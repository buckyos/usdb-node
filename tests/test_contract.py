"""Offline design checks. There is no runtime node or authorization provider here."""

import json
import unittest
from pathlib import Path

from common.evidence import recovery
from jsonschema import Draft202012Validator


ROOT = Path(__file__).resolve().parents[1] / "contracts"


def load_json(path):
    """Catch duplicate fields before the JSON parser silently drops one."""

    def unique(pairs):
        obj = dict(pairs)
        if len(pairs) != len(obj):
            raise ValueError(f"Duplicate key in {path}")
        return obj

    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)


def example(name):
    return load_json(ROOT / "examples" / f"{name}.json")


class TestSnapshot(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        schema = load_json(ROOT / "snapshot.schema.json")
        Draft202012Validator.check_schema(schema)
        cls.validator = Draft202012Validator(schema)

    def test_examples(self):
        expected = {
            "ready": "ready", "mining": "ready", "syncing": "syncing",
            "waiting": "awaiting_peers", "blocked": "blocked", "stopped": "stopped",
        }
        paths = list((ROOT / "examples").glob("*.json"))
        self.assertEqual({p.stem for p in paths}, set(expected))
        for path in paths:
            with self.subTest(file=path.name):
                obj = load_json(path)
                self.validator.validate(obj)
                self.assertEqual(obj["state"], expected[path.stem])
                age = obj["served_at_ms"] - obj["observed_at_ms"]
                self.assertTrue(0 <= age <= 120_000)
                self.assertLessEqual(path.stat().st_size, 256 * 1024)

    def test_no_implicit_mining_grant(self):
        obj = example("mining")
        for scopes in (["node.read"], ["mining.read"], ["node.read", "node.operate"]):
            with self.subTest(scopes=scopes):
                self.assertFalse(self.validator.is_valid({**obj, "scopes": scopes}))
        obj["mining"]["work_available"] = False
        self.assertFalse(self.validator.is_valid(obj))

    def test_reject_extra_fields(self):
        obj = example("mining")
        for target in (obj, obj["network"], obj["mining"], obj["components"]["bitcoin"]):
            with self.subTest(keys=list(target)):
                target["access_token"] = "forbidden"
                self.assertFalse(self.validator.is_valid(obj))
                del target["access_token"]

    def test_diagnostic_requires_negotiated_version_and_consistent_state(self):
        sample = dict(example("ready"), diagnostic="RESOURCE_INVALID", state="blocked")
        self.assertFalse(self.validator.is_valid(sample))
        sample["schema_version"] = "usdbnode.snapshot.v2"
        self.validator.validate(sample)
        for changes in (dict(state="ready"), dict(incident="DATA_READ_ONLY"), dict(diagnostic="SECRET"),
                        dict(diagnostic="BITCOIN_PROBE_TIMEOUT", state="unknown"),
                        dict(scopes=["node.read", "mining.read"], mining=example("mining")["mining"])):
            self.assertFalse(self.validator.is_valid(dict(sample, **changes)))
        sample.update(state="unknown", diagnostic="COLLECTION_TIMEOUT")
        self.validator.validate(sample)
        sample["components"]["bitcoin"].update(state="unknown", current=None, target=None)
        sample.update(bitcoin_history="unknown", diagnostic="BITCOIN_RPC_TIMEOUT")
        self.validator.validate(sample)
        del sample["diagnostic"]
        self.assertFalse(self.validator.is_valid(sample))

    def test_recovery_requires_verified_inventory_and_action(self):
        sample = dict(example("ready"), schema_version="usdbnode.snapshot.v4", recovery=recovery(),
                      state="blocked", diagnostic="RESOURCE_INVALID")
        self.validator.validate(sample)
        self.validator.validate(dict(sample, recovery=recovery(action="up", active_services=[])))
        for change in (dict(state="ready"), dict(schema_version="usdbnode.snapshot.v3"),
                       dict(incident="DATA_READ_ONLY"), dict(diagnostic="RESOURCE_UNAVAILABLE")):
            self.assertFalse(self.validator.is_valid(dict(sample, **change)))
        for change in (dict(action="up"), dict(active_services=[]), dict(active_services=["private"]),
                       dict(current_bytes=15000000000), dict(reason="RESOURCE_PLAN_INVALID"),
                       dict(command="private")):
            self.assertFalse(self.validator.is_valid(dict(sample, recovery=recovery(**change))))

    def test_disk_requires_monitor_and_cannot_export_raw_records_or_stale_counts(self):
        sample = dict(example("ready"), schema_version="usdbnode.snapshot.v5",
                      activity=dict(source="monitor", duration_ms=1, lifecycle_ms=1, processes={}))
        self.assertFalse(self.validator.is_valid(sample))
        disk = dict(status="available", at_ms=1, counts={"filesystem_read_only": 1}, truncated=False)
        for valid in (disk, dict(status="stale"), dict(status="inactive"),
                      dict(status="unavailable", at_ms=1, reason="JOURNAL_PERMISSION")):
            self.validator.validate(dict(sample, disk=valid))
        for change in (dict(message="private"), dict(reason="JOURNAL_PERMISSION"), dict(status="stale"),
                       dict(counts={"io_error": 129}), dict(counts={}, truncated=True), dict(counts={"secret": 1}),
                       dict(status="unavailable")):
            self.assertFalse(self.validator.is_valid(dict(sample, disk=dict(disk, **change))))
        self.assertFalse(self.validator.is_valid(dict(sample, disk=disk, schema_version="usdbnode.snapshot.v3")))
        self.assertFalse(self.validator.is_valid(dict(sample, disk=disk, activity=dict(sample["activity"], source="cli"))))

    def test_activity_is_closed_and_versioned(self):
        info = dict(source="monitor", duration_ms=2200, lifecycle_ms=2100,
                    processes=dict(bitcoin=dict(state="running", health="healthy", restarts=1)),
                    background=dict(height=832533, target=935000))
        sample = dict(example("ready"), activity=info)
        self.assertFalse(self.validator.is_valid(sample))
        sample["schema_version"] = "usdbnode.snapshot.v3"
        self.validator.validate(sample)
        for change in (dict(source="other"), dict(startup="raw"), dict(duration_ms=-1),
                       dict(processes=dict(bitcoin=dict(state="running", path="private"))),
                       dict(lifecycle_probe=dict(outcome="ok", duration_ms=1, method="unknown")),
                       dict(background=dict(height=True, target=0)), dict(timeout_phase="monitor")):
            self.assertFalse(self.validator.is_valid(dict(sample, activity={**info, **change})))
        self.assertFalse(self.validator.is_valid(dict(sample, bitcoin_history="unknown")))
        self.assertFalse(self.validator.is_valid(dict(sample, diagnostic="COLLECTION_TIMEOUT")))

    def test_unknown_evidence_cannot_mean_ready(self):
        obj = example("ready")
        for changes in ({"incident": "unknown"}, {"incident": "DEEP_REORG_HALTED"},
                        {"membership": "UNKNOWN"}, {"membership": "WAITING_FOR_PEERS"}):
            with self.subTest(changes=changes):
                self.assertFalse(self.validator.is_valid({**obj, **changes}))
        for service in ("balance_history", "usdb_indexer"):
            for value in (False, None):
                changed = example("ready")
                changed["components"][service]["consensus_ready"] = value
                self.assertFalse(self.validator.is_valid(changed))

    def test_incident_requires_blocked(self):
        self.assertFalse(self.validator.is_valid({**example("blocked"), "state": "unknown"}))
        read_only = {**example("blocked"), "incident": "DATA_READ_ONLY"}
        self.validator.validate(read_only)
        self.assertFalse(self.validator.is_valid({**read_only, "state": "degraded"}))
        self.assertFalse(self.validator.is_valid({**example("mining"), "state": "blocked",
                                                  "incident": "DATA_READ_ONLY"}))

    def test_stopped_requires_all_services_stopped(self):
        obj = example("stopped")
        obj["components"]["bitcoin"]["state"] = "ready"
        self.assertFalse(self.validator.is_valid(obj))

    def test_unknown_protocol_and_invalid_bindings(self):
        obj = example("ready")
        self.assertFalse(self.validator.is_valid({**obj, "schema_version": "v0"}))
        obj["network"]["genesis_hash"] = "0x1234"
        self.assertFalse(self.validator.is_valid(obj))
