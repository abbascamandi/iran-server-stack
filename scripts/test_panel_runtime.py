#!/usr/bin/env python3
"""Run the pinned 3x-ui image against a fresh installer-prepared database.

This test is intended for an ephemeral GitHub Actions runner. It never uses
repository runtime data, .env, production credentials, or host networking.
"""
from __future__ import annotations

import http.client
import json
import re
import secrets
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import panel_settings  # noqa: E402
import operations  # noqa: E402

CONTAINER_NAME = f"xui-integration-{__import__('os').getpid()}"
PANEL_CONTAINER_PORT = 20530
SUB_CONTAINER_PORT = 18443
STARTUP_TIMEOUT = 120


def run(command: list[str], *, check: bool = True, timeout: int = 60) -> str:
    result = subprocess.run(
        command, text=True, capture_output=True, check=False, timeout=timeout
    )
    if check and result.returncode != 0:
        raise RuntimeError(
            f"Command failed ({result.returncode}): {' '.join(command[:3])}"
        )
    return result.stdout.strip()


def wait_for_tcp(port: int, deadline: float) -> bool:
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=2):
                return True
        except OSError:
            time.sleep(2)
    return False


def read_subscription_port(db_path: Path) -> str | None:
    if not db_path.is_file():
        return None
    uri = f"file:{quote(str(db_path))}?mode=ro"
    try:
        with sqlite3.connect(uri, uri=True, timeout=5) as connection:
            row = connection.execute(
                "SELECT value FROM settings WHERE key = 'subPort' ORDER BY id"
            ).fetchone()
            return row[0] if row else None
    except sqlite3.Error:
        return None


def check_panel_http(port: int, base_path: str, deadline: float) -> bool:
    path = f"/{base_path}/"
    while time.monotonic() < deadline:
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
        try:
            connection.request("GET", path)
            response = connection.getresponse()
            response.read(1024)
            if response.status < 500:
                return True
        except (OSError, http.client.HTTPException):
            pass
        finally:
            connection.close()
        time.sleep(2)
    return False


def safe_container_diagnostics() -> str:
    state = run([
        "docker", "inspect", "--format",
        "{{.State.Status}} exit={{.State.ExitCode}} error={{.State.Error}}",
        CONTAINER_NAME,
    ], check=False)
    logs = run(["docker", "logs", "--tail", "60", CONTAINER_NAME], check=False)
    safe_lines = []
    for line in logs.splitlines():
        if re.search(r"(?i)(password|token|secret|credential|uuid|web.?base.?path|private.?key|sub.?id)", line):
            safe_lines.append("[redacted sensitive log line]")
        else:
            safe_lines.append(line[:400])
    return "Container state: " + (state or "unavailable") + "\nSanitized logs:\n" + "\n".join(safe_lines[-40:])


def start_panel_container(image: str, runtime_root: Path, base_path: str) -> None:
    run([
        "docker", "run", "--detach",
        "--name", CONTAINER_NAME,
        "--label", "com.docker.compose.project=iran-server-stack",
        "--label", "com.docker.compose.service=x-ui",
        "--network", "host",
        "--volume", f"{runtime_root / '3xui'}:/etc/x-ui",
        "--volume", f"{runtime_root / '3xui-crontabs'}:/etc/crontabs",
        "--volume", f"{runtime_root / 'acme'}:/root/.acme.sh",
        "--volume", f"{runtime_root / 'certs'}:/root/cert",
        "--volume", f"{ROOT / 'x-ui' / 'docker-entrypoint-wrapper.sh'}:/usr/local/bin/iran-stack-3xui-entrypoint.sh:ro",
        "--env", "IRAN_SERVER_STACK_DOCKER=1",
        "--env", f"XUI_INIT_WEB_BASE_PATH={base_path}",
        "--env", f"XUI_PORT={PANEL_CONTAINER_PORT}",
        "--env", "TZ=UTC",
        "--env", "XUI_ENABLE_FAIL2BAN=false",
        "--entrypoint", "/bin/sh",
        image, "/usr/local/bin/iran-stack-3xui-entrypoint.sh",
    ], timeout=60)


