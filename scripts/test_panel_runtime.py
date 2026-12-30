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
import stack  # noqa: E402

CONTAINER_NAME = f"xui-integration-{__import__('os').getpid()}"
PANEL_CONTAINER_PORT = 20530
SUB_CONTAINER_PORT = 18443
STARTUP_TIMEOUT = 120


def run(command: list[str], *, check: bool = True, timeout: int = 60) -> str:
    result = subprocess.run(
        command, text=True, capture_output=True, check=False, timeout=timeout
    )
    if check and result.returncode != 0:
        detail = result.stderr or result.stdout
        detail = re.sub(r"(?i)(username|password|token)(\s*[:=]\s*)\S+", r"\1\2[REDACTED]", detail)
        raise RuntimeError(
            f"Command failed ({result.returncode}): {' '.join(command)}\\n{detail[-3000:]}"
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
        acme_script = runtime_root / "acme" / "acme.sh"
        acme_script.write_text(
            """#!/bin/sh
if [ "$1" = "--install-cronjob" ]; then
  if ! crontab -l | grep -Fq '/root/.acme.sh/acme.sh --cron'; then
    tmp=$(mktemp)
    crontab -l > "$tmp"
    printf '%s\\n' '59 4,10,16,22 * * * /root/.acme.sh/acme.sh --cron --home /root/.acme.sh > /dev/null' >> "$tmp"
    crontab "$tmp"
    rm -f "$tmp"
  fi
fi
""",
            encoding="utf-8",
        )
        acme_script.chmod(0o700)
        cron_file = runtime_root / "3xui-crontabs" / "root"
        cron_file.write_text(stack.PANEL_ROOT_CRONTAB, encoding="utf-8")
        cron_file.chmod(0o600)
        generation = runtime_root / "certs" / "ip" / ".xui-ip-ssl" / "gen.test"
        generation.mkdir(mode=0o700, parents=True)
        (runtime_root / "certs" / "ip" / ".xui-ip-ssl" / "current").symlink_to("gen.test")
        (generation / "config").write_text("managed_reload=old\nmanaged_ipv4=192.0.2.10\n", encoding="utf-8")
        renewal_script = generation / "renew-v1"
        renewal_script.write_text("#!/bin/sh\ntouch /tmp/panel-ip-renewal-ran\n", encoding="utf-8")
        renewal_script.chmod(0o700)
        db_path = runtime_dir / "x-ui.db"

        initialized = panel_settings.ensure_subscription_port(db_path, SUB_CONTAINER_PORT)
        if not initialized:
            raise RuntimeError("Expected a newly initialized integration database")
        if read_subscription_port(db_path) != str(SUB_CONTAINER_PORT):
            raise RuntimeError("Installer did not persist the expected subPort value")

        base_path = secrets.token_urlsafe(36)
        container_command = [
            "docker", "run", "--detach",
            "--name", CONTAINER_NAME,
            "--label", "com.docker.compose.project=iran-server-stack",
            "--label", "com.docker.compose.service=x-ui",
            "--network", "host",
            "--entrypoint", "/bin/sh",
            "--volume", f"{ROOT / 'x-ui' / 'docker-entrypoint-wrapper.sh'}:/usr/local/bin/iran-stack-entrypoint.sh:ro",
            "--volume", f"{ROOT / 'x-ui' / 'panel-ip-renewal.sh'}:/usr/local/sbin/panel-ip-renewal.sh:ro",
            "--volume", f"{runtime_dir}:/etc/x-ui",
            "--volume", f"{runtime_root / '3xui-crontabs'}:/etc/crontabs",
            "--volume", f"{runtime_root / 'acme'}:/root/.acme.sh",
            "--volume", f"{runtime_root / 'certs'}:/root/cert",
            "--env", f"XUI_INIT_WEB_BASE_PATH={base_path}",
            "--env", f"XUI_PORT={PANEL_CONTAINER_PORT}",
            "--env", "TZ=UTC",
            "--env", "XUI_ENABLE_FAIL2BAN=false",
            image, "/usr/local/bin/iran-stack-entrypoint.sh",
        ]
        run(container_command)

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
                    logs = run(["docker", "logs", "--tail", "60", CONTAINER_NAME], check=False)
                    logs = re.sub(r"(?i)(username|password|token)(\s*[:=]\s*)\S+", r"\1\2[REDACTED]", logs)
                    raise RuntimeError(f"Pinned 3x-ui container exited during startup:\n{logs[-4000:]}")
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

            cron_status = run(
                ["docker", "exec", CONTAINER_NAME, "sh", "-c", "if ps | grep -q '[c]rond'; then echo running; fi"],
                check=False,
            )
            if cron_status != "running":
                raise RuntimeError("Docker entrypoint wrapper did not start crond")
            cron_entries = run(["docker", "exec", CONTAINER_NAME, "crontab", "-l"])
            if "/bin/sh /usr/local/sbin/panel-ip-renewal.sh" not in cron_entries:
                raise RuntimeError("Persistent root crontab omitted the IP certificate renewal job")
            if cron_entries.count("/root/.acme.sh/acme.sh --cron") != 1:
                raise RuntimeError("Upstream acme.sh cron registration was missing or duplicated")
            menu_script = run([
                "docker", "exec", CONTAINER_NAME, "grep", "-F",
                "# iran-server-stack Docker OpenRC bypass",
                "/usr/bin/x-ui",
            ], check=False)
            if not menu_script:
                raise RuntimeError("Docker startup did not guard the upstream OpenRC cron helper")
            renewal_scheduler = run([
                "docker", "exec", CONTAINER_NAME, "grep", "-F",
                '# iran-server-stack Docker renewal wrapper',
                "/usr/bin/x-ui",
            ], check=False)
            if not renewal_scheduler:
                raise RuntimeError("Upstream 3x-ui IP renewal scheduler was not redirected through the Docker-safe wrapper")
            reload_command = run([
                "docker", "exec", CONTAINER_NAME, "grep", "-F",
                "# iran-server-stack Docker reload command",
                "/usr/bin/x-ui",
            ], check=False)
            if not reload_command:
                raise RuntimeError("Initial IP certificate issuance still uses the unsupported systemctl/OpenRC reload command")

            cert_state = run([
                "docker", "exec", CONTAINER_NAME, "sh", "-c",
                "ls -la /root/cert/ip/.xui-ip-ssl/current && "
                "test -f /root/cert/ip/.xui-ip-ssl/current/config && "
                "test -x /root/cert/ip/.xui-ip-ssl/current/renew-v1 && echo ready",
            ])
            if cert_state.splitlines()[-1] != "ready":
                raise RuntimeError(f"Synthetic IP certificate state is not visible inside container: {cert_state}")
            run(["docker", "exec", CONTAINER_NAME, "sh", "/usr/local/sbin/panel-ip-renewal.sh"])
            reload_setting = run([
                "docker", "exec", CONTAINER_NAME, "grep", "^managed_reload=",
                "/root/cert/ip/.xui-ip-ssl/current/config",
            ])
            expected_reload = r"managed_reload=kill\ -HUP\ 1\;\ sleep\ 1\;\ kill\ -USR1\ 1"
            if reload_setting != expected_reload:
                raise RuntimeError(f"IP renewal wrapper reload mismatch: actual={reload_setting!r}, expected={expected_reload!r}")
            marker = run([
                "docker", "exec", CONTAINER_NAME, "sh", "-c",
                "test -f /tmp/panel-ip-renewal-ran && echo ran",
            ])
            if marker != "ran":
                raise RuntimeError("IP renewal wrapper did not execute renew-v1")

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

            # Recreate the container while keeping only the mounted runtime roots.
            run(["docker", "stop", "--time", "10", CONTAINER_NAME])
            run(["docker", "rm", CONTAINER_NAME])
            run(container_command)
            recreate_deadline = time.monotonic() + STARTUP_TIMEOUT
            if not wait_for_tcp(SUB_CONTAINER_PORT, recreate_deadline):
                raise RuntimeError("Subscription listener did not return after container recreation")
            if not wait_for_tcp(PANEL_CONTAINER_PORT, recreate_deadline):
                raise RuntimeError("Panel listener did not return after container recreation")
            if not check_panel_http(PANEL_CONTAINER_PORT, base_path, recreate_deadline):
                raise RuntimeError("Private panel HTTP endpoint failed after container recreation")
            recreated_cron = run(["docker", "exec", CONTAINER_NAME, "crontab", "-l"])
            if "/bin/sh /usr/local/sbin/panel-ip-renewal.sh" not in recreated_cron:
                raise RuntimeError("IP renewal job did not survive container recreation")
            if recreated_cron.count("/root/.acme.sh/acme.sh --cron") != 1:
                raise RuntimeError("acme.sh renewal job did not survive container recreation exactly once")
            recreated_processes = run(["docker", "exec", CONTAINER_NAME, "ps"])
            if "crond" not in recreated_processes:
                raise RuntimeError("crond did not start automatically after container recreation")
            persisted_reload = run([
                "docker", "exec", CONTAINER_NAME, "grep", "^managed_reload=",
                "/root/cert/ip/.xui-ip-ssl/current/config",
            ])
            if persisted_reload != expected_reload:
                raise RuntimeError("IP certificate reload configuration did not survive container recreation")

            print("PASS: pinned 3x-ui image started with the installer-prepared database.")
            print("PASS: subPort remained 18443 after application startup/migration.")
            print("PASS: operations.py verified container scope, both TCP listeners, read-only subPort, and private panel HTTP route.")
            print("PASS: crond, persistent IP renewal job, certificate config, and HTTPS panel survived a real container recreation.")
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
