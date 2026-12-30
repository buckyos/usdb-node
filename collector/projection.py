"""Pure conversion of node-kit evidence into the USDBNode snapshot allowlist."""

from datetime import datetime, timezone
import re


MAX_INTEGER = 2**53 - 1
MAX_AGE_MS = 120_000
SERVICES = ("bitcoin", "balance_history", "usdb_indexer", "usdb_chain")
MEMBERSHIP = ("FIRST_NODE", "CONNECTED", "SEED_REQUIRED", "WAITING_FOR_PEERS", "SYNCING")


class ObservationError(Exception):
    """A stable, browser-safe error code. Never include upstream error text."""


def require(ok, code="INVALID_OBSERVATION"):
    if not ok:
        raise ObservationError(code)


def number(value):
    return value if type(value) is int and 0 <= value <= MAX_INTEGER else None


def timestamp(value):
    require(isinstance(value, str) and len(value) <= 40)
    try:
        observed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        require(observed.tzinfo is not None)
        delta = observed - datetime(1970, 1, 1, tzinfo=timezone.utc)
        return (delta.days * 86400 + delta.seconds) * 1000 + delta.microseconds // 1000
    except (ValueError, OverflowError, OSError):
        raise ObservationError("INVALID_OBSERVATION") from None


def binding(manifest):
    """Read the full network tuple, including the registry absent from status."""
    require(manifest.get("schema_version") == "usdb-release-manifest:v8", "UNSUPPORTED_VERSION")
    raw = manifest["network_bundle"]
    bundle = raw["bundle_id"]
    release = manifest["release_id"]
    require(re.fullmatch(r"usdb-(testnet|mainnet)-v[0-9]+", bundle) and len(bundle) <= 64)
    require(re.fullmatch(re.escape(bundle) + r"-r[1-9][0-9]*", release) and len(release) <= 96)
    require(re.fullmatch("0x[0-9a-f]{64}", raw["genesis_block_hash"]))
    require(re.fullmatch("[0-9a-f]{64}", raw["btc_activation_registry_id"]))
    require(re.fullmatch("[a-z0-9-]{1,48}", raw["btc_network_id"]))
    require(all(number(raw[k]) is not None for k in ("chain_id", "network_id")))
    return dict(bundle=bundle, chain_id=raw["chain_id"], network_id=raw["network_id"],
                genesis_hash=raw["genesis_block_hash"], bitcoin_network=raw["btc_network_id"],
                activation_registry_id=raw["btc_activation_registry_id"])


def check_binding(report, network, release):
    actual = report["network"]
    require(report.get("release_id") == release and actual.get("name") == network["bundle"]
            and report.get("network_bundle_id", network["bundle"]) == network["bundle"]
            and report.get("bundle_id", network["bundle"]) == network["bundle"]
            and all(actual.get(k) == network[k] and type(actual[k]) is type(network[k])
                    for k in ("chain_id", "network_id", "genesis_hash", "bitcoin_network")),
            "BINDING_MISMATCH")


def incident(observation):
    markers = observation.get("incidents", {})
    events = markers.get("events")
    if isinstance(events, list) and any(e.get("code") == "DEEP_REORG_HALTED" for e in events):
        return "DEEP_REORG_HALTED"
    if markers.get("status") == "available" and events == []:
        return "clear"
    return "unknown"


