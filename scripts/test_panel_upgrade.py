#!/usr/bin/env python3
"""Exercise a real 3x-ui SQLite upgrade and rollback on an ephemeral Docker runtime.

Only synthetic data is used. The baseline and candidate containers are isolated
from production and all runtime files live in a TemporaryDirectory.
"""
from __future__ import annotations

import base64
import contextlib
import hashlib
import io
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import operations  # noqa: E402
import panel_settings  # noqa: E402
import stack  # noqa: E402

REPOSITORY = stack.load_lock()["components"]["x-ui"]["repository"]
BASELINE_VERSION = "v3.12.0"
BASELINE_IMAGE_DIGEST = "sha256:5c7afa4188dcc2220b3f8a19993b0a8c8f9ff1804803259d3dad2595bc7c9ed5"
CANDIDATE_VERSION = "v3.13.5"
CANDIDATE_IMAGE_DIGEST = "sha256:aff6305dcc8531dbb0dd2b54f45613f0555c5dcc70f803d91a7fad778f235702"
PANEL_PORT = 2053
SUB_PORT = 18443
STARTUP_TIMEOUT = 120
SENTINEL_KEY = "iran_server_stack_upgrade_test"
SENTINEL_VALUE = "synthetic-data-must-survive-upgrade-and-rollback"
SUBSCRIPTION_INBOUND_ID = 47003
SUBSCRIPTION_CLIENT_ID = 47004
SUBSCRIPTION_CLIENT_EMAIL = "ci-migrated-subscription-client@example.invalid"
SUBSCRIPTION_CLIENT_UUID = "00000000-0000-4000-8000-000000004704"
SUBSCRIPTION_ID = "ci-migrated-subscription-id"
SUBSCRIPTION_INBOUND_PORT = 62001
SUBSCRIPTION_HOST = "203.0.113.10"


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


def panel_schema_ready(db_path: Path) -> bool:
    """Wait for startup migrations, not merely an early-opened TCP listener."""
    if not db_path.is_file():
        return False
    required = {
        "settings": {"id", "key", "value"},
        "inbounds": {"id", "remark", "port", "protocol", "tag", "enable"},
        "clients": {"id", "email", "sub_id", "uuid", "enable", "comment"},
        # v3.12.0 baseline schema; v3.13.5 adds its incarnation column later.
        "client_inbounds": {"client_id", "inbound_id", "flow_override", "created_at"},
    }
    try:
        with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2) as connection:
            for table, expected in required.items():
                exists = connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
                    (table,),
                ).fetchone()
                if not exists or not expected.issubset(table_columns(connection, table)):
                    return False
    except sqlite3.Error:
        return False
    return True


def wait_for_panel(name: str, db_path: Path, deadline: float) -> tuple[int, int]:
    while time.monotonic() < deadline:
        state = run(["docker", "inspect", "--format", "{{.State.Running}}", name], check=False)
        if state != "true":
            logs = run(["docker", "logs", "--tail", "60", name], check=False)
            logs = re.sub(r"(?i)(username|password|token)(\s*[:=]\s*)\S+", r"\1\2[REDACTED]", logs)
            raise RuntimeError(f"3x-ui container exited during startup:\n{logs[-4000:]}")
        try:
            management = host_port(name, PANEL_PORT)
            subscription = host_port(name, SUB_PORT)
        except (RuntimeError, IndexError, ValueError):
            time.sleep(2)
            continue
        # 3x-ui can bind its listeners before all AutoMigrate work has finished.
        # Do not snapshot or seed the DB until the tables used by the fixtures exist.
        if tcp_open(management) and tcp_open(subscription) and panel_schema_ready(db_path):
            return management, subscription
        time.sleep(2)
    raise RuntimeError("3x-ui listeners and required database schema did not become ready before the startup timeout")


