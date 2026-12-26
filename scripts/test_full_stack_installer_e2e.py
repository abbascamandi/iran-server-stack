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



def exercise_real_panel_promotion(checkout: Path, deployed_image: str) -> None:
    """Exercise the real release CLI against the healthy Compose-owned panel."""
    lock_path = checkout / "versions.lock.json"
    candidate_path = checkout / "versions.lock.candidate.json"
    active_lock = json.loads(lock_path.read_text(encoding="utf-8"))
    original_panel = active_lock["components"]["x-ui"]
    if original_panel.get("image") != deployed_image:
        raise RuntimeError("Installed panel image does not match the repository's locked candidate")
    aether_before = json.loads(json.dumps(active_lock["components"]["aether"]))

    repository = original_panel["repository"]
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
    baseline_lock_bytes = lock_path.read_bytes()

    candidate_lock = json.loads(json.dumps(active_lock))
    wrong_digest = "sha256:" + "0" * 64
    candidate_lock["components"]["x-ui"] = {
        **original_panel,
        "version": "v3.13.1",
        "digest": wrong_digest,
        "image": f"{repository}@{wrong_digest}",
        "release_url": "https://github.com/MHSanaei/3x-ui/releases/tag/v3.13.1",
    }
    candidate_path.write_text(
        json.dumps(candidate_lock, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    command = [
        sys.executable,
        str(checkout / "scripts" / "releases.py"),
        "promote",
        "x-ui",
    ]
    rejected = run(
        command,
        cwd=checkout,
        input_text="PROMOTE x-ui\n",
        timeout=180,
        check=False,
    )
    if rejected.returncode != 2 or "x-ui-panel is not running the candidate image" not in rejected.stdout:
        raise RuntimeError(
            "Real panel promotion did not reject a candidate image that was not deployed:\n"
            f"{rejected.stdout[-5000:]}"
        )
    if lock_path.read_bytes() != baseline_lock_bytes:
        raise RuntimeError("Rejected panel promotion unexpectedly changed the active lock")

    candidate_path.write_text(
        json.dumps(
            {**candidate_lock, "components": {
                **candidate_lock["components"], "x-ui": original_panel
            }},
            ensure_ascii=False,
            indent=2,
        ) + "\n",
        encoding="utf-8",
    )
    candidate_bytes = candidate_path.read_bytes()

    before_container = inspect_container("x-ui-panel")
    before_state = before_container.get("State") or {}
    before_signature = (
        before_container.get("Id"),
        before_state.get("StartedAt"),
        before_container.get("RestartCount"),
        (before_container.get("Config") or {}).get("Image"),
    )

    promoted = run(
        command,
        cwd=checkout,
        input_text="PROMOTE x-ui\n",
        timeout=180,
        check=False,
    )
    if promoted.returncode != 0:
        raise RuntimeError(f"Real 3x-ui candidate promotion failed:\n{promoted.stdout[-8000:]}")
    if "Promoted x-ui v3.13.0 in versions.lock.json." not in promoted.stdout:
        raise RuntimeError("Real panel promotion did not report the expected lock update")
    if "No containers were started, stopped, pulled, or changed." not in promoted.stdout:
        raise RuntimeError("Promotion did not confirm its lock-only behavior")

    promoted_lock = json.loads(lock_path.read_text(encoding="utf-8"))
    if promoted_lock["components"]["x-ui"] != original_panel:
        raise RuntimeError("Promotion did not write the deployed panel candidate to the active lock")
    if promoted_lock["components"]["aether"] != aether_before:
        raise RuntimeError("Panel promotion unexpectedly changed the Aether lock")
    if candidate_path.read_bytes() != candidate_bytes:
        raise RuntimeError("Panel promotion unexpectedly modified the candidate lock")

    after_container = inspect_container("x-ui-panel")
    after_state = after_container.get("State") or {}
    after_signature = (
        after_container.get("Id"),
        after_state.get("StartedAt"),
        after_container.get("RestartCount"),
        (after_container.get("Config") or {}).get("Image"),
    )
    if after_signature != before_signature:
        raise RuntimeError("Panel promotion unexpectedly restarted or changed the running container")

    print("PASS: real releases.py promotion rejected an undeployed panel candidate without changing the lock.")
    print("PASS: real releases.py promotion verified the healthy Compose-owned candidate and updated only the x-ui lock.")
    print("PASS: panel promotion left the running container, Aether lock, and candidate file unchanged.")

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
                raise RuntimeError(
                    f"installer.py --all exited with {install.returncode}:\n"
                    f"{install.stdout[-8000:]}"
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
                health = run(
                    [
                        sys.executable,
                        str(checkout / "scripts" / "operations.py"),
                        "health",
                        service,
                    ],
                    cwd=checkout,
                    timeout=180,
                    check=False,
                )
                if health.returncode != 0:
                    raise RuntimeError(
                        f"{service} end-to-end health check failed:\n{health.stdout[-6000:]}"
                    )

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
            extracted_db_path.write_bytes(archived_db_bytes)
            try:
                with sqlite_connection(
                    f"file:{extracted_db_path}?mode=ro", uri=True, timeout=5
                ) as archived_db_connection:
                    archived_sentinel = archived_db_connection.execute(
                        "SELECT value FROM settings WHERE key = ?",
                        (database_sentinel_key,),
                    ).fetchall()
                if archived_sentinel != [(database_sentinel_original,)]:
                    raise RuntimeError("Manual panel backup did not preserve the SQLite sentinel")
            finally:
                extracted_db_path.unlink(missing_ok=True)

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
                or "checksum and gzip/tar readability verified" not in verify_manual_backup.stdout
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
            safety_db_path.write_bytes(safety_db_bytes)
            try:
                with sqlite_connection(
                    f"file:{safety_db_path}?mode=ro", uri=True, timeout=5
                ) as safety_db_connection:
                    safety_sentinel = safety_db_connection.execute(
                        "SELECT value FROM settings WHERE key = ?",
                        (database_sentinel_key,),
                    ).fetchall()
                if safety_sentinel != [(database_sentinel_mutated,)]:
                    raise RuntimeError("Pre-restore safety snapshot did not capture the mutated SQLite state")
            finally:
                safety_db_path.unlink(missing_ok=True)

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

            exercise_real_panel_promotion(checkout, panel_image)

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