def component(item, probe, times):
    if (item.get("observation_unavailable") or item.get("last_observed_at")
            or item.get("display_state") in ("UNAVAILABLE", "STALE")):
        return empty()
    state = {
        "READY": "ready", "WAITING": "waiting", "STARTING": "starting", "SYNCING": "syncing",
        "VERIFYING": "syncing", "IMPORTING": "syncing", "INSTALLING": "starting",
        "FAILED": "failed", "BLOCKED": "failed",
    }.get(item.get("state"), "unknown")
    if item["id"] == "bitcoin" and state == "syncing" and probe.get("rpc_available") is False:
        return empty()
    ready = None
    if item["id"] in ("balance_history", "usdb_indexer"):
        source = probe.get("readiness", {})
        if (source.get("status") == "available" and probe.get("probe_status") == "available"
                and type(source.get("consensus_ready")) is bool):
            times.append(timestamp(source.get("observed_at")))
            ready = source["consensus_ready"]
        if state == "ready" and ready is not True:
            state = "unknown"
    if state == "ready":
        runtime = probe.get("runtime", {})
        if (probe.get("probe_status") != "available" or runtime.get("state") != "running"
                or runtime.get("health") == "unhealthy" or runtime.get("status") == "unavailable"):
            state = "unknown"
        elif item["id"] == "bitcoin" and probe.get("rpc_available") is not True:
            state = "unknown"
        elif item["id"] == "usdb_chain":
            head = probe.get("head", {})
            height = number(head.get("number"))
            if (height is None or height != number(item.get("current"))
                    or not re.fullmatch("0x[0-9a-f]{64}", head.get("hash", ""))):
                state = "unknown"
    # BH may report UTXOs and preparation jobs may report bytes. The v1 UI
    # labels its quantities as blocks, so never forward those counters.
    blocks = item.get("unit") == "blocks"
    return dict(state=state, current=number(item.get("current")) if blocks else None,
                target=number(item.get("total")) if blocks else None, consensus_ready=ready)


def empty(state="unknown"):
    return dict(state=state, current=None, target=None, consensus_ready=None)


def work(check):
    if check.get("observation_unavailable") or check.get("drift"):
        return dict(state="UNKNOWN", work_available=None)
    state = check.get("state")
    available = check.get("work_available")
    if state == "ACTIVE" and (available is not True or check.get("applied") is not True
                              or check.get("mining") is not True):
        state = "UNKNOWN"
    if state not in ("ACTIVE", "DISABLED", "WARMING_UP", "SWITCHING", "FAILED", "BLOCKED", "WAITING"):
        return dict(state="UNKNOWN", work_available=None)
    return dict(state=state, work_available=available if type(available) is bool else None)


def match_container(left, right):
    # Compose ps may abbreviate IDs, whereas inspect uses the full Docker ID.
    if left is not None and right is not None:
        require(all(re.fullmatch("[0-9a-f]{12,64}", value) for value in (left, right))
                and (left.startswith(right) or right.startswith(left)), "GENERATION_CHANGED")


def resource_block(status):
    """Only resource gates after successful dataset validation allow diagnostic progress."""
    checks = status["checks"]
    if status["overall_state"] == "BLOCKED" and checks.get("data", {}).get("state") == "ok":
        return {"invalid": "RESOURCE_INVALID", "unavailable": "RESOURCE_UNAVAILABLE"}.get(
            checks.get("resources", {}).get("state"))


def partial_timeout(progress):
    """Only a fresh, explicitly incomplete monitor sample can contribute partial evidence."""
    return (progress.get("schema_version") == "usdb-console-monitor:v1"
            and progress.get("observation_available") is False
            and progress.get("overall_state") == "UNAVAILABLE"
            and progress.get("collection", {}).get("outcome") == "timeout"
            and progress["collection"].get("partial") is True)


def bitcoin_diagnostic(item):
    if (item.get("observation_unavailable") is True and item.get("display_state") == "UNAVAILABLE"
            and not item.get("last_observed_at")):
        return {"rpc_timeout": "BITCOIN_RPC_TIMEOUT", "probe_timeout": "BITCOIN_PROBE_TIMEOUT"}.get(
            item.get("progress_phase"), "BITCOIN_UNAVAILABLE")