def start_panel(name: str, image: str, runtime: Path, *, database_read_only: bool = False) -> tuple[int, int]:
    args = [
        "docker", "run", "--detach", "--name", name,
        "--publish", "127.0.0.1::2053/tcp",
        "--publish", "127.0.0.1::18443/tcp",
        "--entrypoint", "/bin/sh",
        "--volume", f"{ROOT / 'x-ui' / 'docker-entrypoint-wrapper.sh'}:/usr/local/bin/iran-stack-entrypoint.sh:ro",
        "--volume", f"{ROOT / 'x-ui' / 'panel-ip-renewal.sh'}:/usr/local/sbin/panel-ip-renewal.sh:ro",
        "--volume", f"{runtime / '3xui'}:/etc/x-ui" + (":ro" if database_read_only else ""),
        "--volume", f"{runtime / '3xui-crontabs'}:/etc/crontabs",
        "--volume", f"{runtime / 'acme'}:/root/.acme.sh",
        "--volume", f"{runtime / 'certs'}:/root/cert",
        "--env", "XUI_PORT=2053",
        "--env", "TZ=UTC",
        "--env", "XUI_ENABLE_FAIL2BAN=false",
    ]
    args.extend([image, "/usr/local/bin/iran-stack-entrypoint.sh"])
    run(args, timeout=60)
    return wait_for_panel(name, runtime / "3xui" / "x-ui.db", time.monotonic() + STARTUP_TIMEOUT)



def make_runtime_readable(runtime: Path, image: str) -> None:
    """Normalize permissions on disposable container-owned files for host-side snapshotting."""
    run([
        "docker", "run", "--rm", "--user", "0:0",
        "--volume", f"{runtime}:/data",
        "--entrypoint", "/bin/sh", image,
        "-c", "chmod -R a+rX /data",
    ], timeout=90)


def stop_panel(name: str) -> None:
    run(["docker", "stop", "--time", "20", name], timeout=35)



def table_columns(connection: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in connection.execute('PRAGMA table_info("' + table + '")')}


def insert_fixture_row(connection: sqlite3.Connection, table: str, values: dict[str, object]) -> None:
    columns = table_columns(connection, table)
    selected = {key: value for key, value in values.items() if key in columns}
    if not selected:
        objects = connection.execute(
            "SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name"
        ).fetchall()
        schema = "; ".join(
            f"{kind}:{name}={sql or '<no SQL>'}" for kind, name, sql in objects
        )
        raise RuntimeError(
            f"Synthetic fixture table {table} has no expected columns; "
            f"available SQLite objects: {schema or '<none>'}"
        )
    names = ", ".join('"' + name + '"' for name in selected)
    placeholders = ", ".join("?" for _ in selected)
    connection.execute(
        'INSERT INTO "' + table + '" (' + names + ') VALUES (' + placeholders + ')',
        tuple(selected.values()),
    )


