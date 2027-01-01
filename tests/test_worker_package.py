"""Validate the staged Worker in an interpreter without site-packages."""

from base64 import b64decode
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
STAGE = ROOT / "deploy/buckyos/stage.py"


@unittest.skipUnless(
    importlib.util.find_spec("fastjsonschema")
    and (ROOT / "web/dist-buckyos/index.html").exists(),
    "Build the BuckyOS frontend and install the staging dependency",
)
class WorkerPackage(unittest.TestCase):
    def test_offline_worker(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "candidate"
            args = [
                sys.executable,
                "-B",
                STAGE,
                "--zone",
                "lab.example.test",
                "--owner",
                "lab",
                "--host",
            ]
            for denied in ("127.0.0.1", "169.254.169.254", "some.host"):
                self.assertNotEqual(
                    subprocess.run(
                        [*args, denied, root], capture_output=True
                    ).returncode,
                    0,
                )
                self.assertFalse(root.exists())
            subprocess.run([*args, "192.168.20.10", root], check=True)
            self.assertNotIn(
                "http_source", json.loads((root / "dist/policy.json").read_bytes())
            )
            root = Path(tmp) / "with-source"
            source = Path(tmp) / "source.json"
            sample = json.loads((ROOT / "contracts/examples/ready.json").read_bytes())
            policy = dict(
                origin="http://192.168.20.11:28041",
                node_id=sample["node_id"],
                network=sample["network"],
            )
            cmd = [*args, "192.168.20.10", "--http-source", source, root]
            for invalid in (
                dict(policy, ticket="secret"),
                dict(policy, origin="http://1.1.1.1:28041"),
            ):
                source.write_text(json.dumps(invalid))
                self.assertNotEqual(
                    subprocess.run(cmd, capture_output=True).returncode, 0
                )
                self.assertFalse(root.exists())
            source.write_text(json.dumps(policy))
            subprocess.run(cmd, check=True)
            self.assertEqual(
                json.loads((root / "dist/policy.json").read_bytes())["http_source"],
                policy,
            )
            app = json.loads((root / "dapp_meta/app.json").read_bytes())
            self.assertEqual(app["show_name"], "USDB Node")
            self.assertEqual(set(app["presentation"]["title"].values()), {"USDB Node"})
            mime, data = app["presentation"]["links"]["app_icon_url"].split(",", 1)
            self.assertEqual(mime, "data:image/svg+xml;base64")
            self.assertEqual(
                b64decode(data, validate=True),
                (ROOT / "assets/app-icons/svg/usdb-node.svg").read_bytes(),
            )
            self.assertEqual(
                (root / "dist/web/usdb.png").read_bytes(),
                (ROOT / "assets/app-icons/png/usdb-node-256.png").read_bytes(),
            )
            self.assertEqual(app["permissions"], [])
            self.assertFalse(
                app["service_config_tips"]["service_endpoints"]["www"]["expose"][
                    "allow_guest"
                ]
            )
            self.assertEqual(app["did"], "did:bns:usdbnode.lab")
            dist = root / "dist"
            self.assertTrue((dist / "fastjsonschema/LICENSE").is_file())
            self.assertFalse((dist / "reader.py").exists())
            self.assertIn("节点管理", (dist / "web/index.html").read_text())
            script = """
import json,sys
import main,client,wire
assert 'jsonschema' not in sys.modules
for raw in json.load(sys.stdin):
    assert wire.valid_snapshot(raw)
    if raw["state"] == "ready" and "mining" not in raw:
        new = dict(raw, schema_version=wire.DIAGNOSTICS, state="blocked", diagnostic="RESOURCE_INVALID")
        assert wire.valid_snapshot(new)
        assert wire.valid_snapshot(wire.negotiate(new, ""))
        assert not wire.valid_snapshot(dict(new, state="ready"))
        assert not wire.valid_snapshot(dict(new, diagnostic="PRIVATE"))
        rich = dict(new, schema_version=wire.ACTIVITY, activity=dict(source="monitor", processes={},
                    duration_ms=25000, lifecycle_ms=223))
        assert wire.valid_snapshot(rich)
        assert wire.negotiate(rich, wire.DIAGNOSTICS) == new
        assert wire.negotiate(rich, wire.DIAGNOSTICS, wire.ACTIVITY) == rich
        assert wire.valid_snapshot(wire.negotiate(rich, ""))
        full = dict(rich, schema_version=wire.RECOVERY, recovery=dict(reason="RESOURCE_REBUDGET_REQUIRED",
                    action="stop_then_up", recorded_bytes=21999050752, current_bytes=17259466752,
                    controller="failed", active_services=["btc-node"]))
        assert wire.valid_snapshot(full)
        journal = dict(full, schema_version=wire.DISK, disk=dict(status="available", at_ms=1,
                       counts={"io_error": 2}, truncated=False))
        assert wire.valid_snapshot(journal)
        assert wire.negotiate(journal, wire.DIAGNOSTICS, wire.ACTIVITY, wire.RECOVERY, wire.DISK) == journal
        assert wire.negotiate(journal, wire.DIAGNOSTICS, wire.ACTIVITY, wire.RECOVERY) == full
        assert not wire.valid_snapshot(dict(journal, disk=dict(journal["disk"], counts={"private": 1})))
        assert not wire.valid_snapshot(dict(journal, disk=dict(journal["disk"], message="private")))
        assert not wire.valid_snapshot(dict(journal, schema_version=wire.RECOVERY))
        assert wire.negotiate(full, wire.DIAGNOSTICS, wire.ACTIVITY, wire.RECOVERY) == full
        assert wire.negotiate(full, wire.DIAGNOSTICS, wire.ACTIVITY) == rich
        assert wire.negotiate(full, wire.DIAGNOSTICS) == new
        assert wire.negotiate(full, "") == wire.negotiate(new, "")
        assert not wire.valid_snapshot(dict(full, recovery=dict(full["recovery"], action="up")))
        rich["activity"]["processes"]["bitcoin"] = dict(state="running", secret="untrusted")
        assert not wire.valid_snapshot(rich)
    raw["components"]["bitcoin"]["private_field"]="must never pass"
    assert not wire.valid_snapshot(raw)
    del raw["components"]["bitcoin"]["private_field"]
    raw["scopes"]=["node.read","node.operate"]
    assert not wire.valid_snapshot(raw)
assert client.generate()[1].startswith("-----BEGIN CERTIFICATE REQUEST-----")
"""
            examples = [
                json.loads(p.read_bytes())
                for p in (ROOT / "contracts/examples").glob("*.json")
            ]
            self.assertEqual(len(examples), 6)
            subprocess.run(
                [sys.executable, "-B", "-S", "-c", script],
                check=True,
                cwd=dist,
                env={"HOME": tmp, "PATH": os.devnull},
                input=json.dumps(examples).encode(),
            )
