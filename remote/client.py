"""BuckyOS-only outbound transport and persistent connection state."""

import http.client
import ssl
import subprocess
import os
from contextlib import ExitStack
import threading

import wire as w

HEX = "[a-f0-9]{64}"
ID = "[a-f0-9]{32}"
CERT = r"-----BEGIN CERTIFICATE-----\n[A-Za-z0-9+/=\n]{32,4096}-----END CERTIFICATE-----\n?"
SAFE_ERRORS = {
    "BINDING_MISMATCH",
    "OBSERVATION_STALE",
    "INVALID_TIMESTAMP",
    "UNSAFE_SOURCE",
    "INVALID_OBSERVATION",
    "OBSERVATION_UNAVAILABLE",
    "PROBE_TIMEOUT",
    "SCOPE_DENIED",
    "UNSUPPORTED_VERSION",
    "RATE_LIMITED",
    "GRANT_INVALID",
    "PAIRING_UNAVAILABLE",
    "NOT_ACTIVE",
    "UNAVAILABLE",
}


def generate():
    def openssl(*args, data=b""):
        return subprocess.run(
            ["/usr/bin/openssl", *args],
            input=data,
            capture_output=True,
            env={},
            timeout=4,
            check=True,
        ).stdout

    key = openssl("genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256")
    csr = openssl(
        "req",
        "-new",
        "-sha256",
        "-subj",
        "/CN=USDBNode",
        "-key",
        "/dev/stdin",
        data=key,
    )
    public = openssl("pkey", "-pubout", "-outform", "DER", data=key)
    return key.decode(), csr.decode(), w.digest(public)


def trust(record):
    w.require(w.matches(record["ca"], CERT), "CA_MISMATCH")
    try:
        der = ssl.PEM_cert_to_DER_cert(record["ca"])
        w.require(record["ca_sha256"] == w.digest(der), "CA_MISMATCH")
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        ctx.hostname_checks_common_name = False
        ctx.load_verify_locations(cadata=der)
        w.require(ctx.cert_store_stats()["x509_ca"] == 1, "CA_MISMATCH")
        return ctx
    except (ValueError, ssl.SSLError):
        raise w.Fault("CA_MISMATCH") from None


def fetch(record, path, payload=None):
    # Direct IPv4 literal, no proxy environment, DNS, URL joins, redirects or
    # platform trust store. A fresh connection rechecks both peers every time.
    ctx = trust(record)
    if path.startswith("/node/"):
        # SSLContext needs pathnames. Anonymous Linux file descriptors avoid
        # copying a client key to the Worker's writable filesystem.
        with ExitStack() as stack:

            def material(name):
                fd = os.memfd_create("usdbnode-tls", os.MFD_CLOEXEC)
                stack.callback(os.close, fd)
                data = record[name].encode()
                w.require(os.write(fd, data) == len(data), "TLS_FAILED", 502)
                return f"/proc/self/fd/{fd}"

            ctx.load_cert_chain(material("certificate"), material("private"))
    conn = http.client.HTTPSConnection(
        record["host"], record["port"], context=ctx, timeout=3
    )
    try:
        headers = {"Content-Type": "application/json"}
        if path == "/node/v1/snapshot":
            headers[w.ACCEPT_SNAPSHOT] = w.DIAGNOSTICS
            headers[w.ACCEPT_ACTIVITY] = w.ACTIVITY
            headers[w.ACCEPT_RECOVERY] = w.RECOVERY
            headers[w.ACCEPT_DISK] = w.DISK
            headers[w.ACCEPT_TXINDEX] = w.TXINDEX
        conn.request(
            "POST" if payload is not None else "GET",
            path,
            w.encode(payload) if payload is not None else None,
            headers,
        )
        response = conn.getresponse()
        w.require(
            response.headers.get_content_type() == "application/json"
            and response.status in (200, 202, 400, 401, 403, 409, 429, 502, 503),
            "INVALID_RESPONSE",
            502,
        )
        value = w.parse(response.read(w.LIMIT + 1))
        w.require(type(value) is dict, "INVALID_RESPONSE", 502)
        if response.status >= 400:
            code = value.get("code")
            raise w.Fault(
                code if code in SAFE_ERRORS else "NODE_REFUSED", response.status
            )
        return value
    except ssl.SSLError:
        raise w.Fault("TLS_FAILED", 502) from None
    except (OSError, http.client.HTTPException):
        raise w.Fault("NODE_OFFLINE", 503) from None
    finally:
        conn.close()