def seed_synthetic_inbound_and_client(db_path: Path) -> None:
    """Add disabled, non-routable synthetic records using the initialized v3.12 schema."""
    with sqlite3.connect(db_path, timeout=10) as connection:
        insert_fixture_row(connection, "inbounds", {
            "id": 47001, "user_id": 1, "up": 0, "down": 0, "total": 0,
            "remark": "CI synthetic migration inbound", "sub_sort_index": 1,
            "exclude_from_sub": 0, "enable": 0, "expiry_time": 0,
            "traffic_reset": "never", "traffic_reset_day": 1,
            "last_traffic_reset_time": 0, "listen": "127.0.0.1", "port": 0,
            "protocol": "vless",
            "settings": '{"clients":[],"decryption":"none"}',
            "stream_settings": '{"network":"tcp","security":"none"}',
            "tag": "ci-synthetic-upgrade-inbound", "sniffing": '{"enabled":false}',
            "share_addr_strategy": "node", "share_addr": "", "disable_flow": 0,
            "origin_node_guid": "",
        })
        insert_fixture_row(connection, "clients", {
            "id": 47002, "email": "ci-upgrade-client@example.invalid",
            "sub_id": "ci-upgrade-subscription-id",
            "uuid": "00000000-0000-4000-8000-000000004702",
            "enable": 1, "total_gb": 0, "expiry_time": 0, "limit_ip": 0,
            "traffic_reset": "never", "traffic_reset_day": 1,
            "comment": "Synthetic CI fixture; not a real user",
            "sync_orphaned_at": 0, "sync_orphaned_by": 0,
        })
        insert_fixture_row(connection, "client_inbounds", {
            "client_id": 47002, "inbound_id": 47001, "flow_override": "",
        })
        # Keep the disabled port-0 migration sentinel above, and add a separate
        # enabled VLESS fixture for the candidate's actual subscription routes.
        insert_fixture_row(connection, "inbounds", {
            "id": SUBSCRIPTION_INBOUND_ID, "user_id": 1, "up": 0, "down": 0,
            "total": 0, "remark": "CI migrated subscription inbound",
            "sub_sort_index": 2, "exclude_from_sub": 0, "enable": 1,
            "expiry_time": 0, "traffic_reset": "never", "traffic_reset_day": 1,
            "last_traffic_reset_time": 0, "listen": "",
            "port": SUBSCRIPTION_INBOUND_PORT, "protocol": "vless",
            "settings": json.dumps({
                "clients": [{
                    "id": SUBSCRIPTION_CLIENT_UUID,
                    "email": SUBSCRIPTION_CLIENT_EMAIL,
                    "flow": "",
                }],
                "decryption": "none",
            }),
            "stream_settings": '{"network":"tcp","security":"none"}',
            "tag": "ci-migrated-subscription-inbound",
            "sniffing": '{"enabled":false}',
            "share_addr_strategy": "custom", "share_addr": SUBSCRIPTION_HOST, "disable_flow": 0,
            "origin_node_guid": "",
        })
        insert_fixture_row(connection, "clients", {
            "id": SUBSCRIPTION_CLIENT_ID,
            "email": SUBSCRIPTION_CLIENT_EMAIL,
            "sub_id": SUBSCRIPTION_ID,
            "uuid": SUBSCRIPTION_CLIENT_UUID,
            "enable": 1, "total_gb": 0, "expiry_time": 0, "limit_ip": 0,
            "traffic_reset": "never", "traffic_reset_day": 1,
            "comment": "Synthetic CI subscription fixture; not a real user",
            "sync_orphaned_at": 0, "sync_orphaned_by": 0,
        })
        insert_fixture_row(connection, "client_inbounds", {
            "client_id": SUBSCRIPTION_CLIENT_ID,
            "inbound_id": SUBSCRIPTION_INBOUND_ID,
            "flow_override": "",
        })
        # Subscription routes and paths are read once during panel startup.
        # Persist the expected defaults explicitly rather than relying on
        # SettingService fallback values that may not have database rows yet.
        for key, value in (
            ("subEnable", "true"),
            ("subJsonEnable", "true"),
            ("subPath", "/sub/"),
            ("subJsonPath", "/json/"),
        ):
            updated = connection.execute(
                "UPDATE settings SET value = ? WHERE key = ?", (value, key)
            ).rowcount
            if updated == 0:
                connection.execute(
                    "INSERT INTO settings(key, value) VALUES (?, ?)", (key, value)
                )
        connection.commit()


def verify_synthetic_inbound_and_client(connection: sqlite3.Connection) -> None:
    inbound = connection.execute(
        "SELECT remark, port, protocol, tag, enable FROM inbounds WHERE id = 47001"
    ).fetchone()
    if inbound != ("CI synthetic migration inbound", 0, "vless", "ci-synthetic-upgrade-inbound", 0):
        raise RuntimeError("Synthetic inbound was lost or changed during migration/rollback")
    client = connection.execute(
        "SELECT email, sub_id, uuid, enable, comment FROM clients WHERE id = 47002"
    ).fetchone()
    if client != (
        "ci-upgrade-client@example.invalid", "ci-upgrade-subscription-id",
        "00000000-0000-4000-8000-000000004702", 1,
        "Synthetic CI fixture; not a real user",
    ):
        raise RuntimeError("Synthetic client was lost or changed during migration/rollback")
    relation = connection.execute(
        "SELECT client_id, inbound_id FROM client_inbounds WHERE client_id = 47002 AND inbound_id = 47001"
    ).fetchall()
    if relation != [(47002, 47001)]:
        raise RuntimeError("Synthetic client-to-inbound association was lost")

    subscription_inbound = connection.execute(
        "SELECT remark, port, protocol, tag, enable FROM inbounds WHERE id = ?",
        (SUBSCRIPTION_INBOUND_ID,),
    ).fetchone()
    if subscription_inbound != (
        "CI migrated subscription inbound", SUBSCRIPTION_INBOUND_PORT, "vless",
        "ci-migrated-subscription-inbound", 1,
    ):
        raise RuntimeError("Enabled subscription inbound was lost or changed during migration/rollback")
    subscription_client = connection.execute(
        "SELECT email, sub_id, uuid, enable FROM clients WHERE id = ?",
        (SUBSCRIPTION_CLIENT_ID,),
    ).fetchone()
    if subscription_client != (
        SUBSCRIPTION_CLIENT_EMAIL, SUBSCRIPTION_ID, SUBSCRIPTION_CLIENT_UUID, 1,
    ):
        raise RuntimeError("Synthetic subscription client was lost or changed during migration/rollback")
    subscription_relation = connection.execute(
        "SELECT client_id, inbound_id FROM client_inbounds WHERE client_id = ? AND inbound_id = ?",
        (SUBSCRIPTION_CLIENT_ID, SUBSCRIPTION_INBOUND_ID),
    ).fetchall()
    if subscription_relation != [(SUBSCRIPTION_CLIENT_ID, SUBSCRIPTION_INBOUND_ID)]:
        raise RuntimeError("Migrated subscription client-to-inbound association was lost")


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
        if expect_sentinel:
            verify_synthetic_inbound_and_client(connection)
            settings = dict(connection.execute(
                "SELECT key, value FROM settings WHERE key IN ('subEnable', 'subJsonEnable', 'subPath', 'subJsonPath')"
            ).fetchall())
            if settings.get("subEnable") != "true" or settings.get("subJsonEnable") != "true":
                raise RuntimeError("Synthetic subscription HTTP endpoints are not enabled in the migrated panel settings")
            if settings.get("subPath") != "/sub/" or settings.get("subJsonPath") != "/json/":
                raise RuntimeError("Migrated panel subscription paths differ from the expected defaults")
            matched = connection.execute(
                """SELECT inbounds.id FROM inbounds
                   JOIN client_inbounds ON client_inbounds.inbound_id = inbounds.id
                   JOIN clients ON clients.id = client_inbounds.client_id
                   WHERE clients.sub_id = ? AND inbounds.enable = 1
                     AND inbounds.protocol = 'vless'""",
                (SUBSCRIPTION_ID,),
            ).fetchall()
            if matched != [(SUBSCRIPTION_INBOUND_ID,)]:
                raise RuntimeError("SQLite subscription lookup does not resolve the synthetic VLESS inbound")


