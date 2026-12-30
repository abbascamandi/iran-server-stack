#!/usr/bin/env python3
"""Exercise a complete clean installation through the real installer --all CLI."""
from __future__ import annotations

import json
from contextlib import contextmanager
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

SOURCE_ROOT = Path(__file__).resolve().parents[1]
CONTAINERS = {
    "h2": ("aether-h2", 1819),
    "psiphon": ("aether-psiphon", 1821),
}


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def distinct_ports(count: int) -> list[int]:
    ports: list[int] = []
    while len(ports) < count:
        port = free_port()
        if port not in ports:
            ports.append(port)
    return ports


def run(
    command: list[str],
    *,
    cwd: Path | None = None,
    input_text: str | None = None,
    timeout: int = 90,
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
            f"Command failed ({result.returncode}): {' '.join(command[:4])}\n"
            f"{result.stdout[-8000:]}"
        )
    return result


def wait_for_aether_health(checkout: Path, service: str, timeout: int = 240) -> str:
    """Retry only transient external egress failures; the health contract remains strict."""
    command = [
        sys.executable,
        str(checkout / "scripts" / "operations.py"),
        "health",
        service,
    ]
    deadline = time.monotonic() + timeout
    last_output = "health check was not attempted"
    while time.monotonic() < deadline:
        health = run(command, cwd=checkout, timeout=180, check=False)
        if health.returncode == 0:
            return health.stdout
        last_output = health.stdout[-3000:]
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
                f"{service} health check failed for a non-transient reason:\n"
                f"{last_output}"
            )
        time.sleep(5)
    raise RuntimeError(
        f"{service} egress did not become verifiable within {timeout} seconds:\n"
        f"{last_output}"
    )


def prepare_isolated_checkout(destination: Path, ports: dict[str, int]) -> None:
    def ignore(_directory: str, names: list[str]) -> set[str]:
        excluded = {".git", ".env", ".generated", "runtime", "__pycache__"}
        return {name for name in names if name in excluded or name.endswith(".pyc")}

    shutil.copytree(SOURCE_ROOT, destination, ignore=ignore)

    for module in ("h2", "psiphon"):
        manifest_path = destination / "aether" / "instances" / f"{module}.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["host_port"] = ports[module]
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    installer_path = destination / "scripts" / "installer.py"
    source = installer_path.read_text(encoding="utf-8")
    for key, port in (("PANEL_DEFAULT_PORT", ports["panel"]),
                      ("SUBSCRIPTION_DEFAULT_PORT", ports["subscription"])):
        source, count = re.subn(
            rf"(?m)^{key} = \d+$", f"{key} = {port}", source
        )
        if count != 1:
            raise RuntimeError(f"Could not parameterize {key} in isolated installer")
    installer_path.write_text(source, encoding="utf-8")

    example = destination / ".env.example"
    env_text = example.read_text(encoding="utf-8")
    for key, port in (("XUI_PORT", ports["panel"]),
                      ("XUI_SUB_PORT", ports["subscription"])):
        env_text, count = re.subn(rf"(?m)^{key}=.*$", f"{key}={port}", env_text)
        if count != 1:
            raise RuntimeError(f"Could not parameterize {key} in isolated environment")
    example.write_text(env_text, encoding="utf-8")


def inspect_container(name: str) -> dict:
    return json.loads(run(["docker", "inspect", name], timeout=30).stdout)[0]



