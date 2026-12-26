#!/usr/bin/env python3
"""Exercise a complete clean installation through the real installer --all CLI."""
from __future__ import annotations

import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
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
                with sqlite3.connect(f"file:{database}?mode=ro", uri=True, timeout=5) as db:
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

            print("PASS: installer --all deployed h2, Psiphon, and 3x-ui in one invocation.")
            print("PASS: all three containers belong to the isolated checkout and are running.")
            print("PASS: Aether ports are loopback-only; panel listeners and SQLite subPort are correct.")
            print("PASS: both Aether SOCKS5 HTTPS/WARP health contracts and panel HTTP route are healthy.")
            print("PASS: private .env has mode 0600 and its generated route was not printed.")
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
