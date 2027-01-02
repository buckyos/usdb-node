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


# Service labels only. Never expose arbitrary Compose names, IDs, CLI text or host paths.
RESOURCE_SERVICES = ("btc-node", "balance-history", "usdb-indexer", "usdb-chain", "usdb-control-plane",
                     "ord-server", "btc-snapshot-bootstrap", "snapshot-loader", "script-registry-installer",
                     "usdb-chain-init", "paired-checkpoint-recovery")


JOURNAL_REASONS = ("JOURNAL_UNSUPPORTED", "JOURNAL_PERMISSION", "JOURNAL_TIMEOUT", "JOURNAL_MISSING",
                   "JOURNAL_INCOMPLETE", "JOURNAL_OUTPUT_LIMIT", "JOURNAL_UNAVAILABLE")
DISK_ERRORS = ("io_error", "ata_link_error", "filesystem_error", "filesystem_read_only")


def disk_observation(progress, now):
    """A journal window is independent of service readiness. Never project free text."""
    monitor = progress.get("monitor")
    if not isinstance(monitor, dict) or monitor.get("schema_version") != "usdb-node-monitor:v2":
        return None
    sample = monitor.get("disk_health")
    if not isinstance(sample, dict):
        return None
    state = sample.get("status")
    if monitor.get("state") not in ("running", "degraded") or state in (
            "disabled", "stopped", "interrupted", "failed", "not_started"):
        return dict(status="inactive")
    at = number(sample.get("at_ms"))
    if state == "stale" or not at or not 0 <= now - at <= 180_000:
        return dict(status="stale")
    if state == "unavailable":
        code = sample.get("reason_code")
        return dict(status=state, at_ms=at, reason=code if code in JOURNAL_REASONS else "JOURNAL_UNAVAILABLE")
    incomplete = dict(status="unavailable", at_ms=at, reason="JOURNAL_INCOMPLETE")
    entries = sample.get("errors")
    if (state != "available" or sample.get("scope") != "host_current_boot" or sample.get("window_ms") != 86400000
            or type(sample.get("truncated")) is not bool or not isinstance(entries, list)
            or len(entries) > len(DISK_ERRORS) or (not entries and sample["truncated"])):
        return incomplete
    counts = {}
    for item in entries:
        if not isinstance(item, dict) or item.get("code") not in DISK_ERRORS or item["code"] in counts:
            return incomplete
        count = number(item.get("count"))
        if not count or count > 128:
            return incomplete
        counts[item["code"]] = count
    return dict(status=state, at_ms=at, counts=counts, truncated=sample["truncated"])


def resource_recovery(checks, diagnostic):
    """Only the current lifecycle check may prescribe a restart, never a cached monitor."""
    info = checks.get("resources", {}).get("recovery")
    if not isinstance(info, dict):
        return None
    reason = info.get("reason")
    if reason not in ("RESOURCE_REBUDGET_REQUIRED", "RESOURCE_TRANSITION_PENDING",
                      "RESOURCE_CAPACITY_INSUFFICIENT", "RESOURCE_PLAN_INVALID", "RESOURCE_INVENTORY_UNAVAILABLE"):
        return None
    if (reason == "RESOURCE_INVENTORY_UNAVAILABLE") != (diagnostic == "RESOURCE_UNAVAILABLE"):
        return None
    old, current = number(info.get("recorded_bytes")), number(info.get("current_bytes"))
    if not old or not current:
        return None
    controller = checks.get("controller", {}).get("runtime_state")
    if controller not in ("active", "inactive", "failed", "activating", "deactivating"):
        controller = "unknown"
    result = dict(reason=reason, recorded_bytes=old, current_bytes=current, controller=controller)
    active = info.get("active_services")
    if active is not None:
        if (not isinstance(active, list) or len(active) > len(RESOURCE_SERVICES)
                or any(name not in RESOURCE_SERVICES for name in active) or len(set(active)) != len(active)):
            return None
        result["active_services"] = active
    action = "review"
    if reason == "RESOURCE_REBUDGET_REQUIRED":
        if active is None or current >= old or current < 16_000_000_000:
            return None
        action = "stop_then_up" if active else "up"
    return dict(result, action=action) if action == info.get("action") else None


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


