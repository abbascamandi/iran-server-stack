#!/usr/bin/env python3
"""Exercise a clean Aether h2 installation through the real first-deploy installer."""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SOURCE_ROOT = Path(__file__).resolve().parents[1]
STARTUP_TIMEOUT = 300
CONTAINER_NAME = "aether-h2"


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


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
            f"Command failed ({result.returncode}): {' '.join(command[:4])}"
        )
    return result


def prepare_isolated_checkout(destination: Path, host_port: int) -> None:
    def ignore(_directory: str, names: list[str]) -> set[str]:
        excluded = {".git", ".env", ".generated", "runtime", "__pycache__"}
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


def wait_tcp(port: int, deadline: float) -> bool:
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=2):
                return True
        except OSError:
            time.sleep(2)
    return False


def wait_for_health(checkout: Path, timeout: int = 240) -> str:
    """Retry only transient external egress failures; never bypass the health contract."""
    command = [
        sys.executable,
        str(checkout / "scripts" / "operations.py"),
        "health",
        "aether-h2",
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
                "Aether health check failed for a non-transient reason:\n"
                f"{last_output}"
            )
        time.sleep(5)
    raise RuntimeError(
        "Aether egress did not become verifiable before timeout:\n"
        f"{last_output}"
    )


def main() -> int:
    if os.geteuid() != 0:
        raise RuntimeError("Run this integration test with sudo on the ephemeral CI runner")

    host_port = free_port()
    with tempfile.TemporaryDirectory(prefix="iran-stack-aether-e2e-") as temporary:
        checkout = Path(temporary) / "checkout"
        prepare_isolated_checkout(checkout, host_port)
        compose = checkout / ".generated" / "compose.yaml"
        private_env = checkout / ".env"

        try:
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
                    f"installer.py exited with status {install.returncode}:\n"
                    f"{install.stdout[-6000:]}"
                )

            if not private_env.is_file():
                raise RuntimeError("Installer did not create .env")
            if private_env.stat().st_mode & 0o777 != 0o600:
                raise RuntimeError("Installer did not restrict .env permissions to 0600")

            inspected = json.loads(
                run(["docker", "inspect", CONTAINER_NAME], timeout=30).stdout
            )[0]
            if not (inspected.get("State") or {}).get("Running"):
                raise RuntimeError("Installer returned successfully but Aether is not running")

            sys.path.insert(0, str(checkout / "scripts"))
            import operations

            operations.ROOT = checkout
            operations.RUNTIME_DIR = checkout / "runtime"
            operations.stack.ROOT = checkout
            operations.stack.INSTANCES_DIR = checkout / "aether" / "instances"
            operations.validate_container_scope("aether-h2", inspected)

            labels = (inspected.get("Config") or {}).get("Labels") or {}
            working_dir = Path(
                labels.get("com.docker.compose.project.working_dir", "")
            ).resolve()
            if working_dir != checkout.resolve():
                raise RuntimeError("Aether container belongs to a different checkout")

            bindings = (
                (inspected.get("HostConfig") or {}).get("PortBindings") or {}
            ).get("1819/tcp") or []
            if not any(
                item.get("HostIp") == "127.0.0.1"
                and item.get("HostPort") == str(host_port)
                for item in bindings
            ):
                raise RuntimeError("Aether SOCKS port is not bound to the expected loopback port")

            if not wait_tcp(host_port, time.monotonic() + STARTUP_TIMEOUT):
                raise RuntimeError("Aether loopback listener did not become ready")

            wait_for_health(checkout)

            print("PASS: actual installer CLI deployed only the h2 module.")
            print("PASS: private .env permissions and Compose checkout ownership verified.")
            print("PASS: Aether runtime mount and loopback-only SOCKS binding verified.")
            print("PASS: SOCKS5 HTTPS egress returned the expected Cloudflare WARP state.")
            return 0
        finally:
            if compose.is_file() and private_env.is_file():
                run(
                    [
                        "docker",
                        "compose",
                        "--project-directory",
                        str(checkout),
                        "--env-file",
                        str(private_env),
                        "-f",
                        str(compose),
                        "down",
                        "--remove-orphans",
                    ],
                    cwd=checkout,
                    timeout=90,
                    check=False,
                )
            run(["docker", "rm", "--force", CONTAINER_NAME], timeout=30, check=False)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        raise SystemExit(1)
