"""Strict, shared protocol for the private reader and the BuckyOS application."""

import hashlib
import ipaddress
import json
import logging
import os
import re
import secrets
import socketserver
import stat
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

LIMIT = 256 * 1024
TTL = 300
POLL = 5
LIFETIME = 30 * 86400
VERSION = "usdbnode.snapshot.v1"
DIAGNOSTICS = "usdbnode.snapshot.v2"
ACTIVITY = "usdbnode.snapshot.v3"
RECOVERY = "usdbnode.snapshot.v4"
DISK = "usdbnode.snapshot.v5"
TXINDEX = "usdbnode.snapshot.v6"
ACCEPT_TXINDEX = "X-USDBNode-Accept-Txindex"
ACCEPT_DISK = "X-USDBNode-Accept-Disk"
ACCEPT_RECOVERY = "X-USDBNode-Accept-Recovery"
ACCEPT_SNAPSHOT = "X-USDBNode-Accept-Snapshot"
ACCEPT_ACTIVITY = "X-USDBNode-Accept-Activity"
READ = ["node.read"]
MINING = [*READ, "mining.read"]
SCHEMA = json.loads(
    (
        Path(__file__).resolve().parent / "snapshot.schema.json"
        if (Path(__file__).resolve().parent / "snapshot.schema.json").is_file()
        else Path(__file__).resolve().parent.parent / "contracts/snapshot.schema.json"
    ).read_bytes()
)


class Fault(Exception):
    def __init__(self, code, status=400):
        super().__init__(code)
        self.code, self.status = code, status


def require(value, code="INVALID_REQUEST", status=400):
    if not value:
        raise Fault(code, status)


def now():
    return int(time.time())


def uid():
    return secrets.token_hex(16)


def digest(value):
    return hashlib.sha256(value).hexdigest()


def encode(value):
    return json.dumps(
        value, separators=(",", ":"), sort_keys=True, allow_nan=False
    ).encode()


def reject(_value):
    raise Fault("INVALID_REQUEST")


def parse(data):
    def unique(pairs):
        obj = dict(pairs)
        require(len(obj) == len(pairs))
        return obj

    try:
        require(len(data) <= LIMIT)
        return json.loads(
            data.decode("utf-8"),
            object_pairs_hook=unique,
            parse_float=reject,
            parse_constant=reject,
        )
    except (ValueError, RecursionError):
        raise Fault("INVALID_REQUEST") from None


def fields(value, names):
    require(type(value) is dict and set(value) == set(names.split()))


def matches(value, pattern):
    return type(value) is str and bool(re.fullmatch(pattern, value))


def endpoint(host, port):
    require(
        matches(host, r"[0-9.]{7,15}") and type(port) is int and 20000 <= port <= 65535,
        "ENDPOINT_DENIED",
    )
    try:
        ip = ipaddress.IPv4Address(host)
    except ValueError:
        raise Fault("ENDPOINT_DENIED") from None
    require(
        str(ip) == host
        and any(
            ip in ipaddress.ip_network(cidr)
            for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
        ),
        "ENDPOINT_DENIED",
    )
    return host, port


def validate_principal(principal):
    fields(principal, "zone_id app_id app_instance_id subject")
    for value in principal.values():
        require(matches(value, r"[A-Za-z0-9][A-Za-z0-9.:_@-]{0,253}"))
    require(
        principal["app_id"].startswith("did:bns:usdbnode.")
        and principal["app_instance_id"].endswith("@" + principal["subject"])
    )


def approval(invite, principal, scopes, key_hash, claim_id, deadline):
    # Both ends construct this independently. No CSR-provided text is displayed.
    return dict(
        revision=1,
        invite_id=invite["invite_id"],
        claim_id=claim_id,
        node_id=invite["node_id"],
        network=invite["network"],
        host=invite["host"],
        port=invite["port"],
        ca_sha256=invite["ca_sha256"],
        principal=principal,
        scopes=scopes,
        key_sha256=key_hash,
        deadline=deadline,
        expires_at=deadline - TTL + LIFETIME,
    )


def validator(schema):
    # The Linux reader uses the system package. The offline Worker ships the
    # pure Python draft-07 evaluator. Both use common keywords plus $defs.
    try:
        from jsonschema import Draft202012Validator
    except ImportError:
        import fastjsonschema

        compatible = json.loads(
            json.dumps(schema).replace("#/$defs/", "#/definitions/")
        )
        compatible.pop("$schema", None)
        if "$defs" in compatible:
            compatible["definitions"] = compatible.pop("$defs")
        validate = fastjsonschema.compile(compatible, use_default=False)

        def valid(value):
            try:
                validate(value)
                return True
            except fastjsonschema.JsonSchemaException:
                return False

        return valid
    return Draft202012Validator(schema).is_valid


valid_network = validator(SCHEMA["properties"]["network"])
valid_snapshot = validator(SCHEMA)


