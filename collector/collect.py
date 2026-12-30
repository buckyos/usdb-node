#!/usr/bin/env python3
"""Collect read-only node-kit evidence outside the HTTP service (Linux, stdlib)."""

import argparse
import contextlib
import errno
import fcntl
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import secrets
import selectors
import signal
import stat
import subprocess
import sys
import tempfile
import time

from projection import MAX_AGE_MS, ObservationError, binding, partial_timeout, project, require, resource_block

MAX_FILE = 256 * 1024
MAX_CLI = 2 * 1024 * 1024
SCRIPT = Path("docker/scripts/tools/usdb_node.py")
DATA_DIRS = {
    b"BTC_NODE_DATA_HOST_DIR": "bitcoin",
    b"BH_DATA_HOST_DIR": "balance_history",
    b"USDB_INDEXER_DATA_HOST_DIR": "usdb_indexer",
    b"USDB_CHAIN_DATA_HOST_DIR": "usdb_chain",
}


def now_ms():
    return time.time_ns() // 1_000_000


def parse(data):
    def unique(pairs):
        obj = dict(pairs)
        require(len(obj) == len(pairs))
        return obj

    def invalid(_):
        raise ObservationError("INVALID_OBSERVATION")

    obj = json.loads(data.decode("utf-8"), object_pairs_hook=unique, parse_constant=invalid)
    require(isinstance(obj, dict))
    return obj


def read_file(path, *, private=False):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ObservationError("UNSAFE_SOURCE") from None
        raise
    with os.fdopen(fd, "rb") as stream:
        meta = os.fstat(fd)
        require(stat.S_ISREG(meta.st_mode) and meta.st_size <= MAX_FILE, "UNSAFE_SOURCE")
        if private:
            require(meta.st_uid == os.geteuid() and not meta.st_mode & 0o077, "UNSAFE_SOURCE")
        data = stream.read(MAX_FILE + 1)
        require(len(data) <= MAX_FILE, "UNSAFE_SOURCE")
        return data


def atomic_json(path, value, mode):
    data = json.dumps(value, allow_nan=False, separators=(",", ":")).encode() + b"\n"
    require(len(data) <= MAX_FILE)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".pending-")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fchmod(fd, mode)
            os.fsync(fd)
        os.replace(name, path)
        directory = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(name).unlink(missing_ok=True)


def node_identity(path, network, env):
    """An installation stays bound to its first network and operator configuration."""
    expected = dict(network=network, config_id=hashlib.sha256(os.fsencode(env)).hexdigest())
    try:
        identity = parse(read_file(path, private=True))
    except FileNotFoundError:
        return dict(expected, node_id="node_" + secrets.token_hex(16)), True
    require(all(identity.get(k) == v for k, v in expected.items()), "BINDING_MISMATCH")
    require(re.fullmatch("node_[0-9a-f]{32}", identity["node_id"]), "BINDING_MISMATCH")
    return identity, False


def read_manifest(kit):
    path = kit / "release/usdb-release-manifest.json"
    data = read_file(path)
    digest = hashlib.sha256(data).hexdigest()
    require(read_file(path.with_suffix(".json.sha256")) == f"{digest}  {path.name}\n".encode(),
            "BINDING_MISMATCH")
    return parse(data)


def query(script, env, flag, timeout, *, inline=False):
    started = time.monotonic()
    try:
        require(timeout > 0, "PROBE_TIMEOUT")
        return _run_query(script, env, flag, started + timeout, inline)
    except ObservationError as exc:
        if str(exc) == "PROBE_TIMEOUT":
            logging.warning("PROBE_TIMEOUT phase=%s elapsed_ms=%d budget_ms=%d",
                            "lifecycle" if flag == "--json" else "progress",
                            round((time.monotonic() - started) * 1000), max(0, round(timeout * 1000)))
        raise


def _run_query(script, env, flag, deadline, inline):
    """Only two fixed status commands are allowed. Bound time, bytes and descendants."""
    require(flag in ("--json", "--progress-json"))
    argv = [sys.executable, "-B", str(script), "--node-env", str(env), "status", flag]
    # Older releases ignore the hints. Keep a hard parent deadline for those
    # releases and for non-cooperative helpers. Reserve time for CLI startup.
    child = dict(os.environ, USDB_STATUS_INLINE_PROGRESS="1" if inline else "0",
                 USDB_STATUS_BUDGET_MS=str(max(1, min(25000, int((deadline - time.monotonic()) * 1000) - 300))))
    with subprocess.Popen(argv, env=child, start_new_session=True, stdin=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, stdout=subprocess.PIPE) as proc:
        data = bytearray()
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout, selectors.EVENT_READ)
                while True:
                    remaining = deadline - time.monotonic()
                    require(remaining > 0 and selector.select(remaining), "PROBE_TIMEOUT")
                    chunk = os.read(proc.stdout.fileno(), 65536)
                    if not chunk:
                        break
                    data.extend(chunk)
                    require(len(data) <= MAX_CLI)
            code = proc.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            raise ObservationError("PROBE_TIMEOUT") from None
        finally:
            # A kit helper can time out internally and leave descendants even
            # after the CLI returns valid JSON. Each query has its own session.
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
    # Both status commands return 1 during normal synchronization.
    require(code in (0, 1) and data, "PROBE_FAILED")
    report = parse(data)
    require((code == 0) == (report.get("overall_state") == "READY"))
    return report