def main() -> int:
    lock = json.loads((ROOT / "versions.lock.json").read_text(encoding="utf-8"))
    image = lock["components"]["x-ui"]["image"]
    if "@sha256:" not in image:
        raise RuntimeError("3x-ui integration image is not digest-pinned")

    run(["docker", "pull", image], timeout=240)

    with tempfile.TemporaryDirectory(prefix="xui-runtime-integration-") as temp:
        runtime_root = Path(temp) / "runtime"
        runtime_dir = runtime_root / "3xui"
        runtime_dir.mkdir(mode=0o700, parents=True)
        for name in ("3xui-crontabs", "acme", "certs"):
            (runtime_root / name).mkdir(mode=0o700)
        db_path = runtime_dir / "x-ui.db"

        initialized = panel_settings.ensure_subscription_port(db_path, SUB_CONTAINER_PORT)
        if not initialized:
            raise RuntimeError("Expected a newly initialized integration database")
        if read_subscription_port(db_path) != str(SUB_CONTAINER_PORT):
            raise RuntimeError("Installer did not persist the expected subPort value")

        base_path = secrets.token_urlsafe(36)
        start_panel_container(image, runtime_root, base_path)

        try:
            panel_host_port = PANEL_CONTAINER_PORT
            sub_host_port = SUB_CONTAINER_PORT
            deadline = time.monotonic() + STARTUP_TIMEOUT

            while time.monotonic() < deadline:
                state = run([
                    "docker", "inspect", "--format", "{{.State.Running}}",
                    CONTAINER_NAME,
                ])
                if state != "true":
                    raise RuntimeError(
                        "Pinned 3x-ui container exited during startup\n"
                        + safe_container_diagnostics()
                    )
                if read_subscription_port(db_path) == str(SUB_CONTAINER_PORT):
                    if wait_for_tcp(sub_host_port, min(deadline, time.monotonic() + 3)):
                        break
                time.sleep(2)
            else:
                raise RuntimeError("3x-ui did not expose the configured subscription listener")

            if read_subscription_port(db_path) != str(SUB_CONTAINER_PORT):
                raise RuntimeError("3x-ui changed subPort during startup/migration")

            if not wait_for_tcp(panel_host_port, min(deadline, time.monotonic() + 10)):
                raise RuntimeError("3x-ui panel TCP listener did not become ready")
            if not check_panel_http(panel_host_port, base_path, deadline):
                raise RuntimeError("3x-ui panel HTTP endpoint did not respond successfully")

            if read_subscription_port(db_path) != str(SUB_CONTAINER_PORT):
                raise RuntimeError("subPort changed after both listeners became ready")

            run([
                "docker", "exec", CONTAINER_NAME, "sh", "-c",
                'grep -Fq "# iran-server-stack Docker OpenRC bypass" /usr/bin/x-ui && grep -Fq \'local reloadCmd="kill -HUP 1; sleep 1; kill -USR1 1"\' /usr/bin/x-ui && grep -Fq \'if [[ -f "$state/current/reload-pending" ]]; then ip_ssl_reload "$state/current" "$managed_reload"; fi\' /usr/bin/x-ui && grep -Fq \'rm -f -- "$gen/reload-pending"\' /usr/bin/x-ui',
            ])

            operations.RUNTIME_DIR = runtime_root
            inspected = json.loads(run(["docker", "inspect", CONTAINER_NAME]))[0]
            operations.validate_container_scope("x-ui", inspected, require_host_network=True)
            health_status, health_detail = operations.panel_application_health(
                PANEL_CONTAINER_PORT,
                SUB_CONTAINER_PORT,
                db_path,
                base_path,
                panel_probe_port=panel_host_port,
                subscription_probe_port=sub_host_port,
            )
            if health_status != "HEALTHY":
                raise RuntimeError(f"operations.py panel health check returned {health_status}: {health_detail}")

            cron_line = "19 * * * * '/root/cert/ip/.xui-ip-ssl/renew-v1' # x-ui managed IP certificate"
            run([
                "docker", "exec", CONTAINER_NAME, "sh", "-c",
                '(crontab -l 2>/dev/null || true; echo "' + cron_line + '") | crontab -',
            ])
            cron_output = run(["docker", "exec", CONTAINER_NAME, "crontab", "-l"])
            if cron_line not in cron_output:
                raise RuntimeError("BusyBox crontab did not write the fixture job to the mounted spool")
            cron_process = run([
                "docker", "exec", CONTAINER_NAME, "sh", "-c",
                'ps | grep -q "[c]rond" && echo running && echo running',
            ], check=False)
            if cron_process != "running":
                raise RuntimeError("Docker entrypoint did not start crond")

            run(["docker", "rm", "--force", CONTAINER_NAME], timeout=30)
            start_panel_container(image, runtime_root, base_path)
            if not wait_for_tcp(PANEL_CONTAINER_PORT, time.monotonic() + STARTUP_TIMEOUT):
                raise RuntimeError(
                    "Panel listener did not recover after container recreation\n"
                    + safe_container_diagnostics()
                )
            if not wait_for_tcp(SUB_CONTAINER_PORT, time.monotonic() + STARTUP_TIMEOUT):
                raise RuntimeError("Subscription listener did not recover after container recreation")
            cron_after_recreate = run(["docker", "exec", CONTAINER_NAME, "crontab", "-l"])
            if cron_line not in cron_after_recreate:
                raise RuntimeError("Root crontab job did not survive container recreation")
            cron_process = run([
                "docker", "exec", CONTAINER_NAME, "sh", "-c",
                'ps | grep -q "[c]rond" && echo running',
            ], check=False)
            if cron_process != "running":
                raise RuntimeError("crond did not restart after container recreation")
            if read_subscription_port(db_path) != str(SUB_CONTAINER_PORT):
                raise RuntimeError("subPort changed after container recreation")
            if not check_panel_http(PANEL_CONTAINER_PORT, base_path, time.monotonic() + 20):
                raise RuntimeError("Private panel HTTP route did not recover after recreation")
            inspected = json.loads(run(["docker", "inspect", CONTAINER_NAME]))[0]
            operations.validate_container_scope("x-ui", inspected, require_host_network=True)

            print("PASS: pinned 3x-ui image started through the Docker entrypoint wrapper.")
            print("PASS: BusyBox crontab writes survive a real container recreation.")
            print("PASS: crond is active before and after recreation.")
            print("PASS: subPort remained 18443 after application startup/migration.")
            print("PASS: operations.py verified container scope, both TCP listeners, read-only subPort, and private panel HTTP route.")
            return 0
        finally:
            subprocess.run(
                ["docker", "rm", "--force", CONTAINER_NAME],
                text=True, capture_output=True, check=False, timeout=30,
            )


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        raise SystemExit(1)
