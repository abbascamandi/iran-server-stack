#!/usr/bin/env python3
"""Check stable GitHub releases and stage digest-pinned image candidates.

This script is deliberately non-deploying: it never restarts containers and never
rewrites versions.lock.json. A candidate must be reviewed and tested separately.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
POLICY_FILE = ROOT / "versions.policy.json"
LOCK_FILE = ROOT / "versions.lock.json"
CANDIDATE_FILE = ROOT / "versions.lock.candidate.json"
USER_AGENT = "iran-server-stack-release-check/0.1"


class ReleaseError(Exception):
    pass


def read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def latest_stable_tag(repo: str) -> tuple[str, str]:
    url = f"https://api.github.com/repos/{repo}/releases/latest"
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json", "User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=20) as response:
            payload = json.load(response)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise ReleaseError(f"Could not query latest stable release for {repo}: {exc}") from exc
    tag = payload.get("tag_name")
    url = payload.get("html_url", f"https://github.com/{repo}/releases")
    if not isinstance(tag, str) or not tag or payload.get("prerelease") is True or payload.get("draft") is True:
        raise ReleaseError(f"GitHub returned no valid stable release tag for {repo}")
    return tag, url


def resolve_digest(image_repository: str, tag: str) -> str:
    ref = f"{image_repository}:{tag}"
    try:
        result = subprocess.run(
            ["docker", "buildx", "imagetools", "inspect", ref],
            check=True, capture_output=True, text=True, timeout=90
        )
    except FileNotFoundError as exc:
        raise ReleaseError("Docker CLI is required to resolve the image digest") from exc
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or str(exc)).strip()
        raise ReleaseError(f"Could not inspect {ref}: {detail}") from exc
    except subprocess.TimeoutExpired as exc:
        raise ReleaseError(f"Timed out inspecting {ref}") from exc
    match = re.search(r"(?m)^Digest:\s*(sha256:[0-9a-f]{64})\s*$", result.stdout)
    if not match:
        raise ReleaseError(f"No manifest digest found in buildx output for {ref}")
    return match.group(1)


def collect(mode: str, dry_only_locked: bool = False) -> dict[str, Any]:
    policy = read_json(POLICY_FILE)
    current = read_json(LOCK_FILE)
    candidate = json.loads(json.dumps(current))
    output: list[tuple[str, str, str, str, str]] = []
    for component, settings in policy.items():
        selected_mode = settings.get("mode")
        if selected_mode == "locked":
            existing = current["components"][component]
            output.append((component, selected_mode, existing["version"], existing["digest"], "kept existing lock"))
            continue
        if selected_mode == "latest-stable":
            tag, release_url = latest_stable_tag(settings["github_repo"])
        elif selected_mode == "pinned":
            tag = settings.get("tag")
            release_url = f"https://github.com/{settings['github_repo']}/releases/tag/{tag}"
            if not isinstance(tag, str) or not tag:
                raise ReleaseError(f"Policy for {component} is pinned but has no tag")
        else:
            raise ReleaseError(f"Unknown version policy for {component}: {selected_mode!r}")
        digest = resolve_digest(settings["image_repository"], tag)
        image = f"{settings['image_repository']}@{digest}"
        old = current["components"].get(component, {})
        status = "unchanged" if old.get("image") == image else "candidate update"
        candidate["components"][component] = {
            "repository": settings["image_repository"],
            "version": tag,
            "digest": digest,
            "image": image,
            "release_url": release_url
        }
        output.append((component, selected_mode, tag, digest, status))

    print(f"Release check: {datetime.now(timezone.utc).isoformat(timespec='seconds')}")
    for component, selected_mode, tag, digest, status in output:
        print(f"{component:8} mode={selected_mode:13} version={tag:10} {digest}  {status}")
    return candidate


def main() -> int:
    parser = argparse.ArgumentParser(description="Check upstream stable releases and stage digest-pinned image locks")
    parser.add_argument("command", choices=("check", "stage"))
    args = parser.parse_args()
    try:
        candidate = collect(args.command)
        if args.command == "stage":
            CANDIDATE_FILE.write_text(json.dumps(candidate, indent=2) + "\n", encoding="utf-8")
            print(f"Wrote {CANDIDATE_FILE.relative_to(ROOT)}. It has NOT been applied or deployed.")
        else:
            print("Read-only check complete; no files or containers were changed.")
        return 0
    except (ReleaseError, KeyError, json.JSONDecodeError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
