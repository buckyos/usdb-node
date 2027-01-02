"""Opt-in Linux read-only bridge. No CLI, Docker or RPC access is needed."""

import argparse
import contextlib
import datetime as dt
import ipaddress
import json
import os
import secrets
import socket
import socketserver
import sqlite3
import ssl
import stat
import struct
import sys
import threading
import time
from collections import deque
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID as Usage, NameOID
import wire as w

PEM = serialization.Encoding.PEM
DER = serialization.Encoding.DER
SOCKET = "/run/usdbnode-pair/control.sock"


def public_hash(key):
    return w.digest(
        key.public_bytes(DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    )


def issue(label, public_key, signing_key, expiry, issuer=None, purpose=None, host=None):
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, label)])
    ca = issuer is None
    cert = (
        x509.CertificateBuilder()
        .serial_number(x509.random_serial_number())
        .issuer_name(issuer.subject if issuer else name)
        .subject_name(name)
        .not_valid_before(dt.datetime.now(dt.UTC) - dt.timedelta(seconds=30))
        .not_valid_after(dt.datetime.fromtimestamp(expiry, dt.UTC))
        .public_key(public_key)
        .add_extension(
            x509.BasicConstraints(ca=ca, path_length=0 if ca else None), True
        )
        .add_extension(
            x509.KeyUsage(True, False, False, False, False, ca, ca, False, False), True
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(public_key), False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(
                signing_key.public_key()
            ),
            False,
        )
    )
    if purpose:
        cert = cert.add_extension(x509.ExtendedKeyUsage([purpose]), False)
    if host:
        cert = cert.add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(host))]),
            False,
        )
    return cert.sign(signing_key, hashes.SHA256())


