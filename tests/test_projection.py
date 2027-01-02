"""Status and progress are separate protocols. Exercise their cross-product."""

from pathlib import Path
import json
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from common.evidence import (ROOT, PRIVATE, RELEASE, NODE, OBSERVED, MANIFEST, iso, evidence,
                             fixture_kit, monitor)

sys.path.insert(0, str(ROOT / "collector"))
import collect
from projection import binding, ObservationError, project


class ProjectionTests(unittest.TestCase):
    def setUp(self):
        self.status, self.progress = evidence()
        self.probes = self.progress["observations"]["services"]

    def output(self, **kwargs):
        return project(MANIFEST, self.status, self.progress, node_id=NODE, now=OBSERVED + 8000, **kwargs)

    def expected(self, name, **kwargs):
        parsed = self.output(**kwargs)
        self.assertEqual(parsed, json.loads((ROOT / "contracts/examples" / f"{name}.json").read_text()))
        self.assertNotIn(PRIVATE, json.dumps(parsed))

    def test_txindex_is_optional_and_never_changes_lifecycle(self):
        self.assertNotIn("txindex", self.output())
        sample = dict(state="READY", enabled=True, core_height=601, txindex_height=601,
                      txindex_synced=True, unexpected=PRIVATE)
        for updates, expected in [
            ({}, "READY"), (dict(state="INDEXING", txindex_height=400, txindex_synced=False), "INDEXING"),
            (dict(state="DISABLED", enabled=False), "DISABLED"), (dict(state="WAITING"), "WAITING"),
            (dict(state="BLOCKED_CONFIG", enabled=None), "BLOCKED_CONFIG"), (dict(state="UNAVAILABLE"), "UNAVAILABLE"),
            (dict(txindex_height=600), "UNAVAILABLE"), (dict(core_height=0, txindex_height=0), "UNAVAILABLE"),
            (dict(txindex_height=602), "UNAVAILABLE"), (dict(txindex_synced=1), "UNAVAILABLE"),
        ]:
            self.status["txindex"] = dict(sample, **updates)
            projected = self.output()
            self.assertEqual(projected["state"], "ready")
            self.assertEqual(projected["schema_version"], "usdbnode.snapshot.v6")
            self.assertEqual(projected["txindex"]["state"], expected)
            self.assertNotIn(PRIVATE, json.dumps(projected))
            self.assertEqual("index_height" in projected["txindex"], expected in ("READY", "INDEXING"))

    def test_ready_and_mining(self):
        self.expected("ready")
        self.progress = monitor(self.progress)
        self.status["checks"]["mining"] = dict(state="ACTIVE", applied=True, work_available=True,
                                               mining=True, observed_at=iso(OBSERVED), runtime=PRIVATE)
        self.expected("ready")
        self.status["checks"]["network_membership"]["reason"] = "FIRST_NODE"
        self.expected("mining", mining=True)
        self.status["checks"]["mining"]["work_available"] = False
        self.assertEqual(self.output(mining=True)["mining"]["state"], "UNKNOWN")

    def test_seed_and_sync_reasons(self):
        self.status["overall_state"] = "AWAITING_PEERS"
        member = self.status["checks"]["network_membership"]
        member.update(state="WAITING", reason="SEED_REQUIRED")
        self.progress["overall_state"] = "WAITING"
        self.progress["components"][-1]["state"] = "WAITING"
        self.expected("waiting")
        member["reason"] = "WAITING_FOR_PEERS"
        self.assertEqual(self.output()["state"], "awaiting_peers")
        member["reason"] = "SYNCING"
        self.assertEqual(self.output()["state"], "syncing")
        del member["reason"]
        self.assertEqual(self.output()["state"], "unknown")

    def test_optional_mining_evidence_and_container_identity(self):
        self.probes["usdb_chain"]["runtime"]["container_id"] = "a" * 12
        self.status["checks"]["mining"] = dict(
            state="ACTIVE", applied=True, mining=True, work_available=True,
            runtime={"id": "a" * 64}, observed_at=iso(OBSERVED - 130000))
        result = self.output(mining=True)
        self.assertEqual(result["state"], "ready")
        self.assertEqual(result["mining"], {"state": "UNKNOWN", "work_available": None})
        self.status["checks"]["mining"]["runtime"]["id"] = "b" * 64
        with self.assertRaisesRegex(ObservationError, "GENERATION_CHANGED"):
            self.output()

    def test_height_is_not_readiness(self):
        self.probes["usdb_indexer"]["readiness"]["consensus_ready"] = False
        self.assertEqual(self.output()["state"], "unknown")
        self.status["overall_state"] = "STARTING"
        self.status["checks"].pop("network_membership")
        self.progress["overall_state"] = "SYNCING"
        self.progress["components"][2]["state"] = "SYNCING"
        self.progress["components"][3].update(state="WAITING", current=None)
        self.expected("syncing")
        self.progress["components"][1].update(state="IMPORTING", unit="utxos", current=123456)
        self.assertIsNone(self.output()["components"]["balance_history"]["current"])

    def test_ready_requires_consistent_service_evidence(self):
        for source, key, bad in (
            (self.status["checks"]["runtime"], "state", "starting"),
            (self.status["checks"]["network_membership"], "state", "WAITING"),
            (self.probes["bitcoin"], "rpc_available", False),
            (self.probes["usdb_chain"]["head"], "number", 100),
            (self.probes["usdb_chain"]["head"], "hash", "invalid"),
            (self.probes["balance_history"]["runtime"], "state", "restarting"),
        ):
            with self.subTest(key=key, value=bad):
                previous = source[key]
                source[key] = bad
                self.assertEqual(self.output()["state"], "unknown")
                source[key] = previous

    def test_one_block_lag_with_ready_lifecycle_is_syncing(self):
        self.progress.update(overall_state="SYNCING")
        self.progress["components"][0].update(state="SYNCING", current=982282, total=982283)
        self.progress["components"][1].update(state="WAITING")
        value = self.output()
        self.assertEqual((value["state"], value["components"]["bitcoin"]["current"]), ("syncing", 982282))
        self.assertNotIn("diagnostic", value)
        self.probes["bitcoin"]["rpc_available"] = False
        self.assertEqual(self.output()["state"], "unknown")
        self.probes["bitcoin"]["rpc_available"] = True
        self.status["observations"]["incidents"]["status"] = "unavailable"
        self.assertEqual(self.output()["state"], "unknown")
        self.status["observations"]["incidents"]["status"] = "available"
        self.progress["components"][0].update(observation_unavailable=True)
        self.assertEqual(self.output()["state"], "unknown")
        self.status["observations"]["incidents"]["events"] = [{"code": "DEEP_REORG_HALTED"}]
        self.assertEqual(self.output()["state"], "blocked")

    def test_missing_bitcoin_is_not_a_restart_or_stale_height(self):
        self.status["checks"]["mining"] = dict(state="ACTIVE", applied=True, work_available=True,
                                               mining=True, observed_at=iso(OBSERVED))
        self.progress.update(overall_state="STARTING")
        btc = self.progress["components"][0]
        btc.update(state="STARTING", observation_unavailable=True, display_state="UNAVAILABLE")
        for phase, reason in (("rpc_timeout", "BITCOIN_RPC_TIMEOUT"), ("probe_timeout", "BITCOIN_PROBE_TIMEOUT"),
                              (PRIVATE, "BITCOIN_UNAVAILABLE")):
            btc.update(progress_phase=phase)
            value = self.output(mining=True)
            self.assertEqual(value["diagnostic"], reason)
            self.assertEqual(value["schema_version"], "usdbnode.snapshot.v2")
            self.assertEqual(value["state"], "unknown")
            self.assertEqual(value["bitcoin_history"], "unknown")
            self.assertIsNone(value["components"]["bitcoin"]["current"])
            self.assertEqual(value["components"]["usdb_chain"]["current"], 154516)
            self.assertEqual(value["mining"], dict(state="UNKNOWN", work_available=None))
            self.assertNotIn(PRIVATE, json.dumps(value))
        value = self.output(readonly={"bitcoin"})
        self.assertEqual(value["incident"], "DATA_READ_ONLY")
        self.assertNotIn("diagnostic", value)

    def test_slow_lifecycle_bitcoin_does_not_override_a_valid_monitor_height(self):
        self.status.update(overall_state="DEGRADED", probes=[dict(service="bitcoin", outcome="timeout",
                                                            duration_ms=21100)])
        readiness = {"btc-node": "not_ready", "balance-history": "ready", "usdb-indexer": "ready"}
        self.status["checks"]["runtime"].update(state="degraded", readiness=readiness)
        self.progress = monitor(self.progress)
        self.progress["probes"] = [dict(service="bitcoin", outcome="ok", duration_ms=400)]
        args = dict(source="monitor", lifecycle_ms=22100, duration_ms=22102, mining=True)
        value = self.output(**args)
        self.assertEqual((value["state"], value["diagnostic"]), ("unknown", "COLLECTION_TIMEOUT"))
        self.assertEqual(value["activity"]["timeout_phase"], "bitcoin")
        self.assertEqual(value["activity"]["progress_probe"]["outcome"], "ok")
        self.assertEqual(value["components"]["bitcoin"]["current"], 967961)
        self.assertEqual(value["mining"]["state"], "UNKNOWN")
        readiness["balance-history"] = "not_ready"
        self.assertEqual(self.output(**args)["state"], "degraded")
        readiness["balance-history"] = "ready"
        self.status["collection"] = dict(outcome="timeout", started_at_ms=OBSERVED-20000)
        self.assertEqual(self.output(**args)["activity"]["timeout_phase"], "budget")
        self.assertEqual(self.output(**args)["observed_at_ms"], OBSERVED-20000)
        self.assertNotIn("diagnostic", self.output(readonly={"bitcoin"}, **args))

    def test_activity_distinguishes_startup_background_and_bootstrap_units(self):
        self.status.update(overall_state="STARTING")
        bitcoin, bh = self.progress["components"][:2]
        bitcoin.update(state="STARTING", current=None, total=None, progress_phase="initializing", stage_elapsed_secs=165,
                       startup_progress=dict(phase="verifying_blocks", rpc_code=-28, progress_percent=42))
        snapshot = dict(id="snapshot", state="INSTALLING", unit="bytes", current=100, total=400,
                        progress_phase="downloading")
        self.progress["components"].append(snapshot)
        bh.update(state="IMPORTING", unit="utxos", current=230123, progress_phase="importing")
        opts = dict(source="inline", duration_ms=121, lifecycle_ms=120)
        value = self.output(**opts)
        self.assertEqual(value["activity"]["startup_percent"], 42)
        self.assertEqual(value["activity"]["startup_secs"], 165)
        self.assertEqual(value["activity"]["snapshot_progress"], dict(unit="bytes", current=100, target=400))
        snapshot.update(unit="blocks")
        self.assertNotIn("snapshot_progress", self.output(**opts)["activity"])
        self.assertEqual(value["activity"]["imported"], 230123)
        self.assertIsNone(value["components"]["balance_history"]["current"])
        bitcoin["startup_progress"]["rpc_code"] = 500
        self.assertNotIn("startup", self.output(**opts)["activity"])
        bitcoin.update(state="SYNCING", progress_phase="pre_snapshot_ibd")
        self.assertEqual(self.output(**opts)["bitcoin_history"], "unknown")

    def test_only_same_round_warmup_or_lag_explains_bitcoin_readiness_failure(self):
        probe = dict(service="bitcoin", outcome="not_ready", duration_ms=43)
        self.status.update(overall_state="DEGRADED", probes=[probe])
        self.status["checks"]["runtime"].update(state="degraded", readiness={
            "btc-node": "not_ready", "balance-history": "ready", "usdb-indexer": "ready"})
        opts = dict(source="inline", lifecycle_ms=75, duration_ms=79)
        btc = self.progress["components"][0]
        btc.update(state="SYNCING", current=960100)
        self.assertEqual(self.output(**opts)["state"], "syncing")
        probe.update(outcome="failed")
        btc.update(state="STARTING", current=None, target=None, progress_phase="initializing",
                   startup_progress=dict(phase="loading_block_index", rpc_code=-28))
        self.assertEqual(self.output(**opts)["state"], "starting")
        self.assertEqual(self.output(**dict(opts, source="monitor"))["state"], "degraded")
        self.status["checks"]["runtime"].update(bitcoin_wait="initializing")
        self.assertEqual(self.output(**dict(opts, source="monitor"))["state"], "starting")
        self.progress.update(overall_state="FAILED")
        self.assertEqual(self.output(**opts)["state"], "degraded")

    def test_kernel_observation_is_independent_closed_and_never_fakes_an_empty_window(self):
        opts = dict(source="monitor", lifecycle_ms=120, duration_ms=151)
        self.progress = monitor(self.progress)
        self.assertNotIn("disk", self.output(**opts))
        raw = dict(status="available", scope="host_current_boot", window_ms=86400000, at_ms=OBSERVED,
                   errors=[dict(code="io_error", count=5, message=PRIVATE)], truncated=True, action=PRIVATE)
        self.progress["monitor"] = dict(schema_version="usdb-node-monitor:v2", state="running", disk_health=raw)
        sample = self.output(**opts)
        self.assertEqual(sample["schema_version"], "usdbnode.snapshot.v5")
        self.assertEqual(sample["state"], "ready")
        self.assertEqual(sample["disk"], dict(status="available", at_ms=OBSERVED, counts={"io_error": 5}, truncated=True))
        self.assertNotIn(PRIVATE, json.dumps(sample))
        for change in (dict(scope=PRIVATE), dict(errors=None), dict(errors=[{"code": PRIVATE}]),
                       dict(errors=raw["errors"] * 2), dict(errors=[dict(code="io_error", count=True)])):
            with patch.dict(raw, change):
                self.assertEqual(self.output(**opts)["disk"]["reason"], "JOURNAL_INCOMPLETE")
        for at in (OBSERVED + 10000, OBSERVED - 180000):
            with patch.dict(raw, dict(at_ms=at)):
                self.assertEqual(self.output(**opts)["disk"], {"status": "stale"})
        raw.update(status="unavailable", reason_code=PRIVATE)
        self.assertEqual(self.output(**opts)["disk"]["reason"], "JOURNAL_UNAVAILABLE")
        raw.update(reason_code="JOURNAL_PERMISSION")
        self.assertEqual(self.output(**opts)["disk"]["reason"], "JOURNAL_PERMISSION")
        self.progress["monitor"]["state"] = "stopped"
        self.assertEqual(self.output(**opts)["disk"], {"status": "inactive"})
        self.assertNotIn("disk", self.output(**dict(opts, source="inline")))

    def test_resource_recovery_requires_verified_lifecycle_and_retains_progress(self):
        self.status.update(overall_state="BLOCKED")
        raw = dict(reason="RESOURCE_REBUDGET_REQUIRED", recorded_bytes=21999050752,
                   current_bytes=17259466752, action="stop_then_up", active_services=["btc-node", "usdb-chain"],
                   guidance=PRIVATE)
        self.status["checks"].update(data={"state":"ok"}, resources=dict(state="invalid", recovery=raw),
                                     controller=dict(runtime_state="failed", summary=PRIVATE))
        value = self.output(source="monitor", lifecycle_ms=150, duration_ms=175, mining=True)
        self.assertEqual(value["schema_version"], "usdbnode.snapshot.v4")
        self.assertEqual(value["state"], "blocked")
        self.assertEqual(value["recovery"]["controller"], "failed")
        self.assertEqual(value["recovery"]["active_services"], ["btc-node", "usdb-chain"])
        self.assertEqual(value["components"]["usdb_chain"]["current"], 154516)
        self.assertEqual(value["mining"]["state"], "UNKNOWN")
        self.assertNotIn(PRIVATE, json.dumps(value))
        for opts in (dict(pending=True), dict(readonly={"usdb_chain"})):
            self.assertNotIn("recovery", self.output(**opts))
        for key, bad in (("reason", PRIVATE), ("current_bytes", True), ("action", "up"),
                         ("active_services", [PRIVATE]), ("active_services", [])):
            with patch.dict(raw, {key: bad}):
                self.assertNotIn("recovery", self.output())
        self.progress = None
        self.assertEqual(self.output()["recovery"]["action"], "stop_then_up")
        self.status["observations"]["incidents"]["events"] = [{"code": "DEEP_REORG_HALTED"}]
        self.assertNotIn("recovery", self.output())

    def test_resource_diagnostic_never_supersedes_incidents_or_a_pending_upgrade(self):
        self.status.update(overall_state="BLOCKED")
        self.status["checks"].update(data={"state":"ok"}, resources=dict(state="invalid", summary=PRIVATE))
        value = self.output()
        self.assertEqual((value["state"], value["diagnostic"]), ("blocked", "RESOURCE_INVALID"))
        self.assertNotIn(PRIVATE, json.dumps(value))
        self.assertNotIn("diagnostic", self.output(pending=True))
        self.assertNotIn("diagnostic", self.output(readonly={"usdb_chain"}))
        self.status["observations"]["incidents"]["events"] = [{"code": "DEEP_REORG_HALTED"}]
        self.assertNotIn("diagnostic", self.output())

    def test_persistent_incident_and_missing_evidence(self):
        self.status["observations"]["incidents"]["status"] = "unavailable"
        self.assertEqual(self.output()["state"], "unknown")
        self.status["observations"]["incidents"]["events"] = [{"code": "DEEP_REORG_HALTED"}]
        self.assertEqual(self.output()["state"], "blocked")
        self.status["checks"].clear()
        self.progress = None
        self.expected("blocked")

    def test_readonly_datasets_override_rpc_and_mining(self):
        self.status["checks"]["mining"] = dict(state="ACTIVE", applied=True, work_available=True,
                                               mining=True, observed_at=iso(OBSERVED))
        sample = self.output(readonly={"usdb_chain"}, mining=True)
        self.assertEqual((sample["state"], sample["incident"]), ("blocked", "DATA_READ_ONLY"))
        self.assertEqual(sample["mining"], {"state": "UNKNOWN", "work_available": None})
        self.assertEqual(sample["components"]["usdb_chain"]["current"], 154516)
        self.assertEqual(sample["components"]["usdb_chain"]["state"], "failed")
        self.assertEqual(sample["components"]["bitcoin"]["state"], "ready")
        self.status["observations"]["incidents"]["events"] = [{"code": "DEEP_REORG_HALTED"}]
        self.assertEqual(self.output(readonly={"bitcoin"})["incident"], "DEEP_REORG_HALTED")

    def test_shutdown_requires_receipt_and_inventory(self):
        self.status["overall_state"] = "READY_TO_START"
        self.status["checks"] = {"runtime": {"state": "stopped"}}
        self.progress = None
        self.assertEqual(self.output()["state"], "not_running")
        receipt = dict(schema_version="usdbnode.stop.v1", node_id=NODE, network=binding(MANIFEST),
                       release_id=RELEASE, completed=True, keep_bitcoin=False, finished_at_ms=OBSERVED)
        services = ("controller", "btc-node", "balance-history", "usdb-indexer", "usdb-chain",
                    "usdb-control-plane", "ord-server")
        inventory = dict(schema_version="usdb-node-top:v1", network_bundle_id="usdb-testnet-v1",
                         release_id=RELEASE, observation="available", observed_at=iso(OBSERVED),
                         services=[dict(service=name, state="NOT_CREATED") for name in services])
        self.expected("stopped", stop_receipt=receipt, inventory=inventory)
        inventory["services"][-1]["state"] = "RUNNING"
        self.assertEqual(self.output(stop_receipt=receipt, inventory=inventory)["state"], "not_running")
        inventory["services"].pop()
        self.expected("stopped", stop_receipt=receipt, inventory=inventory)
        inventory["services"][1]["state"] = "RUNNING"
        self.assertEqual(self.output(stop_receipt=receipt, inventory=inventory)["state"], "not_running")

    def test_old_nested_readiness_and_future_data(self):
        readiness = self.probes["usdb_indexer"]["readiness"]
        readiness["observed_at"] = iso(OBSERVED - 112000)
        self.assertEqual(self.output()["observed_at_ms"], OBSERVED - 112000)
        readiness["observed_at"] = iso(OBSERVED - 112001)
        with self.assertRaisesRegex(ObservationError, "STALE"):
            self.output()
        readiness["observed_at"] = iso(OBSERVED + 8001)
        with self.assertRaisesRegex(ObservationError, "INVALID_TIMESTAMP"):
            self.output()

    def test_generation_identity_and_version(self):
        self.status["observations"]["services"]["bitcoin"] = {"runtime":{"container_id":"original"}}
        self.probes["bitcoin"]["runtime"]["container_id"] = "other"
        with self.assertRaisesRegex(ObservationError, "GENERATION"):
            self.output()
        self.progress["network"] = dict(self.progress["network"], genesis_hash="0x"+"a"*64)
        with self.assertRaisesRegex(ObservationError, "BINDING"):
            self.output()
        self.status["schema_version"] = "usdb-node-status:v99"
        with self.assertRaisesRegex(ObservationError, "UNSUPPORTED"):
            self.output()

    def test_missing_services_and_duplicate_entries(self):
        item = self.progress["components"].pop()
        self.assertEqual(self.output()["state"], "unknown")
        self.progress["components"].extend([item, item])
        with self.assertRaises(ObservationError):
            self.output()

    def test_duplicate_keys(self):
        with self.assertRaises(ObservationError):
            collect.parse(b'{"a":{"a":1,"a":2}}')


class CollectorTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.now = collect.now_ms()
        self.cli, self.env = fixture_kit(self.root, self.now)
        self.opts = SimpleNamespace(cli=self.cli, node_env=self.env, output_dir=self.root, timeout=2,
                                    mining=False, progress="auto")
        self.out = self.root / "current.json"

    def test_inline_progress_without_second_command_and_allowlisted_runtime(self):
        status, progress = evidence(self.now)
        status["progress"] = monitor(progress, self.now)
        status["probes"] = [dict(service="bitcoin", outcome="ok", duration_ms=4456, rpc_slowest_ms=4150,
                                 rpc_slowest_method="getblockchaininfo", details=PRIVATE)]
        status["progress"]["components"][0]["background_validation"].update(height=832533, target=935000)
        status["observations"]["services"]["bitcoin"] = dict(runtime=dict(status="available", state="running",
            started_at=iso(self.now-3601000), restart_count=0, health="healthy", env=PRIVATE))
        (self.root / "kit/--json").write_text(json.dumps(status))
        with self.cli.open("a") as script:
            script.write('import os\nassert os.environ["USDB_STATUS_INLINE_PROGRESS"] == "1"\n')
        result = collect.collect(self.opts)
        self.assertEqual((self.root / "kit/calls").read_text(), "--json\n")
        self.assertNotIn(PRIVATE, json.dumps(result))
        a = result["activity"]
        self.assertEqual((result["state"], a["source"]), ("ready", "inline"))
        self.assertEqual(a["background"], dict(height=832533, target=935000))
        self.assertEqual(a["processes"]["bitcoin"], dict(state="running", uptime_secs=3601, health="healthy", restarts=0))
        self.assertEqual(a["lifecycle_probe"]["method_ms"], 4150)
        self.assertNotIn("progress_probe", a)

    def test_only_bound_monitor_can_survive_lifecycle_timeout(self):
        path = self.root / "console/node-progress.json"
        path.parent.mkdir()
        now = collect.now_ms()
        sample = monitor(evidence(now)[1], now)
        collect.atomic_json(path, sample, 0o600)
        with patch.object(collect, "query", side_effect=ObservationError("PROBE_TIMEOUT")):
            with self.assertRaisesRegex(ObservationError, "PROBE_TIMEOUT"):
                collect.collect(self.opts)
        self.assertFalse((self.root / ".identity").exists())
        self.assertEqual(collect.sample(self.opts), "ready")
        self.opts.timeout = .15
        self.opts.mining = True
        self.cli.write_text("import time; time.sleep(30)")
        with self.assertLogs(level="WARNING") as logs:
            result = collect.collect(self.opts)
        self.assertIn("phase=lifecycle", logs.output[0])
        self.assertEqual((result["state"], result["diagnostic"]), ("unknown", "COLLECTION_TIMEOUT"))
        self.assertEqual(result["activity"]["timeout_phase"], "lifecycle")
        self.assertEqual(result["mining"]["state"], "UNKNOWN")
        self.assertEqual(result["incident"], "unknown")
        self.assertEqual(result["components"]["usdb_chain"]["current"], 154516)
        sample["network"]["chain_id"] += 1
        collect.atomic_json(path, sample, 0o600)
        with self.assertRaisesRegex(ObservationError, "BINDING_MISMATCH"):
            collect.collect(self.opts)
        self.env.touch()
        with self.assertRaisesRegex(ObservationError, "GENERATION_CHANGED"):
            collect.collect(self.opts)
        (self.root / ".usdb-upgrade-pending.json").touch()
        with self.assertRaisesRegex(ObservationError, "PROBE_TIMEOUT"):
            collect.collect(self.opts)

    def test_legacy_fallback_shares_deadline_and_keeps_lifecycle_only(self):
        self.opts.timeout = .6
        with self.cli.open("a") as script:
            script.write('import time\ntime.sleep(.2 if sys.argv[4]=="--json" else 30)\n')
        with self.assertLogs(level="WARNING") as logs:
            value = collect.collect(self.opts)
        self.assertIn("phase=progress", logs.output[0])
        self.assertEqual(value["activity"]["timeout_phase"], "progress")
        self.assertLess(value["activity"]["duration_ms"], 790)
        self.assertEqual((value["state"], value["diagnostic"]), ("unknown", "COLLECTION_TIMEOUT"))
        self.assertIsNone(value["components"]["bitcoin"]["current"])
        self.assertEqual(value["membership"], "CONNECTED")

    def test_superblock_flags_distinguish_systemd_sandbox(self):
        mounts = [
            b"41 1 8:1 / /data rw,noatime shared:1 - ext4 /dev/sda1 rw,emergency_ro",
            b"42 1 8:2 / /other rw - ext4 /dev/sdb1 ro,noatime",
            b"43 1 8:3 / /sandbox ro - ext4 /dev/sdc1 rw,errors=remount-ro",
            b"44 1 8:4 / /emergency_ro rw - ext4 /dev/sdd1 rw,discard",
        ]
        self.assertEqual(collect.readonly_mounts(mounts), {b"41", b"42"})

    def test_only_validated_resource_blocks_take_diagnostic_progress(self):
        status, progress = evidence(self.now)
        self.env.chmod(0o600)
        status.update(overall_state="BLOCKED")
        status["checks"] = dict(data={"state":"ok"}, resources=dict(state="invalid", summary=PRIVATE))
        path = self.root / "console/node-progress.json"
        path.parent.mkdir()
        collect.atomic_json(path, monitor(progress, self.now), 0o600)
        with self.cli.open("a") as script:
            script.write("sys.exit(int(sys.argv[4] == '--json'))\n")
        for resource, data, expected in (("invalid", "ok", "RESOURCE_INVALID"),
                                         ("unavailable", "ok", "RESOURCE_UNAVAILABLE"),
                                         ("invalid", "invalid", None), ("steady", "ok", None)):
            status["checks"]["data"]["state"] = data
            status["checks"]["resources"]["state"] = resource
            (self.root / "kit/--json").write_text(json.dumps(status))
            result = collect.collect(self.opts)
            self.assertEqual(result["state"], "blocked")
            self.assertEqual(result.get("diagnostic"), expected)
            self.assertEqual(result["components"]["usdb_chain"]["current"], 154516 if expected else None)
        self.assertNotIn("--progress-json", (self.root / "kit/calls").read_text())
        self.opts.progress = "monitor"
        status["checks"]["resources"]["state"] = "invalid"
        (self.root / "kit/--json").write_text(json.dumps(status))
        stale = monitor(progress, self.now)
        stale["observed_at_ms"] -= 121000
        collect.atomic_json(path, stale, 0o600)
        result = collect.collect(self.opts)
        self.assertEqual(result["diagnostic"], "RESOURCE_INVALID")
        self.assertIsNone(result["components"]["usdb_chain"]["current"])
        stale["network"]["chain_id"] += 1
        collect.atomic_json(path, stale, 0o600)
        with self.assertRaisesRegex(ObservationError, "BINDING_MISMATCH"):
            collect.collect(self.opts)

    def test_partial_monitor_preserves_completed_components_without_new_probe(self):
        path = self.root / "console/node-progress.json"
        path.parent.mkdir()
        sample = monitor(evidence(self.now)[1], self.now)
        sample.update(observation_available=False, overall_state="UNAVAILABLE",
                      collection=dict(outcome="timeout", partial=True))
        sample["components"].pop(0)
        sample["observations"]["incidents"] = dict(status="unavailable", events=[])
        collect.atomic_json(path, sample, 0o600)
        result = collect.collect(self.opts)
        self.assertEqual((result["state"],result["diagnostic"]), ("unknown", "COLLECTION_TIMEOUT"))
        self.assertEqual(result["incident"], "unknown")
        self.assertEqual(result["components"]["usdb_chain"]["current"], 154516)
        self.assertIsNone(result["components"]["bitcoin"]["current"])
        self.assertEqual((self.root / "kit/calls").read_text(), "--json\n")
        self.opts.progress = "monitor"
        sample["observed_at_ms"] -= 121000
        collect.atomic_json(path, sample, 0o600)
        with self.assertRaisesRegex(ObservationError, "OBSERVATION_STALE"):
            collect.collect(self.opts)
        sample["observed_at_ms"] = self.now
        sample["network"]["chain_id"] += 1
        collect.atomic_json(path, sample, 0o600)
        with self.assertRaisesRegex(ObservationError, "BINDING_MISMATCH"):
            collect.collect(self.opts)

    def test_only_dataset_mount_ids_reach_projection(self):
        private = self.root / PRIVATE
        private.mkdir()
        self.env.write_text(f"USDB_CHAIN_DATA_HOST_DIR={private}\nUNRELATED=/unavailable\n")
        self.env.chmod(0o600)
        status, _ = evidence(self.now)
        status["checks"]["data"] = {"state": "ok"}
        (self.root / "kit/--json").write_text(json.dumps(status))
        with self.env.open() as stream:
            info = Path(f"/proc/self/fdinfo/{stream.fileno()}").read_bytes()
        mount_id = next(row.split()[1] for row in info.splitlines() if row.startswith(b"mnt_id:"))
        with patch.object(collect, "readonly_mounts", return_value={mount_id}):
            self.assertEqual(collect.sample(self.opts), "blocked")
        self.assertEqual(json.loads(self.out.read_text())["incident"], "DATA_READ_ONLY")
        self.assertNotIn(PRIVATE, self.out.read_text())
        with patch.object(collect, "readonly_mounts", return_value={b"9999999999"}):
            self.assertEqual(collect.sample(self.opts), "ready")

    def test_prefers_existing_monitor_and_rejects_symbolic_links(self):
        directory = self.root / "console"
        directory.mkdir()
        path = directory / "node-progress.json"
        _, progress = evidence(self.now)
        collect.atomic_json(path, monitor(progress, self.now), 0o600)
        self.assertEqual(collect.sample(self.opts), "ready")
        self.assertEqual((self.root/"kit/calls").read_text(), "--json\n")
        self.assertNotIn(PRIVATE, self.out.read_text())
        node = json.loads(self.out.read_text())["node_id"]
        path.unlink()
        self.assertEqual(collect.sample(self.opts), "ready")
        self.assertEqual(json.loads(self.out.read_text())["node_id"], node)
        self.assertTrue((self.root/"kit/calls").read_text().endswith("--progress-json\n"))
        path.symlink_to(self.env)
        with self.assertLogs(level="WARNING") as errors:
            self.assertIsNone(collect.sample(self.opts))
        self.assertNotIn(PRIVATE, str(errors.output))
        self.assertEqual(json.loads(self.out.read_text())["error"], "UNSAFE_SOURCE")
        self.assertNotIn("state", json.loads(self.out.read_text()))
        self.assertEqual(self.env.read_text(), PRIVATE)

    def test_stale_or_unavailable_monitor_only_falls_back_in_auto_mode(self):
        path = self.root / "console/node-progress.json"
        path.parent.mkdir()
        calls = self.root / "kit/calls"
        old = self.now - 121000
        for value, reason in (
            (monitor(evidence(old)[1], old), "OBSERVATION_STALE"),
            (dict(schema_version="usdb-console-monitor:v1", observation_available=False),
             "OBSERVATION_UNAVAILABLE"),
        ):
            with self.subTest(reason=reason):
                collect.atomic_json(path, value, 0o600)
                calls.write_text("")
                self.opts.progress = "monitor"
                with self.assertRaisesRegex(ObservationError, reason):
                    collect.collect(self.opts)
                self.assertEqual(calls.read_text(), "--json\n")
                self.opts.progress = "auto"
                self.assertEqual(collect.sample(self.opts), "ready")
                self.assertEqual(calls.read_text(), "--json\n--json\n--progress-json\n")

    def test_another_network_in_fresh_monitor_is_not_ignored(self):
        path = self.root / "console/node-progress.json"
        path.parent.mkdir()
        value = monitor(evidence(self.now)[1], self.now)
        value["network"]["chain_id"] += 1
        collect.atomic_json(path, value, 0o600)
        with self.assertRaisesRegex(ObservationError, "BINDING_MISMATCH"):
            collect.collect(self.opts)
        self.assertEqual((self.root / "kit/calls").read_text(), "--json\n")

    def test_rejected_sample_does_not_pin_first_identity(self):
        status, _ = evidence(self.now)
        status["network"]["chain_id"] += 1
        (self.root / "kit/--json").write_text(json.dumps(status))
        with self.assertRaisesRegex(ObservationError, "BINDING_MISMATCH"):
            collect.collect(self.opts)
        self.assertFalse((self.root / ".identity").exists())

    def test_not_ready_exit_is_an_observation(self):
        status, _ = evidence(self.now)
        status.update(overall_state="READY_TO_START", checks={"runtime": {"state": "stopped"}})
        (self.root / "kit/--json").write_text(json.dumps(status))
        with self.cli.open("a") as script:
            script.write("sys.exit(1)\n")
        self.assertEqual(collect.sample(self.opts), "not_running")
        self.assertEqual((self.root / "kit/calls").read_text(), "--json\n")

    def test_pending_upgrade_and_rebinding(self):
        (self.root / ".usdb-upgrade-pending.json").touch()
        self.assertEqual(collect.sample(self.opts), "blocked")
        self.opts.node_env = self.root / "other.env"
        self.opts.node_env.touch()
        with self.assertRaisesRegex(ObservationError, "BINDING"):
            collect.collect(self.opts)

    def test_timeout_is_bounded(self):
        self.cli.write_text("import time\ntime.sleep(30)")
        with self.assertRaisesRegex(ObservationError, "PROBE_TIMEOUT"):
            collect.query(self.cli, self.env, "--json", .1)

    def test_bad_manifest_and_untrusted_stdout(self):
        manifest = self.root / "kit/release/usdb-release-manifest.json"
        manifest.write_text("{}")
        with self.assertRaisesRegex(ObservationError, "BINDING"):
            collect.collect(self.opts)
        self.cli.write_text("print('not-json')")
        with self.assertRaises(ValueError):
            collect.query(self.cli, self.env, "--json", 2)
