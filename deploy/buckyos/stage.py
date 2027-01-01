"""Assemble an offline standard Worker source tree for buckyos pikg build."""

import argparse
from base64 import b64encode
import importlib.metadata
import json
import re
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "remote"))
import wire as w  # noqa: E402
from lan import Source  # noqa: E402


def write(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n")


def stage(args):
    w.endpoint(args.host, args.port)
    extra = {}
    if args.http_source:
        # Copy only reviewed identity fields. No credentials belong in a PIKG.
        policy = w.parse(args.http_source.read_bytes())
        Source(policy)
        extra["http_source"] = policy
    if not re.fullmatch("[a-z0-9][a-z0-9-]{0,44}", args.owner) or not re.fullmatch(
        r"(?:[a-z0-9-]+\.)+[a-z0-9-]+", args.zone
    ):
        raise ValueError("Expected a BNS short owner and a canonical Zone hostname")
    dist = importlib.metadata.distribution("fastjsonschema")
    if dist.version != "2.21.2":
        raise ValueError("Install fastjsonschema==2.21.2 in the build environment")
    output = args.output.resolve()
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    meta = output / "dapp_meta"
    meta.mkdir()
    shutil.copyfile(HERE / "pikg.json", meta / "pikg.json")
    app = json.loads((HERE / "app.json").read_bytes())
    # Desktop renders this before there is an authenticated Worker session.
    icon = (ROOT / "assets/app-icons/svg/usdb-node.svg").read_bytes()
    app["presentation"]["links"]["app_icon_url"] = (
        "data:image/svg+xml;base64," + b64encode(icon).decode("ascii")
    )
    app["owner"] = app["author"] = "did:bns:" + args.owner
    app["did"] = "did:bns:usdbnode." + args.owner
    write(meta / "app.json", app)
    script = output / "dist"
    script.mkdir()
    write(
        script / "policy.json",
        dict(
            zone=args.zone,
            owner=args.owner,
            app_did=app["did"],
            host=args.host,
            port=args.port,
            **extra,
        ),
    )
    for name in ("main.py", "client.py", "wire.py", "lan.py"):
        shutil.copyfile(ROOT / "remote" / name, script / name)
    shutil.copyfile(
        ROOT / "contracts/snapshot.schema.json", script / "snapshot.schema.json"
    )
    shutil.copytree(
        dist.locate_file("fastjsonschema"),
        script / "fastjsonschema",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    license_file = next(f for f in dist.files if f.name == "LICENSE")
    shutil.copyfile(license_file.locate(), script / "fastjsonschema" / "LICENSE")
    shutil.copytree(ROOT / "web/dist-buckyos", script / "web")
    write(
        output / "delivery.json",
        dict(
            zone=args.zone,
            owner=args.owner,
            appDid=app["did"],
            appType="dapp",
            subpackages=["script"],
            grant=[],
            requireSigned=False,
            requireAppDid=True,
        ),
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    for field in ("zone", "owner", "host"):
        cli.add_argument("--" + field, required=True)
    cli.add_argument("--port", type=int, default=28441)
    cli.add_argument(
        "--http-source",
        type=Path,
        help="Approved M1 origin and pinned node/network JSON",
    )
    cli.add_argument("output", type=Path)
    stage(cli.parse_args())