def lifecycle(overall, progress_state, membership, incident_state, components):
    if (incident_state in ("DEEP_REORG_HALTED", "DATA_READ_ONLY") or overall in ("BLOCKED", "SNAPSHOT_INCOMPLETE")
            or progress_state == "BLOCKED"):
        return "blocked"
    if overall == "DEGRADED" or progress_state == "FAILED":
        return "degraded"
    if overall == "READY_TO_START":
        return "not_running"
    if (overall == "READY" and progress_state in ("SYNCING", "IMPORTING", "VERIFYING")
            and incident_state == "clear" and membership in ("FIRST_NODE", "CONNECTED")
            and any(item["state"] == "syncing" for item in components.values())
            and all(item["state"] not in ("failed", "unknown") for item in components.values())):
        return "syncing"
    if overall in ("PREPARATION_REQUIRED", "STARTING"):
        return "syncing" if progress_state in ("SYNCING", "IMPORTING", "VERIFYING") else "starting"
    if overall == "AWAITING_PEERS":
        if membership in ("WAITING_FOR_PEERS", "SEED_REQUIRED"):
            return "awaiting_peers"
        if membership == "SYNCING":
            return "syncing"
    if (overall == "READY" and progress_state == "READY" and incident_state == "clear"
            and membership in ("FIRST_NODE", "CONNECTED")
            and all(item["state"] == "ready" for item in components.values())
            and all(components[name]["consensus_ready"] is True
                    for name in ("balance_history", "usdb_indexer"))):
        return "ready"
    return {"UNCONFIGURED": "unconfigured", "ACTIVATION_REQUIRED": "activation_required"}.get(
        overall, "unknown")


