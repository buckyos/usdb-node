"""Short-lived, ticket-authenticated access to one explicitly provisioned M1 origin."""

import http.client
import ipaddress
import os
from pathlib import Path
import socket
import threading
from urllib.parse import urlsplit

import wire as w

SOURCE_ID = "lan"
PREFIX = "/api/v1/"
SESSION_SECONDS = 900
MAX_SESSIONS = 32


def target(origin):
    """Only the canonical M1 HTTP origin is eligible. No hostnames or arbitrary ports."""
    w.require(type(origin) is str, "ENDPOINT_DENIED")
    try:
        ip = ipaddress.IPv4Address(urlsplit(origin).hostname)
    except (ValueError, TypeError):
        raise w.Fault("ENDPOINT_DENIED") from None
    w.require(origin == f"http://{ip}:28041", "ENDPOINT_DENIED")
    if str(ip) != "127.0.0.1":
        w.endpoint(str(ip), 28041)
        w.require(ip.packed[3] not in (0, 255), "ENDPOINT_DENIED")
    return ip


def direct_connection(ip, ood_ipv4=None):
    """No router on the LAN. A pinned Docker deployment needs one hop out of its bridge."""
    host = str(ip)
    conn = http.client.HTTPConnection(host, 28041, timeout=3)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.settimeout(3)
        bridge = (
            ood_ipv4 is not None
            and os.environ.get("BUCKYOS_HOST_GATEWAY") == "host.docker.internal"
            and Path("/.dockerenv").is_file()
        )
        if bridge:
            # This socket can cross the Docker host, but not a second IP router.
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_TTL, 2)
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_DONTROUTE, 1)
        sock.connect((host, 28041))
        source = ipaddress.IPv4Address(sock.getsockname()[0])
        if bridge:
            w.endpoint(str(source), 28041)
            w.require(source.packed[:3] != ip.packed[:3], "ENDPOINT_DENIED", 403)
        else:
            w.require(source.packed[:3] == ip.packed[:3], "ENDPOINT_DENIED", 403)
            w.require(ood_ipv4 is None or source == ood_ipv4, "ENDPOINT_DENIED", 403)
        conn.sock = sock
        return conn
    except Exception:
        sock.close()
        raise


def exchange(ip, path, session=None, ticket=None, *, ood_ipv4=None):
    """Use a fresh connection. Never forward Zone credentials, follow redirects or retry login."""
    headers = {"Content-Type": "application/json", w.ACCEPT_SNAPSHOT: w.DIAGNOSTICS}
    if path == "connections/local/snapshot":
        headers[w.ACCEPT_ACTIVITY] = w.ACTIVITY
        headers[w.ACCEPT_RECOVERY] = w.RECOVERY
        headers[w.ACCEPT_DISK] = w.DISK
        headers[w.ACCEPT_TXINDEX] = w.TXINDEX
    if session:
        headers.update(
            {"Cookie": session["cookie"], "X-USDBNode-Proof": session["proof"]}
        )
    method = "GET" if path == "connections/local/snapshot" else "POST"
    if method == "POST":
        headers["Origin"] = f"http://{ip}:28041"
    conn = None
    try:
        conn = direct_connection(ip, ood_ipv4)
        conn.request(
            method,
            PREFIX + path,
            w.encode({"ticket": ticket}) if ticket else None,
            headers,
        )
        response = conn.getresponse()
        if response.status == 401:
            raise w.Fault("INVALID_TICKET" if ticket else "LAN_LOGIN_REQUIRED", 401)
        if path == "logout":
            w.require(response.status == 204, "NODE_REFUSED", 502)
            return
        w.require(
            response.headers.get_content_type() == "application/json"
            and response.status in (200, 409, 502, 503, 504),
            "NODE_REFUSED",
            502,
        )
        body = w.parse(response.read(w.LIMIT + 1))
        w.require(type(body) is dict, "INVALID_OBSERVATION", 502)
        if response.status != 200:
            code = body.get("code")
            if code in (
                "PROBE_TIMEOUT",
                "OBSERVATION_STALE",
                "UNSAFE_SOURCE",
                "OBSERVATION_UNAVAILABLE",
                "INVALID_OBSERVATION",
                "BINDING_MISMATCH",
                "UNSUPPORTED_VERSION",
            ):
                raise w.Fault(code, 503)
            raise w.Fault("NODE_REFUSED", 502)
        if ticket:
            cookie = (response.getheader("Set-Cookie") or "").split(";")[0]
            w.require(
                w.matches(cookie, r"usdbnode=[a-f0-9]{64}")
                and w.matches(body.get("proof"), r"[a-f0-9]{64}"),
                "NODE_REFUSED",
                502,
            )
            return dict(cookie=cookie, proof=body["proof"])
        return body
    except (OSError, http.client.HTTPException):
        raise w.Fault("NODE_OFFLINE", 503) from None
    finally:
        if conn is not None:
            conn.close()