STARTUP = ("starting", "loading_block_index", "loading_wallet", "validating_snapshot",
           "reinitializing_chainstate", "verifying_blocks")
SNAPSHOT = ("downloading", "download_retry", "verifying_file", "waiting_for_core", "waiting_for_headers", "waiting_for_rpc",
            "core_reading", "core_flushing_cache", "core_flushing", "core_loading", "core_verifying",
            "core_activating", "file_verified", "file_published")
METHODS = ("getblockchaininfo", "getnetworkinfo", "getchainstates", "getblockhash", "getblockheader", "getindexinfo")


def bitcoin_probe(report):
    # Older kits sometimes sampled Bitcoin twice. Keep the timeout or longest observation.
    return max((p for p in report.get("probes", []) if p.get("service") == "bitcoin"
                and number(p.get("duration_ms")) is not None
                and p.get("outcome") in ("ok", "timeout", "failed", "not_ready")),
               key=lambda p: (p["outcome"] == "timeout", p["duration_ms"]), default=None)


def bitcoin_wait(checks, progress, components, probe, source):
    """Only a Bitcoin-only readiness wait may explain an otherwise degraded lifecycle."""
    runtime = checks.get("runtime", {})
    readiness = runtime.get("readiness", {})
    if (runtime.get("state") != "degraded" or readiness.get("btc-node") not in ("not_ready", "timeout")
            or not all(readiness.get(k) == "ready" for k in ("balance-history", "usdb-indexer"))
            or not probe or not progress or progress.get("overall_state") in ("FAILED", "BLOCKED")
            or any(c["state"] == "failed" for c in components.values())):
        return None
    if probe["outcome"] == "timeout":
        return "unknown"
    # For independent progress, require corroboration from the current lifecycle probe.
    btc = components["bitcoin"]
    if ((source == "inline" or runtime.get("bitcoin_wait") == "catching_up")
            and probe["outcome"] == "not_ready" and btc["state"] == "syncing"
            and btc["current"] is not None and btc["target"] is not None and btc["current"] < btc["target"]):
        return "syncing"
    if (source == "inline" or runtime.get("bitcoin_wait") == "initializing") and btc["state"] == "starting" and any(
            item["id"] == "bitcoin" and item.get("progress_phase") == "initializing"
            and item.get("startup_progress", {}).get("rpc_code") == -28 for item in progress["components"]):
        return "starting"