def project(manifest, status, progress, *, node_id, now, mining=False, pending=False, readonly=(),
            stop_receipt=None, inventory=None):
    """Join lifecycle and progress only when identity, timestamps and runtime agree."""
    network = binding(manifest)
    release = manifest["release_id"]
    require(status.get("schema_version") == "usdb-node-status:v3", "UNSUPPORTED_VERSION")
    check_binding(status, network, release)
    require(status.get("network_bundle_id") == network["bundle"], "BINDING_MISMATCH")
    checks = status["checks"]
    overall = status["overall_state"]
    times = []
    components = {name: empty() for name in SERVICES}
    history = "unknown"
    peers = checks.get("network_membership", {})
    membership = peers.get("reason")
    membership = membership if membership in MEMBERSHIP else "UNKNOWN"

    def evidence(report):
        obs = report.get("observations", {})
        require(obs.get("schema_version") == "usdb-node-observation:v1", "UNSUPPORTED_VERSION")
        require(obs.get("status") == "available", "OBSERVATION_UNAVAILABLE")
        times.append(timestamp(obs.get("observed_at")))
        return obs

    base = evidence(status)
    guard = incident(base)
    progress_state = None
    diagnostic = None
    if progress is not None:
        version = progress.get("schema_version")
        require(version in ("usdb-node-progress:v5", "usdb-console-monitor:v1"), "UNSUPPORTED_VERSION")
        check_binding(progress, network, release)
        if version == "usdb-console-monitor:v1":
            if partial_timeout(progress):
                diagnostic = "COLLECTION_TIMEOUT"
            else:
                require(progress.get("observation_available") is True, "OBSERVATION_UNAVAILABLE")
            times.append(number(progress["observed_at_ms"]))
        times.append(timestamp(progress["observed_at"]))
        obs = evidence(progress)
        other = incident(obs)
        if other == "DEEP_REORG_HALTED" or (guard == "clear" and other == "unknown"):
            guard = other
        progress_state = progress.get("overall_state")
        seen = set()
        for item in progress["components"]:
            name = item["id"]
            if name not in SERVICES:
                continue
            require(name not in seen)
            seen.add(name)
            probe = obs.get("services", {}).get(name, {})
            previous = base.get("services", {}).get(name, {}).get("runtime", {})
            runtime = probe.get("runtime", {})
            match_container(previous.get("container_id"), runtime.get("container_id"))
            if name == "usdb_chain":
                chain = checks.get("mining", {}).get("runtime")
                if isinstance(chain, dict):
                    match_container(chain.get("id"), runtime.get("container_id"))
            for key in ("started_at", "restart_count", "state"):
                if previous.get(key) is not None and runtime.get(key) is not None:
                    require(previous[key] == runtime[key], "GENERATION_CHANGED")
            components[name] = component(item, probe, times)
            if name == "bitcoin":
                diagnostic = diagnostic or bitcoin_diagnostic(item)
            if name == "bitcoin" and components[name]["state"] in ("ready", "syncing"):
                bg = item.get("background_validation", {})
                if bg.get("available") is True and type(bg.get("validated")) is bool:
                    history = "validated" if bg["validated"] else "validating"
    # RPC may still answer from memory after the filesystem has stopped accepting writes.
    if readonly:
        if guard != "DEEP_REORG_HALTED":
            guard = "DATA_READ_ONLY"
        for name in readonly:
            components[name]["state"] = "failed"
    state = lifecycle("BLOCKED" if pending else overall, progress_state, membership, guard, components)
    if pending or guard in ("DEEP_REORG_HALTED", "DATA_READ_ONLY"):
        diagnostic = None
    elif state == "blocked":
        diagnostic = resource_block(status)
    elif diagnostic:
        # A sample failure alone cannot establish a service failure or a restart.
        if state != "degraded":
            state = "unknown"
    if state == "ready" and (checks.get("runtime", {}).get("state") != "ready"
                             or peers.get("state") != "READY"):
        state = "unknown"
    # Current kits do not provide a full shutdown receipt. Explicitly distinguish
    # that case from confirmed shutdown in fixtures and future integrations.
    if state == "not_running" and stop_receipt and inventory:
        stopped = confirmed_stop(stop_receipt, inventory, node_id, release, network, times)
        if stopped:
            state = "stopped"
            components = {name: empty("stopped") for name in SERVICES}
            history = "unknown"
    result = dict(schema_version="usdbnode.snapshot.v1", node_id=node_id, network=network,
                  kit_release=release, scopes=["node.read"], state=state, membership=membership,
                  incident=guard, bitcoin_history=history, components=components)
    if diagnostic:
        result.update(schema_version="usdbnode.snapshot.v2", diagnostic=diagnostic)
    if mining:
        result["scopes"].append("mining.read")
        source = checks.get("mining", {})
        try:
            sampled = timestamp(source.get("observed_at"))
        except ObservationError:
            sampled = None
        if (not diagnostic and state not in ("blocked", "stopped", "not_running") and sampled is not None
                and 0 <= now - sampled <= MAX_AGE_MS):
            times.append(sampled)
        else:
            source = {}
        result["mining"] = work(source)
    require(all(t is not None and 0 < t <= now for t in times), "INVALID_TIMESTAMP")
    require(now - min(times) <= MAX_AGE_MS, "OBSERVATION_STALE")
    result.update(observed_at_ms=min(times), served_at_ms=now)
    return result


def confirmed_stop(receipt, inventory, node_id, release, network, times):
    """Only a dedicated, matching receipt plus a complete fresh inventory can attest a stop."""
    if (receipt.get("schema_version") != "usdbnode.stop.v1" or receipt.get("node_id") != node_id
            or receipt.get("network") != network or receipt.get("release_id") != release
            or receipt.get("completed") is not True or receipt.get("keep_bitcoin") is not False
            or inventory.get("schema_version") != "usdb-node-top:v1"
            or inventory.get("release_id") != release or inventory.get("network_bundle_id") != network["bundle"]
            or inventory.get("observation") != "available"):
        return False
    observed = timestamp(inventory["observed_at"])
    finished = number(receipt.get("finished_at_ms"))
    if not finished or not finished <= observed or observed - finished > MAX_AGE_MS:
        return False
    rows = inventory["services"]
    required = {"controller", "btc-node", "usdb-chain", "balance-history",
                "usdb-indexer", "usdb-control-plane", "ord-server"}
    if (not required.issubset({row["service"] for row in rows})
            or any(row["state"] not in ("STOPPED", "NOT_CREATED", "NOT_INSTALLED", "COMPLETED",
                                        "DISABLED") for row in rows)):
        return False
    times.extend((finished, observed))
    return True
