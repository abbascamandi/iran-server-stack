#!/usr/bin/env python3
"""Render generic Xray SOCKS outbounds for all declared Aether instances.

This only writes a reusable fragment. It never edits the 3x-ui database or
restarts Xray; the operator merges the generated outbounds in the panel.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
INSTANCES_DIR = ROOT / "aether" / "instances"
OUTPUT = ROOT / ".generated" / "xray-outbounds.json"


class XrayFragmentError(Exception):
    pass


def load_instances() -> list[dict[str, Any]]:
    instances: list[dict[str, Any]] = []
    for path in sorted(INSTANCES_DIR.glob("*.json")):
        try:
            item = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise XrayFragmentError(f"Cannot read {path.relative_to(ROOT)}: {exc}") from exc
        instance_id = item.get("id")
        host_port = item.get("host_port")
        if not isinstance(instance_id, str) or not instance_id:
            raise XrayFragmentError(f"Invalid or missing id in {path.name}")
        if path.stem != instance_id:
            raise XrayFragmentError(f"Filename must match id in {path.name}")
        if not isinstance(host_port, int) or isinstance(host_port, bool) or not 1 <= host_port <= 65535:
            raise XrayFragmentError(f"Invalid host_port in {path.name}")
        instances.append({"id": instance_id, "host_port": host_port})
    if not instances:
        raise XrayFragmentError("No Aether instance manifests were found")
    ids = [item["id"] for item in instances]
    ports = [item["host_port"] for item in instances]
    if len(ids) != len(set(ids)) or len(ports) != len(set(ports)):
        raise XrayFragmentError("Aether instance IDs and host ports must be unique")
    return instances


def build_fragment() -> dict[str, Any]:
    outbounds = []
    for item in load_instances():
        outbounds.append({
            "tag": f"aether-{item['id']}",
            "protocol": "socks",
            "settings": {
                "servers": [{
                    "address": "127.0.0.1",
                    "port": item["host_port"]
                }]
            }
        })
    return {"outbounds": outbounds}


def render(output: Path = OUTPUT) -> Path:
    fragment = build_fragment()
    output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)

    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{output.name}.",
        suffix=".tmp",
        dir=output.parent,
    )

    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(fragment, handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())

        os.chmod(temporary_name, 0o600)
        os.replace(temporary_name, output)

    finally:
        if os.path.exists(temporary_name):
            os.unlink(temporary_name)

    return output


def main() -> int:
    parser = argparse.ArgumentParser(description="Render Xray SOCKS outbounds for all Aether instances")
    parser.add_argument("--output", type=Path, default=OUTPUT, help="Output JSON fragment path")
    args = parser.parse_args()
    try:
        result = render(args.output.resolve())
        fragment = json.loads(result.read_text(encoding="utf-8"))
        print(f"Rendered {result}")
        print(f"Generated Aether outbounds: {len(fragment['outbounds'])}")
        print("No 3x-ui database, Xray process, or container was changed.")
        return 0
    except (XrayFragmentError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