def activity(status, progress, history, source, lifecycle_ms, duration_ms, timeout_phase):
    """Rebuild display evidence from fixed fields. No paths, process IDs, raw logs or RPC arguments."""
    value = dict(source=source, lifecycle_ms=lifecycle_ms, duration_ms=duration_ms, processes={})
    if timeout_phase:
        value["timeout_phase"] = timeout_phase
    progress = progress or {}
    sample = progress.get("collection", {})
    if source == "monitor" and number(sample.get("duration_ms")) is not None:
        value["monitor_ms"] = sample["duration_ms"]
    for name in SERVICES:
        current = status.get("observations", {}).get("services", {}).get(name, {}).get("runtime", {})
        previous = progress.get("observations", {}).get("services", {}).get(name, {}).get("runtime", {})
        runtime = current if current.get("state") else previous
        if runtime.get("status") != "available" or runtime.get("state") not in (
                "running", "created", "restarting", "exited", "dead", "paused", "removing"):
            continue
        row = dict(state=runtime["state"])
        if runtime.get("health") in ("healthy", "starting", "unhealthy"):
            row["health"] = runtime["health"]
        if number(runtime.get("restart_count")) is not None:
            row["restarts"] = runtime["restart_count"]
        if runtime["state"] == "running" and runtime.get("started_at"):
            observed = (status if runtime is current else progress)["observations"]["observed_at"]
            elapsed = timestamp(observed) - timestamp(runtime["started_at"])
            if elapsed >= 0:
                row["uptime_secs"] = elapsed // 1000
        value["processes"][name] = row
    for item in progress.get("components", []):
        if (item.get("observation_unavailable") or item.get("last_observed_at")
                or item.get("display_state") in ("STALE", "UNAVAILABLE")):
            continue
        phase = item.get("progress_phase")
        if item["id"] == "bitcoin":
            bg = item.get("background_validation", {})
            if (history == "validating" and number(bg.get("height")) is not None
                    and number(bg.get("target")) and bg["height"] <= bg["target"]):
                value["background"] = dict(height=bg["height"], target=bg["target"])
            startup = item.get("startup_progress", {})
            if phase == "initializing" and startup.get("rpc_code") == -28 and startup.get("phase") in STARTUP:
                value["startup"] = startup["phase"]
                if number(item.get("stage_elapsed_secs")) is not None:
                    value["startup_secs"] = item["stage_elapsed_secs"]
                percent = number(startup.get("progress_percent"))
                if percent is not None and percent <= 100 and startup["phase"] == "verifying_blocks":
                    value["startup_percent"] = percent
        elif item["id"] == "snapshot" and phase in SNAPSHOT and item.get("state") not in ("FAILED", "BLOCKED", "READY"):
            value["snapshot"] = phase
            unit = {"core_reading": "utxos", "downloading": "bytes", "download_retry": "bytes"}.get(phase)
            if (unit and item.get("unit") == unit and number(item.get("current")) is not None
                    and number(item.get("total")) and item["current"] <= item["total"]):
                value["snapshot_progress"] = dict(current=item["current"], target=item["total"], unit=unit)
        elif item["id"] == "balance_history" and phase in ("importing", "verifying", "replaying", "waiting_for_blocks"):
            value["bootstrap"] = phase
            if phase == "importing" and item.get("unit") == "utxos" and number(item.get("current")) is not None:
                value["imported"] = item["current"]
    # Keep timings tied to the sample they describe, even if heights came from another source.
    for report, key in ((status, "lifecycle_probe"), (progress, "progress_probe")):
        if report is progress and source == "inline" and "lifecycle_probe" in value:
            continue
        probe = bitcoin_probe(report)
        if not probe:
            continue
        row = dict(duration_ms=probe["duration_ms"], outcome=probe["outcome"])
        if probe.get("rpc_slowest_method") in METHODS and number(probe.get("rpc_slowest_ms")) is not None:
            row.update(method=probe["rpc_slowest_method"], method_ms=probe["rpc_slowest_ms"])
        value[key] = row
    return value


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


def txindex_observation(value):
    """Only project coherent evidence about the local chain. Never promote node readiness."""
    if not isinstance(value, dict):
        return None
    unknown = {"state": "UNAVAILABLE"}
    state = value.get("state")
    enabled = value.get("enabled")
    if state == "DISABLED" and enabled is False:
        return {"state": state}
    if state == "BLOCKED_CONFIG" and enabled is None:
        return {"state": state}
    if enabled is not True:
        return unknown
    if state == "WAITING":
        return {"state": state}
    core, index, synced = (value.get(k) for k in ("core_height", "txindex_height", "txindex_synced"))
    if (state not in ("READY", "INDEXING") or type(synced) is not bool
            or not all(type(h) is int and 0 <= h <= 2147483647 for h in (core, index))
            or core == 0 or index > core or (state == "READY") != (synced and index == core)):
        return unknown
    return {"state": state, "core_height": core, "index_height": index}


