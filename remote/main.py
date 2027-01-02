"""BuckyOS standard Worker entry point. Authentication is per request."""

import base64
import hashlib
import hmac
import http.client
import json
import os
import secrets
from pathlib import Path

import wire as w
from client import Connections
from lan import Source

ROOT = Path(__file__).resolve().parent
SESSION = "buckyos_session_token="


def jwt_body(token):
    raw = token.split(".")[1]
    return w.parse(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))


class VerifyHub:
    def __init__(self, host):
        self.host = host

    def __call__(self, token, target):
        seq = secrets.randbelow(2**48)
        query = dict(
            method="verify_token",
            sys=[seq],
            params=dict(session_token=token, expected_target=target),
        )
        conn = http.client.HTTPConnection(self.host, 3180, timeout=2)
        try:
            conn.request(
                "POST",
                "/kapi/verify-hub",
                w.encode(query),
                {"Content-Type": "application/json"},
            )
            resp = conn.getresponse()
            w.require(resp.status == 200, "AUTH_UNAVAILABLE", 503)
            data = w.parse(resp.read(8193))
            w.require(
                type(data) is dict and data.get("sys", [None])[0] == seq,
                "AUTH_UNAVAILABLE",
                503,
            )
            return data.get("result") is True and "error" not in data
        except (OSError, http.client.HTTPException, ValueError, IndexError):
            raise w.Fault("AUTH_UNAVAILABLE", 503) from None
        finally:
            conn.close()


class App(w.Handler):
    def session(self):
        principal = self.server.connections.principal
        cookies = [
            part.strip()[len(SESSION) :]
            for part in self.single("Cookie").split(";")
            if part.strip().startswith(SESSION)
        ]
        w.require(
            len(cookies) == 1
            and len(cookies[0]) <= 12288
            and w.matches(cookies[0], r"[\w-]+\.[\w-]+\.[\w-]+"),
            "LOGIN_REQUIRED",
            401,
        )
        token = cookies[0]
        target = dict(kind="app", app_instance_id=principal["app_instance_id"])
        w.require(self.server.verify(token, target) is True, "LOGIN_REQUIRED", 401)
        try:
            claims = jwt_body(token)
        except (ValueError, w.Fault):
            raise w.Fault("LOGIN_REQUIRED", 401) from None
        w.require(
            type(claims) is dict
            and claims.get("principal_kind") == "user"
            and claims.get("sub") == principal["subject"]
            and claims.get("restricted", False) is False
            and type(claims.get("exp")) is int
            and claims["exp"] > w.now(),
            "OWNER_REQUIRED",
            403,
        )
        proof = hmac.new(self.server.secret, token.encode(), hashlib.sha256).hexdigest()
        return dict(
            mode="connected",
            subject=principal["subject"],
            proof=proof,
            expires_in=claims["exp"] - w.now(),
        )

    def route(self, body):
        app = self.server
        if self.command == "GET" and self.path in app.static:
            return 200, app.static[self.path]
        w.require(self.path.startswith("/api/v1/"), "NOT_FOUND", 404)
        w.require(self.single("Host").lower() == app.hostname, "HOST_DENIED", 403)
        origin = self.single("Origin")
        w.require(
            (not origin and self.command == "GET")
            or origin == "https://" + app.hostname,
            "ORIGIN_DENIED",
            403,
        )
        w.require(
            self.single("Sec-Fetch-Site") in ("", "same-origin", "none"),
            "ORIGIN_DENIED",
            403,
        )
        session = self.session()
        route = self.path[len("/api/v1/") :]
        if self.command == "GET" and route == "session":
            return 200, session
        supplied = self.single("X-USDBNode-Proof")
        w.require(
            supplied.isascii() and hmac.compare_digest(supplied, session["proof"]),
            "PROOF_REQUIRED",
            403,
        )
        key = session["proof"]
        if app.lan and self.command == "POST" and route == "connections/lan/login":
            return 200, app.lan.login(key, session["expires_in"], body)
        if app.lan and self.command == "POST" and route == "connections/lan/logout":
            w.fields(body, "")
            return 200, app.lan.logout(key)
        if app.lan and self.command == "GET" and route == "connections/lan/snapshot":
            response = 200, app.lan.snapshot(key)
        else:
            response = app.connections.route(self.command, route, body)
            if app.lan and self.command == "GET" and route == "connections":
                response[1].append(app.lan.view(key))
        if route.endswith("/snapshot"):
            # Do not release a slow read if the owner session has since expired.
            self.session()
            return response[0], w.negotiate(
                response[1], self.single(w.ACCEPT_SNAPSHOT), self.single(w.ACCEPT_ACTIVITY),
                self.single(w.ACCEPT_RECOVERY), self.single(w.ACCEPT_DISK), self.single(w.ACCEPT_TXINDEX),
            )
        return response


def create(address, connections, verify, zone, web, lan=None):
    server = w.Server(address, App)
    server.connections = connections
    server.lan = lan
    server.verify = verify
    server.secret = secrets.token_bytes(32)
    server.hostname = "usdbnode." + zone
    server.csp = (
        "default-src 'self'; base-uri 'none'; form-action 'none'; object-src 'none'; "
        f"frame-ancestors 'self' https://{zone} https://sys.{zone} https://desktop.{zone}"
    )
    server.static = {}
    types = {
        ".html": "text/html; charset=utf-8",
        ".js": "text/javascript",
        ".css": "text/css",
        ".png": "image/png",
        ".svg": "image/svg+xml",
    }
    for asset in web.rglob("*"):
        if asset.is_file() and asset.suffix in types:
            server.static["/" + asset.relative_to(web).as_posix()] = (
                types[asset.suffix],
                asset.read_bytes(),
            )
    server.static["/"] = server.static["/index.html"]
    return server


def runtime(env, policy):
    config = json.loads(env["BUCKYOS_ZONE_CONFIG"])["zone_document"]
    zone = json.loads(config) if config.startswith("{") else jwt_body(config)
    w.require(
        policy["zone"] == zone["hostname"]
        and policy["owner"] == env["BUCKYOS_OWNER_USER_ID"]
        and policy["app_did"] == env["BUCKYOS_APP_DID"],
        "INSTANCE_MISMATCH",
    )
    app_id = policy["app_did"].removeprefix("did:bns:") + ".bns.did"
    w.require(
        env["BUCKYOS_APP_INSTANCE_ID"] == app_id + "@" + policy["owner"],
        "INSTANCE_MISMATCH",
    )
    return dict(
        zone_id=zone["id"],
        app_id=policy["app_did"],
        app_instance_id=env["BUCKYOS_APP_INSTANCE_ID"],
        subject=policy["owner"],
    )


def main():
    os.umask(0o077)
    env = os.environ
    policy = w.parse((ROOT / "policy.json").read_bytes())
    principal = runtime(env, policy)
    connections = Connections(
        Path(env["BUCKYOS_DATA_DIR"]), principal, (policy["host"], policy["port"])
    )
    server = create(
        ("0.0.0.0", int(env["BUCKYOS_SERVICE_PORT"])),
        connections,
        VerifyHub(env["BUCKYOS_HOST_GATEWAY"]),
        policy["zone"],
        ROOT / "web",
        Source(policy["http_source"]) if "http_source" in policy else None,
    )
    print("USDBNode Worker ready", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