class Source:
    """Keep M1 secrets in memory, isolated per verified Desktop session."""

    def __init__(self, policy):
        w.require(type(policy) is dict)
        w.fields(
            policy,
            "origin node_id network" + (" ood_ipv4" if "ood_ipv4" in policy else ""),
        )
        self.ip = target(policy["origin"])
        self.ood_ipv4 = None
        if "ood_ipv4" in policy:
            host = policy["ood_ipv4"]
            w.endpoint(host, 28041)
            self.ood_ipv4 = ipaddress.IPv4Address(host)
            w.require(
                self.ood_ipv4.packed[:3] == self.ip.packed[:3]
                and self.ood_ipv4.packed[3] not in (0, 255)
                and self.ood_ipv4 != self.ip,
                "ENDPOINT_DENIED",
            )
        w.require(
            w.matches(policy["node_id"], r"node_[a-f0-9]{32}")
            and w.valid_network(policy["network"])
        )
        self.policy = policy
        self.sessions = {}
        self.lock = threading.Lock()

    def _active(self, key):
        now = w.now()
        self.sessions = {
            k: v for k, v in self.sessions.items() if v["expires_at"] > now
        }
        return self.sessions.get(key)

    def view(self, key):
        with self.lock:
            session = self._active(key)
            return dict(
                id=SOURCE_ID,
                alias=self.policy["origin"],
                transport="http",
                status="active" if session else "locked",
                expires_at=session["expires_at"] if session else 0,
            )

    def login(self, key, ttl, body):
        w.fields(body, "ticket")
        w.require(w.matches(body["ticket"], r"[0-9a-f]{64}"), "INVALID_TICKET")
        with self.lock:
            w.require(not self._active(key), "ALREADY_CONNECTED", 409)
            w.require(len(self.sessions) < MAX_SESSIONS, "RATE_LIMITED", 429)
            expires = w.now() + min(ttl, SESSION_SECONDS)
            session = exchange(
                self.ip, "login", ticket=body["ticket"], ood_ipv4=self.ood_ipv4
            )
            self.sessions[key] = dict(session, expires_at=expires)
        return {"status": "connected"}

    def logout(self, key):
        with self.lock:
            session = self.sessions.pop(key, None)
        if session:
            try:
                exchange(self.ip, "logout", session, ood_ipv4=self.ood_ipv4)
            except w.Fault:
                return {"status": "local_only"}
        return {"status": "signed_out"}

    def snapshot(self, key):
        with self.lock:
            session = self._active(key)
        w.require(session, "LAN_LOGIN_REQUIRED", 401)
        try:
            data = exchange(
                self.ip, "connections/local/snapshot", session, ood_ipv4=self.ood_ipv4
            )
            w.snapshot_check(data)
            w.verify_binding(self.policy, data)
        except w.Fault as e:
            if e.code in ("LAN_LOGIN_REQUIRED", "BINDING_MISMATCH"):
                with self.lock:
                    if self.sessions.get(key) is session:
                        self.sessions.pop(key)
            raise
        with self.lock:
            w.require(self._active(key) is session, "LAN_LOGIN_REQUIRED", 401)
        return data
