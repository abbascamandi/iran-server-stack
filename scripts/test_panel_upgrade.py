#!/usr/bin/env python3
"""Exercise a real 3x-ui SQLite upgrade and rollback on an ephemeral Docker runtime.

Only synthetic data is used. The baseline and candidate containers are isolated
from production and all runtime files live in a TemporaryDirectory.
"""
from __future__ import annotations

import json
import os
import secrets
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import operations  # noqa: E402
import panel_settings  # noqa: E402
import stack  # noqa: E402

REPOSITORY = stack.load_lock()["components"]["x-ui"]["repository"]
BASELINE_IMAGE_DIGEST = "sha256:1628adbd9bed680d25d6f714bef4a20f132105f4612ea294952f6665dad32e5b"
CANDIDATE = stack.load_lock()["components"]["x-ui"]
PANEL_PORT = 2053
SUB_PORT = 18443
STARTUP_TIMEOUT = 120
SENTINEL_KEY = "iran_server_stack_upgrade_test"
SENTINEL_VALUE = "synthetic-data-must-survive-upgrade-and-rollback"


def run(command: list[str], *, check: bool = True, timeout: int = 90) -> str:
    result = subprocess.run(command, text=True, capture_output=True, check=False, timeout=timeout)
    if check and result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip().splitlines()
        raise RuntimeError(f"Command failed ({result.returncode}): {' '.join(command[:3])}: {detail[-1][:240] if detail else 'no detail'}")
    return result.stdout.strip()


def host_port(container_name: str, port: int) -> int:
    value = run(["docker", "port", container_name, f"{port}/tcp"]).splitlines()[0]
    return int(value.rsplit(":", 1)[1])


def tcp_open(port: int, timeout: float = 1.5) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def wait_for_panel(name: str, db_path: Path, deadline: float) -> tuple[int, int]:
    while time.monotonic() < deadline:
        state = run(["docker", "inspect", "--format", "{{.State.Running}}", name], check=False)
        if state != "true":
            # Container startup may print generated credentials; never forward logs to CI.
            raise RuntimeError("3x-ui container exited during startup (container logs intentionally suppressed)")
        try:
            management = host_port(name, PANEL_PORT)
            subscription = host_port(name, SUB_PORT)
        except (RuntimeError, IndexError, ValueError):
            time.sleep(2)
            continue
        if db_path.is_file() and tcp_open(management) and tcp_open(subscription):
            return management, subscription
        time.sleep(2)
    raise RuntimeError("3x-ui did not expose both listeners before the startup timeout")


def start_panel(name: str, image: str, runtime: Path, *, base_path: str | None = None) -> tuple[int, int]:
    args = [
        "docker", "run", "--detach", "--name", name,
        "--publish", "127.0.0.1::2053/tcp",
        "--publish", "127.0.0.1::18443/tcp",
        "--volume", f"{runtime / '3xui'}:/etc/x-ui",
        "--volume", f"{runtime / 'acme'}:/root/.acme.sh",
        "--volume", f"{runtime / 'certs'}:/root/cert",
        "--env", "XUI_PORT=2053",
        "--env", "TZ=UTC",
        "--env", "XUI_ENABLE_FAIL2BAN=false",
    ]
    if base_path:
        args += ["--env", f"XUI_INIT_WEB_BASE_PATH={base_path}"]
    args.append(image)
    run(args, timeout=60)
    return wait_for_panel(name, runtime / "3xui" / "x-ui.db", time.monotonic() + STARTUP_TIMEOUT)


def stop_panel(name: str) -> None:
    run(["docker", "stop", "--time", "20", name], timeout=35)


def verify_database(db_path: Path, *, expect_sentinel: bool = True) -> None:
    with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=10) as connection:
        integrity = connection.execute("PRAGMA integrity_check").fetchone()
        if not integrity or integrity[0] != "ok":
            raise RuntimeError("SQLite integrity_check failed")
        rows = connection.execute(
            "SELECT value FROM settings WHERE key = ?", (SENTINEL_KEY,)
        ).fetchall()
        if expect_sentinel and rows != [(SENTINEL_VALUE,)]:
            raise RuntimeError("Synthetic settings sentinel was lost or changed")
        ports = connection.execute(
            "SELECT value FROM settings WHERE key = 'subPort' ORDER BY id"
        ).fetchall()
        if ports != [(str(SUB_PORT),)]:
            raise RuntimeError("subPort changed or became ambiguous during migration")



