"""Private TLS, local approval and scope regression tests."""

import concurrent.futures
import http.client
import json
import os
import unittest
from unittest.mock import patch

from common.evidence import recovery
from common.pairing import PairingLab, USER, LOOPBACK, client, reader, w


class Pairing(PairingLab):
    def test_reader_rejects_other_sources_and_unauthenticated_business_routes(self):
        self.assertFalse(self.server.verify_request(None, ("192.168.20.21", 28441)))
        for method, path in [
            ("GET", "/node/v1/capabilities"),
            ("POST", "/node/v1/revoke-self"),
        ]:
            conn = http.client.HTTPSConnection(
                *self.address, context=client.trust(self.invite)
            )
            conn.request(
                method,
                path,
                b"{}" if method == "POST" else None,
                {"Content-Type": "application/json"},
            )
            res = conn.getresponse()
            self.assertEqual(res.status, 401)
            self.assertEqual(json.loads(res.read())["code"], "CLIENT_CERT_REQUIRED")
            conn.close()
        self.assertEqual(self.node.load(self.invite["invite_id"])["status"], "invited")

    def test_approved_but_unclaimed_expires(self):
        view = self.claim()
        self.approve(view)
        row = self.client.get(view["id"])
        self.ready_poll()
        lookup = dict(claim_id=row["claim_id"], credential=row["credential"])
        details = client.fetch(row, "/pair/v1/result", lookup)
        with patch.object(w, "now", return_value=row["deadline"]):
            with self.assertRaisesRegex(w.Fault, "GRANT_INVALID"):
                client.fetch(dict(row, **details), "/node/v1/capabilities")
            self.assertEqual(
                self.node.admin(dict(action="list"))[0]["status"], "expired"
            )

    def test_full_lifecycle(self):
        conn = http.client.HTTPSConnection(
            *self.address, context=client.trust(self.invite)
        )
        conn.request("GET", "/node/v1/snapshot")
        self.assertEqual(
            json.loads(conn.getresponse().read())["code"], "CLIENT_CERT_REQUIRED"
        )
        conn.close()
        view = self.claim()
        for name in (
            "secret",
            "credential",
            "private",
            "certificate",
            "ca",
            "host",
            "port",
        ):
            self.assertNotIn(name, view)
        with self.assertRaisesRegex(w.Fault, "PAIRING_UNAVAILABLE"):
            self.claim()
        row = self.client.get(view["id"])
        with self.assertRaisesRegex(w.Fault, "APPROVAL_MISMATCH"):
            self.node.admin(dict(action="approve", id=view["claim_id"], fingerprint=""))
        with self.assertRaisesRegex(w.Fault, "RATE_LIMITED"):
            client.fetch(
                row,
                "/pair/v1/result",
                dict(claim_id=row["claim_id"], credential=row["credential"]),
            )
        self.approve(view)
        self.ready_poll()
        self.assertEqual(
            self.client.poll(self.client.get(row["id"]))["status"], "active"
        )
        row = self.client.get(view["id"])
        data = self.client.snapshot(row)
        self.assertNotIn("mining", data)
        self.assertEqual(data["scopes"], w.READ)
        self.assertNotIn("credential", self.client.get(row["id"]))
        self.assertNotIn("secret", json.dumps(self.node.admin(dict(action="list"))))
        self.assertEqual(
            (self.client.directory / (row["id"] + ".json")).stat().st_mode & 0o777,
            0o600,
        )
        self.assertEqual(
            client.Connections(self.root, USER, self.address).get(view["id"])["status"],
            "active",
        )
        self.node.admin(dict(action="revoke", id=view["claim_id"]))
        with self.assertRaisesRegex(w.Fault, "GRANT_INVALID"):
            self.client.snapshot(row)
        self.assertNotIn("private", self.client.get(view["id"]))
        self.assertEqual(self.node.admin(dict(action="audit"))[0]["action"], "revoked")

    def test_racing_claim_and_deny(self):
        def concurrent_claim(_):
            try:
                return self.claim()
            except w.Fault as e:
                self.assertEqual(e.code, "PAIRING_UNAVAILABLE")

        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            claims = list(filter(None, pool.map(concurrent_claim, range(4))))
        self.assertEqual(len(claims), 1)
        self.node.admin(dict(action="deny", id=claims[0]["claim_id"]))
        with self.assertRaisesRegex(w.Fault, "APPROVAL_MISMATCH"):
            self.approve(claims[0])
        self.ready_poll()
        result = self.client.poll(self.client.get(claims[0]["id"]))
        self.assertEqual(result["status"], "denied")

    def test_scopes_binding_disconnect(self):
        with self.assertRaisesRegex(w.Fault, "SCOPE_DENIED"):
            self.claim(scopes=w.MINING)
        invite = self.node.admin(dict(action="invite", mining=True))
        row = self.activate(invite, w.MINING)
        self.assertIn("mining", self.client.snapshot(row))
        self.node.mining = False
        self.assertNotIn("mining", self.client.snapshot(row))
        self.data["network"]["chain_id"] += 1
        self.write()
        with self.assertRaisesRegex(w.Fault, "BINDING_MISMATCH"):
            self.client.snapshot(row)
        self.assertEqual(
            self.client.disconnect(row, {"mode": "revoke"}), {"status": "revoked"}
        )
        with self.assertRaisesRegex(w.Fault, "GRANT_INVALID"):
            client.fetch(row, "/node/v1/snapshot")

    def test_wrong_ca_wrong_endpoint_and_session_isolation(self):
        other = reader.Reader(self.root / "other", self.source, *self.address, LOOPBACK)
        self.addCleanup(other.db.close)
        invite = other.admin(dict(action="invite"))
        with self.assertRaisesRegex(w.Fault, "TLS_FAILED"):
            self.claim(invite)
        with self.assertRaisesRegex(w.Fault, "ENDPOINT_DENIED"):
            self.claim(dict(invite, port=12345))
        with self.assertRaisesRegex(w.Fault, "CA_MISMATCH"):
            self.claim(dict(invite, ca_sha256="a" * 64))
        row = self.activate()
        other_client = client.Connections(
            self.root, dict(USER, zone_id="did:bns:other"), self.address
        )
        with self.assertRaisesRegex(w.Fault, "NOT_FOUND"):
            other_client.get(row["id"])
        self.assertEqual(
            self.client.disconnect(row, dict(mode="forget")), dict(status="local_only")
        )
        self.assertEqual(self.node.load(row["claim_id"])["status"], "active")

    def test_observation_fails_closed(self):
        row = self.activate()
        self.data["components"]["bitcoin"]["unexpected"] = True
        self.write()
        with self.assertRaisesRegex(w.Fault, "INVALID_OBSERVATION"):
            self.client.snapshot(row)
        del self.data["components"]["bitcoin"]["unexpected"]
        self.data["observed_at_ms"] -= 121000
        w.save(self.source, w.encode(self.data))
        with self.assertRaisesRegex(w.Fault, "OBSERVATION_STALE"):
            self.client.snapshot(row)
        os.chmod(self.source, 0o644)
        with self.assertRaisesRegex(w.Fault, "UNSAFE_SOURCE"):
            self.client.snapshot(row)

    def test_diagnostics_are_negotiated_without_repairing_or_expanding_scopes(self):
        row = self.activate()
        self.data.update(schema_version=w.DIAGNOSTICS, diagnostic="RESOURCE_INVALID", state="blocked")
        self.data["mining"].update(state="UNKNOWN", work_available=None)
        self.write()
        data = self.client.snapshot(row)
        self.assertEqual(data["diagnostic"], "RESOURCE_INVALID")
        self.assertNotIn("mining", data)
        self.assertEqual(data["scopes"], w.READ)
        self.assertEqual(client.fetch(row, "/node/v1/capabilities")["versions"], [w.VERSION, w.DIAGNOSTICS, w.ACTIVITY, w.RECOVERY, w.DISK, w.TXINDEX])
        self.data.update(schema_version=w.RECOVERY, recovery=recovery())
        self.write()
        full = self.client.snapshot(row)
        self.assertEqual(full["recovery"], recovery())
        self.assertNotIn("mining", full)
        with self.assertRaisesRegex(w.Fault, "INVALID_OBSERVATION"):
            w.snapshot_check(dict(full, recovery=recovery(current_bytes=24000000000)))
        disk = dict(status="unavailable", at_ms=full["observed_at_ms"], reason="JOURNAL_PERMISSION")
        self.data.update(schema_version=w.DISK, disk=disk, activity=dict(source="monitor", duration_ms=1,
                                                                       lifecycle_ms=1, processes={}))
        self.write()
        current = self.client.snapshot(row)
        self.assertEqual(current["disk"], disk)
        self.data.update(schema_version=w.TXINDEX, txindex=dict(state="DISABLED"))
        self.write()
        latest = self.client.snapshot(row)
        self.assertEqual(latest["txindex"], {"state": "DISABLED"})
        self.assertGreaterEqual(latest["served_at_ms"], current["served_at_ms"])
        self.assertEqual(latest["observed_at_ms"], self.data["observed_at_ms"])
        self.assertEqual(w.negotiate(latest, w.DIAGNOSTICS, w.ACTIVITY, w.RECOVERY, w.DISK),
                         dict(current, observed_at_ms=latest["observed_at_ms"], served_at_ms=latest["served_at_ms"]))
        with self.assertRaisesRegex(w.Fault, "INVALID_OBSERVATION"):
            w.snapshot_check(dict(latest, txindex=dict(state="READY", index_height=1, core_height=2)))
        self.data.pop("txindex")
        self.data.update(schema_version=w.DISK)
        self.write()
        self.assertEqual(current["recovery"], recovery())
        self.assertNotIn("mining", current)
        for args, version in (((None,), w.VERSION), ((w.DIAGNOSTICS,), w.DIAGNOSTICS),
                              ((w.DIAGNOSTICS, w.ACTIVITY), w.ACTIVITY),
                              ((w.DIAGNOSTICS, w.ACTIVITY, w.RECOVERY), w.RECOVERY)):
            legacy = w.negotiate(current, *args)
            self.assertEqual(legacy["schema_version"], version)
            self.assertNotIn("disk", legacy)
            w.snapshot_check(legacy)
        old_disk = dict(current, disk=dict(disk, at_ms=1))
        w.snapshot_check(old_disk)
        self.assertEqual(old_disk["disk"], {"status": "stale"})
        original = http.client.HTTPSConnection.request

        def legacy(connection, method, path, body, headers):
            headers.pop(w.ACCEPT_SNAPSHOT)
            headers.pop(w.ACCEPT_RECOVERY)
            headers.pop(w.ACCEPT_ACTIVITY)
            headers.pop(w.ACCEPT_DISK)
            return original(connection, method, path, body, headers)

        with patch.object(http.client.HTTPSConnection, "request", legacy):
            old = self.client.snapshot(row)
        self.assertEqual(old["schema_version"], w.VERSION)
        self.assertNotIn("diagnostic", old)
        self.assertEqual(old["components"], data["components"])
        self.assertEqual(old["state"], "blocked")
        for code, expected in (("PROBE_TIMEOUT", "PROBE_TIMEOUT"), ("OBSERVATION_STALE", "OBSERVATION_STALE"),
                               ("PRIVATE", "INVALID_OBSERVATION")):
            w.save(self.source, w.encode(dict(error=code)))
            with self.assertRaisesRegex(w.Fault, expected):
                self.client.snapshot(row)

    def test_expired_invite(self):
        with patch.object(w, "now", return_value=w.now() + w.TTL + 1):
            with self.assertRaisesRegex(w.Fault, "INVITATION_EXPIRED"):
                self.claim()
            self.assertEqual(
                self.node.admin(dict(action="list"))[0]["status"], "expired"
            )

    def test_stable_ca_and_grants_after_restart(self):
        row = self.activate()
        identity = self.node.admin(dict(action="identity"))
        self.server.shutdown()
        self.server.server_close()
        self.node.db.close()
        self.start()
        self.assertEqual(self.node.admin(dict(action="identity")), identity)
        self.assertEqual(self.client.snapshot(row)["node_id"], identity["node_id"])
        self.node.admin(dict(action="revoke", id=row["claim_id"]))
        self.server.shutdown()
        self.server.server_close()
        self.node.db.close()
        self.start()
        with self.assertRaisesRegex(w.Fault, "GRANT_INVALID"):
            self.client.snapshot(row)

    def test_lost_certificate_then_activation(self):
        view = self.claim()
        self.approve(view)
        row = self.client.get(view["id"])
        lookup = dict(claim_id=row["claim_id"], credential=row["credential"])
        self.ready_poll()
        first = client.fetch(row, "/pair/v1/result", lookup)
        self.ready_poll()
        self.assertEqual(first, client.fetch(row, "/pair/v1/result", lookup))
        cert = dict(row, **first)
        with self.assertRaisesRegex(w.Fault, "NOT_ACTIVE"):
            client.fetch(cert, "/node/v1/snapshot")
        client.fetch(cert, "/node/v1/capabilities")
        with self.assertRaisesRegex(w.Fault, "PAIRING_UNAVAILABLE"):
            client.fetch(row, "/pair/v1/result", lookup)

    def test_per_invite_limit_and_cancel(self):
        wrong = dict(self.invite, secret="a" * 64)
        for _ in range(6):
            with self.assertRaisesRegex(w.Fault, "PAIRING_UNAVAILABLE"):
                self.claim(wrong)
        with self.assertRaisesRegex(w.Fault, "RATE_LIMITED"):
            self.claim()
        invite = self.node.admin(dict(action="invite"))
        view = self.claim(invite)
        self.node.admin(dict(action="cancel", id=view["claim_id"]))
        self.ready_poll()
        self.assertEqual(
            self.client.poll(self.client.get(view["id"]))["status"], "cancelled"
        )

    def test_grant_expiry_and_clock_rollback(self):
        row = self.activate()
        with patch.object(w, "now", return_value=w.now() - 10):
            with self.assertRaisesRegex(w.Fault, "INVALID_TIMESTAMP"):
                self.client.snapshot(row)
        with patch.object(w, "now", return_value=row["expires_at"]):
            with self.assertRaisesRegex(w.Fault, "GRANT_INVALID"):
                client.fetch(row, "/node/v1/snapshot")
            self.assertEqual(self.client.get(row["id"])["status"], "expired")
            self.assertNotIn("private", self.client.get(row["id"]))


class Endpoint(unittest.TestCase):
    def test_private_only(self):
        for host in (
            "127.0.0.1",
            "0.0.0.0",
            "::ffff:10.1.2.3",
            "169.254.169.254",
            "10.01.1.1",
            "192.168.1.1/",
            "example.com",
            "172.32.0.1",
            "100.64.0.1",
            "8.8.8.8",
        ):
            with self.assertRaises(w.Fault):
                w.endpoint(host, 28441)
        for port in (22, 2375, 3180, 65536, "28441", True):
            with self.assertRaises(w.Fault):
                w.endpoint("10.0.0.1", port)
        self.assertEqual(w.endpoint("192.168.1.23", 28441), ("192.168.1.23", 28441))