def read_monitor(env, mode):
    if mode == "cli":
        return None
    directory = env.parent / "console"
    require(not directory.is_symlink(), "UNSAFE_SOURCE")
    try:
        value = parse(read_file(directory / "node-progress.json", private=True))
    except FileNotFoundError:
        return None
    require(value.get("schema_version") == "usdb-console-monitor:v1", "UNSUPPORTED_VERSION")
    if value.get("observation_available") is True or partial_timeout(value):
        age = now_ms() - value["observed_at_ms"]
        if age <= MAX_AGE_MS or mode == "monitor":
            return value
    return None


def get_progress(opts, script, env, status, deadline):
    # The daemon can complete another sample while lifecycle checks run.
    progress = read_monitor(env, opts.progress)
    if progress is not None:
        return progress, "monitor"
    require(opts.progress != "monitor", "OBSERVATION_UNAVAILABLE")
    if "progress" in status:
        require(isinstance(status["progress"], dict))
        return status["progress"], "inline"
    return query(script, env, "--progress-json", deadline - time.monotonic()), "cli"


def generation(env):
    """Catch replacement of configuration and pending upgrades during collection."""
    result = []
    for path in (env, env.parent / ".usdb-upgrade-pending.json"):
        try:
            meta = path.lstat()
            require(stat.S_ISREG(meta.st_mode), "UNSAFE_SOURCE")
            result.append((meta.st_dev, meta.st_ino, meta.st_ctime_ns))
        except FileNotFoundError:
            result.append(None)
    return result


def readonly_mounts(lines):
    """Check the filesystem, not per-mount 'ro' imposed by ProtectSystem=strict."""
    result = set()
    for line in lines:
        mount, sep, fs = line.partition(b" - ")
        fields = fs.split()
        if sep and len(fields) >= 3 and {b"ro", b"emergency_ro"}.intersection(fields[2].split(b",")):
            result.add(mount.split()[0])
    return result


def readonly_services(env):
    """Match the real dataset directories to Linux mount IDs without a write probe."""
    with open("/proc/self/mountinfo", "rb") as mounts:
        readonly = readonly_mounts(mounts)
    affected = set()
    for line in read_file(env, private=True).splitlines():
        key, _, path = line.strip().partition(b"=")
        if key not in DATA_DIRS or not path.startswith(b"/"):
            continue
        # O_PATH resolves nested mounts, bind mounts and symlinks. No directory contents are read.
        fd = os.open(path, os.O_PATH | os.O_DIRECTORY)
        try:
            with open(f"/proc/self/fdinfo/{fd}", "rb") as info:
                if any(row.startswith(b"mnt_id:") and row.split()[1] in readonly for row in info):
                    affected.add(DATA_DIRS[key])
        finally:
            os.close(fd)
    return affected