def read_private_base_path(db_path: Path) -> str:
    with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=10) as connection:
        rows = connection.execute(
            "SELECT value FROM settings WHERE key = 'webBasePath' ORDER BY id"
        ).fetchall()
    if len(rows) != 1 or not isinstance(rows[0][0], str):
        raise RuntimeError("Could not read one private panel base path from the synthetic database")
    value = rows[0][0].strip("/")
    if len(value) < 32 or any(ch not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-" for ch in value):
        raise RuntimeError("Synthetic panel database contains an invalid private base path")
    return value


def seed_sentinel(db_path: Path) -> None:
    with sqlite3.connect(db_path, timeout=10) as connection:
        connection.execute(
            "INSERT INTO settings(key, value) VALUES (?, ?)",
            (SENTINEL_KEY, SENTINEL_VALUE),
        )
        connection.commit()


def main() -> int:
    if CANDIDATE.get("version") != "v3.12.0":
        raise RuntimeError("This migration fixture is specifically validated for v3.11.0 -> v3.12.0")
    if not CANDIDATE.get("image", "").startswith(REPOSITORY + "@sha256:"):
        raise RuntimeError("Candidate image must be digest-pinned in versions.lock.json")

    baseline_image = f"{REPOSITORY}@{BASELINE_IMAGE_DIGEST}"
    candidate_image = CANDIDATE["image"]
    run(["docker", "pull", baseline_image], timeout=300)
    run(["docker", "pull", candidate_image], timeout=300)

    with tempfile.TemporaryDirectory(prefix="xui-upgrade-rollback-") as temporary:
        root = Path(temporary)
        runtime = root / "runtime"
        for name in ("3xui", "acme", "certs"):
            (runtime / name).mkdir(mode=0o700, parents=True)
        db_path = runtime / "3xui" / "x-ui.db"
        panel_settings.ensure_subscription_port(db_path, SUB_PORT)

        (runtime / "acme" / "upgrade-fixture.txt").write_text("acme-before-upgrade", encoding="utf-8")
        (runtime / "certs" / "upgrade-fixture.txt").write_text("certificate-before-upgrade", encoding="utf-8")

        # Redirect the production snapshot/restore implementation to disposable paths.
        operations.ROOT = root
        operations.RUNTIME_DIR = runtime
        operations.BACKUP_DIR = root / "backups"

        initial_base_path = secrets.token_urlsafe(36)
        baseline_name = f"xui-upgrade-baseline-{os.getpid()}"
        candidate_name = f"xui-upgrade-candidate-{os.getpid()}"
        try:
            start_panel(baseline_name, baseline_image, runtime, base_path=initial_base_path)
            stop_panel(baseline_name)
            private_path = read_private_base_path(db_path)
            seed_sentinel(db_path)
            verify_database(db_path)
            before = operations.create_snapshot("x-ui", baseline_image, "pre-update")
            print("PASS: baseline v3.11.0 started and a consistent pre-update snapshot was created.")

            # Simulate changes after backup so rollback must restore all three roots.
            (runtime / "acme" / "upgrade-fixture.txt").write_text("changed-by-candidate", encoding="utf-8")
            (runtime / "certs" / "upgrade-fixture.txt").write_text("changed-by-candidate", encoding="utf-8")

            management_port, subscription_port = start_panel(
                candidate_name, candidate_image, runtime, base_path=private_path
            )
            status, detail = operations.panel_application_health(
                PANEL_PORT, SUB_PORT, db_path, private_path,
                panel_probe_port=management_port,
                subscription_probe_port=subscription_port,
            )
            if status != "HEALTHY":
                raise RuntimeError(f"Candidate health check failed: {status}: {detail}")
            stop_panel(candidate_name)
            verify_database(db_path)
            print("PASS: v3.12.0 migrated the v3.11.0 database; SQLite integrity and synthetic data survived.")

            # Restore both the old database and ACME/certificate roots, then boot the old image.
            operations.create_snapshot("x-ui", candidate_image, "pre-rollback")
            operations.restore_snapshot(before["backup_id"])
            if (runtime / "acme" / "upgrade-fixture.txt").read_text(encoding="utf-8") != "acme-before-upgrade":
                raise RuntimeError("ACME state was not restored from the pre-update snapshot")
            if (runtime / "certs" / "upgrade-fixture.txt").read_text(encoding="utf-8") != "certificate-before-upgrade":
                raise RuntimeError("Certificate state was not restored from the pre-update snapshot")

            rollback_name = f"xui-upgrade-rollback-{os.getpid()}"
            start_panel(rollback_name, baseline_image, runtime, base_path=private_path)
            stop_panel(rollback_name)
            verify_database(db_path)
            print("PASS: rollback restored the old database, ACME state, certificates, and v3.11.0 startup.")
            print("PASS: all test data was synthetic and confined to a temporary directory.")
            return 0
        finally:
            for name in (baseline_name, candidate_name, f"xui-upgrade-rollback-{os.getpid()}"):
                subprocess.run(["docker", "rm", "--force", name], text=True, capture_output=True, check=False, timeout=30)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        raise SystemExit(1)
