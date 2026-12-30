#!/usr/bin/env python3
"""First-deploy orchestrator for a fresh Iran Server Stack host.

This installer never upgrades Docker, replaces an unrelated container, or
migrates data from another project. It prepares configuration, validates the
Compose project, then starts only explicitly selected modules.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import re
import secrets
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Sequence

import panel_settings

ROOT = Path(__file__).resolve().parents[1]
PROJECT_NAME = "iran-server-stack"
INSTANCES_DIR = ROOT / "aether" / "instances"
LOCK_FILE = ROOT / "versions.lock.json"
ENV_FILE = ROOT / ".env"
ENV_EXAMPLE = ROOT / ".env.example"
STACK_SCRIPT = ROOT / "scripts" / "stack.py"
BOOTSTRAP_SCRIPT = ROOT / "bootstrap" / "install-prerequisites.sh"
BASE_PATH_KEY = "XUI_INIT_WEB_BASE_PATH"
BASE_PATH_PLACEHOLDER = "REPLACE_WITH_A_LONG_RANDOM_PATH"
MIN_COMPOSE_VERSION = (2, 24)
PANEL_DEFAULT_PORT = 20530
SUBSCRIPTION_DEFAULT_PORT = 18443
XRAY_API_DEFAULT_PORT = 62789
XRAY_METRICS_DEFAULT_PORT = 11111


class InstallerError(Exception):
    """A safe, actionable installation error."""


def _run_capture(command: Sequence[str], *, timeout: int = 20) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            list(command), capture_output=True, text=True, check=False, timeout=timeout
        )
    except FileNotFoundError as exc:
        raise InstallerError(f"Required command not found: {command[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise InstallerError(f"Command timed out: {' '.join(command)}") from exc


def _run_visible(command: Sequence[str], *, cwd: Path = ROOT) -> None:
    print("$ " + " ".join(str(part) for part in command), flush=True)
    try:
        result = subprocess.run(list(command), cwd=cwd, check=False)
    except FileNotFoundError as exc:
        raise InstallerError(f"Required command not found: {command[0]}") from exc
    if result.returncode != 0:
        raise InstallerError(f"Command failed with exit code {result.returncode}: {command[0]}")


def load_modules(root: Path = ROOT) -> list[str]:
    """Read instance IDs from manifests; 'panel' is the optional fixed module."""
    directory = root / "aether" / "instances"
    files = sorted(directory.glob("*.json"))
    if not files:
        raise InstallerError(f"No Aether instance manifests found in {directory}")
    result: list[str] = []
    ports: set[int] = set()
    id_pattern = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
    for path in files:
        try:
            item = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise InstallerError(f"Cannot read instance manifest {path.name}: {exc}") from exc
        if not isinstance(item, dict):
            raise InstallerError(f"Instance manifest {path.name} must contain a JSON object")
        instance_id = item.get("id")
        if not isinstance(instance_id, str) or not id_pattern.fullmatch(instance_id):
            raise InstallerError(f"Invalid instance id in {path.name}")
        if path.stem != instance_id:
            raise InstallerError(f"Manifest filename must match its id: expected {instance_id}.json")
        if instance_id in result:
            raise InstallerError(f"Duplicate instance id: {instance_id}")
        host_port = item.get("host_port")
        if not isinstance(host_port, int) or isinstance(host_port, bool) or not 1 <= host_port <= 65535:
            raise InstallerError(f"{path.name}: host_port must be an integer from 1 to 65535")
        if host_port in ports:
            raise InstallerError(f"Duplicate Aether host port: {host_port}")
        ports.add(host_port)
        result.append(instance_id)
    return [*result, "panel"]


def validate_lock(root: Path = ROOT) -> None:
    try:
        lock = json.loads((root / "versions.lock.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise InstallerError(f"Cannot read versions.lock.json: {exc}") from exc
    components = lock.get("components") if isinstance(lock, dict) else None
    if not isinstance(components, dict):
        raise InstallerError("versions.lock.json must contain a components object")
    for component in ("aether", "x-ui"):
        item = components.get(component)
        if not isinstance(item, dict):
            raise InstallerError(f"Missing lock entry for {component}")
        image = item.get("image")
        if not isinstance(image, str) or not re.search(r"@sha256:[0-9a-f]{64}$", image):
            raise InstallerError(f"{component} image must be pinned to a SHA-256 digest")


def select_modules(requested: Sequence[str] | None, all_modules: bool, available: Sequence[str]) -> list[str]:
    if all_modules and requested:
        raise InstallerError("Use either --all or --modules, not both")
    if all_modules:
        return list(available)
    if not requested:
        raise InstallerError("No modules selected")
    selected = list(dict.fromkeys(requested))
    unknown = [module for module in selected if module not in available]
    if unknown:
        raise InstallerError(
            f"Unknown module(s): {', '.join(unknown)}. Available: {', '.join(available)}"
        )
    if not selected:
        raise InstallerError("No modules selected")
    return selected


def interactive_selection(available: Sequence[str], input_fn: Callable[[str], str] = input) -> list[str]:
    print("Available modules:")
    for module in available:
        description = "3x-ui / Xray panel" if module == "panel" else f"Aether instance: {module}"
        print(f"  {module:<12} {description}")
    raw = input_fn("Enter comma-separated module IDs, or 'all': ").strip()
    if raw.lower() == "all":
        return list(available)
    return select_modules([item.strip() for item in raw.split(",") if item.strip()], False, available)


def read_os_release(path: Path = Path("/etc/os-release")) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise InstallerError(f"Cannot read {path}: {exc}") from exc
    for line in lines:
        if not line or line.lstrip().startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key] = value.strip().strip('"').strip("'")
    return values


def check_platform(os_release: dict[str, str] | None = None, machine: str | None = None) -> str:
    info = os_release if os_release is not None else read_os_release()
    current_machine = (machine or platform.machine()).lower()
    if info.get("ID") != "ubuntu":
        raise InstallerError(f"Only Ubuntu is supported (detected: {info.get('ID', 'unknown')})")
    version = info.get("VERSION_ID", "unknown")
    if version != "24.04":
        raise InstallerError(f"The first-deploy installer currently supports Ubuntu 24.04 (detected: {version})")
    if current_machine not in ("x86_64", "amd64"):
        raise InstallerError(f"This lockfile targets linux/amd64 (detected: {current_machine})")
    return version


def check_prerequisites() -> list[str]:
    missing: list[str] = []
    if sys.version_info < (3, 11):
        missing.append("Python 3.11 or newer")
    if shutil.which("docker") is None:
        missing.append("Docker Engine CLI")
    if shutil.which("git") is None:
        missing.append("Git")
    compose = _run_capture(["docker", "compose", "version"]) if shutil.which("docker") else None
    if compose is not None:
        if compose.returncode != 0:
            missing.append("Docker Compose plugin")
        else:
            match = re.search(r"(?:Docker Compose version|Docker Compose)\s*v?(\d+)\.(\d+)", compose.stdout + compose.stderr)
            if not match or (int(match.group(1)), int(match.group(2))) < MIN_COMPOSE_VERSION:
                missing.append("Docker Compose plugin >= 2.24")
    if shutil.which("docker"):
        info = _run_capture(["docker", "info"], timeout=15)
        if info.returncode != 0:
            missing.append("Docker daemon reachable by the current user (run with sudo if appropriate)")
    return missing


def container_name_for(module: str) -> str:
    return "x-ui-panel" if module == "panel" else f"aether-{module}"


def _inspect_container_labels(container_name: str) -> dict[str, Any] | None:
    result = _run_capture(["docker", "container", "inspect", container_name])
    if result.returncode != 0:
        message = (result.stderr or result.stdout).lower()
        if "no such object" in message or "no such container" in message:
            return None
        raise InstallerError(f"Could not inspect container {container_name}: {(result.stderr or result.stdout).strip()}")
    try:
        payload = json.loads(result.stdout)
        labels = payload[0]["Config"].get("Labels") or {}
        return labels
    except (json.JSONDecodeError, KeyError, IndexError, TypeError) as exc:
        raise InstallerError(f"Unexpected Docker inspect output for {container_name}") from exc

def _configured_env_port(key: str, default: int, root: Path = ROOT) -> int:
    """Read and validate a port from .env, falling back to .env.example."""
    env_path = root / ".env"
    if not env_path.is_file():
        env_path = root / ".env.example"

    if not env_path.is_file():
        return default

    try:
        content = env_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise InstallerError(f"Cannot read panel environment file: {exc}") from exc

    matches = re.findall(rf"(?m)^\s*{re.escape(key)}\s*=\s*(.*?)\s*$", content)
    if len(matches) > 1:
        raise InstallerError(f"{key} is defined more than once")

    if not matches:
        return default

    value = matches[0].split("#", 1)[0].strip().strip('"').strip("'")
    if not value:
        return default

    if not value.isdecimal():
        raise InstallerError(f"{key} must be an integer from 1 to 65535")

    port = int(value)
    if not 1 <= port <= 65535:
        raise InstallerError(f"{key} must be an integer from 1 to 65535")

    return port


def configured_panel_port(root: Path = ROOT) -> int:
    return _configured_env_port("XUI_PORT", PANEL_DEFAULT_PORT, root)


def configured_subscription_port(root: Path = ROOT) -> int:
    return _configured_env_port("XUI_SUB_PORT", SUBSCRIPTION_DEFAULT_PORT, root)


def _read_host_listening_tcp_ports() -> dict[int, list[str]]:
    result: dict[int, list[str]] = {}

    for table in ("tcp", "tcp6"):
        path = Path("/proc/net") / table

        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except FileNotFoundError as exc:
            if table == "tcp":
                raise InstallerError("Cannot inspect host TCP listeners: /proc/net/tcp is missing") from exc
            continue
        except OSError as exc:
            raise InstallerError(f"Cannot read {path}: {exc}") from exc

        for line in lines[1:]:
            if not line.strip():
                continue

            fields = line.split()
            if len(fields) < 4:
                raise InstallerError(f"Unexpected entry in {path}")

            if fields[3].upper() != "0A":
                continue

            try:
                port = int(fields[1].rsplit(":", 1)[1], 16)
            except (IndexError, ValueError) as exc:
                raise InstallerError(f"Cannot parse listening port in {path}") from exc

            result.setdefault(port, []).append(f"{table}:LISTEN")

    return result


def _read_docker_published_tcp_ports() -> dict[int, list[str]]:
    listing = _run_capture(["docker", "container", "ls", "--all", "--quiet"])

    if listing.returncode != 0:
        raise InstallerError(
            f"Cannot list Docker containers: {(listing.stderr or listing.stdout).strip()}"
        )

    container_ids = [line.strip() for line in listing.stdout.splitlines() if line.strip()]
    if not container_ids:
        return {}

    inspected = _run_capture(
        ["docker", "container", "inspect", *container_ids],
        timeout=30,
    )

    if inspected.returncode != 0:
        raise InstallerError(
            f"Cannot inspect Docker containers: {(inspected.stderr or inspected.stdout).strip()}"
        )

    try:
        containers = json.loads(inspected.stdout)
    except json.JSONDecodeError as exc:
        raise InstallerError("Unexpected Docker inspect JSON") from exc

    if not isinstance(containers, list):
        raise InstallerError("Unexpected Docker inspect result")

    found: dict[int, set[str]] = {}

    for container in containers:
        if not isinstance(container, dict):
            raise InstallerError("Unexpected Docker container entry")

        name = str(container.get("Name") or "unknown").lstrip("/")
        state = (container.get("State") or {}).get("Status", "unknown")
        if state not in {"running","restarting","paused","removing"}:
            continue

        sources = (
            (
                (container.get("HostConfig") or {}).get("PortBindings") or {}
            ),
            (
                (container.get("NetworkSettings") or {}).get("Ports") or {}
            ),
        )

        for mappings in sources:
            if not isinstance(mappings, dict):
                raise InstallerError(f"Unexpected port mapping in container {name}")

            for container_port, bindings in mappings.items():
                if container_port.rsplit("/", 1)[-1].lower() != "tcp":
                    continue
                if bindings is None:
                    continue

                if not isinstance(bindings, list):
                    raise InstallerError(f"Unexpected TCP binding in container {name}")

                for binding in bindings:
                    if not isinstance(binding, dict):
                        raise InstallerError(f"Unexpected binding in container {name}")

                    host_port = binding.get("HostPort")
                    if not host_port:
                        continue

                    try:
                        port = int(host_port)
                    except (TypeError, ValueError) as exc:
                        raise InstallerError(
                            f"Invalid published port in container {name}"
                        ) from exc

                    host_ip = binding.get("HostIp") or "*"
                    description = (
                        f"{name} ({state}) publishes "
                        f"{container_port} on {host_ip}:{port}"
                    )
                    found.setdefault(port, set()).add(description)

    return {port: sorted(items) for port, items in found.items()}


def check_host_port_conflicts(
    modules: Sequence[str],
    root: Path = ROOT,
    *,
    include_docker: bool = True,
) -> None:
    requested: dict[int, str] = {}

    for module in modules:
        if module == "panel":
            module_ports = [
                (configured_panel_port(root), "3x-ui web panel"),
                (configured_subscription_port(root), "3x-ui subscription server"),
                (XRAY_API_DEFAULT_PORT, "Xray API"),
                (XRAY_METRICS_DEFAULT_PORT, "Xray metrics"),
            ]
        else:
            manifest_path = root / "aether" / "instances" / f"{module}.json"

            try:
                item = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise InstallerError(
                    f"Cannot read Aether manifest for {module}: {exc}"
                ) from exc

            port = item.get("host_port") if isinstance(item, dict) else None
            if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
                raise InstallerError(f"Invalid host_port in {manifest_path.name}")

            module_ports = [(port, f"Aether {module}")]

        for port, label in module_ports:
            if port in requested:
                raise InstallerError(
                    f"Internal port conflict: {requested[port]} and {label} "
                    f"both require TCP/{port}"
                )
            requested[port] = label

    host_ports = _read_host_listening_tcp_ports()
    docker_ports = _read_docker_published_tcp_ports() if include_docker else {}

    conflicts = []

    for port, label in requested.items():
        if port in host_ports:
            conflicts.append(
                f"{label} requires TCP/{port}, already listening on host "
                f"({', '.join(host_ports[port])})"
            )

        if port in docker_ports:
            conflicts.append(
                f"{label} requires TCP/{port}, already published by Docker: "
                f"{'; '.join(docker_ports[port])}"
            )

    if conflicts:
        raise InstallerError(
            "Host port conflict(s) detected. Deployment stopped:\n - "
            + "\n - ".join(conflicts)
        )

    print(
        "OK      requested host TCP ports are available: "
        + ", ".join(str(port) for port in sorted(requested))
    )


def check_container_conflicts(modules: Sequence[str], root: Path = ROOT) -> None:
    for module in modules:
        container_name = container_name_for(module)
        labels = _inspect_container_labels(container_name)
        if labels is None:
            continue
        expected_service = "x-ui" if module == "panel" else f"aether-{module}"
        working_dir = labels.get("com.docker.compose.project.working_dir")
        if (
            labels.get("com.docker.compose.project") == PROJECT_NAME
            and isinstance(working_dir, str)
            and bool(working_dir)
            and Path(working_dir).resolve() == root.resolve()
            and labels.get("com.docker.compose.service") == expected_service
        ):
            print(f"OK      existing container {container_name} belongs to this checkout")
            continue
        raise InstallerError(
            f"Container name conflict: {container_name} already exists but is not owned by "
            f"Compose project '{PROJECT_NAME}' at {root}. No container was changed."
        )


def validate_existing_env(root: Path = ROOT) -> bool:
    path = root / ".env"
    if not path.exists():
        return False
    try:
        content = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise InstallerError(f"Cannot read .env: {exc}") from exc
    match = re.search(r"(?m)^XUI_INIT_WEB_BASE_PATH=(.*)$", content)
    if not match:
        raise InstallerError(".env exists but XUI_INIT_WEB_BASE_PATH is missing; refusing to overwrite it")
    value = match.group(1).strip().strip('"').strip("'")
    if value == BASE_PATH_PLACEHOLDER or len(value) < 32:
        raise InstallerError(".env contains an empty, placeholder, or too-short XUI_INIT_WEB_BASE_PATH")
    return True


def ensure_env(root: Path = ROOT, token_factory: Callable[[], str] = lambda: secrets.token_urlsafe(36)) -> bool:
    """Create a private .env only when absent; never overwrite an existing one."""
    env_path = root / ".env"
    if env_path.exists():
        validate_existing_env(root)
        os.chmod(env_path, 0o600)
        return False
    template_path = root / ".env.example"
    try:
        template = template_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise InstallerError(f"Cannot read .env.example: {exc}") from exc
    if template.count(BASE_PATH_PLACEHOLDER) != 1:
        raise InstallerError(".env.example does not contain exactly one expected web-path placeholder")
    token = token_factory()
    if len(token) < 32 or not re.fullmatch(r"[A-Za-z0-9_-]+", token):
        raise InstallerError("Generated web path did not meet the minimum safety requirements")
    content = template.replace(BASE_PATH_PLACEHOLDER, token)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    try:
        fd = os.open(env_path, flags, 0o600)
    except FileExistsError:
        # Another installer won the race; validate its result without overwriting it.
        validate_existing_env(root)
        os.chmod(env_path, 0o600)
        return False
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(content)
        os.chmod(env_path, 0o600)
    except Exception:
        try:
            env_path.unlink(missing_ok=True)
        finally:
            raise
    return True


def run_bootstrap_prerequisites() -> None:
    if shutil.which("docker") is not None:
        raise InstallerError("Docker is already installed. Do not use --with-prerequisites on an existing Docker host.")
    if os.geteuid() != 0:
        raise InstallerError("--with-prerequisites requires root; run the installer with sudo")
    if not BOOTSTRAP_SCRIPT.is_file():
        raise InstallerError(f"Missing prerequisite installer: {BOOTSTRAP_SCRIPT}")
    _run_visible(["bash", str(BOOTSTRAP_SCRIPT), "--install"])


def _stack_command(*arguments: str) -> list[str]:
    return [sys.executable, str(STACK_SCRIPT), *arguments]


def prepare_panel_settings(root: Path = ROOT) -> None:
    """Initialize safe listener settings only in a fresh 3x-ui database."""
    database_path = root / "runtime" / "3xui" / "x-ui.db"
    port = configured_subscription_port(root)
    try:
        initialized = panel_settings.ensure_subscription_port(database_path, port)
    except panel_settings.PanelSettingsError as exc:
        raise InstallerError(str(exc)) from exc
    if initialized:
        print(
            f"Initialized 3x-ui subscription port TCP/{port}; "
            f"management port is configured as TCP/{configured_panel_port(root)}."
        )


def deploy(modules: Sequence[str], root: Path = ROOT) -> None:
    selected = list(modules)
    check_container_conflicts(selected, root)
    check_host_port_conflicts(selected, root)
    created = ensure_env(root)
    if created:
        print("Created .env with a fresh private XUI_INIT_WEB_BASE_PATH (value hidden).")
    if "panel" in selected:
        prepare_panel_settings(root)
    _run_visible(_stack_command("render"), cwd=root)
    _run_visible(_stack_command("validate"), cwd=root)
    command = _stack_command("up", *selected)
    _run_visible(command, cwd=root)
    for module in selected:
        container_name = container_name_for(module)
        state = _run_capture(["docker", "container", "inspect", "--format", "{{.State.Status}}", container_name])
        if state.returncode != 0 or state.stdout.strip() != "running":
            raise InstallerError(f"Deployment did not leave {container_name} running")
    print("Deployment completed. Only selected modules were targeted.")
    if any(module != "panel" for module in selected):
        print("Run 'sudo python3 scripts/operations.py health' for each Aether module to verify end-to-end egress.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Safely deploy selected Iran Server Stack modules on a fresh Ubuntu host"
    )
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--check", action="store_true", help="Read-only platform, module, and prerequisite check")
    modes.add_argument("--with-prerequisites", action="store_true", help="Install base tools and Docker first; fresh hosts only")
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--modules", nargs="+", metavar="MODULE", help="Aether instance IDs and/or panel")
    selection.add_argument("--all", action="store_true", help="Select all Aether instances and the panel")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        version = check_platform()
        available = load_modules()
        validate_lock()
        print(f"Ubuntu {version}; architecture {platform.machine()}; available modules: {', '.join(available)}")
        if args.check:
            missing = check_prerequisites()
            if missing:
                for item in missing:
                    print(f"MISSING {item}")
                print("check completed: prerequisites are incomplete. No files or containers were changed.")
                return 2
            if ENV_FILE.exists():
                validate_existing_env()
                print("OK      existing .env is valid (contents hidden)")
            else:
                print("INFO    .env will be generated securely after deployment confirmation")
            print("check completed: platform, manifests, lockfile, and prerequisites are ready. No changes were made.")
            return 0
        if os.geteuid() != 0:
            raise InstallerError("Deployment changes the host; run with sudo")

# Validate the requested modules before changing host packages.
        if args.all:
                selected = list(available)
        elif args.modules:
                selected = select_modules(args.modules, False, available)
        else:
                if not sys.stdin.isatty():
                        raise InstallerError("Select modules with --modules or --all when running non-interactively")
                selected = interactive_selection(available)

        if args.with_prerequisites:
            if shutil.which("docker") is not None:
                raise InstallerError(
                    "Docker is already installed; --with-prerequisites is for fresh hosts only"
                )
            if not BOOTSTRAP_SCRIPT.is_file():
                raise InstallerError(f"Missing prerequisite installer: {BOOTSTRAP_SCRIPT}")
            if shutil.which("podman") is not None:
                raise InstallerError(
                    "Podman is installed; refusing fresh-host bootstrap on this host."
                )

            check_host_port_conflicts(selected, include_docker=False)
        else:
            missing = check_prerequisites()
            if missing:
                    raise InstallerError("Missing prerequisites: " + "; ".join(missing) + ". Run --check or use --with-prerequisites on a fresh host.")
            check_container_conflicts(selected)
            check_host_port_conflicts(selected)
            # Verify .env now, without creating or altering it before the user's approval.
            existing_env = validate_existing_env()
            _run_visible(_stack_command("render"))
            validate_env = ENV_FILE if existing_env else ENV_EXAMPLE
            if not validate_env.is_file():
                raise InstallerError("Neither .env nor .env.example exists")
            # Compose validation uses stack.py's config command; .env.example is used
            # for preflight when no private .env exists yet.
            _run_visible(_stack_command("validate"))
        printable = ", ".join(selected)
        print("\nDeployment plan:")
        print(f"  Repository: {ROOT}")
        print(f"  Modules:    {printable}")
        if args.with_prerequisites:
            print("  Host changes: install base packages and Docker Engine")
        print("  Existing unrelated containers will not be replaced.")
        action = "INSTALL PREREQUISITES AND DEPLOY" if args.with_prerequisites else "DEPLOY"
        expected = f"{action} {printable}"
        confirmation = input(f"Type exactly '{expected}' to continue: ").strip()
        if confirmation != expected:
            print("Cancelled. No application containers were changed.")
            return 1
        if args.with_prerequisites:
            run_bootstrap_prerequisites()
            missing = check_prerequisites()
            if missing:
                raise InstallerError(
                    "Prerequisites remain incomplete after bootstrap: " + "; ".join(missing)
                )
            check_container_conflicts(selected)
            check_host_port_conflicts(selected)
            validate_existing_env()
            _run_visible(_stack_command("render"))
            _run_visible(_stack_command("validate"))
        deploy(selected)
        return 0
    except InstallerError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nInterrupted. No further actions were attempted.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