def prepare_panel_release_fixture(checkout: Path) -> None:
    """Install 3x-ui v3.12.0 and stage the repository's pinned v3.13.0 candidate."""
    lock_path = checkout / "versions.lock.json"
    candidate_path = checkout / "versions.lock.candidate.json"
    active_lock = json.loads(lock_path.read_text(encoding="utf-8"))
    candidate_lock = json.loads(json.dumps(active_lock))
    candidate_panel = candidate_lock["components"]["x-ui"]
    if candidate_panel.get("version") != "v3.13.0":
        raise RuntimeError("The panel release integration fixture expects the pinned v3.13.0 candidate")

    repository = candidate_panel["repository"]
    previous_digest = "sha256:5c7afa4188dcc2220b3f8a19993b0a8c8f9ff1804803259d3dad2595bc7c9ed5"
    active_lock["components"]["x-ui"] = {
        "repository": repository,
        "version": "v3.12.0",
        "digest": previous_digest,
        "image": f"{repository}@{previous_digest}",
        "release_url": "https://github.com/MHSanaei/3x-ui/releases/tag/v3.12.0",
    }
    lock_path.write_text(
        json.dumps(active_lock, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    candidate_path.write_text(
        json.dumps(candidate_lock, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.chmod(candidate_path, 0o600)


def exercise_real_panel_release_rollback(checkout: Path, deployed_image: str) -> None:
    """Run the real panel update, promotion, and promoted-release rollback CLIs."""
    lock_path = checkout / "versions.lock.json"
    candidate_path = checkout / "versions.lock.candidate.json"
    backup_directory = checkout / "backups"
    database = checkout / "runtime" / "3xui" / "x-ui.db"
    active_lock = json.loads(lock_path.read_text(encoding="utf-8"))
    baseline_panel = active_lock["components"]["x-ui"]
    aether_before = json.loads(json.dumps(active_lock["components"]["aether"]))
    candidate_lock = json.loads(candidate_path.read_text(encoding="utf-8"))
    candidate_panel = candidate_lock["components"]["x-ui"]
    candidate_image = candidate_panel.get("image")

    if baseline_panel.get("version") != "v3.12.0" or baseline_panel.get("image") != deployed_image:
        raise RuntimeError("The installed panel does not match the expected v3.12.0 baseline lock")
    if candidate_panel.get("version") != "v3.13.0" or not isinstance(candidate_image, str):
        raise RuntimeError("The candidate lock does not contain the pinned v3.13.0 panel release")
    if candidate_image == deployed_image or "@sha256:" not in candidate_image:
        raise RuntimeError("The panel candidate must be a different digest-pinned image")

    baseline_lock_bytes = lock_path.read_bytes()
    candidate_bytes = candidate_path.read_bytes()
    database_key = "ci-panel-release-rollback-sentinel"
    database_before = "database-state-before-panel-update"
    acme_before = checkout / "runtime" / "acme" / "ci-panel-release-rollback.txt"
    cert_before = checkout / "runtime" / "certs" / "ci-panel-release-rollback.txt"
    acme_before.write_text("acme-state-before-panel-update\n", encoding="utf-8")
    cert_before.write_text("certificate-state-before-panel-update\n", encoding="utf-8")
    with sqlite_connection(database, timeout=10) as db:
        db.execute(
            "INSERT INTO settings(key, value) VALUES (?, ?)",
            (database_key, database_before),
        )
        db.commit()

    def container_signature(container: dict) -> tuple:
        state = container.get("State") or {}
        return (
            container.get("Id"),
            state.get("StartedAt"),
            container.get("RestartCount"),
            (container.get("Config") or {}).get("Image"),
        )

    # A candidate that is not deployed must be rejected without changing the lock.
    invalid_lock = json.loads(candidate_bytes.decode("utf-8"))
    wrong_digest = "sha256:" + "0" * 64
    invalid_lock["components"]["x-ui"] = {
        **candidate_panel,
        "version": "v3.13.1",
        "digest": wrong_digest,
        "image": f"{candidate_panel['repository']}@{wrong_digest}",
        "release_url": "https://github.com/MHSanaei/3x-ui/releases/tag/v3.13.1",
    }
    candidate_path.write_text(
        json.dumps(invalid_lock, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    promote_command = [
        sys.executable,
        str(checkout / "scripts" / "releases.py"),
        "promote",
        "x-ui",
    ]
    rejected = run(
        promote_command,
        cwd=checkout,
        input_text="PROMOTE x-ui\n",
        timeout=180,
        check=False,
    )
    if rejected.returncode != 2 or "x-ui-panel is not running the candidate image" not in rejected.stdout:
        raise RuntimeError(
            "Promotion did not reject an undeployed panel candidate:\n"
            f"{rejected.stdout[-5000:]}"
        )
    if lock_path.read_bytes() != baseline_lock_bytes:
        raise RuntimeError("Rejected panel promotion unexpectedly changed the active lock")
    candidate_path.write_bytes(candidate_bytes)

    # Use the real operations CLI to migrate the Compose-owned panel and capture
    # its pre-update runtime plus previous lock item.
    update = run(
        [
            sys.executable,
            str(checkout / "scripts" / "operations.py"),
            "update-x-ui",
            "--yes",
        ],
        cwd=checkout,
        timeout=900,
        check=False,
    )
    if update.returncode != 0:
        raise RuntimeError(f"Real 3x-ui update CLI failed:\n{update.stdout[-10000:]}")
    backup_match = re.search(
        r"(?m)^Rollback snapshot retained: ([0-9]{8}T[0-9]{6}Z-x-ui-[0-9a-f]{8})$",
        update.stdout,
    )
    if not backup_match:
        raise RuntimeError("3x-ui update did not report its pre-update rollback snapshot")
    update_backup_id = backup_match.group(1)
    update_metadata_path = backup_directory / f"{update_backup_id}.json"
    update_archive_path = backup_directory / f"{update_backup_id}.tar.gz"
    update_metadata = json.loads(update_metadata_path.read_text(encoding="utf-8"))
    if (
        update_metadata.get("service") != "x-ui"
        or update_metadata.get("reason") != "pre-update"
        or update_metadata.get("image") != deployed_image
        or update_metadata.get("updated_image") != candidate_image
        or update_metadata.get("previous_lock") != baseline_panel
        or update_metadata.get("update_result") != "updated"
        or update_metadata.get("restorable") is not True
    ):
        raise RuntimeError("Real panel update did not create a valid paired rollback snapshot")
    for path in (update_metadata_path, update_archive_path):
        if not path.is_file() or path.stat().st_mode & 0o777 != 0o600:
            raise RuntimeError(f"Panel update backup {path.name} is missing or not private")

    updated_container = inspect_container("x-ui-panel")
    if (
        not (updated_container.get("State") or {}).get("Running")
        or (updated_container.get("Config") or {}).get("Image") != candidate_image
    ):
        raise RuntimeError("The real panel update did not leave the v3.13.0 candidate running")
    wait_for_panel_health(checkout)
    with sqlite_connection(database, timeout=10) as db:
        upgraded_sentinel = db.execute(
            "SELECT value FROM settings WHERE key = ?", (database_key,)
        ).fetchall()
    if upgraded_sentinel != [(database_before,)]:
        raise RuntimeError("The panel update did not preserve the pre-update SQLite sentinel")
    if acme_before.read_text(encoding="utf-8") != "acme-state-before-panel-update\n":
        raise RuntimeError("The panel update changed the ACME fixture")
    if cert_before.read_text(encoding="utf-8") != "certificate-state-before-panel-update\n":
        raise RuntimeError("The panel update changed the certificate fixture")

    # Change candidate runtime state so rollback must restore the paired snapshot.
    database_candidate = "database-state-created-by-panel-candidate"
    with sqlite_connection(database, timeout=10) as db:
        db.execute(
            "UPDATE settings SET value = ? WHERE key = ?",
            (database_candidate, database_key),
        )
        db.commit()
    acme_before.write_text("acme-state-created-by-panel-candidate\n", encoding="utf-8")
    cert_before.write_text("certificate-state-created-by-panel-candidate\n", encoding="utf-8")
    acme_candidate_only = checkout / "runtime" / "acme" / "ci-panel-candidate-only.txt"
    cert_candidate_only = checkout / "runtime" / "certs" / "ci-panel-candidate-only.txt"
    acme_candidate_only.write_text("remove on rollback\n", encoding="utf-8")
    cert_candidate_only.write_text("remove on rollback\n", encoding="utf-8")

    candidate_container_before_promotion = inspect_container("x-ui-panel")
    signature_before_promotion = container_signature(candidate_container_before_promotion)
    promoted = run(
        promote_command,
        cwd=checkout,
        input_text="PROMOTE x-ui\n",
        timeout=180,
        check=False,
    )
    if promoted.returncode != 0:
        raise RuntimeError(f"Real 3x-ui promotion failed:\n{promoted.stdout[-8000:]}")
    if f"Promoted x-ui {candidate_panel['version']} in versions.lock.json." not in promoted.stdout:
        raise RuntimeError("Panel promotion did not report the expected lock update")
    if "No containers were started, stopped, pulled, or changed." not in promoted.stdout:
        raise RuntimeError("Panel promotion did not confirm its lock-only behavior")

    promoted_lock = json.loads(lock_path.read_text(encoding="utf-8"))
    if promoted_lock["components"]["x-ui"] != candidate_panel:
        raise RuntimeError("Panel promotion did not write the candidate to the active lock")
    if promoted_lock["components"]["aether"] != aether_before:
        raise RuntimeError("Panel promotion unexpectedly changed the Aether lock")
    if candidate_path.read_bytes() != candidate_bytes:
        raise RuntimeError("Panel promotion unexpectedly modified the candidate lock")
    if container_signature(inspect_container("x-ui-panel")) != signature_before_promotion:
        raise RuntimeError("Panel promotion unexpectedly restarted or changed the running container")

    # Roll back through the real operations CLI after promotion. This must
    # restore the pre-update database/certificates and the previous lock item.
    rolled_back = run(
        [
            sys.executable,
            str(checkout / "scripts" / "operations.py"),
            "rollback",
            update_backup_id,
            "--yes",
        ],
        cwd=checkout,
        timeout=900,
        check=False,
    )
    if rolled_back.returncode != 0:
        raise RuntimeError(f"Real promoted-panel rollback failed:\n{rolled_back.stdout[-10000:]}")
    if f"Rolled back x-ui to {deployed_image}" not in rolled_back.stdout:
        raise RuntimeError("Panel rollback did not report the previous digest-pinned image")
    if "The active 3x-ui lock was restored to its previous image." not in rolled_back.stdout:
        raise RuntimeError("Panel rollback did not report restoring the previously promoted lock")

    restored_lock = json.loads(lock_path.read_text(encoding="utf-8"))
    if restored_lock["components"]["x-ui"] != baseline_panel:
        raise RuntimeError("Panel rollback did not restore the previous x-ui lock item")
    if restored_lock["components"]["aether"] != aether_before:
        raise RuntimeError("Panel rollback unexpectedly changed the Aether lock")
    if candidate_path.read_bytes() != candidate_bytes:
        raise RuntimeError("Panel rollback unexpectedly modified the candidate file")

    restored_container = inspect_container("x-ui-panel")
    if (
        not (restored_container.get("State") or {}).get("Running")
        or (restored_container.get("Config") or {}).get("Image") != deployed_image
    ):
        raise RuntimeError("Panel rollback did not restart the previous 3x-ui image")
    wait_for_panel_health(checkout)
    with sqlite_connection(database, timeout=10) as db:
        restored_sentinel = db.execute(
            "SELECT value FROM settings WHERE key = ?", (database_key,)
        ).fetchall()
    if restored_sentinel != [(database_before,)]:
        raise RuntimeError("Panel rollback did not restore the pre-update SQLite state")
    if acme_before.read_text(encoding="utf-8") != "acme-state-before-panel-update\n":
        raise RuntimeError("Panel rollback did not restore the pre-update ACME state")
    if cert_before.read_text(encoding="utf-8") != "certificate-state-before-panel-update\n":
        raise RuntimeError("Panel rollback did not restore the pre-update certificate state")
    if acme_candidate_only.exists() or cert_candidate_only.exists():
        raise RuntimeError("Panel rollback left candidate-only ACME or certificate files")

    rolled_back_metadata = json.loads(update_metadata_path.read_text(encoding="utf-8"))
    if rolled_back_metadata.get("update_result") != "rolled-back":
        raise RuntimeError("Panel rollback did not finalize the pre-update backup metadata")
    safety_match = re.search(
        r"(?m)^Current-state safety snapshot retained: ([0-9]{8}T[0-9]{6}Z-x-ui-[0-9a-f]{8})$",
        rolled_back.stdout,
    )
    if not safety_match:
        raise RuntimeError("Panel rollback did not retain its pre-rollback safety snapshot")
    safety_id = safety_match.group(1)
    safety_metadata_path = backup_directory / f"{safety_id}.json"
    safety_archive_path = backup_directory / f"{safety_id}.tar.gz"
    safety_metadata = json.loads(safety_metadata_path.read_text(encoding="utf-8"))
    if (
        safety_metadata.get("reason") != "pre-rollback"
        or safety_metadata.get("image") != candidate_image
        or safety_metadata.get("service") != "x-ui"
    ):
        raise RuntimeError("Panel rollback safety snapshot metadata is incorrect")
    for path in (safety_metadata_path, safety_archive_path):
        if not path.is_file() or path.stat().st_mode & 0o777 != 0o600:
            raise RuntimeError(f"Panel rollback safety snapshot {path.name} is missing or not private")
    with tarfile.open(safety_archive_path, "r:gz") as archive:
        safety_db_file = archive.extractfile("runtime/3xui/x-ui.db")
        safety_acme_file = archive.extractfile("runtime/acme/ci-panel-release-rollback.txt")
        safety_cert_file = archive.extractfile("runtime/certs/ci-panel-release-rollback.txt")
        if safety_db_file is None or safety_acme_file is None or safety_cert_file is None:
            raise RuntimeError("Pre-rollback safety snapshot omitted panel runtime state")
        safety_db_path = checkout / "ci-panel-pre-rollback-verify.db"
        try:
            write_archived_sqlite_database(
                archive, "runtime/3xui/x-ui.db", safety_db_path
            )
            with sqlite_connection(
                f"file:{safety_db_path}?mode=ro", uri=True, timeout=5
            ) as db:
                safety_sentinel = db.execute(
                    "SELECT value FROM settings WHERE key = ?", (database_key,)
                ).fetchall()
            if safety_sentinel != [(database_candidate,)]:
                raise RuntimeError(
                    "Pre-rollback safety snapshot did not capture candidate SQLite state "
                    f"(found {safety_sentinel!r})"
                )
        finally:
            remove_sqlite_inspection_files(safety_db_path)
        if safety_acme_file.read().decode("utf-8") != "acme-state-created-by-panel-candidate\n":
            raise RuntimeError("Pre-rollback safety snapshot omitted candidate ACME state")
        if safety_cert_file.read().decode("utf-8") != "certificate-state-created-by-panel-candidate\n":
            raise RuntimeError("Pre-rollback safety snapshot omitted candidate certificate state")

    verified_backup = run(
        [
            sys.executable,
            str(checkout / "scripts" / "operations.py"),
            "backup-verify",
            update_backup_id,
        ],
        cwd=checkout,
        timeout=120,
        check=False,
    )
    if verified_backup.returncode != 0:
        raise RuntimeError("The pre-update rollback backup was not reusable after rollback")
    print("PASS: real 3x-ui update migrated the Compose-owned panel and preserved synthetic runtime data.")
    print("PASS: promotion changed only the x-ui lock and did not restart the panel.")
    print("PASS: real post-promotion rollback restored the baseline image, SQLite, ACME, certificates, and previous lock.")
    print("PASS: rollback retained a verified pre-rollback safety snapshot and the original pre-update backup.")


def assert_loopback_binding(container: dict, container_port: int, host_port: int) -> None:
    bindings = ((container.get("HostConfig") or {}).get("PortBindings") or {}).get(
        f"{container_port}/tcp"
    ) or []
    if not any(
        item.get("HostIp") == "127.0.0.1"
        and item.get("HostPort") == str(host_port)
        for item in bindings
    ):
        raise RuntimeError(
            f"{container.get('Name', 'Aether')} is not bound to the expected loopback port"
        )


@contextmanager
def sqlite_connection(*args, **kwargs):
    """Use SQLite's transaction context and always close the underlying connection."""
    connection = sqlite3.connect(*args, **kwargs)
    try:
        with connection:
            yield connection
    finally:
        connection.close()



def write_archived_sqlite_database(archive: tarfile.TarFile, member: str, destination: Path) -> None:
    """Inspect a SQLite backup with its WAL or rollback journal sidecar, when present."""
    database_file = archive.extractfile(member)
    if database_file is None:
        raise RuntimeError(f"Backup archive omitted {member}")
    destination.write_bytes(database_file.read())
    for suffix in ("-wal", "-journal"):
        try:
            sidecar = archive.extractfile(member + suffix)
        except KeyError:
            continue
        if sidecar is not None:
            destination.with_name(destination.name + suffix).write_bytes(sidecar.read())


def remove_sqlite_inspection_files(database_path: Path) -> None:
    database_path.unlink(missing_ok=True)
    for suffix in ("-wal", "-journal", "-shm"):
        database_path.with_name(database_path.name + suffix).unlink(missing_ok=True)

def wait_for_panel_health(checkout: Path, timeout: int = 120) -> str:
    command = [
        sys.executable,
        str(checkout / "scripts" / "operations.py"),
        "health",
        "x-ui",
    ]
    deadline = time.monotonic() + timeout
    last_output = "panel health check was not attempted"
    while time.monotonic() < deadline:
        result = run(command, cwd=checkout, timeout=30, check=False)
        if result.returncode == 0:
            return result.stdout
        last_output = result.stdout[-3000:]
        time.sleep(2)
    raise RuntimeError(f"Panel did not pass its full health contract:\n{last_output}")


def main() -> int:
    if os.geteuid() != 0:
        raise RuntimeError("Run this integration test with sudo on the ephemeral CI runner")

    panel_port, subscription_port, h2_port, psiphon_port = distinct_ports(4)
    ports = {
        "panel": panel_port,
        "subscription": subscription_port,
        "h2": h2_port,
        "psiphon": psiphon_port,
    }

    with tempfile.TemporaryDirectory(prefix="iran-stack-full-install-e2e-") as temporary:
        checkout = Path(temporary) / "checkout"
        prepare_isolated_checkout(checkout, ports)
        prepare_panel_release_fixture(checkout)
        compose = checkout / ".generated" / "compose.yaml"
        private_env = checkout / ".env"

        try:
            install = run(
                [
                    sys.executable,
                    str(checkout / "scripts" / "installer.py"),
                    "--all",
                ],
                cwd=checkout,
                input_text="DEPLOY h2, psiphon, panel\n",
                timeout=900,
                check=False,
            )
            if install.returncode != 0:
                panel_logs = run(
                    ["docker", "logs", "--tail", "80", "x-ui-panel"],
                    cwd=checkout,
                    check=False,
                ).stdout
                panel_logs = re.sub(
                    r"(?i)(username|password|token)(\\s*[:=]\\s*)\\S+",
                    r"\\1\\2[REDACTED]",
                    panel_logs,
                )
                raise RuntimeError(
                    f"installer.py --all exited with {install.returncode}:\\n"
                    f"{install.stdout[-5000:]}\\nPanel startup diagnostics:\\n{panel_logs[-5000:]}"
                )

            if not private_env.is_file():
                raise RuntimeError("Installer did not create the private .env file")
            if private_env.stat().st_mode & 0o777 != 0o600:
                raise RuntimeError("Installer did not restrict .env permissions to 0600")

            env_content = private_env.read_text(encoding="utf-8")
            match = re.search(r"(?m)^XUI_INIT_WEB_BASE_PATH=([A-Za-z0-9_-]+)$", env_content)
            if not match or len(match.group(1)) < 32:
                raise RuntimeError("Installer did not generate a valid private panel route")
            base_path = match.group(1)
            if base_path in install.stdout:
                raise RuntimeError("Installer unexpectedly printed the private panel route")

            sys.path.insert(0, str(checkout / "scripts"))
            import operations

            operations.ROOT = checkout
            operations.RUNTIME_DIR = checkout / "runtime"
            operations.BACKUP_DIR = checkout / "backups"
            operations.stack.ROOT = checkout
            operations.stack.INSTANCES_DIR = checkout / "aether" / "instances"
            operations.stack.RUNTIME_DIR = checkout / "runtime"

            for module, (container_name, container_port) in CONTAINERS.items():
                inspected = inspect_container(container_name)
                if not (inspected.get("State") or {}).get("Running"):
                    raise RuntimeError(f"{container_name} is not running")
                operations.validate_container_scope(container_name, inspected)
                labels = (inspected.get("Config") or {}).get("Labels") or {}
                working_dir = Path(
                    labels.get("com.docker.compose.project.working_dir", "")
                ).resolve()
                if working_dir != checkout.resolve():
                    raise RuntimeError(f"{container_name} belongs to a different checkout")
                assert_loopback_binding(inspected, container_port, ports[module])

            panel = inspect_container("x-ui-panel")
            if not (panel.get("State") or {}).get("Running"):
                raise RuntimeError("x-ui-panel is not running")
            operations.validate_container_scope("x-ui", panel, require_host_network=True)
            panel_labels = (panel.get("Config") or {}).get("Labels") or {}
            panel_working_dir = Path(
                panel_labels.get("com.docker.compose.project.working_dir", "")
            ).resolve()
            if panel_working_dir != checkout.resolve():
                raise RuntimeError("x-ui-panel belongs to a different checkout")

            database = checkout / "runtime" / "3xui" / "x-ui.db"
            try:
                with sqlite_connection(f"file:{database}?mode=ro", uri=True, timeout=5) as db:
                    rows = db.execute(
                        "SELECT value FROM settings WHERE key='subPort' ORDER BY id"
                    ).fetchall()
            except sqlite3.Error as exc:
                raise RuntimeError("Could not read the fresh panel subscription setting") from exc
            if len(rows) != 1 or str(rows[0][0]) != str(subscription_port):
                raise RuntimeError("Fresh panel database does not contain the selected subPort")

            deadline = time.monotonic() + 300
            for label, port in (("Aether h2", h2_port), ("Aether Psiphon", psiphon_port),
                                ("panel management", panel_port),
                                ("panel subscription", subscription_port)):
                while time.monotonic() < deadline:
                    try:
                        with socket.create_connection(("127.0.0.1", port), timeout=2):
                            break
                    except OSError:
                        time.sleep(2)
                else:
                    raise RuntimeError(f"{label} listener did not become ready")

            for service in ("aether-h2", "aether-psiphon"):
                wait_for_aether_health(checkout, service)

            status, detail = operations.panel_application_health(
                panel_port,
                subscription_port,
                database,
                base_path,
            )
            if status != "HEALTHY":
                raise RuntimeError(f"Panel application health returned {status}: {detail}")

            # Exercise the public panel backup/verify/restore CLI against the
            # real Compose-owned x-ui-panel. All fixture values are synthetic.
            panel_image = (panel.get("Config") or {}).get("Image")
            if not isinstance(panel_image, str) or "@sha256:" not in panel_image:
                raise RuntimeError("Fresh panel is not running a digest-pinned image")

            database_sentinel_key = "ci-manual-backup-sentinel"
            database_sentinel_original = "panel-database-before-manual-backup"
            database_sentinel_mutated = "panel-database-mutated-after-backup"
            acme_sentinel = checkout / "runtime" / "acme" / "ci-manual-backup.txt"
            cert_sentinel = checkout / "runtime" / "certs" / "ci-manual-backup.txt"
            acme_sentinel.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            cert_sentinel.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            acme_sentinel.write_text("acme-before-manual-backup\n", encoding="utf-8")
            cert_sentinel.write_text("certificate-before-manual-backup\n", encoding="utf-8")

            with sqlite_connection(database, timeout=10) as db:
                db.execute(
                    "INSERT INTO settings(key, value) VALUES (?, ?)",
                    (database_sentinel_key, database_sentinel_original),
                )
                db.commit()

            manual_backup = run(
                [
                    sys.executable,
                    str(checkout / "scripts" / "operations.py"),
                    "backup",
                    "x-ui",
                    "--yes",
                ],
                cwd=checkout,
                timeout=300,
                check=False,
            )
            if manual_backup.returncode != 0:
                raise RuntimeError(
                    f"Manual panel backup failed:\n{manual_backup.stdout[-8000:]}"
                )
            backup_match = re.search(
                r"(?m)^Backup created: ([0-9]{8}T[0-9]{6}Z-x-ui-[0-9a-f]{8})$",
                manual_backup.stdout,
            )
            if not backup_match:
                raise RuntimeError("Manual panel backup did not report a valid backup ID")
            manual_backup_id = backup_match.group(1)

            backup_directory = checkout / "backups"
            manual_metadata_path = backup_directory / f"{manual_backup_id}.json"
            manual_archive_path = backup_directory / f"{manual_backup_id}.tar.gz"
            manual_metadata_bytes = manual_metadata_path.read_bytes()
            manual_archive_bytes = manual_archive_path.read_bytes()
            manual_metadata = json.loads(manual_metadata_bytes.decode("utf-8"))
            if (
                manual_metadata.get("service") != "x-ui"
                or manual_metadata.get("reason") != "manual-backup"
                or manual_metadata.get("image") != panel_image
                or manual_metadata.get("restorable") is not True
                or manual_metadata.get("backup_id") != manual_backup_id
            ):
                raise RuntimeError("Manual panel backup metadata does not describe the running panel")
            if backup_directory.stat().st_mode & 0o777 != 0o700:
                raise RuntimeError("Panel backup directory is not private (mode 0700)")
            for path in (manual_metadata_path, manual_archive_path):
                if path.stat().st_mode & 0o777 != 0o600:
                    raise RuntimeError(f"Panel backup {path.name} is not private (mode 0600)")

            database_member = "runtime/3xui/x-ui.db"
            acme_member = "runtime/acme/ci-manual-backup.txt"
            cert_member = "runtime/certs/ci-manual-backup.txt"
            with tarfile.open(manual_archive_path, "r:gz") as archive:
                members = set(archive.getnames())
                for member in (database_member, acme_member, cert_member):
                    if member not in members:
                        raise RuntimeError(f"Manual panel backup omitted {member}")
                archived_db = archive.extractfile(database_member)
                archived_acme = archive.extractfile(acme_member)
                archived_cert = archive.extractfile(cert_member)
                if archived_db is None or archived_acme is None or archived_cert is None:
                    raise RuntimeError("Manual panel backup contains an unreadable required file")
                if archived_acme.read().decode("utf-8") != "acme-before-manual-backup\n":
                    raise RuntimeError("Manual panel backup did not preserve the ACME fixture")
                if archived_cert.read().decode("utf-8") != "certificate-before-manual-backup\n":
                    raise RuntimeError("Manual panel backup did not preserve the certificate fixture")
                archived_db_bytes = archived_db.read()

            extracted_db_path = checkout / "ci-manual-backup-verify.db"
            try:
                with tarfile.open(manual_archive_path, "r:gz") as archive:
                    write_archived_sqlite_database(archive, database_member, extracted_db_path)
                with sqlite_connection(
                    f"file:{extracted_db_path}?mode=ro", uri=True, timeout=5
                ) as archived_db_connection:
                    archived_sentinel = archived_db_connection.execute(
                        "SELECT value FROM settings WHERE key = ?",
                        (database_sentinel_key,),
                    ).fetchall()
                if archived_sentinel != [(database_sentinel_original,)]:
                    raise RuntimeError(
                        "Manual panel backup did not preserve the SQLite sentinel "
                        f"(found {archived_sentinel!r})"
                    )
            finally:
                remove_sqlite_inspection_files(extracted_db_path)

            verify_manual_backup = run(
                [
                    sys.executable,
                    str(checkout / "scripts" / "operations.py"),
                    "backup-verify",
                    manual_backup_id,
                ],
                cwd=checkout,
                timeout=120,
                check=False,
            )
            if (
                verify_manual_backup.returncode != 0
                or "checksum, archive structure and full payload verified" not in verify_manual_backup.stdout
            ):
                raise RuntimeError(
                    f"Manual panel backup verification failed:\n{verify_manual_backup.stdout[-5000:]}"
                )
            wait_for_panel_health(checkout)

            # Change the SQLite setting and both mounted external roots; also
            # create post-backup files that must disappear after restoration.
            with sqlite_connection(database, timeout=10) as db:
                db.execute(
                    "UPDATE settings SET value = ? WHERE key = ?",
                    (database_sentinel_mutated, database_sentinel_key),
                )
                db.commit()
            acme_sentinel.write_text("acme-mutated-after-backup\n", encoding="utf-8")
            cert_sentinel.write_text("certificate-mutated-after-backup\n", encoding="utf-8")
            acme_after_backup = checkout / "runtime" / "acme" / "ci-created-after-backup.txt"
            cert_after_backup = checkout / "runtime" / "certs" / "ci-created-after-backup.txt"
            acme_after_backup.write_text("remove after restore\n", encoding="utf-8")
            cert_after_backup.write_text("remove after restore\n", encoding="utf-8")

            manual_restore = run(
                [
                    sys.executable,
                    str(checkout / "scripts" / "operations.py"),
                    "restore-backup",
                    manual_backup_id,
                    "--yes",
                ],
                cwd=checkout,
                timeout=600,
                check=False,
            )
            if manual_restore.returncode != 0:
                raise RuntimeError(
                    f"Manual panel restore failed:\n{manual_restore.stdout[-10000:]}"
                )
            safety_match = re.search(
                r"(?m)^Pre-restore safety snapshot: ([0-9]{8}T[0-9]{6}Z-x-ui-[0-9a-f]{8})$",
                manual_restore.stdout,
            )
            if not safety_match:
                raise RuntimeError("Manual panel restore did not report its pre-restore safety snapshot")
            pre_restore_id = safety_match.group(1)

            restored_panel = inspect_container("x-ui-panel")
            if not (restored_panel.get("State") or {}).get("Running"):
                raise RuntimeError("Panel did not return to running state after manual restore")
            if (restored_panel.get("Config") or {}).get("Image") != panel_image:
                raise RuntimeError("Manual restore unexpectedly changed the panel image")
            wait_for_panel_health(checkout)
            with sqlite_connection(
                f"file:{database}?mode=ro", uri=True, timeout=5
            ) as db:
                restored_sentinel = db.execute(
                    "SELECT value FROM settings WHERE key = ?",
                    (database_sentinel_key,),
                ).fetchall()
            if restored_sentinel != [(database_sentinel_original,)]:
                raise RuntimeError("Manual panel restore did not recover the original SQLite sentinel")
            if acme_sentinel.read_text(encoding="utf-8") != "acme-before-manual-backup\n":
                raise RuntimeError("Manual panel restore did not recover the ACME state")
            if cert_sentinel.read_text(encoding="utf-8") != "certificate-before-manual-backup\n":
                raise RuntimeError("Manual panel restore did not recover the certificate state")
            if acme_after_backup.exists() or cert_after_backup.exists():
                raise RuntimeError("Manual panel restore left files created after the backup")

            pre_restore_metadata_path = backup_directory / f"{pre_restore_id}.json"
            pre_restore_archive_path = backup_directory / f"{pre_restore_id}.tar.gz"
            pre_restore_metadata = json.loads(
                pre_restore_metadata_path.read_text(encoding="utf-8")
            )
            if (
                pre_restore_metadata.get("service") != "x-ui"
                or pre_restore_metadata.get("reason") != "pre-restore"
                or pre_restore_metadata.get("image") != panel_image
                or pre_restore_metadata.get("restorable") is not True
            ):
                raise RuntimeError("Manual panel restore did not retain the expected safety snapshot")
            for path in (pre_restore_metadata_path, pre_restore_archive_path):
                if not path.is_file() or path.stat().st_mode & 0o777 != 0o600:
                    raise RuntimeError(f"Pre-restore panel safety backup {path.name} is missing or not private")

            with tarfile.open(pre_restore_archive_path, "r:gz") as archive:
                members = set(archive.getnames())
                for member in (database_member, acme_member, cert_member):
                    if member not in members:
                        raise RuntimeError(f"Pre-restore safety snapshot omitted {member}")
                safety_acme = archive.extractfile(acme_member)
                safety_cert = archive.extractfile(cert_member)
                safety_db = archive.extractfile(database_member)
                if safety_acme is None or safety_cert is None or safety_db is None:
                    raise RuntimeError("Pre-restore panel safety snapshot contains unreadable data")
                if safety_acme.read().decode("utf-8") != "acme-mutated-after-backup\n":
                    raise RuntimeError("Pre-restore safety snapshot omitted the mutated ACME state")
                if safety_cert.read().decode("utf-8") != "certificate-mutated-after-backup\n":
                    raise RuntimeError("Pre-restore safety snapshot omitted the mutated certificate state")
                safety_db_bytes = safety_db.read()

            safety_db_path = checkout / "ci-pre-restore-panel-verify.db"
            try:
                with tarfile.open(pre_restore_archive_path, "r:gz") as archive:
                    write_archived_sqlite_database(
                        archive, database_member, safety_db_path
                    )
                with sqlite_connection(
                    f"file:{safety_db_path}?mode=ro", uri=True, timeout=5
                ) as safety_db_connection:
                    safety_sentinel = safety_db_connection.execute(
                        "SELECT value FROM settings WHERE key = ?",
                        (database_sentinel_key,),
                    ).fetchall()
                if safety_sentinel != [(database_sentinel_mutated,)]:
                    raise RuntimeError(
                        "Pre-restore safety snapshot did not capture the mutated SQLite state "
                        f"(found {safety_sentinel!r})"
                    )
            finally:
                remove_sqlite_inspection_files(safety_db_path)

            if manual_metadata_path.read_bytes() != manual_metadata_bytes:
                raise RuntimeError("Manual panel restore unexpectedly modified the requested backup metadata")
            if manual_archive_path.read_bytes() != manual_archive_bytes:
                raise RuntimeError("Manual panel restore unexpectedly modified the requested archive")
            verify_after_restore = run(
                [
                    sys.executable,
                    str(checkout / "scripts" / "operations.py"),
                    "backup-verify",
                    manual_backup_id,
                ],
                cwd=checkout,
                timeout=120,
                check=False,
            )
            if verify_after_restore.returncode != 0:
                raise RuntimeError(
                    f"Manual panel backup was not reusable after restore:\n{verify_after_restore.stdout[-5000:]}"
                )

            exercise_real_panel_release_rollback(checkout, panel_image)

            print("PASS: installer --all deployed h2, Psiphon, and 3x-ui in one invocation.")
            print("PASS: all three containers belong to the isolated checkout and are running.")
            print("PASS: Aether ports are loopback-only; panel listeners and SQLite subPort are correct.")
            print("PASS: both Aether SOCKS5 HTTPS/WARP health contracts and panel HTTP route are healthy.")
            print("PASS: private .env has mode 0600 and its generated route was not printed.")
            print("PASS: real panel backup/verify/restore preserved SQLite, ACME, and certificate data.")
            print("PASS: pre-restore panel safety snapshot captured the changed state; original backup remained reusable.")
            return 0
        finally:
            if compose.is_file() and private_env.is_file():
                run(
                    [
                        "docker", "compose",
                        "--project-directory", str(checkout),
                        "--env-file", str(private_env),
                        "-f", str(compose),
                        "--profile", "panel",
                        "down", "--remove-orphans",
                    ],
                    cwd=checkout,
                    timeout=120,
                    check=False,
                )
            for container_name in ("aether-h2", "aether-psiphon", "x-ui-panel"):
                run(["docker", "rm", "--force", container_name], timeout=30, check=False)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        raise SystemExit(1)
