#!/usr/bin/env python3
"""Exercise the real Aether update and rollback lifecycle with official images."""
from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

SOURCE_ROOT = Path(__file__).resolve().parents[1]
BASELINE_VERSION = "v2.4.0"
SERVICE = "aether-h2"
CONTAINER_NAME = "aether-h2"
SENTINEL_RELATIVE = Path("runtime/aether/h2/ci-update-preservation.txt")
BACKUP_ID_PATTERN = re.compile(
    r"(?:Rollback snapshot retained|Pre-update backup):\s*"
    r"([0-9]{8}T[0-9]{6}Z-aether-h2-[0-9a-f]{8})"
)


def run(
    command: list[str],
    *,
    cwd: Path | None = None,
    timeout: int = 90,
    input_text: str | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        command,
        cwd=cwd,
        input=input_text,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=timeout,
        check=False,
    )
    if check and result.returncode != 0:
        raise RuntimeError(
            f"Command failed ({result.returncode}): {' '.join(command[:5])}\n"
            f"{result.stdout[-8000:]}"
        )
    return result


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def resolve_release_image(repository: str, version: str) -> tuple[str, str]:
    inspected = run(
        ["docker", "buildx", "imagetools", "inspect", f"{repository}:{version}"],
        timeout=180,
    )
    match = re.search(r"(?m)^Digest:\s*(sha256:[0-9a-f]{64})\s*$", inspected.stdout)
    if not match:
        raise RuntimeError(
            f"Could not resolve the digest for the official Aether {version} image"
        )
    digest = match.group(1)
    return digest, f"{repository}@{digest}"