def verify_migrated_subscription(subscription_port: int) -> None:
    """Fetch raw and JSON subscriptions from the candidate using migrated SQLite rows."""
    def fetch(path: str) -> bytes:
        request = urllib.request.Request(
            f"http://127.0.0.1:{subscription_port}{path}",
            headers={
                "Host": "127.0.0.1",
                "User-Agent": "iran-server-stack-ci/1.0",
            },
        )
        deadline = time.monotonic() + 30
        last_error: OSError | None = None
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(request, timeout=5) as response:
                    if response.status != 200:
                        raise RuntimeError(f"Subscription endpoint returned HTTP {response.status}")
                    return response.read()
            except urllib.error.HTTPError as exc:
                raise RuntimeError(f"Subscription endpoint {path} returned HTTP {exc.code}") from None
            except (urllib.error.URLError, OSError) as exc:
                last_error = exc if isinstance(exc, OSError) else OSError(str(exc.reason))
                time.sleep(1)
        raise RuntimeError(
            f"Subscription endpoint did not become ready within 30 seconds: {last_error}"
        ) from None

    raw_body = fetch(f"/sub/{SUBSCRIPTION_ID}")
    try:
        raw_text = base64.b64decode(raw_body, validate=True).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        raise RuntimeError("Migrated raw subscription was not valid base64-encoded UTF-8") from None
    expected_link = (
        f"vless://{SUBSCRIPTION_CLIENT_UUID}@{SUBSCRIPTION_HOST}:"
        f"{SUBSCRIPTION_INBOUND_PORT}"
    )
    if expected_link not in raw_text:
        raise RuntimeError("Raw subscription did not contain the migrated VLESS client and inbound")

    json_body = fetch(f"/json/{SUBSCRIPTION_ID}")
    try:
        parsed = json.loads(json_body)
    except (ValueError, UnicodeDecodeError):
        raise RuntimeError("Migrated JSON subscription endpoint did not return valid JSON") from None
    if not isinstance(parsed, dict) or not isinstance(parsed.get("outbounds"), list):
        raise RuntimeError("Migrated JSON subscription did not contain an outbounds array")
    serialized = json.dumps(parsed, sort_keys=True)
    if (
        SUBSCRIPTION_CLIENT_UUID not in serialized
        or SUBSCRIPTION_HOST not in serialized
        or str(SUBSCRIPTION_INBOUND_PORT) not in serialized
    ):
        raise RuntimeError("JSON subscription did not contain the migrated VLESS client and inbound")
    print("PASS: candidate HTTP subscription endpoints rendered the migrated SQLite VLESS client/inbound as raw and JSON subscriptions.")


