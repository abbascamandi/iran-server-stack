#!/usr/bin/env python3
"""Exercise the real multi-instance Aether promotion and release rollback lifecycle."""
from __future__ import annotations

import hashlib
import io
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
SERVICES = {
    "aether-h2": {
        "instance": "h2",
        "container_port": 1819,
        "sentinel": Path("runtime/aether/h2/release-rollback-preserve.txt"),
        "payload": "preserve h2 runtime through the Aether release rollback\n",
    },
    "aether-psiphon": {
        "instance": "psiphon",
        "container_port": 1821,
        "sentinel": Path("runtime/aether/psiphon/release-rollback-preserve.txt"),
        "payload": "preserve Psiphon runtime through the Aether release rollback\n",
    },
}
BACKUP_ID_PATTERN = re.compile(
    r"(?:Rollback snapshot retained|Pre-update backup):\s*"
    r"([0-9]{8}T[0-9]{6}Z-aether-(?:h2|psiphon)-[0-9a-f]{8})"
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
            f"Could not resolve the official Aether {version} image to a digest"
        )
    digest = match.group(1)
    return digest, f"{repository}@{digest}"


def prepare_isolated_checkout(
    destination: Path,
    ports: dict[str, int],
    baseline_item: dict,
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

    for service, settings in SERVICES.items():
        manifest_path = (
            destination / "aether" / "instances" / f"{settings['instance']}.json"
        )
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["host_port"] = ports[service]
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
    (destination / "versions.lock.candidate.json").write_text(
        json.dumps(candidate_lock, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def inspect_container(service: str) -> dict:
    result = run(["docker", "inspect", service], timeout=30)
    return json.loads(result.stdout)[0]


def assert_container_image(service: str, expected: str) -> None:
    inspected = inspect_container(service)
    actual = (inspected.get("Config") or {}).get("Image")
    if actual != expected:
        raise RuntimeError(f"{service} runs {actual!r}; expected {expected!r}")
    if not (inspected.get("State") or {}).get("Running"):
        raise RuntimeError(f"{service} is not running")


def wait_for_tcp(port: int, timeout: int = 300) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=2):
                return
        except OSError:
            time.sleep(2)
    raise RuntimeError(f"Loopback listener 127.0.0.1:{port} did not become ready")


def wait_for_health(checkout: Path, service: str, timeout: int = 300) -> str:
    """Retry only transient external egress failures; retain the real health contract."""
    command = [
        sys.executable,
        str(checkout / "scripts" / "operations.py"),
        "health",
        service,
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
            raise RuntimeError(
                f"{service} health check failed for a non-transient reason:\n{last_output}"
            )
        time.sleep(5)
    raise RuntimeError(
        f"{service} egress did not become verifiable before timeout:\n{last_output}"
    )


def update_instance(
    checkout: Path,
    service: str,
    baseline_image: str,
    candidate_image: str,
) -> str:
    command = [
        sys.executable,
        str(checkout / "scripts" / "operations.py"),
        "update-aether",
        service,
        "--yes",
    ]
    backup_id: str | None = None
    last_output = ""
    for attempt in range(1, 4):
        result = run(command, cwd=checkout, timeout=900, check=False)
        last_output = result.stdout[-7000:]
        match = BACKUP_ID_PATTERN.search(result.stdout)
        if match:
            backup_id = match.group(1)

        if result.returncode == 0:
            if not backup_id:
                raise RuntimeError(f"{service} update succeeded without reporting a backup ID")
            return backup_id

        lowered = result.stdout.lower()
        transient = (
            "transient network failure" in lowered
            or "egress verification is inconclusive" in lowered
        )
        if not transient:
            raise RuntimeError(f"{service} update failed:\n{last_output}")

        try:
            wait_for_health(checkout, service, timeout=240)
        except RuntimeError:
            if attempt == 3:
                raise
            time.sleep(5)
            continue

        actual = (inspect_container(service).get("Config") or {}).get("Image")
        if actual == candidate_image and backup_id:
            return backup_id
        if actual != baseline_image:
            raise RuntimeError(
                f"{service} has unexpected image {actual!r} after transient update failure"
            )
        if attempt < 3:
            time.sleep(5)

    raise RuntimeError(f"{service} update did not complete after transient retries:\n{last_output}")


def assert_private_backup(checkout: Path, backup_id: str, service: str, baseline: str, candidate: str) -> None:
    backup_dir = checkout / "backups"
    metadata_path = backup_dir / f"{backup_id}.json"
    archive_path = backup_dir / f"{backup_id}.tar.gz"
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    expected_sentinel = SERVICES[service]["sentinel"].as_posix()

    if (
        metadata.get("service") != service
        or metadata.get("reason") != "pre-update"
        or metadata.get("image") != baseline
        or metadata.get("updated_image") != candidate
        or metadata.get("update_result") not in {"updated", "updated-egress-unverified"}
    ):
        raise RuntimeError(f"{service} pre-update metadata does not describe the expected release transition")
    for path in (metadata_path, archive_path):
        if path.stat().st_mode & 0o777 != 0o600:
            raise RuntimeError(f"{service} backup file {path.name} is not private (mode 0600)")
    with tarfile.open(archive_path, "r:gz") as archive:
        if expected_sentinel not in archive.getnames():
            raise RuntimeError(f"{service} pre-update snapshot omitted its runtime sentinel")


def assert_no_release_safety_snapshots(checkout: Path) -> None:
    backup_dir = checkout / "backups"
    for metadata_path in backup_dir.glob("*.json"):
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        if metadata.get("reason") == "pre-release-rollback":
            raise RuntimeError(
                "Incomplete-backup preflight unexpectedly created a release-rollback safety snapshot"
            )


def inject_unsafe_backup_member(checkout: Path, backup_id: str) -> tuple[bytes, bytes]:
    """Corrupt only a disposable backup in a checksum-consistent, restorable-tar form."""
    metadata_path = checkout / "backups" / f"{backup_id}.json"
    archive_path = checkout / "backups" / f"{backup_id}.tar.gz"
    original_metadata = metadata_path.read_bytes()
    original_archive = archive_path.read_bytes()

    payload = io.BytesIO()
    with tarfile.open(fileobj=io.BytesIO(original_archive), mode="r:gz") as source:
        with tarfile.open(fileobj=payload, mode="w:gz") as destination:
            for member in source.getmembers():
                member_payload = source.extractfile(member) if member.isfile() else None
                destination.addfile(member, member_payload)

            unsafe_payload = b"synthetic path used to exercise rollback recovery\n"
            unsafe_member = tarfile.TarInfo("unexpected/outside.txt")
            unsafe_member.mode = 0o600
            unsafe_member.size = len(unsafe_payload)
            destination.addfile(unsafe_member, io.BytesIO(unsafe_payload))

    corrupted_archive = payload.getvalue()
    archive_path.write_bytes(corrupted_archive)
    os.chmod(archive_path, 0o600)

    metadata = json.loads(original_metadata.decode("utf-8"))
    metadata["archive_sha256"] = hashlib.sha256(corrupted_archive).hexdigest()
    metadata_path.write_text(
        json.dumps(metadata, indent=2, sort_keys=True) + chr(10),
        encoding="utf-8",
    )
    os.chmod(metadata_path, 0o600)

    with tarfile.open(archive_path, mode="r:gz") as check:
        if "unexpected/outside.txt" not in check.getnames():
            raise RuntimeError("Fault-injection archive does not contain the expected unsafe member")

    return original_metadata, original_archive


def assert_recovered_candidate_safety_snapshots(
    checkout: Path, candidate_image: str
) -> None:
    backup_dir = checkout / "backups"
    records = []
    for metadata_path in sorted(backup_dir.glob("*.json")):
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        if metadata.get("reason") == "pre-release-rollback":
            records.append((metadata_path, metadata))

    if len(records) != len(SERVICES):
        raise RuntimeError(
            f"Failed group rollback retained {len(records)} safety snapshots; "
            f"expected {len(SERVICES)}"
        )

    by_service = {metadata.get("service"): (metadata_path, metadata) for metadata_path, metadata in records}
    if set(by_service) != set(SERVICES):
        raise RuntimeError("Failed group rollback did not retain one safety snapshot per Aether instance")

    for service, settings in SERVICES.items():
        metadata_path, metadata = by_service[service]
        archive_path = backup_dir / f"{metadata.get('backup_id')}.tar.gz"
        if metadata.get("image") != candidate_image or metadata.get("restorable") is not True:
            raise RuntimeError(f"{service} recovery snapshot does not describe the candidate image")
        for path in (metadata_path, archive_path):
            if not path.is_file() or path.stat().st_mode & 0o777 != 0o600:
                raise RuntimeError(f"{service} recovery snapshot {path.name} is missing or not private")
        with tarfile.open(archive_path, "r:gz") as archive:
            if settings["sentinel"].as_posix() not in archive.getnames():
                raise RuntimeError(f"{service} recovery snapshot omitted its runtime sentinel")


def main() -> int:
    if os.geteuid() != 0:
        raise RuntimeError("Run this integration test with sudo on the ephemeral CI runner")

    repository = "ghcr.io/cluvexstudio/aether"
    original_lock = json.loads(
        (SOURCE_ROOT / "versions.lock.json").read_text(encoding="utf-8")
    )
    candidate_lock = json.loads(json.dumps(original_lock))
    candidate_item = dict(original_lock["components"]["aether"])
    candidate_image = candidate_item["image"]
    candidate_version = candidate_item["version"]
    if candidate_version == BASELINE_VERSION:
        raise RuntimeError("The active candidate matches BASELINE_VERSION; choose an older published release")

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

    ports = {service: free_port() for service in SERVICES}
    with tempfile.TemporaryDirectory(prefix="iran-stack-aether-release-e2e-") as temporary:
        # The directory name is intentional: Compose's fixed project name remains
        # iran-server-stack, while the working directory is still this disposable checkout.
        checkout = Path(temporary) / "iran-server-stack"
        prepare_isolated_checkout(checkout, ports, baseline_item, candidate_lock)
        compose = checkout / ".generated" / "compose.yaml"
        private_env = checkout / ".env"
        backup_ids: dict[str, str] = {}

        try:
            run(["docker", "pull", baseline_image], timeout=360)

            install = run(
                [
                    sys.executable,
                    str(checkout / "scripts" / "installer.py"),
                    "--modules",
                    "h2",
                    "psiphon",
                ],
                cwd=checkout,
                input_text="DEPLOY h2, psiphon\n",
                timeout=900,
                check=False,
            )
            if install.returncode != 0:
                raise RuntimeError(f"Clean two-instance baseline installation failed:\n{install.stdout[-8000:]}")
            if not private_env.is_file() or private_env.stat().st_mode & 0o777 != 0o600:
                raise RuntimeError("Installer did not create a private .env file with mode 0600")

            for service, settings in SERVICES.items():
                inspected = inspect_container(service)
                if not (inspected.get("State") or {}).get("Running"):
                    raise RuntimeError(f"{service} is not running after installation")
                labels = (inspected.get("Config") or {}).get("Labels") or {}
                if labels.get("com.docker.compose.project") != "iran-server-stack":
                    raise RuntimeError(f"{service} is not owned by the expected Compose project")
                working_dir = Path(
                    labels.get("com.docker.compose.project.working_dir", "")
                ).resolve()
                if working_dir != checkout.resolve():
                    raise RuntimeError(f"{service} does not belong to the disposable checkout")
                assert_container_image(service, baseline_image)

                container_port = settings["container_port"]
                bindings = (
                    (inspected.get("HostConfig") or {}).get("PortBindings") or {}
                ).get(f"{container_port}/tcp") or []
                if not any(
                    item.get("HostIp") == "127.0.0.1"
                    and item.get("HostPort") == str(ports[service])
                    for item in bindings
                ):
                    raise RuntimeError(f"{service} is not bound only to its selected loopback port")

                wait_for_tcp(ports[service])
                sentinel = checkout / settings["sentinel"]
                sentinel.parent.mkdir(parents=True, exist_ok=True)
                sentinel.write_text(settings["payload"], encoding="utf-8")
                os.chmod(sentinel, 0o600)
                wait_for_health(checkout, service)

            for service in SERVICES:
                backup_ids[service] = update_instance(
                    checkout, service, baseline_image, candidate_image
                )
                assert_container_image(service, candidate_image)
                wait_for_tcp(ports[service])
                wait_for_health(checkout, service)
                sentinel = checkout / SERVICES[service]["sentinel"]
                if sentinel.read_text(encoding="utf-8") != SERVICES[service]["payload"]:
                    raise RuntimeError(f"{service} runtime sentinel changed during update")
                assert_private_backup(
                    checkout, backup_ids[service], service, baseline_image, candidate_image
                )

            # Promotion validates real Compose ownership, exact runtime mounts,
            # digest identity, loopback bindings, and both live containers.
            promotion = run(
                [
                    sys.executable,
                    str(checkout / "scripts" / "releases.py"),
                    "promote",
                    "aether",
                ],
                cwd=checkout,
                input_text="PROMOTE aether\n",
                timeout=180,
                check=False,
            )
            if promotion.returncode != 0:
                raise RuntimeError(f"Real Aether candidate promotion failed:\n{promotion.stdout[-8000:]}")
            promoted_lock = json.loads(
                (checkout / "versions.lock.json").read_text(encoding="utf-8")
            )
            if promoted_lock["components"]["aether"]["image"] != candidate_image:
                raise RuntimeError("Promotion did not write the candidate Aether image to the active lock")
            for service in SERVICES:
                assert_container_image(service, candidate_image)

            # Prove that incomplete rollback input is rejected before downtime or
            # safety snapshots. Both instances must remain on the promoted candidate.
            incomplete = run(
                [
                    sys.executable,
                    str(checkout / "scripts" / "operations.py"),
                    "rollback-release",
                    backup_ids["aether-h2"],
                    "--yes",
                ],
                cwd=checkout,
                timeout=180,
                check=False,
            )
            if incomplete.returncode == 0:
                raise RuntimeError("rollback-release unexpectedly accepted an incomplete backup set")
            if "Missing update backup for candidate-running instance aether-psiphon" not in incomplete.stdout:
                raise RuntimeError(
                    "rollback-release failed for an unexpected reason with incomplete backups:\n"
                    f"{incomplete.stdout[-5000:]}"
                )
            for service in SERVICES:
                assert_container_image(service, candidate_image)
                wait_for_tcp(ports[service])
                sentinel = checkout / SERVICES[service]["sentinel"]
                if sentinel.read_text(encoding="utf-8") != SERVICES[service]["payload"]:
                    raise RuntimeError(f"{service} data changed during incomplete-backup preflight")
            lock_after_rejection = json.loads(
                (checkout / "versions.lock.json").read_text(encoding="utf-8")
            )
            if lock_after_rejection["components"]["aether"]["image"] != candidate_image:
                raise RuntimeError("Incomplete rollback preflight unexpectedly changed the active lock")
            assert_no_release_safety_snapshots(checkout)

            # Inject a checksum-consistent but structurally unsafe member into the
            # Psiphon pre-update archive. h2 is restored first; Psiphon archive
            # validation then fails before its runtime is removed. The real
            # rollback-release recovery path must put both instances back on the
            # candidate using the safety snapshots created for both services.
            failed_service = "aether-psiphon"
            failed_backup_id = backup_ids[failed_service]
            failed_metadata_path = checkout / "backups" / f"{failed_backup_id}.json"
            failed_archive_path = checkout / "backups" / f"{failed_backup_id}.tar.gz"
            original_metadata, original_archive = inject_unsafe_backup_member(
                checkout, failed_backup_id
            )
            try:
                failed_rollback = run(
                    [
                        sys.executable,
                        str(checkout / "scripts" / "operations.py"),
                        "rollback-release",
                        backup_ids["aether-h2"],
                        backup_ids["aether-psiphon"],
                        "--yes",
                    ],
                    cwd=checkout,
                    timeout=1200,
                    check=False,
                )
            finally:
                failed_archive_path.write_bytes(original_archive)
                os.chmod(failed_archive_path, 0o600)
                failed_metadata_path.write_bytes(original_metadata)
                os.chmod(failed_metadata_path, 0o600)

            if failed_rollback.returncode == 0:
                raise RuntimeError("rollback-release unexpectedly accepted an unsafe backup archive")
            if "Unexpected path in backup archive: unexpected/outside.txt" not in failed_rollback.stdout:
                raise RuntimeError(
                    "Group rollback did not fail at the intended archive-safety check:" + chr(10)
                    f"{failed_rollback.stdout[-8000:]}"
                )
            if "Release rollback did not complete; the active lock was not changed" not in failed_rollback.stdout:
                raise RuntimeError(
                    "Group rollback failure did not report its guarded recovery outcome:" + chr(10)
                    f"{failed_rollback.stdout[-8000:]}"
                )

            lock_after_recovery = json.loads(
                (checkout / "versions.lock.json").read_text(encoding="utf-8")
            )
            if lock_after_recovery["components"]["aether"]["image"] != candidate_image:
                raise RuntimeError("Failed group rollback unexpectedly changed the active Aether lock")

            for service, settings in SERVICES.items():
                assert_container_image(service, candidate_image)
                wait_for_tcp(ports[service])
                wait_for_health(checkout, service)
                sentinel = checkout / settings["sentinel"]
                if sentinel.read_text(encoding="utf-8") != settings["payload"]:
                    raise RuntimeError(f"{service} runtime sentinel was not recovered to candidate state")
                update_metadata = json.loads(
                    (checkout / "backups" / f"{backup_ids[service]}.json").read_text(
                        encoding="utf-8"
                    )
                )
                if (
                    update_metadata.get("update_result") != "updated"
                    or update_metadata.get("release_rollback_safety_backup_id") is not None
                ):
                    raise RuntimeError(f"{service} update metadata changed despite failed group rollback")

            assert_recovered_candidate_safety_snapshots(checkout, candidate_image)

            rollback = run(
                [
                    sys.executable,
                    str(checkout / "scripts" / "operations.py"),
                    "rollback-release",
                    backup_ids["aether-h2"],
                    backup_ids["aether-psiphon"],
                    "--yes",
                ],
                cwd=checkout,
                timeout=1200,
                check=False,
            )
            if rollback.returncode != 0:
                raise RuntimeError(f"Real multi-instance Aether release rollback failed:\n{rollback.stdout[-10000:]}")

            final_lock = json.loads(
                (checkout / "versions.lock.json").read_text(encoding="utf-8")
            )
            if final_lock["components"]["aether"] != baseline_item:
                raise RuntimeError("Successful group rollback did not restore the previous Aether lock item")
            if final_lock["components"]["x-ui"] != original_lock["components"]["x-ui"]:
                raise RuntimeError("Aether release rollback unexpectedly changed the 3x-ui lock")

            for service, settings in SERVICES.items():
                assert_container_image(service, baseline_image)
                wait_for_tcp(ports[service])
                wait_for_health(checkout, service)
                sentinel = checkout / settings["sentinel"]
                if sentinel.read_text(encoding="utf-8") != settings["payload"]:
                    raise RuntimeError(f"{service} runtime sentinel was not preserved by group rollback")

                metadata_path = checkout / "backups" / f"{backup_ids[service]}.json"
                metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
                safety_id = metadata.get("release_rollback_safety_backup_id")
                if metadata.get("update_result") != "rolled-back" or not safety_id:
                    raise RuntimeError(f"{service} update metadata does not record group rollback")
                safety_metadata_path = checkout / "backups" / f"{safety_id}.json"
                safety_archive_path = checkout / "backups" / f"{safety_id}.tar.gz"
                safety_metadata = json.loads(safety_metadata_path.read_text(encoding="utf-8"))
                if (
                    safety_metadata.get("service") != service
                    or safety_metadata.get("reason") != "pre-release-rollback"
                    or safety_metadata.get("image") != candidate_image
                ):
                    raise RuntimeError(f"{service} release-rollback safety metadata is invalid")
                for path in (safety_metadata_path, safety_archive_path):
                    if path.stat().st_mode & 0o777 != 0o600:
                        raise RuntimeError(f"{service} safety snapshot {path.name} is not private")
                with tarfile.open(safety_archive_path, "r:gz") as archive:
                    if settings["sentinel"].as_posix() not in archive.getnames():
                        raise RuntimeError(f"{service} safety snapshot omitted its runtime sentinel")

            print(f"PASS: installed both Aether instances on official {BASELINE_VERSION} digest.")
            print(f"PASS: updated h2 and Psiphon independently to candidate {candidate_version}.")
            print("PASS: both pre-update snapshots contain their private runtime sentinels.")
            print("PASS: real releases.py promotion validated and promoted the candidate lock.")
            print("PASS: incomplete rollback backup set was rejected without downtime or safety snapshots.")
            print("PASS: failed group rollback restored both candidate instances from private safety snapshots.")
            print("PASS: real rollback-release restored both previous images and runtime sentinels.")
            print("PASS: active Aether lock reverted only after both instances passed SOCKS5 HTTPS/WARP health.")
            print("PASS: each instance retained a private pre-release-rollback safety snapshot.")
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
                    timeout=180,
                    check=False,
                )
            for service in SERVICES:
                run(["docker", "rm", "--force", service], timeout=30, check=False)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        raise SystemExit(1)
