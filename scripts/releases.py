#!/usr/bin/env python3
"""Check stable releases, stage image candidates, and explicitly promote tested locks.

`check` is read-only, `stage` writes only a candidate, and `promote aether` changes
only the lockfile after verifying every declared Aether instance is running that digest.
No command deploys or restarts containers.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import os
import socket
import tempfile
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


def collect() -> dict[str, Any]:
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



DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")


def verify_aether_instances_deployed(candidate_image: str) -> None:
    """Require every declared Aether instance to run the candidate from this checkout."""
    instance_files = sorted((ROOT / "aether" / "instances").glob("*.json"))
    if not instance_files:
        raise ReleaseError("No Aether instance manifests found; refusing to promote")
    for manifest_path in instance_files:
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ReleaseError(f"Could not read Aether manifest {manifest_path.name}: {exc}") from exc
        instance_id = manifest.get("id")
        if not isinstance(instance_id, str) or manifest_path.stem != instance_id:
            raise ReleaseError(f"Invalid Aether manifest: {manifest_path.name}")
        service = f"aether-{instance_id}"
        try:
            result = subprocess.run(
                ["docker", "inspect", service], capture_output=True, text=True, check=False, timeout=20
            )
        except FileNotFoundError as exc:
            raise ReleaseError("Docker CLI is required to verify deployed Aether instances") from exc
        except subprocess.TimeoutExpired as exc:
            raise ReleaseError(f"Timed out inspecting {service}") from exc
        if result.returncode != 0:
            raise ReleaseError(f"{service} is missing; every Aether instance must be updated before promote")
        try:
            container = json.loads(result.stdout)[0]
        except (json.JSONDecodeError, IndexError, TypeError) as exc:
            raise ReleaseError(f"Invalid Docker inspect result for {service}") from exc
        labels = (container.get("Config") or {}).get("Labels") or {}
        if labels.get("com.docker.compose.project") != "iran-server-stack" or labels.get("com.docker.compose.service") != service:
            raise ReleaseError(f"{service} is not owned by this iran-server-stack Compose project")
        if (container.get("Config") or {}).get("Image") != candidate_image:
            raise ReleaseError(f"{service} is not running the candidate image")
        if not (container.get("State") or {}).get("Running"):
            raise ReleaseError(f"{service} is not running")
        expected_mount = os.path.realpath(ROOT / "runtime" / "aether" / instance_id)
        actual_mounts = {
            (os.path.realpath(mount.get("Source", "")), mount.get("Destination"))
            for mount in (container.get("Mounts") or [])
            if mount.get("Source")
        }
        if (expected_mount, "/data") not in actual_mounts:
            raise ReleaseError(f"{service} runtime mount does not match this checkout")
        unexpected_binds = {
            (os.path.realpath(mount.get("Source", "")), mount.get("Destination"))
            for mount in (container.get("Mounts") or [])
            if mount.get("Type") == "bind"
        } - {(expected_mount, "/data")}
        if unexpected_binds:
            raise ReleaseError(f"{service} has unexpected host bind mounts")
        port = manifest.get("host_port")
        container_port = manifest.get("container_port")
        if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
            raise ReleaseError(f"Invalid host_port in {manifest_path.name}")
        if not isinstance(container_port, int) or isinstance(container_port, bool) or not 1 <= container_port <= 65535:
            raise ReleaseError(f"Invalid container_port in {manifest_path.name}")
        published_ports = (container.get("NetworkSettings") or {}).get("Ports") or {}
        bindings = published_ports.get(f"{container_port}/tcp") or []
        actual_bindings = {(binding.get("HostIp"), binding.get("HostPort")) for binding in bindings}
        if actual_bindings != {("127.0.0.1", str(port))}:
            raise ReleaseError(f"{service} does not publish TCP {container_port} only on 127.0.0.1:{port}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=2.0):
                pass
        except OSError as exc:
            raise ReleaseError(f"{service} TCP listener 127.0.0.1:{port} is not reachable") from exc


def verify_xui_deployed(candidate_image: str, *, existing_aether_xray: bool = False) -> None:
    """Require the host-network panel to run and pass read-only health."""
    if existing_aether_xray:
        scripts_dir = str(Path(__file__).resolve().parent)
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        try:
            import operations
            operations.configure_existing_aether_xray_profile()
            operations.verify_existing_aether_xray_compose_definition()
            container = operations.inspect_container("x-ui")
            if (container.get("Config") or {}).get("Image") != candidate_image:
                raise ReleaseError("x-ui-panel is not running the candidate image")
            if not (container.get("State") or {}).get("Running"):
                raise ReleaseError("x-ui-panel is not running")
            if not operations.health_one("x-ui"):
                raise ReleaseError("x-ui-panel did not pass its read-only health check")
        except ReleaseError:
            raise
        except Exception as exc:
            raise ReleaseError(f"Could not verify the existing aether-xray panel deployment: {exc}") from exc
        return

    try:
        result = subprocess.run(
            ["docker", "inspect", "x-ui-panel"],
            capture_output=True, text=True, check=False, timeout=20
        )
    except FileNotFoundError as exc:
        raise ReleaseError("Docker CLI is required to verify the deployed 3x-ui panel") from exc
    except subprocess.TimeoutExpired as exc:
        raise ReleaseError("Timed out inspecting x-ui-panel") from exc
    if result.returncode != 0:
        raise ReleaseError("x-ui-panel is missing; deploy the candidate before promoting its lock")
    try:
        container = json.loads(result.stdout)[0]
    except (json.JSONDecodeError, IndexError, TypeError) as exc:
        raise ReleaseError("Invalid Docker inspect result for x-ui-panel") from exc
    labels = (container.get("Config") or {}).get("Labels") or {}
    if labels.get("com.docker.compose.project") != "iran-server-stack" or labels.get("com.docker.compose.service") != "x-ui":
        raise ReleaseError("x-ui-panel is not owned by this iran-server-stack Compose project")
    if (container.get("Config") or {}).get("Image") != candidate_image:
        raise ReleaseError("x-ui-panel is not running the candidate image")
    if not (container.get("State") or {}).get("Running"):
        raise ReleaseError("x-ui-panel is not running")
    if (container.get("HostConfig") or {}).get("NetworkMode") != "host":
        raise ReleaseError("x-ui-panel is not using the expected host network")
    expected_mounts = {
        (os.path.realpath(ROOT / "runtime" / "3xui"), "/etc/x-ui"),
        (os.path.realpath(ROOT / "runtime" / "acme"), "/root/.acme.sh"),
        (os.path.realpath(ROOT / "runtime" / "certs"), "/root/cert"),
    }
    actual_mounts = {
        (os.path.realpath(mount.get("Source", "")), mount.get("Destination"))
        for mount in (container.get("Mounts") or []) if mount.get("Source")
    }
    if not expected_mounts.issubset(actual_mounts):
        raise ReleaseError("x-ui-panel runtime mounts do not match this checkout")
    unexpected_binds = {
        (os.path.realpath(mount.get("Source", "")), mount.get("Destination"))
        for mount in (container.get("Mounts") or []) if mount.get("Type") == "bind"
    } - expected_mounts
    if unexpected_binds:
        raise ReleaseError("x-ui-panel has unexpected host bind mounts")
    try:
        health = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "operations.py"), "health", "x-ui"],
            cwd=ROOT, capture_output=True, text=True, check=False, timeout=90
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ReleaseError(f"Could not run the read-only 3x-ui health check: {exc}") from exc
    if health.returncode != 0:
        detail = (health.stdout or health.stderr or "health check failed").strip()
        raise ReleaseError(f"x-ui-panel did not pass its read-only health check: {detail[-500:]}")

def promote_candidate(component: str, *, existing_aether_xray: bool = False) -> None:
    """Promote one reviewed candidate into the active lockfile; never deploy."""
    if component not in {"aether", "x-ui"}:
        raise ReleaseError(f"Unsupported component for promotion: {component}")
    if existing_aether_xray and component != "x-ui":
        raise ReleaseError("--existing-aether-xray is valid only when promoting x-ui")
    candidate = read_json(CANDIDATE_FILE)
    current = read_json(LOCK_FILE)
    candidate_item = (candidate.get("components") or {}).get(component)
    current_item = (current.get("components") or {}).get(component)
    if not isinstance(candidate_item, dict) or not isinstance(current_item, dict):
        raise ReleaseError(f"Candidate or active lock is missing {component}")
    repository = current_item.get("repository")
    digest = candidate_item.get("digest")
    if candidate_item.get("repository") != repository or not isinstance(digest, str) or not DIGEST_RE.fullmatch(digest):
        raise ReleaseError("Candidate repository or digest does not match the active lock")
    expected_image = f"{repository}@{digest}"
    if candidate_item.get("image") != expected_image:
        raise ReleaseError("Candidate image does not match its repository and digest")
    version = candidate_item.get("version")
    release_url = candidate_item.get("release_url")
    policy = read_json(POLICY_FILE)
    upstream_repo = (policy.get(component) or {}).get("github_repo")
    expected_release_prefix = f"https://github.com/{upstream_repo}/releases/"
    if (
        not isinstance(version, str)
        or not version
        or not isinstance(upstream_repo, str)
        or not isinstance(release_url, str)
        or not release_url.startswith(expected_release_prefix)
    ):
        raise ReleaseError("Candidate version or release URL is invalid for the configured upstream")
    if current_item.get("image") == expected_image:
        print(f"{component} is already at {version}; lockfile unchanged")
        return

    if component == "aether":
        verify_aether_instances_deployed(expected_image)
    elif existing_aether_xray:
        verify_xui_deployed(expected_image, existing_aether_xray=True)
    else:
        verify_xui_deployed(expected_image)
    phrase = f"PROMOTE {component}"
    try:
        entered = input(f"This changes versions.lock.json only; it does not deploy. Type exactly '{phrase}': ").strip()
    except EOFError as exc:
        raise ReleaseError("Interactive confirmation required") from exc
    if entered != phrase:
        raise ReleaseError("Confirmation did not match; lockfile unchanged")

    current["components"][component] = {
        "repository": repository,
        "version": version,
        "digest": digest,
        "image": expected_image,
        "release_url": release_url,
    }
    LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(prefix="versions.lock.", suffix=".tmp", dir=LOCK_FILE.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(current, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary_name, 0o644)
        os.replace(temporary_name, LOCK_FILE)
    finally:
        if os.path.exists(temporary_name):
            os.unlink(temporary_name)
    print(f"Promoted {component} {version} in versions.lock.json.")
    print("No containers were started, stopped, pulled, or changed.")

def main() -> int:
    parser = argparse.ArgumentParser(description="Check upstream stable releases and stage digest-pinned image locks")
    parser.add_argument("command", choices=("check", "stage", "promote"))
    parser.add_argument("component", nargs="?", choices=("aether", "x-ui"))
    parser.add_argument(
        "--existing-aether-xray",
        action="store_true",
        help="Verify the confirmed /opt/aether-xray panel before promoting the x-ui lock",
    )
    args = parser.parse_args()
    try:
        if args.command == "promote":
            if not args.component:
                raise ReleaseError("promote requires the component: aether")
            promote_candidate(args.component, existing_aether_xray=args.existing_aether_xray)
            return 0
        if args.component:
            raise ReleaseError("component is only valid with the promote command")
        if args.existing_aether_xray:
            raise ReleaseError("--existing-aether-xray is valid only with: promote x-ui")
        candidate = collect()
        if args.command == "stage":
            CANDIDATE_FILE.write_text(json.dumps(candidate, indent=2) + "\n", encoding="utf-8")
            try:
                os.chmod(CANDIDATE_FILE, 0o600)
            except OSError:
                pass
            print(f"Wrote {CANDIDATE_FILE.relative_to(ROOT)}. It has NOT been applied or deployed.")
        else:
            print("Read-only check complete; no files or containers were changed.")
        return 0
    except (ReleaseError, KeyError, json.JSONDecodeError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
