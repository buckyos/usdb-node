"""Synthetic node-kit inputs. Keep independent of live services and sibling repos."""

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NODE = "node_96b821110ade40b780825246c02aa909"
OBSERVED = 1794292000000
RELEASE = "usdb-testnet-v1-r27"
NETWORK = dict(bundle_id="usdb-testnet-v1", chain_id=202610030, network_id=202610030,
               genesis_block_hash="0xb0b6ebc9a6c2e051855c2d61dff9a51635ea1db09c898a3c0126e27b9e779314",
               btc_network_id="btc-mainnet",
               btc_activation_registry_id="53b4bfed53b55a4accbd947d04d113a684f1af896d39d2d9bd984e07ad543f32")
MANIFEST = dict(schema_version="usdb-release-manifest:v8", release_id=RELEASE, network_bundle=NETWORK)
PRIVATE = "SYNTHETIC_DATA_MUST_STAY_PRIVATE"


def recovery(**values):
    return dict(dict(reason="RESOURCE_REBUDGET_REQUIRED", action="stop_then_up",
                     recorded_bytes=21999050752, current_bytes=17259466752, controller="failed",
                     active_services=["btc-node", "balance-history", "usdb-indexer", "usdb-chain",
                                      "usdb-control-plane"]), **values)


def iso(ms):
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat()


def observation(ms):
    return dict(schema_version="usdb-node-observation:v1", observed_at=iso(ms), status="available",
                incidents=dict(status="available", events=[]), services={})


def evidence(ms=OBSERVED):
    network = dict(name=NETWORK["bundle_id"], chain_id=NETWORK["chain_id"],
                   network_id=NETWORK["network_id"], genesis_hash=NETWORK["genesis_block_hash"],
                   bitcoin_network=NETWORK["btc_network_id"])
    shared = dict(network=network, network_bundle_id=network["name"], overall_state="READY", release_id=RELEASE)
    status = dict(shared, schema_version="usdb-node-status:v3", observations=observation(ms),
                  checks=dict(runtime=dict(state="ready"), network_membership=dict(state="READY", reason="CONNECTED")),
                  operator_guidance=[PRIVATE])
    progress = dict(shared, schema_version="usdb-node-progress:v5", observations=observation(ms),
                    observed_at=iso(ms), components=[])
    for name, current, total in (("bitcoin", 967961, 967961), ("balance_history", 967951, 967951),
                                 ("usdb_indexer", 967951, 967951), ("usdb_chain", 154516, None)):
        item = dict(id=name, current=current, total=total, unit="blocks", state="READY", detail=PRIVATE)
        probe = dict(probe_status="available", runtime=dict(state="running"))
        if name in ("balance_history", "usdb_indexer"):
            probe["readiness"] = dict(consensus_ready=True, observed_at=iso(ms), status="available")
        if name == "bitcoin":
            item["background_validation"] = dict(available=True, validated=False)
            probe["rpc_available"] = True
        if name == "usdb_chain":
            probe["head"] = dict(number=current, hash="0x" + "a" * 64)
        progress["components"].append(item)
        progress["observations"]["services"][name] = probe
    return status, progress


def monitor(progress, ms=OBSERVED):
    return dict(progress, schema_version="usdb-console-monitor:v1", observation_available=True,
                observed_at_ms=ms, host_resources={"path": PRIVATE})


def fixture_kit(root, ms):
    """Minimal process fixture records every query, including accidental mutations."""
    kit = root / "kit"
    script = kit / "docker/scripts/tools/usdb_node.py"
    script.parent.mkdir(parents=True)
    script.write_text('''import sys
from pathlib import Path
kit = Path(__file__).resolve().parents[3]
assert sys.argv[1] == "--node-env" and sys.argv[3] == "status"
with (kit / "calls").open("a") as stream:
    stream.write(sys.argv[4] + "\\n")
print((kit / sys.argv[4]).read_text())
''')
    manifest = kit / "release/usdb-release-manifest.json"
    manifest.parent.mkdir()
    manifest.write_text(json.dumps(MANIFEST))
    manifest.with_suffix(".json.sha256").write_text(
        hashlib.sha256(manifest.read_bytes()).hexdigest() + "  " + manifest.name + "\n")
    status, progress = evidence(ms)
    (kit / "--json").write_text(json.dumps(status))
    (kit / "--progress-json").write_text(json.dumps(progress))
    env = root / "node.env"
    env.write_text(PRIVATE)
    return script, env