def view(row):
    return {
        k: row[k]
        for k in (
            "id",
            "alias",
            "status",
            "fingerprint",
            "key_sha256",
            "scopes",
            "expires_at",
            "deadline",
            "interval",
            "claim_id",
            "grant_id",
            "last_contact",
        )
        if k in row
    }


class Connections:
    def __init__(self, root, principal, approved):
        w.validate_principal(principal)
        self.principal = principal
        self.approved = w.endpoint(*approved)
        self.directory = w.private_dir(
            root / ("usdbnode-" + w.digest(w.encode(principal)))
        )
        self.lock = threading.RLock()

    def store(self, record):
        w.save(self.directory / (record["id"] + ".json"), w.encode(record))

    def get(self, key):
        w.require(w.matches(key, ID))
        path = self.directory / (key + ".json")
        w.require(
            path.is_file()
            and not path.is_symlink()
            and path.stat().st_uid == os.getuid()
            and not path.stat().st_mode & 0o077,
            "NOT_FOUND",
            404,
        )
        data = w.parse(path.read_bytes())
        w.require(
            data["id"] == key and data["principal"] == self.principal, "FORBIDDEN", 403
        )
        if data["status"] in ("pending", "approved", "active"):
            limit = (
                data["expires_at"] if data["status"] == "active" else data["deadline"]
            )
            if w.now() >= limit:
                self.retire(data, "expired")
        return data

    def retire(self, row, status):
        row.update(status=status)
        for field in ("private", "credential", "certificate"):
            row.pop(field, None)
        self.store(row)

    def request(self, row, path, payload=None):
        w.require(
            w.endpoint(row["host"], row["port"]) == self.approved,
            "ENDPOINT_DENIED",
            403,
        )
        try:
            return fetch(row, path, payload)
        except w.Fault as e:
            if e.code == "GRANT_INVALID" and path.startswith("/node/"):
                self.retire(row, "revoked")
            raise

    def inspect(self, invite):
        w.fields(
            invite,
            "node_id network host port ca ca_sha256 invite_id secret deadline scopes",
        )
        w.require(
            w.endpoint(invite["host"], invite["port"]) == self.approved,
            "ENDPOINT_DENIED",
            403,
        )
        w.require(
            w.matches(invite["node_id"], "node_" + ID)
            and w.valid_network(invite["network"])
            and w.matches(invite["invite_id"], ID)
            and w.matches(invite["secret"], HEX)
            and invite["scopes"] in (w.READ, w.MINING)
        )
        w.require(
            type(invite["deadline"]) is int
            and w.now() < invite["deadline"] <= w.now() + w.TTL + 5,
            "INVITATION_EXPIRED",
        )
        trust(invite)
        return {
            k: invite[k]
            for k in ("node_id", "network", "ca_sha256", "deadline", "scopes")
        }

    def claim(self, body):
        w.fields(body, "invitation scopes ca_sha256")
        invitation = body["invitation"]
        self.inspect(invitation)
        w.require(body["ca_sha256"] == invitation["ca_sha256"], "CA_MISMATCH")
        scopes = body["scopes"]
        w.require(
            scopes == w.READ or invitation["scopes"] == scopes == w.MINING,
            "SCOPE_DENIED",
        )
        key, csr, key_hash = generate()
        response = self.request(
            invitation,
            "/pair/v1/claims",
            dict(
                invite_id=invitation["invite_id"],
                secret=invitation["secret"],
                csr=csr,
                principal=self.principal,
                scopes=scopes,
            ),
        )
        w.fields(response, "claim_id credential deadline interval fingerprint")
        deadline = response["deadline"]
        w.require(
            type(deadline) is int
            and w.now() < deadline <= w.now() + w.TTL + 5
            and w.matches(response["claim_id"], ID)
            and w.matches(response["credential"], HEX)
            and response["interval"] == w.POLL,
            "INVALID_RESPONSE",
            502,
        )
        req = w.approval(
            invitation, self.principal, scopes, key_hash, response["claim_id"], deadline
        )
        w.require(
            response["fingerprint"] == w.digest(w.encode(req)), "APPROVAL_MISMATCH", 502
        )
        row = dict(
            **req,
            id=w.uid(),
            ca=invitation["ca"],
            private=key,
            status="pending",
            alias=invitation["network"]["bundle"] + " · " + invitation["node_id"][-8:],
            credential=response["credential"],
            interval=w.POLL,
            fingerprint=response["fingerprint"],
            next_poll=w.now() + w.POLL,
        )
        self.store(row)
        return view(row)

    def poll(self, row):
        if row["status"] == "pending" and w.now() >= row["next_poll"]:
            row["next_poll"] = w.now() + w.POLL
            self.store(row)
            answer = self.request(
                row,
                "/pair/v1/result",
                dict(claim_id=row["claim_id"], credential=row["credential"]),
            )
            if answer["status"] in ("denied", "cancelled"):
                self.retire(row, answer["status"])
            elif answer["status"] == "approved":
                w.require(
                    w.matches(answer["certificate"], CERT)
                    and w.matches(answer["grant_id"], ID),
                    "INVALID_RESPONSE",
                    502,
                )
                row.update(
                    status="approved",
                    certificate=answer["certificate"],
                    grant_id=answer["grant_id"],
                )
                row.pop("credential")
                # Persist before first activation: a lost reply must be retryable.
                self.store(row)
            else:
                w.require(answer["status"] == "pending", "INVALID_RESPONSE", 502)
        if row["status"] == "approved":
            details = self.request(row, "/node/v1/capabilities")
            w.verify_binding(row, details)
            w.require(
                details["version"] == w.VERSION
                and details["scopes"] in (w.READ, row["scopes"])
                and all(
                    row[k] == details[k]
                    for k in ("grant_id", "key_sha256", "expires_at")
                ),
                "BINDING_MISMATCH",
                409,
            )
            row.update(status="active", last_contact=w.now())
            self.store(row)
        return view(row)

    def snapshot(self, row):
        w.require(row["status"] == "active", "GRANT_INVALID", 403)
        data = self.request(row, "/node/v1/snapshot")
        w.snapshot_check(data)
        w.verify_binding(row, data)
        w.require(
            data["scopes"] in (w.READ, row["scopes"]) and row["expires_at"] > w.now(),
            "SCOPE_DENIED",
            403,
        )
        row["last_contact"] = w.now()
        self.store(row)
        return data

    def disconnect(self, row, body):
        w.fields(body, "mode")
        w.require(body["mode"] in ("forget", "revoke"))
        if body["mode"] == "revoke":
            w.require(row["status"] in ("active", "approved"), "NOT_ACTIVE", 409)
            w.require(
                self.request(row, "/node/v1/revoke-self", {}) == {"status": "revoked"},
                "INVALID_RESPONSE",
                502,
            )
        (self.directory / (row["id"] + ".json")).unlink()
        return dict(status="revoked" if body["mode"] == "revoke" else "local_only")

    def route(self, method, path, body):
        with self.lock:
            if method == "GET" and path == "connections":
                return 200, [
                    view(self.get(p.stem))
                    for p in sorted(self.directory.glob("*.json"))
                ]
            if method == "POST" and path == "pairings/preview":
                w.fields(body, "invitation")
                return 200, self.inspect(body["invitation"])
            if method == "POST" and path == "pairings":
                return 202, self.claim(body)
            match (method, path.split("/")):
                case "GET", ["pairings", key]:
                    return 200, self.poll(self.get(key))
                case "GET", ["connections", key, "snapshot"]:
                    return 200, self.snapshot(self.get(key))
                case "POST", ["connections", key, "disconnect"]:
                    return 200, self.disconnect(self.get(key), body)
            raise w.Fault("NOT_FOUND", 404)