def prepare_isolated_checkout(
    destination: Path,
    host_port: int,
    baseline_item: dict[str, str],
    candidate_lock: dict,
) -> None:
    def ignore(_directory: str, names: list[str]) -> set[str]:
        excluded = {
            ".git", ".env", ".generated", "runtime", "backups", "__pycache__"
        }
        return {
            name for name in names
            if name in excluded or name.endswith(".pyc")
        }

    shutil.copytree(SOURCE_ROOT, destination, ignore=ignore)

    manifest_path = destination / "aether" / "instances" / "h2.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["host_port"] = host_port
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    lock_path = destination / "versions.lock.json"
    working_lock = json.loads(lock_path.read_text(encoding="utf-8"))
    working_lock["components"]["aether"] = baseline_item
    lock_path.write_text(
        json.dumps(working_lock, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    candidate_path = destination / "versions.lock.candidate.json"
    candidate_path.write_text(
        json.dumps(candidate_lock, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def inspect_container() -> dict:
    result = run(["docker", "inspect", CONTAINER_NAME], timeout=30)
    return json.loads(result.stdout)[0]


def wait_for_tcp(port: int, timeout: int = 300) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=2):
                return
        except OSError:
            time.sleep(2)
    raise RuntimeError(f"Aether listener 127.0.0.1:{port} did not become ready")


def wait_for_health(checkout: Path, timeout: int = 300) -> str:
    """Retry only transient external egress failures; preserve the real health contract."""
    command = [
        sys.executable,
        str(checkout / "scripts" / "operations.py"),
        "health",
        SERVICE,
    ]
    deadline = time.monotonic() + timeout
    last_output = "health check was not attempted"
    while time.monotonic() < deadline:
        result = run(command, cwd=checkout, timeout=90, check=False)
        if result.returncode == 0:
            return result.stdout
        last_output = result.stdout[-3000:]
        lowered = last_output.lower()
        if not any(
            marker in lowered
            for marker in (
                "transient",
                "timed out",
                "temporarily unavailable",
                "connection reset by peer",
                "curl failed with exit code 28",
                "curl failed with exit code 56",
            )
        ):
            raise RuntimeError(f"Aether health check failed for a non-transient reason:\n{last_output}")
        time.sleep(5)
    raise RuntimeError(f"Aether egress did not become verifiable before timeout:\n{last_output}")


def assert_container_image(expected: str) -> None:
    actual = (inspect_container().get("Config") or {}).get("Image")
    if actual != expected:
        raise RuntimeError(f"Aether is running an unexpected image: {actual}")


def main() -> int:
    if os.geteuid() != 0:
        raise RuntimeError("Run this integration test with sudo on the ephemeral CI runner")

    repository = "ghcr.io/cluvexstudio/aether"
    active_lock_path = SOURCE_ROOT / "versions.lock.json"
    active_lock = json.loads(active_lock_path.read_text(encoding="utf-8"))
    candidate_item = dict(active_lock["components"]["aether"])
    candidate_image = candidate_item["image"]
    candidate_version = candidate_item["version"]
    if candidate_version == BASELINE_VERSION:
        raise RuntimeError(
            "The Aether candidate matches the integration baseline; update BASELINE_VERSION "
            "to a previously published stable release."
        )

    baseline_digest, baseline_image = resolve_release_image(repository, BASELINE_VERSION)
    if baseline_image == candidate_image:
        raise RuntimeError("Baseline and candidate unexpectedly resolve to the same image")

    baseline_item = {
        "repository": repository,
        "version": BASELINE_VERSION,
        "digest": baseline_digest,
        "image": baseline_image,
        "release_url": f"https://github.com/CluvexStudio/Aether/releases/tag/{BASELINE_VERSION}",
    }

    port = free_port()
    with tempfile.TemporaryDirectory(prefix="iran-stack-aether-update-e2e-") as temporary:
        checkout = Path(temporary) / "checkout"
        prepare_isolated_checkout(checkout, port, baseline_item, active_lock)
        compose = checkout / ".generated" / "compose.yaml"
        private_env = checkout / ".env"
        runtime_data = checkout / "runtime" / "aether" / "h2"
        backup_directory = checkout / "backups"
        backup_id: str | None = None

        try:
            run(["docker", "pull", baseline_image], timeout=360)

            install = run(
                [
                    sys.executable,
                    str(checkout / "scripts" / "installer.py"),
                    "--modules",
                    "h2",
                ],
                cwd=checkout,
                input_text="DEPLOY h2\n",
                timeout=600,
                check=False,
            )
            if install.returncode != 0:
                raise RuntimeError(
                    f"Clean baseline installation failed:\n{install.stdout[-8000:]}"
                )
            if not private_env.is_file() or private_env.stat().st_mode & 0o777 != 0o600:
                raise RuntimeError("Installer did not create a private .env file with mode 0600")

            container = inspect_container()
            if not (container.get("State") or {}).get("Running"):
                raise RuntimeError("Baseline Aether container is not running")
            labels = (container.get("Config") or {}).get("Labels") or {}
            working_dir = Path(
                labels.get("com.docker.compose.project.working_dir", "")
            ).resolve()
            if working_dir != checkout.resolve():
                raise RuntimeError("Baseline container does not belong to the disposable checkout")

            bindings = (
                (container.get("HostConfig") or {}).get("PortBindings") or {}
            ).get("1819/tcp") or []
            if not any(
                item.get("HostIp") == "127.0.0.1"
                and item.get("HostPort") == str(port)
                for item in bindings
            ):
                raise RuntimeError("Baseline Aether SOCKS listener is not loopback-only")
            assert_container_image(baseline_image)
            wait_for_tcp(port)

            # The same health contract used by update-aether must pass before mutation.
            wait_for_health(checkout)

            if not runtime_data.is_dir():
                raise RuntimeError("Aether runtime data directory was not created")
            sentinel = checkout / SENTINEL_RELATIVE
            sentinel.parent.mkdir(parents=True, exist_ok=True)
            sentinel.write_text("preserve this file across update and rollback\n", encoding="utf-8")
            os.chmod(sentinel, 0o600)

            update_command = [
                sys.executable,
                str(checkout / "scripts" / "operations.py"),
                "update-aether",
                SERVICE,
                "--yes",
            ]
            update_completed = False
            last_update_output = ""
            for attempt in range(1, 4):
                update = run(update_command, cwd=checkout, timeout=900, check=False)
                last_update_output = update.stdout[-6000:]
                match = BACKUP_ID_PATTERN.search(update.stdout)
                if match:
                    backup_id = match.group(1)

                if update.returncode == 0:
                    update_completed = True
                    break

                lowered = update.stdout.lower()
                transient = (
                    "transient network failure" in lowered
                    or "egress verification is inconclusive" in lowered
                )
                if not transient:
                    raise RuntimeError(
                        f"Aether update failed for a non-transient reason:\n{last_update_output}"
                    )

                # If the candidate was already deployed but its egress probe timed out,
                # a fresh successful health check resolves the uncertainty without
                # repeating a deployment. If the old image is still running, retry update.
                try:
                    wait_for_health(checkout, timeout=240)
                except RuntimeError:
                    if attempt == 3:
                        raise
                    time.sleep(5)
                    continue

                actual = (inspect_container().get("Config") or {}).get("Image")
                if actual == candidate_image and backup_id:
                    update_completed = True
                    break
                if actual != baseline_image:
                    raise RuntimeError(f"Unexpected Aether image after transient update failure: {actual}")
                if attempt < 3:
                    time.sleep(5)

            if not update_completed:
                raise RuntimeError(
                    f"Aether update did not complete after transient retries:\n{last_update_output}"
                )
            if not backup_id:
                raise RuntimeError("Aether update did not report its pre-update backup ID")

            assert_container_image(candidate_image)
            wait_for_tcp(port)
            wait_for_health(checkout)
            if sentinel.read_text(encoding="utf-8") != "preserve this file across update and rollback\n":
                raise RuntimeError("Runtime data sentinel changed or disappeared after update")

            metadata_path = backup_directory / f"{backup_id}.json"
            archive_path = backup_directory / f"{backup_id}.tar.gz"
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            if (
                metadata.get("reason") != "pre-update"
                or metadata.get("image") != baseline_image
                or metadata.get("updated_image") != candidate_image
                or metadata.get("update_result") not in {"updated", "updated-egress-unverified"}
            ):
                raise RuntimeError("Pre-update snapshot metadata does not describe the tested image transition")
            if metadata_path.stat().st_mode & 0o777 != 0o600:
                raise RuntimeError("Pre-update metadata is not private (mode 0600)")
            if archive_path.stat().st_mode & 0o777 != 0o600:
                raise RuntimeError("Pre-update archive is not private (mode 0600)")
            with tarfile.open(archive_path, "r:gz") as archive:
                if SENTINEL_RELATIVE.as_posix() not in archive.getnames():
                    raise RuntimeError("Pre-update snapshot does not contain the runtime preservation fixture")

            rollback = run(
                [
                    sys.executable,
                    str(checkout / "scripts" / "operations.py"),
                    "rollback",
                    backup_id,
                    "--yes",
                ],
                cwd=checkout,
                timeout=600,
                check=False,
            )
            if rollback.returncode != 0:
                raise RuntimeError(f"Aether rollback failed:\n{rollback.stdout[-8000:]}")

            assert_container_image(baseline_image)
            wait_for_tcp(port)
            wait_for_health(checkout)
            if sentinel.read_text(encoding="utf-8") != "preserve this file across update and rollback\n":
                raise RuntimeError("Runtime data sentinel was not restored by rollback")

            final_metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            safety_id = final_metadata.get("rollback_safety_backup_id")
            if final_metadata.get("update_result") != "rolled-back" or not safety_id:
                raise RuntimeError("Rollback metadata does not record a completed rollback and safety snapshot")
            safety_metadata = backup_directory / f"{safety_id}.json"
            safety_archive = backup_directory / f"{safety_id}.tar.gz"
            if not safety_metadata.is_file() or not safety_archive.is_file():
                raise RuntimeError("Rollback safety snapshot files are missing")

            final_lock = json.loads((checkout / "versions.lock.json").read_text(encoding="utf-8"))
            if final_lock["components"]["aether"]["image"] != baseline_image:
                raise RuntimeError("Aether rollback unexpectedly changed the active image lock")

            print(f"PASS: installed official Aether {BASELINE_VERSION} by digest.")
            print(f"PASS: operations.py updated only {SERVICE} to {candidate_version} by digest.")
            print("PASS: pre-update snapshot captured private runtime data and retained mode 0600.")
            print("PASS: real rollback restored the previous image and runtime preservation fixture.")
            print("PASS: rollback created a separate safety snapshot and left the active lock unchanged.")
            return 0
        finally:
            if compose.is_file() and private_env.is_file():
                run(
                    [
                        "docker", "compose",
                        "--project-directory", str(checkout),
                        "--env-file", str(private_env),
                        "-f", str(compose),
                        "down", "--remove-orphans",
                    ],
                    cwd=checkout,
                    timeout=120,
                    check=False,
                )
            run(["docker", "rm", "--force", CONTAINER_NAME], timeout=30, check=False)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        raise SystemExit(1)
