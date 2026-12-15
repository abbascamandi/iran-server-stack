#!/usr/bin/env python3
"""Import only the existing Aether MASQUE SNI values into ignored runtime files.

The importer deliberately copies one allow-listed setting only. It does not
print values and never copies WARP identities, certificates, tokens or other
runtime data.
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INSTANCES_DIR = ROOT / "aether" / "instances"
RUNTIME_ENV_DIR = ROOT / "runtime" / "env"
KEY = "AETHER_MASQUE_SNI"
LINE_RE = re.compile(r"^\s*(?:export\s+)?AETHER_MASQUE_SNI\s*=\s*(.*)\s*$")


class ImportErrorSafe(Exception):
    pass


def read_setting(path: Path) -> str:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise ImportErrorSafe(f"Cannot read source file {path}: {exc}") from exc
    matches = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = LINE_RE.match(line)
        if match:
            value = match.group(1).strip()
            if value:
                matches.append(value)
    if not matches:
        raise ImportErrorSafe(f"{KEY} was not found or is empty in {path}")
    if len(matches) > 1:
        raise ImportErrorSafe(f"More than one {KEY} entry was found in {path}")
    value = matches[0]
    if "\n" in value or "\r" in value:
        raise ImportErrorSafe(f"Invalid multiline value in {path}")
    return value


def update_env_file(destination: Path, value: str) -> None:
    existing: list[str] = []
    if destination.exists():
        existing = destination.read_text(encoding="utf-8").splitlines()
    existing = [line for line in existing if not LINE_RE.match(line)]
    existing.append(f"{KEY}={value}")
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    destination.write_text("\n".join(existing) + "\n", encoding="utf-8")
    os.chmod(destination, 0o600)


def main() -> int:
    parser = argparse.ArgumentParser(description="Copy only AETHER_MASQUE_SNI from the old project profiles")
    parser.add_argument("--source", type=Path, default=Path("/opt/aether-xray/profiles"),
                        help="Old project's profiles directory")
    args = parser.parse_args()
    try:
        manifests = sorted(INSTANCES_DIR.glob("*.json"))
        if not manifests:
            raise ImportErrorSafe("No Aether instance manifests found")
        values: list[tuple[str, str]] = []
        for manifest in manifests:
            instance_id = manifest.stem
            source = args.source / f"aether-{instance_id}.env"
            values.append((instance_id, read_setting(source)))
        for instance_id, value in values:
            update_env_file(RUNTIME_ENV_DIR / f"{instance_id}.env", value)
        try:
            os.chmod(RUNTIME_ENV_DIR, 0o700)
        except OSError:
            pass
        print(f"Imported {KEY} for {len(values)} Aether instance(s). Values were not displayed.")
        print(f"Protected runtime files are stored in {RUNTIME_ENV_DIR}")
        return 0
    except ImportErrorSafe as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