def project(manifest, status, progress, *, node_id, now, mining=False, pending=False, readonly=(),
            stop_receipt=None, inventory=None, source=None, lifecycle_ms=None, duration_ms=None,
            progress_timeout=False):
    """Join lifecycle and progress only when identity, timestamps and runtime agree."""
    network = binding(manifest)
    release = manifest["release_id"]
    missing = status is None
    if missing:
        require(source == "monitor" and progress and progress.get("schema_version") == "usdb-console-monitor:v1"
                and not pending and not readonly, "PROBE_TIMEOUT")
        status = {}
        checks, overall = {}, "UNAVAILABLE"
    else:
        require(status.get("schema_version") == "usdb-node-status:v3", "UNSUPPORTED_VERSION")
        check_binding(status, network, release)
        require(status.get("network_bundle_id") == network["bundle"], "BINDING_MISMATCH")
        checks, overall = status["checks"], status["overall_state"]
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

    base = {} if missing else evidence(status)
    guard = incident(base)
    progress_state = None
    exhausted = status.get("collection", {}).get("outcome") == "timeout"
    timeout_phase = "lifecycle" if missing else "budget" if exhausted else "progress" if progress_timeout else None
    diagnostic = "COLLECTION_TIMEOUT" if timeout_phase else None
    if "started_at_ms" in status.get("collection", {}):
        times.append(number(status["collection"]["started_at_ms"]))
    if progress is not None:
        version = progress.get("schema_version")
        require(version in ("usdb-node-progress:v5", "usdb-console-monitor:v1"), "UNSUPPORTED_VERSION")
        check_binding(progress, network, release)
        if version == "usdb-node-progress:v5" and progress.get("collection", {}).get("outcome") == "timeout":
            diagnostic = "COLLECTION_TIMEOUT"
            timeout_phase = timeout_phase or "progress"
            times.append(number(progress["collection"].get("started_at_ms")))
        if version == "usdb-console-monitor:v1":
            if partial_timeout(progress):
                diagnostic = "COLLECTION_TIMEOUT"
                timeout_phase = timeout_phase or "monitor"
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
                if (bg.get("available") is True and type(bg.get("validated")) is bool
                        and item.get("progress_phase") != "pre_snapshot_ibd"):
                    history = "validated" if bg["validated"] else "validating"
    probe = bitcoin_probe(status)
    if not diagnostic and probe and probe["outcome"] == "timeout":
        # An independent, valid monitor height may coexist with a timed-out lifecycle RPC.
        diagnostic, timeout_phase = "COLLECTION_TIMEOUT", "bitcoin"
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
    else:
        if state == "degraded":
            state = bitcoin_wait(checks, progress, components, probe, source) or state
        if diagnostic and (state != "degraded" or missing):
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
    if source and (progress or progress_timeout):
        result.update(schema_version="usdbnode.snapshot.v3", activity=activity(
            status, progress, history, source, lifecycle_ms, duration_ms, timeout_phase))
    if diagnostic in ("RESOURCE_INVALID", "RESOURCE_UNAVAILABLE"):
        recovery = resource_recovery(checks, diagnostic)
        if recovery:
            result.update(schema_version="usdbnode.snapshot.v4", recovery=recovery)
    if source == "monitor" and progress and progress["schema_version"] == "usdb-console-monitor:v1":
        disk = disk_observation(progress, now)
        if disk:
            result.update(schema_version="usdbnode.snapshot.v5", disk=disk)
    index = txindex_observation(status.get("txindex"))
    if index:
        if index["state"] in ("READY", "INDEXING") and (
                diagnostic or pending or state in ("stopped", "not_running", "unconfigured", "blocked")):
            index = {"state": "UNAVAILABLE"}
        result.update(schema_version="usdbnode.snapshot.v6", txindex=index)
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
                "usdb-indexer", "usdb-control-plane"}
    if (not required.issubset({row["service"] for row in rows})
            or any(row["state"] not in ("STOPPED", "NOT_CREATED", "NOT_INSTALLED", "COMPLETED",
                                        "DISABLED") for row in rows)):
        return False
    times.extend((finished, observed))
    return True