def collect(opts):
    started = time.monotonic()
    deadline = started + opts.timeout
    script = opts.cli.resolve(strict=True)
    kit = script.parents[len(SCRIPT.parts) - 1]
    require(script == kit / SCRIPT, "UNSAFE_SOURCE")
    manifest = read_manifest(kit)
    network = binding(manifest)
    env = opts.node_env or Path.home() / ".config/usdb" / network["bundle"] / "node.env"
    env = env.parent.resolve() / env.name
    path = opts.output_dir / ".identity"
    identity, first = node_identity(path, network, env)
    before = generation(env)
    pending = before[1] is not None
    inline = False
    if before[0] and not pending and opts.progress != "monitor":
        cached = read_monitor(env, opts.progress)
        # A sample about to age out during this call shouldn't cost another CLI probe.
        inline = cached is None or now_ms() + opts.timeout * 1000 - cached["observed_at_ms"] >= MAX_AGE_MS
    try:
        status = query(script, env, "--json", deadline - time.monotonic(), inline=inline)
    except ObservationError as error:
        # Only an already bound installation can show monitor-only evidence.
        # No new binding, lifecycle verdict, disk check or mining inference.
        if str(error) != "PROBE_TIMEOUT" or pending or first or before[0] is None:
            raise
        progress = read_monitor(env, opts.progress)
        if progress is None:
            raise
        # A replaced node.env can describe a different runtime at the same path.
        # Without lifecycle evidence we cannot compare container generations.
        require(progress["observed_at_ms"] >= before[0][2] // 1_000_000, "GENERATION_CHANGED")
        require(generation(env) == before and opts.cli.resolve(strict=True) == script, "GENERATION_CHANGED")
        elapsed = round((time.monotonic() - started) * 1000)
        return project(manifest, None, progress, node_id=identity["node_id"], now=now_ms(), mining=opts.mining,
                       source="monitor", lifecycle_ms=elapsed, duration_ms=elapsed)
    lifecycle_ms = round((time.monotonic() - started) * 1000)
    overall = status["overall_state"]
    progress = None
    supplemental = not pending and resource_block(status)
    source = None
    timed_out = False
    if supplemental or (not pending and overall in ("STARTING", "READY", "AWAITING_PEERS", "DEGRADED")):
        try:
            progress, source = get_progress(opts, script, env, status, deadline)
        except ObservationError as error:
            if str(error) == "PROBE_TIMEOUT":
                timed_out = True
                source = "cli"
            elif not supplemental or str(error) not in ("PROBE_FAILED", "OBSERVATION_UNAVAILABLE"):
                raise
    # Only inspect paths after the installed kit has validated its node.env.
    readonly = set()
    if status.get("checks", {}).get("data", {}).get("state") == "ok":
        readonly = readonly_services(env)
    require(generation(env) == before and opts.cli.resolve(strict=True) == script, "GENERATION_CHANGED")
    require((before[0] is None) == (overall == "UNCONFIGURED") or overall == "BLOCKED",
            "GENERATION_CHANGED")
    context = dict(node_id=identity["node_id"], now=now_ms(), mining=opts.mining, pending=pending, readonly=readonly,
                   progress_timeout=timed_out, source=source, lifecycle_ms=lifecycle_ms,
                   duration_ms=round((time.monotonic() - started) * 1000))
    try:
        value = project(manifest, status, progress, **context)
    except ObservationError as error:
        if not supplemental or progress is None or str(error) not in ("OBSERVATION_STALE", "OBSERVATION_UNAVAILABLE"):
            raise
        # Revalidate the lifecycle on its own. Never carry stale heights over,
        # or discard an identity, generation or clock mismatch.
        value = project(manifest, status, None, **context)
    if first:
        atomic_json(path, identity, 0o600)
    return value


def sample(opts):
    """Invalidate an older green snapshot on any failed observation."""
    try:
        value = collect(opts)
    except (ObservationError, OSError, ValueError, KeyError, IndexError, TypeError, AttributeError,
            OverflowError, RecursionError, subprocess.SubprocessError) as exc:
        code = str(exc) if isinstance(exc, ObservationError) else "INVALID_OBSERVATION"
        if isinstance(exc, FileNotFoundError):
            code = "KIT_UNAVAILABLE"
        logging.warning("Collection failed: %s (%s)", code, type(exc).__name__)
        value = dict(error=code, attempted_at_ms=now_ms())
    atomic_json(opts.output_dir / "current.json", value, 0o640)
    return value.get("state")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cli", type=Path, default=Path.home() / ".local/bin/usdb-node",
                        help="installed symlink or immutable kit docker/scripts/tools/usdb_node.py")
    parser.add_argument("--node-env", type=Path, help="explicit operator-owned node.env")
    parser.add_argument("--output-dir", type=Path, default=Path("observations"))
    parser.add_argument("--progress", choices=("auto", "monitor", "cli"), default="auto",
                        help="progress source only; lifecycle always uses status --json")
    parser.add_argument("--timeout", type=int, default=30, help="shared seconds for lifecycle and progress queries (1-50)")
    parser.add_argument("--interval", type=int, default=30, help="seconds between samples (10-90)")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--mining", action="store_true", help="export optional work state")
    opts = parser.parse_args()
    if not 1 <= opts.timeout <= 50 or not 10 <= opts.interval <= 90:
        parser.error("timeout or interval is outside its allowed range")
    opts.output_dir.mkdir(mode=0o750, parents=True, exist_ok=True)
    meta = opts.output_dir.lstat()
    require(stat.S_ISDIR(meta.st_mode) and meta.st_uid == os.geteuid()
            and not meta.st_mode & 0o027, "UNSAFE_OUTPUT")
    # Lock the directory inode so a second writer cannot replace the lock file.
    directory = os.open(opts.output_dir, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        failures = 0
        previous = None
        while True:
            state = sample(opts)
            if state != previous:
                logging.info("Observation state: %s", state or "unavailable")
                previous = state
            if opts.once:
                return 0 if state else 1
            failures = 0 if state else min(failures + 1, 3)
            time.sleep(min(90, opts.interval * 2**failures))
    finally:
        os.close(directory)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        sys.exit(main())
    except (OSError, ObservationError) as error:
        logging.error("Cannot publish observation: %s", type(error).__name__)
        sys.exit(1)