def keys(directory, host):
    def create(name, ca=None):
        key = ec.generate_private_key(ec.SECP256R1())
        crt = issue(
            name,
            key.public_key(),
            ca[0] if ca else key,
            w.now() + 365 * 86400,
            ca[1] if ca else None,
            Usage.SERVER_AUTH if ca else None,
            host if ca else None,
        )
        if name != "server-ca":
            w.save(
                directory / (name + ".key"),
                key.private_bytes(
                    PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
                ),
            )
        w.save(directory / (name + ".pem"), crt.public_bytes(PEM))
        return key, crt

    if not (directory / "grants.sqlite").exists():
        # Never silently regenerate a missing identity from a partial restore.
        w.require(not any(directory.iterdir()), "INCOMPLETE_IDENTITY")
        create("server", create("server-ca"))
        create("client-ca")
    ca = (directory / "server-ca.pem").read_bytes()
    server = x509.load_pem_x509_certificate((directory / "server.pem").read_bytes())
    w.require(
        server.extensions.get_extension_for_class(
            x509.SubjectAlternativeName
        ).value.get_values_for_type(x509.IPAddress)
        == [ipaddress.ip_address(host)],
        "HOST_CHANGED",
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.num_tickets = 0
    context.verify_mode = ssl.CERT_OPTIONAL
    context.load_cert_chain(directory / "server.pem", directory / "server.key")
    context.load_verify_locations(directory / "client-ca.pem")
    client_key = serialization.load_pem_private_key(
        (directory / "client-ca.key").read_bytes(), None
    )
    client_ca = x509.load_pem_x509_certificate(
        (directory / "client-ca.pem").read_bytes()
    )
    w.require(
        public_hash(client_ca.public_key()) == public_hash(client_key.public_key()),
        "INCOMPLETE_IDENTITY",
    )
    return context, ca.decode(), client_key, client_ca


def observe(path):
    try:
        folder = path.parent.lstat()
        w.require(
            stat.S_ISDIR(folder.st_mode) and not folder.st_mode & 0o027,
            "UNSAFE_SOURCE",
            503,
        )
        with os.fdopen(
            os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
        ) as f:
            meta = os.fstat(f.fileno())
            w.require(
                stat.S_ISREG(meta.st_mode)
                and meta.st_uid == folder.st_uid
                and not meta.st_mode & 0o027
                and meta.st_size <= w.LIMIT,
                "UNSAFE_SOURCE",
                503,
            )
            data = w.parse(f.read(w.LIMIT + 1))
    except OSError:
        raise w.Fault("OBSERVATION_UNAVAILABLE", 503) from None
    if isinstance(data, dict) and "error" in data:
        code = data["error"]
        if code in ("PROBE_TIMEOUT", "OBSERVATION_STALE", "OBSERVATION_UNAVAILABLE",
                    "INVALID_TIMESTAMP", "BINDING_MISMATCH", "UNSAFE_SOURCE", "UNSUPPORTED_VERSION"):
            raise w.Fault(code, 503)
        raise w.Fault("INVALID_OBSERVATION", 502)
    w.snapshot_check(data)
    w.require(
        data["served_at_ms"] <= time.time_ns() // 1_000_000, "INVALID_TIMESTAMP", 503
    )
    return data


def request_key(pem):
    w.require(
        w.matches(
            pem,
            r"-----BEGIN CERTIFICATE REQUEST-----[A-Za-z0-9+/=\r\n]{1,4096}-----END CERTIFICATE REQUEST-----\n?",
        )
    )
    try:
        csr = x509.load_pem_x509_csr(pem.encode())
        key = csr.public_key()
        w.require(
            isinstance(key, ec.EllipticCurvePublicKey)
            and isinstance(key.curve, ec.SECP256R1)
            and isinstance(csr.signature_hash_algorithm, hashes.SHA256)
            and csr.is_signature_valid,
            "INVALID_CSR",
        )
        return key
    except ValueError:
        raise w.Fault("INVALID_CSR") from None


def check_secret(secret, expected):
    w.require(
        w.matches(secret, "[a-f0-9]{64}")
        and secrets.compare_digest(w.digest(secret.encode()), expected),
        "PAIRING_UNAVAILABLE",
        403,
    )


def summary(row):
    return {
        k: v
        for k, v in row.items()
        if k
        in (
            "id",
            "status",
            "revision",
            "request",
            "fingerprint",
            "grant_id",
            "deadline",
            "approved_at",
            "revoked_at",
            "activated_at",
            "created_at",
            "serial",
        )
    }


class Reader:
    def __init__(self, directory, source, host, port, peer, mining=False):
        self.host, self.port = w.endpoint(host, port)
        self.peer = w.endpoint(peer, port)[0]
        self.source = source
        self.mining = mining
        self.tls, self.ca, self.signer, self.issuer = keys(
            w.private_dir(directory), host
        )
        self.ca_hash = w.digest(ssl.PEM_cert_to_DER_cert(self.ca))
        self.lock = threading.Lock()
        self.rate = deque()
        self.claim_rate = {}
        self.db = sqlite3.connect(directory / "grants.sqlite", check_same_thread=False)
        self.db.executescript("""
            PRAGMA secure_delete=ON;
            CREATE TABLE IF NOT EXISTS records(id TEXT PRIMARY KEY, body BLOB NOT NULL);
            CREATE TABLE IF NOT EXISTS events(at INTEGER, id TEXT, action TEXT, subject TEXT);
            CREATE TABLE IF NOT EXISTS clock(last INTEGER);
            INSERT INTO clock SELECT 0 WHERE NOT EXISTS (SELECT 1 FROM clock);
        """)
        self.db.commit()

    def save(self, row, action=None):
        self.db.execute(
            "INSERT OR REPLACE INTO records VALUES (?,?)", (row["id"], w.encode(row))
        )
        if action:
            subject = row.get("request", {}).get("principal", {}).get("subject")
            self.db.execute(
                "INSERT INTO events VALUES(?,?,?,?)",
                (w.now(), row["id"], action, subject),
            )

    def load(self, key):
        w.require(w.matches(key, "[a-f0-9]{32}"))
        row = self.db.execute("SELECT body FROM records WHERE id=?", (key,)).fetchone()
        w.require(row, "UNAVAILABLE", 403)
        return w.parse(row[0])

    @contextlib.contextmanager
    def transaction(self, admin=False):
        with self.lock, self.db:
            self.db.execute("BEGIN IMMEDIATE")
            now = w.now()
            last = self.db.execute("SELECT last FROM clock").fetchone()[0]
            if not admin:
                w.require(now >= last, "INVALID_TIMESTAMP", 503)
            self.db.execute("UPDATE clock SET last=max(last,?)", (now,))
            for (raw,) in self.db.execute(
                "SELECT body FROM records WHERE json_extract(CAST(body AS TEXT),'$.status') IN ('invited','pending','approved','active')"
            ).fetchall():
                row = w.parse(raw)
                deadline = (
                    row["request"]["expires_at"]
                    if row["status"] == "active"
                    else row["deadline"]
                )
                if now >= deadline:
                    self.close_row(row, "expired")
            yield

    def close_row(self, row, status):
        row.update(status=status, revision=row["revision"] + 1)
        for k in ("proof", "poll", "csr", "certificate"):
            if k == "poll" and status in ("denied", "cancelled"):
                continue
            row.pop(k, None)
        self.save(row, status)

    def admin(self, command):
        op = command["action"]
        with self.transaction(op in ("list", "audit", "revoke", "deny", "cancel")):
            if op == "identity":
                data = observe(self.source)
                return dict(
                    node_id=data["node_id"],
                    network=data["network"],
                    ca_sha256=self.ca_hash,
                    host=self.host,
                    port=self.port,
                )
            if op == "audit":
                return [
                    dict(zip(("at", "id", "action", "subject"), event))
                    for event in self.db.execute(
                        "SELECT * FROM events ORDER BY rowid DESC LIMIT 100"
                    )
                ]
            if op == "list":
                return [
                    summary(w.parse(raw))
                    for (raw,) in self.db.execute(
                        "SELECT body FROM records ORDER BY rowid DESC"
                    )
                ]
            if op == "invite":
                data = observe(self.source)
                scopes = w.MINING if command.get("mining") else w.READ
                w.require(
                    scopes == w.READ or self.mining and "mining.read" in data["scopes"],
                    "SCOPE_DENIED",
                )
                secret, key, now = secrets.token_hex(32), w.uid(), w.now()
                binding = dict(
                    node_id=data["node_id"],
                    network=data["network"],
                    invite_id=key,
                    host=self.host,
                    port=self.port,
                    ca_sha256=self.ca_hash,
                    scopes=scopes,
                )
                self.save(
                    dict(
                        id=key,
                        binding=binding,
                        revision=1,
                        status="invited",
                        created_at=now,
                        proof=w.digest(secret.encode()),
                        deadline=now + w.TTL,
                    ),
                    "invite",
                )
                return dict(**binding, secret=secret, ca=self.ca, deadline=now + w.TTL)
            row = self.load(command["id"])
            if op == "approve":
                w.require(
                    row["status"] == "pending"
                    and command.get("fingerprint") == row["fingerprint"],
                    "APPROVAL_MISMATCH",
                )
                req = row["request"]
                observation = self.check(req)
                w.require(
                    req["scopes"] == w.READ
                    or self.mining
                    and "mining.read" in observation["scopes"],
                    "SCOPE_DENIED",
                    403,
                )
                key = request_key(row.pop("csr"))
                w.require(
                    req["key_sha256"] == public_hash(key)
                    and row["fingerprint"] == w.digest(w.encode(req)),
                    "APPROVAL_MISMATCH",
                )
                grant = w.uid()
                w.require(
                    req["expires_at"] < self.issuer.not_valid_after_utc.timestamp(),
                    "CA_RENEWAL_REQUIRED",
                )
                cert = issue(
                    grant,
                    key,
                    self.signer,
                    req["expires_at"],
                    self.issuer,
                    Usage.CLIENT_AUTH,
                )
                row.update(
                    approved_at=w.now(),
                    status="approved",
                    serial=str(cert.serial_number),
                    grant_id=grant,
                    certificate=cert.public_bytes(PEM).decode(),
                    cert_hash=w.digest(cert.public_bytes(DER)),
                )
                self.save(row, op)
            elif op == "revoke":
                w.require(row["status"] in ("active", "approved"), "NOT_ACTIVE")
                row["revoked_at"] = w.now()
                self.close_row(row, "revoked")
            elif op in ("deny", "cancel"):
                w.require(
                    row["status"] == "pending"
                    or op == "cancel"
                    and row["status"] == "invited",
                    "NOT_PENDING",
                )
                self.close_row(row, "denied" if op == "deny" else "cancelled")
            else:
                raise w.Fault("INVALID_COMMAND")
            return summary(row)

    def check(self, req):
        w.require(
            (req["ca_sha256"], req["host"], req["port"])
            == (self.ca_hash, self.host, self.port),
            "BINDING_MISMATCH",
            409,
        )
        data = observe(self.source)
        w.verify_binding(req, data)
        return data

    def pair(self, path, body):
        with self.transaction():
            # There is exactly one allowed source per listener.
            stamp = time.monotonic()
            while self.rate and self.rate[0] <= stamp - 60:
                self.rate.popleft()
            w.require(len(self.rate) < 48, "RATE_LIMITED", 429)
            self.rate.append(stamp)
            if path == "/pair/v1/claims":
                w.fields(body, "invite_id secret principal scopes csr")
                row = self.load(body["invite_id"])
                w.require(row["status"] == "invited", "PAIRING_UNAVAILABLE", 403)
                self.claim_rate = {
                    k: v for k, v in self.claim_rate.items() if v[0] > stamp - 60
                }
                key = row["id"]
                failures = self.claim_rate.get(key, (stamp, 0))
                w.require(failures[1] < 6, "RATE_LIMITED", 429)
                self.claim_rate[key] = (failures[0], failures[1] + 1)
                check_secret(body["secret"], row["proof"])
                invite = row["binding"]
                data = self.check(invite)
                scopes = body["scopes"]
                w.require(
                    scopes == w.READ
                    or (
                        self.mining
                        and invite["scopes"] == scopes == w.MINING
                        and "mining.read" in data["scopes"]
                    ),
                    "SCOPE_DENIED",
                    403,
                )
                w.validate_principal(body["principal"])
                key = request_key(body["csr"])
                poll, claim, now = secrets.token_hex(32), w.uid(), w.now()
                request = w.approval(
                    invite,
                    body["principal"],
                    scopes,
                    public_hash(key),
                    claim,
                    now + w.TTL,
                )
                self.close_row(row, "claimed")
                fingerprint = w.digest(w.encode(request))
                self.save(
                    dict(
                        id=claim,
                        request=request,
                        status="pending",
                        revision=1,
                        deadline=now + w.TTL,
                        poll=w.digest(poll.encode()),
                        csr=body["csr"],
                        next_poll=now + w.POLL,
                        fingerprint=fingerprint,
                        created_at=now,
                    ),
                    "claim",
                )
                return 202, dict(
                    claim_id=claim,
                    credential=poll,
                    deadline=now + w.TTL,
                    interval=w.POLL,
                    fingerprint=fingerprint,
                )
            w.require(path == "/pair/v1/result", "NOT_FOUND", 404)
            w.fields(body, "claim_id credential")
            row = self.load(body["claim_id"])
            w.require(
                row["status"] in ("pending", "approved", "denied", "cancelled"),
                "PAIRING_UNAVAILABLE",
                403,
            )
            if row["status"] in ("denied", "cancelled"):
                w.require(row["deadline"] > w.now(), "PAIRING_UNAVAILABLE", 403)
                check_secret(body["credential"], row.get("poll", ""))
                return 200, dict(status=row["status"])
            check_secret(body["credential"], row["poll"])
            w.require(row["next_poll"] <= w.now(), "RATE_LIMITED", 429)
            row["next_poll"] = w.now() + w.POLL
            self.save(row)
            if row["status"] == "pending":
                return 202, dict(status="pending")
            self.check(row["request"])
            return 200, dict(
                status="approved",
                certificate=row["certificate"],
                grant_id=row["grant_id"],
            )

    def business(self, path, der):
        w.require(der, "CLIENT_CERT_REQUIRED", 401)
        with self.transaction(admin=path == "/node/v1/revoke-self"):
            cert = x509.load_der_x509_certificate(der)
            grant = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value
            match = self.db.execute(
                "SELECT id FROM records WHERE json_extract(CAST(body AS TEXT),'$.grant_id')=?",
                (grant,),
            ).fetchone()
            w.require(match, "GRANT_INVALID", 403)
            row = self.load(match[0])
            req = row["request"]
            w.require(
                row["status"] in ("approved", "active")
                and row["cert_hash"] == w.digest(der)
                and row["serial"] == str(cert.serial_number)
                and req["key_sha256"] == public_hash(cert.public_key())
                and row["fingerprint"] == w.digest(w.encode(req))
                and row["revision"] == req["revision"]
                and req["scopes"] in (w.READ, w.MINING),
                "GRANT_INVALID",
                403,
            )
            if path == "/node/v1/revoke-self":
                row["revoked_at"] = w.now()
                self.close_row(row, "revoked")
                return 200, dict(status="revoked")
            data = self.check(req)
            if "mining.read" not in req["scopes"] or not self.mining:
                data.pop("mining", None)
                data["scopes"] = w.READ
            if path == "/node/v1/capabilities":
                if row["status"] == "approved":
                    row.update(status="active", activated_at=w.now())
                    row.pop("poll")
                    row.pop("certificate")
                    self.save(row, "activate")
                return 200, dict(
                    grant_id=grant,
                    node_id=req["node_id"],
                    network=req["network"],
                    key_sha256=req["key_sha256"],
                    expires_at=req["expires_at"],
                    scopes=data["scopes"],
                    version=w.VERSION,
                    versions=[w.VERSION, w.DIAGNOSTICS, w.ACTIVITY, w.RECOVERY, w.DISK, w.TXINDEX],
                )
            w.require(row["status"] == "active", "NOT_ACTIVE", 403)
            data["served_at_ms"] = time.time_ns() // 1_000_000
            return 200, data


class PrivateHTTP(w.Handler):
    def route(self, body):
        reader = self.server.reader
        peer = self.connection.getpeercert(binary_form=True)
        if (self.command, self.path) in {
            ("GET", "/node/v1/capabilities"),
            ("GET", "/node/v1/snapshot"),
            ("POST", "/node/v1/revoke-self"),
        }:
            w.require(body is None or body == {})
            accepted = self.single(w.ACCEPT_SNAPSHOT)
            status, data = reader.business(self.path, peer)
            if self.path == "/node/v1/snapshot":
                data = w.negotiate(
                    data, accepted, self.single(w.ACCEPT_ACTIVITY),
                    self.single(w.ACCEPT_RECOVERY), self.single(w.ACCEPT_DISK), self.single(w.ACCEPT_TXINDEX),
                )
            return status, data
        if self.command == "POST" and self.path in (
            "/pair/v1/claims",
            "/pair/v1/result",
        ):
            w.require(not peer, "WRONG_CHANNEL", 403)
            return reader.pair(self.path, body)
        raise w.Fault("NOT_FOUND", 404)


class PrivateServer(w.Server):
    def __init__(self, reader):
        self.reader = reader
        super().__init__((reader.host, reader.port), PrivateHTTP)

    def verify_request(self, request, address):
        return address[0] == self.reader.peer

    def finish_request(self, request, address):
        with self.reader.tls.wrap_socket(request, server_side=True) as tls:
            super().finish_request(tls, address)


class Control(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(5)
        try:
            _, uid, _ = struct.unpack(
                "3i", self.request.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            )
            w.require(uid == os.getuid(), "OPERATOR_REQUIRED")
            response = dict(
                result=self.server.reader.admin(w.parse(self.rfile.readline(4096)))
            )
        except w.Fault as exc:
            response = dict(error=exc.code)
        except Exception:
            response = dict(error="CONTROL_FAILED")
        self.wfile.write(w.encode(response))


def main():
    os.umask(0o077)
    cli = argparse.ArgumentParser()
    cli.add_argument("--socket", default=SOCKET)
    subs = cli.add_subparsers(dest="action", required=True)
    start = subs.add_parser("serve")
    start.add_argument("--host", required=True)
    start.add_argument("--peer", required=True)
    start.add_argument("--port", type=int, default=28441)
    start.add_argument("--state", type=Path, default=Path("/var/lib/usdbnode-pair"))
    start.add_argument(
        "--source",
        type=Path,
        default=Path("/var/lib/usdbnode-observations/current.json"),
    )
    for command in (
        "serve",
        "invite",
        "approve",
        "cancel",
        "deny",
        "revoke",
        "list",
        "audit",
        "identity",
    ):
        p = start if command == "serve" else subs.add_parser(command)
        if command in ("serve", "invite"):
            p.add_argument("--mining", action="store_true")
        if command in ("approve", "cancel", "deny", "revoke"):
            p.add_argument("id")
        if command == "approve":
            p.add_argument("fingerprint")
    args = cli.parse_args()
    if args.action == "serve":
        reader = Reader(
            args.state, args.source, args.host, args.port, args.peer, args.mining
        )
        path = Path(args.socket)
        w.private_dir(path.parent)
        with PrivateServer(reader) as server:
            path.unlink(missing_ok=True)
            with socketserver.UnixStreamServer(args.socket, Control) as admin:
                os.chmod(path, 0o600)
                admin.reader = reader
                threading.Thread(target=admin.serve_forever, daemon=True).start()
                print("USDBNode private reader ready", flush=True)
                server.serve_forever()
    else:
        with socket.socket(socket.AF_UNIX) as conn:
            conn.settimeout(5)
            conn.connect(args.socket)
            conn.sendall(w.encode(vars(args)) + b"\n")
            result = json.loads(conn.makefile("rb").read())
        if "error" in result:
            sys.exit(result["error"])
        print(
            json.dumps(result["result"], indent=None if args.action == "invite" else 2)
        )


if __name__ == "__main__":
    main()