def seed_sentinel(db_path: Path) -> None:
    with sqlite3.connect(db_path, timeout=10) as connection:
        connection.execute(
            "INSERT INTO settings(key, value) VALUES (?, ?)",
            (SENTINEL_KEY, SENTINEL_VALUE),
        )
        connection.commit()


def main() -> int:
    baseline_image = f"{REPOSITORY}@{BASELINE_IMAGE_DIGEST}"
    candidate_image = f"{REPOSITORY}@{CANDIDATE_IMAGE_DIGEST}"
    if "@sha256:" not in baseline_image or "@sha256:" not in candidate_image:
        raise RuntimeError("Baseline and candidate images must be digest-pinned")
    run(["docker", "pull", baseline_image], timeout=300)
    run(["docker", "pull", candidate_image], timeout=300)

    with tempfile.TemporaryDirectory(prefix="xui-upgrade-rollback-") as temporary:
        root = Path(temporary)
        runtime = root / "runtime"
        for name in ("3xui", "3xui-crontabs", "acme", "certs"):
            (runtime / name).mkdir(mode=0o700, parents=True)
        cron_file = runtime / "3xui-crontabs" / "root"
        cron_file.write_text(stack.PANEL_ROOT_CRONTAB, encoding="utf-8")
        cron_file.chmod(0o600)
        db_path = runtime / "3xui" / "x-ui.db"
        panel_settings.ensure_subscription_port(db_path, SUB_PORT)
        (runtime / "acme" / "upgrade-fixture.txt").write_text("acme-before-upgrade", encoding="utf-8")
        (runtime / "certs" / "upgrade-fixture.txt").write_text("certificate-before-upgrade", encoding="utf-8")

        # Redirect the production snapshot/restore implementation to disposable paths.
        operations.ROOT = root
        operations.RUNTIME_DIR = runtime
        operations.BACKUP_DIR = root / "backups"

        baseline_name = f"xui-upgrade-baseline-{os.getpid()}"
        candidate_name = f"xui-upgrade-candidate-{os.getpid()}"
        try:
            start_panel(baseline_name, baseline_image, runtime)
            stop_panel(baseline_name)
            seed_sentinel(db_path)
            seed_synthetic_inbound_and_client(db_path)
            verify_database(db_path)
            before = operations.create_snapshot("x-ui", baseline_image, "pre-update")
            print(f"PASS: baseline {BASELINE_VERSION} started and a consistent pre-update snapshot was created.")

            # Failure injection: make the persistent panel-state mount read-only.
            # Depending on the candidate's migration path, it may either fail
            # closed or start without writing. Both outcomes are safe only if the
            # old database remains byte-for-byte unchanged.
            database_before_failed_attempt = hashlib.sha256(db_path.read_bytes()).hexdigest()
            failure_name = f"xui-upgrade-failure-{os.getpid()}"
            failed_start = False
            started_read_only = False
            try:
                start_panel(
                    failure_name, candidate_image, runtime,
                    database_read_only=True,
                )
                stop_panel(failure_name)
                started_read_only = True
            except RuntimeError as exc:
                detail = str(exc).lower()
                if "readonly" not in detail and "read-only" not in detail:
                    raise RuntimeError(f"Candidate failed for a reason unrelated to the read-only database: {exc}") from exc
                state = run(
                    ["docker", "inspect", "--format", "{{.State.Running}}", failure_name],
                    check=False,
                )
                exit_code = run(
                    ["docker", "inspect", "--format", "{{.State.ExitCode}}", failure_name],
                    check=False,
                )
                if state != "false" or not exit_code.isdigit() or int(exit_code) == 0:
                    raise RuntimeError(
                        "Read-only database failure injection did not produce the expected candidate startup failure"
                    )
                failed_start = True
            finally:
                subprocess.run(
                    ["docker", "rm", "--force", failure_name],
                    text=True, capture_output=True, check=False, timeout=30,
                )
            if not failed_start and not started_read_only:
                raise RuntimeError("Read-only candidate outcome was not classified")
            database_after_failed_attempt = hashlib.sha256(db_path.read_bytes()).hexdigest()
            if database_after_failed_attempt != database_before_failed_attempt:
                raise RuntimeError("Candidate startup modified the read-only baseline database")
            verify_database(db_path)
            if failed_start:
                print(
                    "PASS: candidate failed closed when SQLite writes were denied; "
                    "the v3.12.0 database remained byte-for-byte unchanged."
                )
            else:
                print(
                    "PASS: candidate started against read-only panel state without changing "
                    "the v3.12.0 database."
                )

            # Model a partially modified runtime after an interrupted upgrade.
            # Recovery must pair the pre-update database with its exact old image.
            with sqlite3.connect(db_path, timeout=10) as connection:
                connection.execute(
                    "UPDATE settings SET value = ? WHERE key = ?",
                    ("partial-candidate-write", SENTINEL_KEY),
                )
                connection.commit()
            (runtime / "acme" / "upgrade-fixture.txt").write_text(
                "changed-by-failed-candidate", encoding="utf-8"
            )
            (runtime / "certs" / "upgrade-fixture.txt").write_text(
                "changed-by-failed-candidate", encoding="utf-8"
            )
            operations.restore_snapshot(before["backup_id"])
            verify_database(db_path)
            if (runtime / "acme" / "upgrade-fixture.txt").read_text(encoding="utf-8") != "acme-before-upgrade":
                raise RuntimeError("Failure recovery did not restore the pre-update ACME state")
            if (runtime / "certs" / "upgrade-fixture.txt").read_text(encoding="utf-8") != "certificate-before-upgrade":
                raise RuntimeError("Failure recovery did not restore the pre-update certificate state")
            recovery_name = f"xui-upgrade-failure-recovery-{os.getpid()}"
            start_panel(recovery_name, baseline_image, runtime)
            stop_panel(recovery_name)
            verify_database(db_path)
            print(
                f"PASS: recovery from failed {CANDIDATE_VERSION} startup restored the exact "
                f"{BASELINE_VERSION} database, ACME state, certificate state, and baseline startup."
            )

            # Exercise the real restore command when the requested restore has
            # already removed one runtime root and then fails. The command must
            # restore its own real pre-restore safety snapshot.
            with sqlite3.connect(db_path, timeout=10) as connection:
                connection.execute(
                    "UPDATE settings SET value = ? WHERE key = ?",
                    ("restore-target-state", SENTINEL_KEY),
                )
                connection.commit()
            (runtime / "acme" / "upgrade-fixture.txt").write_text(
                "restore-target-acme", encoding="utf-8"
            )
            (runtime / "certs" / "upgrade-fixture.txt").write_text(
                "restore-target-certificate", encoding="utf-8"
            )
            restore_target = operations.create_snapshot(
                "x-ui", baseline_image, "manual-backup"
            )

            with sqlite3.connect(db_path, timeout=10) as connection:
                connection.execute(
                    "UPDATE settings SET value = ? WHERE key = ?",
                    (SENTINEL_VALUE, SENTINEL_KEY),
                )
                connection.commit()
            (runtime / "acme" / "upgrade-fixture.txt").write_text(
                "state-to-preserve-acme", encoding="utf-8"
            )
            (runtime / "certs" / "upgrade-fixture.txt").write_text(
                "state-to-preserve-certificate", encoding="utf-8"
            )

            original_remove = operations._safe_remove
            remove_count = [0]

            def fail_after_first_removed_root(path: Path) -> None:
                original_remove(path)
                remove_count[0] += 1
                if remove_count[0] == 1:
                    raise RuntimeError("injected interruption after first runtime root removal")

            original_create_snapshot = operations.create_snapshot
            safety_snapshots: list[dict[str, object]] = []

            def capture_safety_snapshot(service: str, image: str, reason: str):
                metadata = original_create_snapshot(service, image, reason)
                safety_snapshots.append(metadata)
                return metadata

            running_panel = {
                "Config": {"Image": baseline_image},
                "State": {"Running": True},
            }
            stopped_panel = {"State": {"Running": False}}
            interrupted_restore_recovery_name = (
                f"xui-restore-recovery-{os.getpid()}"
            )
            try:
                with patch.object(
                    operations, "inspect_container",
                    side_effect=[running_panel, running_panel],
                ), patch.object(
                    operations, "inspect_container_optional",
                    return_value=stopped_panel,
                ), patch.object(
                    operations, "env_file_for",
                    return_value=root / ".env",
                ), patch.object(
                    operations, "confirm",
                ), patch.object(
                    operations, "run_compose",
                ), patch.object(
                    operations, "_start_with_image",
                ), patch.object(
                    operations, "_verify_started_service",
                ), patch.object(
                    operations, "validate_container_scope",
                ), patch.object(
                    operations, "create_snapshot",
                    side_effect=capture_safety_snapshot,
                ), patch.object(
                    operations, "_safe_remove",
                    side_effect=fail_after_first_removed_root,
                ):
                    with contextlib.redirect_stderr(io.StringIO()):
                        try:
                            operations.cmd_restore_backup(
                                SimpleNamespace(
                                    backup_id=restore_target["backup_id"],
                                    yes=True,
                                )
                            )
                        except operations.OperationsError as exc:
                            if "The original safety snapshot was restored" not in str(exc):
                                raise
                        else:
                            raise RuntimeError(
                                "Interrupted restore unexpectedly reported success"
                            )
            except Exception:
                raise

            if remove_count[0] < 2:
                raise RuntimeError(
                    "Restore failure injection did not interrupt after destructive work began"
                )
            if len(safety_snapshots) != 1 or safety_snapshots[0].get("reason") != "pre-restore":
                raise RuntimeError("Restore command did not create its real pre-restore safety snapshot")
            verify_database(db_path)
            if (runtime / "acme" / "upgrade-fixture.txt").read_text(encoding="utf-8") != "state-to-preserve-acme":
                raise RuntimeError("Interrupted restore recovery did not restore the current ACME state")
            if (runtime / "certs" / "upgrade-fixture.txt").read_text(encoding="utf-8") != "state-to-preserve-certificate":
                raise RuntimeError("Interrupted restore recovery did not restore the current certificate state")

            start_panel(interrupted_restore_recovery_name, baseline_image, runtime)
            stop_panel(interrupted_restore_recovery_name)
            verify_database(db_path)
            print(
                "PASS: a restore interrupted after deleting a runtime root triggered the real "
                "pre-restore safety snapshot; database, ACME, certificates, and baseline startup recovered."
            )

            # Simulate changes after backup so the normal successful-upgrade
            # rollback path must independently restore all three roots.
            (runtime / "acme" / "upgrade-fixture.txt").write_text("changed-by-candidate", encoding="utf-8")
            (runtime / "certs" / "upgrade-fixture.txt").write_text("changed-by-candidate", encoding="utf-8")

            management_port, subscription_port = start_panel(
                candidate_name, candidate_image, runtime
            )
            if not tcp_open(management_port) or not tcp_open(subscription_port):
                raise RuntimeError("Candidate management or subscription listener did not become reachable")
            verify_migrated_subscription(subscription_port)
            stop_panel(candidate_name)
            # The candidate image may create root-owned/private maintenance files.
            # The runtime is disposable synthetic data; make it host-readable so
            # the real snapshot implementation can archive it as the runner user.
            make_runtime_readable(runtime, candidate_image)
            verify_database(db_path)
            print(f"PASS: {CANDIDATE_VERSION} migrated the {BASELINE_VERSION} database; both listeners, SQLite integrity, synthetic settings, inbound, client, and their association survived.")

            # Restore both the old database and ACME/certificate roots, then boot the old image.
            operations.create_snapshot("x-ui", candidate_image, "pre-rollback")
            operations.restore_snapshot(before["backup_id"])
            if (runtime / "acme" / "upgrade-fixture.txt").read_text(encoding="utf-8") != "acme-before-upgrade":
                raise RuntimeError("ACME state was not restored from the pre-update snapshot")
            if (runtime / "certs" / "upgrade-fixture.txt").read_text(encoding="utf-8") != "certificate-before-upgrade":
                raise RuntimeError("Certificate state was not restored from the pre-update snapshot")

            rollback_name = f"xui-upgrade-rollback-{os.getpid()}"
            start_panel(rollback_name, baseline_image, runtime)
            stop_panel(rollback_name)
            verify_database(db_path)
            print(f"PASS: rollback restored the old database, ACME state, certificates, synthetic records, and {BASELINE_VERSION} startup.")
            print("PASS: all test data was synthetic and confined to a temporary directory.")
            return 0
        finally:
            for name in (baseline_name, candidate_name, f"xui-upgrade-rollback-{os.getpid()}", f"xui-upgrade-failure-{os.getpid()}", f"xui-upgrade-failure-recovery-{os.getpid()}", f"xui-restore-recovery-{os.getpid()}"):
                subprocess.run(["docker", "rm", "--force", name], text=True, capture_output=True, check=False, timeout=30)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        raise SystemExit(1)
