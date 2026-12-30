"""End-to-end TLS tests. Only the bind address restriction is patched in lab."""

import json
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "remote"))
import client  # noqa: E402
import reader  # noqa: E402
import wire as w  # noqa: E402

USER = dict(
    zone_id="did:bns:lab",
    subject="lab",
    app_id="did:bns:usdbnode.lab",
    app_instance_id="usdbnode.lab.bns.did@lab",
)
LOOPBACK = "127.0.0.1"


class PairingLab(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / "snapshot"
        self.data = json.loads((ROOT / "contracts/examples/mining.json").read_text())
        self.write()
        with socket.socket() as s:
            s.bind((LOOPBACK, 0))
            self.address = s.getsockname()
        self.patch = patch.object(
            w, "endpoint", side_effect=lambda host, port: (host, port)
        )
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.start()
        self.client = client.Connections(self.root, USER, self.address)
        self.invite = self.node.admin(dict(action="invite"))

    def write(self):
        self.data["observed_at_ms"] = self.data["served_at_ms"] = (
            time.time_ns() // 1_000_000
        )
        w.save(self.source, w.encode(self.data))

    def start(self):
        self.node = reader.Reader(
            self.root / "node", self.source, *self.address, LOOPBACK, True
        )
        self.addCleanup(self.node.db.close)
        self.server = reader.PrivateServer(self.node)
        self.run_server(self.server)

    def run_server(self, server):
        thread = threading.Thread(
            target=server.serve_forever, args=(0.03,), daemon=True
        )
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

    def ready_poll(self):
        # Simulate arrival of the next allowed poll without rewinding the
        # service's persisted wall clock or changing certificate validation.
        for path in self.client.directory.glob("*.json"):
            row = self.client.get(path.stem)
            if row["status"] == "pending":
                with self.node.transaction():
                    claim = self.node.load(row["claim_id"])
                    claim["next_poll"] = 0
                    self.node.save(claim)
                row["next_poll"] = 0
                self.client.store(row)

    def claim(self, invite=None, scopes=w.READ):
        invite = invite or self.invite
        return self.client.claim(
            dict(invitation=invite, scopes=scopes, ca_sha256=invite["ca_sha256"])
        )

    def approve(self, view):
        self.node.admin(
            dict(action="approve", id=view["claim_id"], fingerprint=view["fingerprint"])
        )

    def activate(self, invite=None, scopes=w.READ):
        view = self.claim(invite, scopes)
        self.approve(view)
        self.ready_poll()
        self.assertEqual(
            self.client.poll(self.client.get(view["id"]))["status"], "active"
        )
        return self.client.get(view["id"])