def snapshot_check(data):
    require(
        type(data) is dict and data.get("schema_version") in (VERSION, DIAGNOSTICS, ACTIVITY, RECOVERY, DISK, TXINDEX),
        "UNSUPPORTED_VERSION",
        502,
    )
    require(valid_snapshot(data), "INVALID_OBSERVATION", 502)
    # JSON Schema bounds each number, but cannot compare two properties.
    index = data.get("txindex", {})
    if "index_height" in index:
        require(index["index_height"] <= index["core_height"] and
                (index["state"] != "READY" or index["index_height"] == index["core_height"]),
                "INVALID_OBSERVATION", 502)
    info = data.get("recovery")
    if info and info["reason"] == "RESOURCE_REBUDGET_REQUIRED":
        require(info["current_bytes"] < info["recorded_bytes"], "INVALID_OBSERVATION", 502)
    observed = data["observed_at_ms"]
    published = data["served_at_ms"]
    current = time.time_ns() // 1_000_000
    require(observed <= published <= current + 2000, "INVALID_TIMESTAMP", 503)
    require(current - observed <= 120000, "OBSERVATION_STALE", 503)
    at = data.get("disk", {}).get("at_ms")
    if at is not None and (at > published or current - at > 180000):
        data["disk"] = {"status": "stale"}


def negotiate(data, accepted, activity=None, recovery=None, disk=None, txindex=None):
    """Drop unsupported extensions in order without mutating the source snapshot."""
    if data["schema_version"] == TXINDEX:
        if txindex == TXINDEX:
            return data
        version = next((v for k, v in (("disk", DISK), ("recovery", RECOVERY), ("activity", ACTIVITY),
                                       ("diagnostic", DIAGNOSTICS)) if k in data), VERSION)
        data = dict(data, schema_version=version)
        del data["txindex"]
    if data["schema_version"] == DISK:
        if disk == DISK:
            return data
        data = dict(data, schema_version=RECOVERY if "recovery" in data else ACTIVITY)
        del data["disk"]
    if data["schema_version"] == RECOVERY:
        if recovery == RECOVERY:
            return data
        data = dict(data, schema_version=ACTIVITY if "activity" in data else DIAGNOSTICS)
        del data["recovery"]
    if data["schema_version"] == ACTIVITY:
        if activity == ACTIVITY:
            return data
        data = dict(data, schema_version=DIAGNOSTICS if "diagnostic" in data else VERSION)
        del data["activity"]
    if data["schema_version"] == DIAGNOSTICS and accepted != DIAGNOSTICS:
        data = dict(data, schema_version=VERSION)
        del data["diagnostic"]
    return data


def verify_binding(record, data):
    require(
        all(data.get(k) == record[k] for k in ("node_id", "network")),
        "BINDING_MISMATCH",
        409,
    )


def private_dir(path):
    path.mkdir(mode=0o700, exist_ok=True)
    meta = path.lstat()
    require(
        stat.S_ISDIR(meta.st_mode)
        and meta.st_uid == os.getuid()
        and not meta.st_mode & 0o077,
        "UNSAFE_STORAGE",
        503,
    )
    return path


def save(path, data):
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
        d = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(d)
        finally:
            os.close(d)
    finally:
        Path(name).unlink(missing_ok=True)


class Server(socketserver.ThreadingMixIn, HTTPServer):
    daemon_threads = True
    request_queue_size = 24

    def __init__(self, address, handler):
        self.slots = threading.BoundedSemaphore(16)
        super().__init__(address, handler)

    def process_request(self, request, address):
        if not self.slots.acquire(False):
            self.shutdown_request(request)
            return
        super().process_request(request, address)

    def process_request_thread(self, request, address):
        try:
            request.settimeout(5)
            super().process_request_thread(request, address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        # Do not write TLS material, request data or Python exceptions to logs.
        pass


class Handler(BaseHTTPRequestHandler):
    server_version = "USDBNode"
    sys_version = ""

    def log_message(self, *args):
        pass

    def single(self, key):
        values = self.headers.get_all(key, [])
        require(len(values) <= 1)
        return values[0] if values else ""

    def handle_request(self):
        try:
            require(
                self.requestline.split()[1] == self.path
                and self.path.startswith("/")
                and "?" not in self.path
                and "#" not in self.path,
                "NOT_FOUND",
                404,
            )
            require("Transfer-Encoding" not in self.headers)
            length = self.single("Content-Length") or "0"
            require(matches(length, r"[0-9]{1,6}") and int(length) <= 32768)
            if self.command == "POST":
                require(
                    self.single("Content-Type").split(";")[0].strip().lower()
                    == "application/json",
                    "JSON_REQUIRED",
                    415,
                )
                data = self.rfile.read(int(length))
                require(len(data) == int(length))
                body = parse(data)
                require(type(body) is dict)
            else:
                require(length == "0")
                body = None
            status, value = self.route(body)
        except Fault as error:
            status, value = error.status, dict(code=error.code, request_id=uid())
        except Exception as exc:
            status, value = 503, dict(code="SERVICE_UNAVAILABLE", request_id=uid())
            logging.error(
                "request_id=%s error_type=%s", value["request_id"], type(exc).__name__
            )
        if status >= 400:
            logging.warning(
                "request_id=%s status=%s code=%s",
                value["request_id"],
                status,
                value["code"],
            )
        mime = "application/json"
        if isinstance(value, tuple):
            mime, payload = value
        else:
            payload = encode(value)
        self.send_response(status)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy", getattr(self.server, "csp", "default-src 'none'")
        )
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(payload)

    do_GET = do_POST = handle_request
