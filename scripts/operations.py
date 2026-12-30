#!/usr/bin/env python3
"""Safely inspect, back up, update, and roll back individual stack services.

Only containers created by this repository's Compose project and mounted from this
checkout's runtime directory are eligible for mutating operations.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import tarfile
import time
import uuid
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Iterator

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
import stack
import xray

ROOT = Path(__file__).resolve().parents[1]
PROJECT_NAME = "iran-server-stack"
RUNTIME_DIR = ROOT / "runtime"
BACKUP_DIR = ROOT / "backups"
CANDIDATE_FILE = ROOT / "versions.lock.candidate.json"
BACKUP_SCHEMA = 1
BACKUP_MIN_FREE_BYTES = 64 * 1024 * 1024
BACKUP_SPACE_FACTOR = 1.15
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
BACKUP_ID_RE = re.compile(r"^[0-9]{8}T[0-9]{6}Z-(?:aether-[a-z0-9_-]+|x-ui)-[0-9a-f]{8}$")


class OperationsError(Exception):
    pass


class EgressUnverifiedError(OperationsError):
    """External egress could not be verified because of a transient network failure."""



def service_names() -> list[str]:
    return sorted(stack.compose_document()["services"].keys())


def _service_id(service: str) -> str:
    if service == "x-ui":
        return service
    if isinstance(service, str) and re.fullmatch(r"aether-[a-z0-9_-]+", service):
        return service.removeprefix("aether-")
    raise OperationsError(f"Unknown service: {service}")


def service_roots(service: str) -> list[Path]:
    """All runtime paths that must be captured/restored for a service."""
    instance_id = _service_id(service)
    if instance_id == "x-ui":
        return [
            RUNTIME_DIR / "3xui",
            RUNTIME_DIR / "3xui-crontabs",
            RUNTIME_DIR / "acme",
            RUNTIME_DIR / "certs",
        ]
    return [
        RUNTIME_DIR / "aether" / instance_id,
        RUNTIME_DIR / "env" / f"{instance_id}.env",
    ]


def required_mount_mapping(service: str) -> dict[Path, str]:
    roots = service_roots(service)
    if service == "x-ui":
        return {
            roots[0]: "/etc/x-ui",
            roots[1]: "/etc/crontabs",
            roots[2]: "/root/.acme.sh",
            roots[3]: "/root/cert",
        }
    return {roots[0]: "/data"}


def required_mount_roots(service: str) -> list[Path]:
    return list(required_mount_mapping(service).keys())


def env_file_for(service: str) -> Path:
    if service == "x-ui":
        stack.check_env_for_deploy()
        return stack.ENV_FILE
    if stack.ENV_FILE.is_file():
        text = stack.ENV_FILE.read_text(encoding="utf-8", errors="replace")
        if (
            "REPLACE_WITH_A_LONG_RANDOM_PATH" not in text
            and re.search(r"(?m)^XUI_INIT_WEB_BASE_PATH=.+$", text)
        ):
            return stack.ENV_FILE
    if not stack.ENV_EXAMPLE.is_file():
        raise OperationsError("A usable .env or .env.example is required for Compose interpolation")
    return stack.ENV_EXAMPLE


def _compose_prefix(service: str, env_file: Path, override: Path | None = None) -> list[str]:
    command = stack.compose_base(env_file)
    command += ["--project-name", PROJECT_NAME]
    if service == "x-ui":
        command += ["--profile", "panel"]
    if override is not None:
        command += ["-f", str(override)]
    return command


def run_compose(
    service: str,
    args: list[str],
    env_file: Path,
    override: Path | None = None,
    *,
    check: bool = True,
) -> int:
    command = _compose_prefix(service, env_file, override) + args
    print("$ " + " ".join(command))
    try:
        result = subprocess.run(command, cwd=ROOT, check=False)
    except FileNotFoundError as exc:
        raise OperationsError("Docker CLI not found") from exc
    if check and result.returncode != 0:
        raise OperationsError(f"Docker Compose command failed with exit code {result.returncode}")
    return result.returncode


def inspect_container(service: str) -> dict[str, Any]:
    container = inspect_container_optional(service)
    if container is None:
        definition = stack.compose_document()["services"].get(service) or {}
        container_name = definition.get("container_name", service)
        raise OperationsError(f"Container {container_name} was not found")
    validate_container_scope(service, container)
    return container


def inspect_container_optional(service: str) -> dict[str, Any] | None:
    """Inspect by fixed name; return None only when Docker confirms it is absent."""
    document = stack.compose_document()
    definition = document["services"].get(service)
    if not isinstance(definition, dict):
        raise OperationsError(f"Unknown service: {service}")
    container_name = definition.get("container_name")
    if not isinstance(container_name, str) or not container_name:
        raise OperationsError(f"No fixed container name configured for {service}")
    try:
        result = subprocess.run(
            ["docker", "inspect", container_name],
            capture_output=True,
            text=True,
            check=False,
            timeout=20,
        )
    except FileNotFoundError as exc:
        raise OperationsError("Docker CLI not found") from exc
    except subprocess.TimeoutExpired as exc:
        raise OperationsError("Timed out inspecting Docker container") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").lower()
        if "no such object" in detail or "no such container" in detail:
            return None
        raise OperationsError(f"Could not inspect {container_name}: Docker did not confirm the container is absent")
    try:
        items = json.loads(result.stdout)
        container = items[0]
    except (json.JSONDecodeError, IndexError, TypeError) as exc:
        raise OperationsError(f"Docker returned invalid inspect data for {container_name}") from exc
    if not isinstance(container, dict):
        raise OperationsError(f"Docker returned invalid container data for {container_name}")
    return container

def _panel_runtime_layout_current(container: dict[str, Any]) -> bool:
    actual_binds = {
        (os.path.realpath(mount.get("Source", "")), mount.get("Destination"))
        for mount in (container.get("Mounts") or [])
        if mount.get("Type") == "bind" and mount.get("Source")
    }
    expected = {
        (os.path.realpath(source), destination)
        for source, destination in required_mount_mapping("x-ui").items()
    }
    wrapper = (
        os.path.realpath(ROOT / "x-ui" / "docker-entrypoint-wrapper.sh"),
        "/usr/local/bin/iran-stack-3xui-entrypoint.sh",
    )
    return actual_binds == expected | {wrapper}


def validate_container_scope(service: str, container: dict[str, Any], *, require_host_network: bool = True) -> None:
    """Reject containers not owned by this Compose project and checkout."""
    labels = (container.get("Config") or {}).get("Labels") or {}
    if labels.get("com.docker.compose.project") != PROJECT_NAME:
        raise OperationsError(
            f"Refusing to operate on {service}: Compose project label does not match {PROJECT_NAME!r}"
        )
    if labels.get("com.docker.compose.service") != service:
        raise OperationsError(
            f"Refusing to operate on {service}: Compose service label does not match {service!r}"
        )

    actual_mounts = {
        (os.path.realpath(mount.get("Source", "")), mount.get("Destination"))
        for mount in (container.get("Mounts") or [])
        if mount.get("Source")
    }
    actual_binds = {
        (os.path.realpath(mount.get("Source", "")), mount.get("Destination"))
        for mount in (container.get("Mounts") or [])
        if mount.get("Type") == "bind" and mount.get("Source")
    }
    expected_mounts = {
        (os.path.realpath(source), destination)
        for source, destination in required_mount_mapping(service).items()
    }
    if service == "x-ui":
        legacy_mounts = {
            item for item in expected_mounts if item[1] != "/etc/crontabs"
        }
        wrapper_mount = (
            os.path.realpath(ROOT / "x-ui" / "docker-entrypoint-wrapper.sh"),
            "/usr/local/bin/iran-stack-3xui-entrypoint.sh",
        )
        current_mounts = expected_mounts | {wrapper_mount}
        if actual_binds == legacy_mounts:
            accepted_mounts = legacy_mounts
        elif actual_binds == current_mounts:
            accepted_mounts = current_mounts
        else:
            raise OperationsError(
                "Refusing to operate on x-ui: panel runtime mounts are neither the safe legacy layout nor the managed Docker layout"
            )
    else:
        if not expected_mounts.issubset(actual_mounts):
            raise OperationsError(
                f"Refusing to operate on {service}: runtime mount paths/destinations do not match this checkout"
            )
        accepted_mounts = expected_mounts
    unexpected_binds = actual_binds - accepted_mounts
    if unexpected_binds:
        raise OperationsError(f"Refusing to operate on {service}: unexpected host bind mount detected")
    if service == "x-ui" and require_host_network and (container.get("HostConfig") or {}).get("NetworkMode") != "host":
        raise OperationsError("Refusing to operate on x-ui: container is not using the expected host network")
    if service.startswith("aether-"):
        instance_id = _service_id(service)
        instance = next((item for item in stack.load_instances() if item["id"] == instance_id), None)
        if instance is None:
            raise OperationsError(f"No instance manifest found for {service}")
        port_key = f"{instance['container_port']}/tcp"
        expected_binding = ("127.0.0.1", str(instance["host_port"]))

        # HostConfig retains the configured publish address even while the
        # container is stopped. NetworkSettings.Ports may be empty in that state.
        configured_bindings = (
            (container.get("HostConfig") or {}).get("PortBindings") or {}
        ).get(port_key) or []
        actual_configured = {
            (item.get("HostIp"), item.get("HostPort"))
            for item in configured_bindings
            if isinstance(item, dict)
        }
        if actual_configured != {expected_binding}:
            raise OperationsError(
                f"Refusing to operate on {service}: configured TCP port does not match the loopback manifest"
            )

        # While running, also verify Docker's effective runtime mapping.
        # A stopped container has no active runtime mapping to inspect.
        state = container.get("State") or {}
        if state.get("Running"):
            runtime_bindings = (
                (container.get("NetworkSettings") or {}).get("Ports") or {}
            ).get(port_key) or []
            actual_runtime = {
                (item.get("HostIp"), item.get("HostPort"))
                for item in runtime_bindings
                if isinstance(item, dict)
            }
            if actual_runtime != {expected_binding}:
                raise OperationsError(
                    f"Refusing to operate on {service}: published TCP port does not match the loopback manifest"
                )


def _instance_host_port(service: str) -> int:
    instance_id = _service_id(service)
    if instance_id == "x-ui":
        raise OperationsError("The 3x-ui panel has no fixed health-check port in this manifest")
    for item in stack.load_instances():
        if item["id"] == instance_id:
            return int(item["host_port"])
    raise OperationsError(f"No instance manifest found for {service}")


def tcp_listener_open(port: int, timeout: float = 2.0) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def wait_for_tcp(port: int, timeout: float = 40.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if tcp_listener_open(port, timeout=1.5):
            return True
        time.sleep(1.0)
    return False


CLOUDFLARE_TRACE_URL = "https://www.cloudflare.com/cdn-cgi/trace"
TRACE_STATUS_MARKER = "__IRAN_SERVER_STACK_HTTP_STATUS__="



def instance_expected_warp(service: str) -> str:
    instance_id = _service_id(service)
    for item in stack.load_instances():
        if item["id"] == instance_id:
            value = (item.get("healthcheck") or {}).get("expected_warp")
            if value not in ("on", "off"):
                raise OperationsError(f"{service} has no valid healthcheck.expected_warp in its manifest")
            return value
    raise OperationsError(f"No instance manifest found for {service}")


def parse_cloudflare_trace(body: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for line in body.splitlines():
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        if re.fullmatch(r"[a-z_]+", key):
            fields[key] = value.strip()
    return fields


def _socks5_egress_check_once(
    port: int,
    expected_warp: str,
    *,
    timeout: int = 30,
) -> tuple[bool, str]:
    """Perform one HTTPS egress probe through a local SOCKS5 listener."""
    if expected_warp not in ("on", "off"):
        return False, "invalid expected WARP state in instance manifest"
    curl = shutil.which("curl")
    if not curl:
        return False, "curl is not installed; install prerequisites before using the egress health check"
    command = [
        curl,
        "--disable",
        "--fail",
        "--silent",
        "--show-error",
        "--max-time", str(timeout),
        "--connect-timeout", str(min(15, timeout)),
        "--noproxy", "",
        "--proxy", f"socks5h://127.0.0.1:{port}",
        "--proto", "=https",
        "--write-out", f"\n{TRACE_STATUS_MARKER}%{{http_code}}\n",
        CLOUDFLARE_TRACE_URL,
    ]
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout + 5,
        )
    except subprocess.TimeoutExpired:
        return False, f"SOCKS5 HTTPS egress timed out after {timeout} seconds"
    except OSError as exc:
        return False, f"could not execute curl: {exc}"
    output = result.stdout or ""
    status_pattern = re.compile(rf"(?m)^{re.escape(TRACE_STATUS_MARKER)}([0-9]{{3}})\s*$")
    status_match = status_pattern.search(output)
    if result.returncode != 0:
        detail = (result.stderr or "").strip().splitlines()
        suffix = f": {detail[-1][:180]}" if detail else ""
        return False, f"curl failed with exit code {result.returncode}{suffix}"
    if not status_match:
        return False, "Cloudflare trace response did not include an HTTP status marker"
    if status_match.group(1) != "200":
        return False, f"Cloudflare trace returned HTTP {status_match.group(1)}, expected 200"
    fields = parse_cloudflare_trace(output[:status_match.start()])
    observed_warp = fields.get("warp")
    if observed_warp not in ("on", "off"):
        return False, "Cloudflare trace response is missing a valid warp=on/off field"
    if not fields.get("loc"):
        return False, "Cloudflare trace response is missing the loc field"
    if observed_warp != expected_warp:
        return False, (
            f"SOCKS5 request reached Cloudflare, but warp={observed_warp}; "
            f"this instance expects warp={expected_warp}"
        )
    details = ["HTTPS egress verified", f"warp={observed_warp}", f"loc={fields['loc']}"]
    if fields.get("colo"):
        details.append(f"colo={fields['colo']}")
    return True, "; ".join(details)


def _is_transient_egress_failure(detail: str) -> bool:
    """Return True only for transport errors/temporary HTTP responses worth retrying."""
    lowered = detail.lower()
    if (
        "timed out" in lowered
        or "temporarily unavailable" in lowered
        or "connection reset by peer" in lowered
    ):
        return True
    if re.search(r"curl failed with exit code (?:5|6|7|18|28|35|52|55|56|92)\b", detail):
        return True
    if re.search(r"Cloudflare trace returned HTTP (?:408|425|429|500|502|503|504)\b", detail):
        return True
    if re.search(r"returned error: (?:408|425|429|500|502|503|504)\b", detail, re.I):
        return True
    return False


def socks5_egress_check(
    port: int,
    expected_warp: str,
    *,
    timeout: int = 30,
    attempts: int = 2,
    retry_delay: float = 2.0,
) -> tuple[bool, str]:
    """Verify HTTPS egress, retrying transient network failures without hiding configuration errors."""
    if attempts < 1:
        return False, "egress check attempts must be at least one"
    last_detail = "no egress check was attempted"
    for attempt in range(1, attempts + 1):
        healthy, detail = _socks5_egress_check_once(port, expected_warp, timeout=timeout)
        if healthy:
            if attempt > 1:
                detail += f" (passed on attempt {attempt}/{attempts})"
            return True, detail
        last_detail = detail
        if attempt >= attempts or not _is_transient_egress_failure(detail):
            break
        time.sleep(max(0.0, retry_delay) * attempt)
    if attempts > 1:
        last_detail += f" (attempts={attempt}/{attempts})"
    return False, last_detail


def verify_aether_egress(service: str, *, timeout: int = 30) -> tuple[bool, str]:
    port = _instance_host_port(service)
    expected_warp = instance_expected_warp(service)
    return socks5_egress_check(port, expected_warp, timeout=timeout)


def _require_aether_egress(service: str) -> None:
    healthy, detail = verify_aether_egress(service)
    if not healthy:
        message = f"{service} failed its SOCKS5 egress check: {detail}"
        if _is_transient_egress_failure(detail):
            raise EgressUnverifiedError(
                f"{service} external egress is unverified because of a transient network failure: {detail}"
            )
        raise OperationsError(message)



def _panel_env_value(key: str, default: str, env_file: Path | None = None) -> str:
    """Read one panel setting without displaying the environment file or secret values."""
    path = env_file or (stack.ENV_FILE if stack.ENV_FILE.is_file() else stack.ENV_EXAMPLE)
    if not path.is_file():
        return default
    try:
        content = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise OperationsError("Could not read panel configuration") from exc
    match = re.search(rf"(?m)^{re.escape(key)}=(.*)$", content)
    if not match:
        return default
    return match.group(1).strip().strip('"').strip("'").strip()


def _panel_database_subscription_port(db_path: Path) -> str | None:
    """Read subPort using SQLite read-only mode; never expose database contents."""
    from urllib.parse import quote
    import sqlite3

    if db_path.is_symlink() or not db_path.is_file():
        return None
    uri = f"file:{quote(str(db_path))}?mode=ro"
    try:
        with sqlite3.connect(uri, uri=True, timeout=3) as connection:
            rows = connection.execute(
                "SELECT value FROM settings WHERE key = 'subPort' ORDER BY id"
            ).fetchall()
        return str(rows[0][0]) if len(rows) == 1 else None
    except sqlite3.Error:
        return None


def _panel_http_reachable(port: int, base_path: str, timeout: float = 3.0) -> bool:
    """Probe only the configured private panel route; never log its path or response."""
    import http.client

    if not re.fullmatch(r"[A-Za-z0-9_-]{32,}", base_path):
        return False
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        connection.request("GET", f"/{base_path}/")
        response = connection.getresponse()
        response.read(1024)
        return 200 <= response.status < 400
    except (OSError, http.client.HTTPException):
        return False
    finally:
        connection.close()


def panel_application_health(
    panel_port: int,
    subscription_port: int,
    db_path: Path,
    base_path: str,
    *,
    panel_probe_port: int | None = None,
    subscription_probe_port: int | None = None,
) -> tuple[str, str]:
    """Run read-only 3x-ui checks.

    Configured ports are compared with the panel database. Optional probe ports
    let isolated tests use Docker's published host ports without confusing them
    with the ports configured inside 3x-ui.
    """
    panel_probe_port = panel_port if panel_probe_port is None else panel_probe_port
    subscription_probe_port = (
        subscription_port
        if subscription_probe_port is None
        else subscription_probe_port
    )
    panel_tcp = tcp_listener_open(panel_probe_port)
    subscription_tcp = tcp_listener_open(subscription_probe_port)
    if not panel_tcp or not subscription_tcp:
        missing = []
        if not panel_tcp:
            missing.append("management TCP listener")
        if not subscription_tcp:
            missing.append("subscription TCP listener")
        return "DOWN", "unreachable " + " and ".join(missing)

    stored_port = _panel_database_subscription_port(db_path)
    if stored_port is None:
        return "UNVERIFIED", "panel database subPort could not be read unambiguously"
    if stored_port != str(subscription_port):
        return "DEGRADED", "database subPort does not match the configured subscription port"
    if not _panel_http_reachable(panel_probe_port, base_path):
        return "DEGRADED", "panel HTTP endpoint did not return a successful response"
    return "HEALTHY", (
        f"management TCP/{panel_port}; subscription TCP/{subscription_port}; "
        "database subPort matches; panel HTTP endpoint reachable"
    )


def health_one(service: str) -> bool:
    try:
        container = inspect_container_optional(service)
        if container is None:
            if service == "x-ui":
                print("x-ui: UNVERIFIED (optional panel profile is not deployed)")
                return True
            print(f"{service}: DOWN (container not found)")
            return False
        validate_container_scope(service, container)
    except OperationsError:
        print(f"{service}: UNVERIFIED (container ownership or configuration could not be verified)")
        return False
    state = container.get("State") or {}
    if not state.get("Running"):
        print(f"{service}: DOWN (container state={state.get('Status', 'unknown')})")
        return False
    health = state.get("Health") or {}
    health_status = health.get("Status")
    if health_status == "unhealthy":
        print(f"{service}: DOWN (Docker healthcheck is unhealthy)")
        return False
    if service == "x-ui":
        try:
            panel_port = int(_panel_env_value("XUI_PORT", "20530"))
            subscription_port = int(_panel_env_value("XUI_SUB_PORT", "18443"))
            if not (1 <= panel_port <= 65535 and 1 <= subscription_port <= 65535):
                raise ValueError
            base_path = _panel_env_value("XUI_INIT_WEB_BASE_PATH", "")
            if not re.fullmatch(r"[A-Za-z0-9_-]{32,}", base_path):
                raise OperationsError("private panel route is not configured safely")
        except (ValueError, OperationsError):
            print("x-ui: UNVERIFIED (panel health-check configuration is invalid or unavailable)")
            return False
        status, detail = panel_application_health(
            panel_port, subscription_port, RUNTIME_DIR / "3xui" / "x-ui.db", base_path
        )
        print(f"x-ui: {status}; {detail}")
        return status == "HEALTHY"
    port = _instance_host_port(service)
    if not tcp_listener_open(port):
        print(f"{service}: DOWN (TCP listener 127.0.0.1:{port} is not reachable)")
        return False
    healthy, detail = verify_aether_egress(service)
    if not healthy:
        if _is_transient_egress_failure(detail):
            print(f"{service}: UNVERIFIED; TCP listener reachable, external egress check failed transiently: {detail}")
        else:
            print(f"{service}: DEGRADED; TCP listener reachable, but {detail}")
        return False
    suffix = f"127.0.0.1:{port}; {detail}"
    suffix += f"; Docker health={health_status}" if health_status else "; Docker healthcheck=absent"
    print(f"{service}: HEALTHY; {suffix}")
    return True



def cmd_health(args: argparse.Namespace) -> int:
    stack.render()
    selected = [args.service] if args.service else service_names()
    results = [health_one(service) for service in selected]
    return 0 if all(results) else 1


def _assert_no_symlinks(path: Path) -> None:
    if path.is_symlink():
        raise OperationsError(f"Backup refused: symlink found at {path}")
    if not path.exists():
        return
    if path.is_dir():
        for current, dirs, files in os.walk(path, followlinks=False):
            current_path = Path(current)
            for name in dirs + files:
                entry = current_path / name
                if entry.is_symlink():
                    raise OperationsError(f"Backup refused: symlink found at {entry}")


def _relative_roots(service: str, *, include_manifest: bool = False) -> list[str]:
    roots = [path.relative_to(ROOT).as_posix() for path in service_roots(service)]
    if include_manifest:
        if not service.startswith("aether-"):
            raise OperationsError("Only Aether instance backups may include a manifest")
        roots.append((ROOT / "aether" / "instances" / f"{_service_id(service)}.json").relative_to(ROOT).as_posix())
    return roots


def _open_regular_file(path: Path, *, description: str):
    """Open a regular file without following symlinks or blocking on special files."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        file_fd = os.open(path, flags)
    except OSError as exc:
        raise OperationsError(
            f"{description} must be a regular, non-symlink file"
        ) from exc
    try:
        if not stat.S_ISREG(os.fstat(file_fd).st_mode):
            raise OperationsError(f"{description} must be a regular file")
        handle = os.fdopen(file_fd, "rb")
        file_fd = -1
        return handle
    finally:
        if file_fd >= 0:
            os.close(file_fd)


def sha256_file(path: Path) -> str:
    """Hash a regular file without following symlinks or blocking on special files."""
    digest = hashlib.sha256()
    with _open_regular_file(path, description="File to checksum") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()




def estimate_snapshot_bytes(roots: list[Path]) -> int:
    """Conservative uncompressed size estimate used before taking services offline."""
    total = 0
    for root in roots:
        if not root.exists():
            continue
        if root.is_file():
            total += root.stat().st_size
            continue
        for current, _, files in os.walk(root, followlinks=False):
            for name in files:
                path = Path(current) / name
                if path.is_symlink():
                    raise OperationsError(f"Backup refused: symlink found at {path}")
                try:
                    total += path.stat().st_size
                except OSError as exc:
                    raise OperationsError("Could not estimate backup size safely") from exc
    return total


def require_backup_space(roots: list[Path], *, destination: Path | None = None) -> int:
    """Require free space for a conservative snapshot plus fixed headroom."""
    target = destination or BACKUP_DIR
    if target.is_symlink():
        raise OperationsError("Backup destination must not be a symlink")
    probe = target
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    if not probe.is_dir():
        raise OperationsError("Backup destination parent is not a directory")
    estimated = estimate_snapshot_bytes(roots)
    required = max(BACKUP_MIN_FREE_BYTES, int(estimated * BACKUP_SPACE_FACTOR) + BACKUP_MIN_FREE_BYTES)
    try:
        free = shutil.disk_usage(probe).free
    except OSError as exc:
        raise OperationsError("Could not determine free disk space for backup") from exc
    if free < required:
        raise OperationsError(
            f"Insufficient disk space for backup: need at least {required} bytes, have {free} bytes; "
            "service data was not modified"
        )
    return required


def _backup_inventory() -> list[tuple[str, dict[str, Any] | None, str | None]]:
    """Return valid backup records and safely report malformed ones."""
    if BACKUP_DIR.is_symlink():
        raise OperationsError("Backup directory must not be a symlink")
    if not BACKUP_DIR.exists():
        return []
    records = []
    for path in sorted(BACKUP_DIR.glob("*.json")):
        backup_id = path.stem
        if not BACKUP_ID_RE.fullmatch(backup_id) or path.is_symlink():
            continue
        try:
            metadata, _, _ = load_backup(backup_id)
            records.append((backup_id, metadata, None))
        except (OperationsError, OSError, json.JSONDecodeError) as exc:
            records.append((backup_id, None, str(exc)))
    return records


def cmd_backup_list(args: argparse.Namespace) -> int:
    records = _backup_inventory()
    if not records:
        print("No backups found.")
        return 0
    for backup_id, metadata, error in records:
        if metadata is None:
            print(f"{backup_id} | INVALID | {error}")
            continue
        size = (BACKUP_DIR / metadata["archive"]).stat().st_size
        print(f"{backup_id} | {metadata['service']} | {metadata['reason']} | "
              f"{metadata['created_at']} | {size} bytes | CHECKSUM OK")
    return 0


def validate_snapshot_archive(
    archive_path: Path | None,
    service: str,
    *,
    archive_file: Any | None = None,
    include_manifest: bool = False,
) -> list[tarfile.TarInfo]:
    """Validate restorable archive structure and read every file payload."""
    expected_roots = set(_relative_roots(service, include_manifest=include_manifest))
    required_roots = {
        path.relative_to(ROOT).as_posix()
        for path in required_mount_roots(service)
    }

    seen: set[str] = set()
    member_types: dict[str, str] = {}

    try:
        if archive_file is None and archive_path is None:
            raise OperationsError("Backup archive path is required")
        archive_context = (
            _open_regular_file(archive_path, description="Backup archive")
            if archive_file is None
            else nullcontext(archive_file)
        )
        with archive_context as archive_handle:
            with tarfile.open(fileobj=archive_handle, mode="r:gz") as archive:
                members = archive.getmembers()

                for member in members:
                    raw_name = member.name
                    normalized_name = raw_name[:-1] if raw_name.endswith("/") else raw_name

                    if (
                        not normalized_name
                        or normalized_name.startswith("/")
                        or "\\" in normalized_name
                    ):
                        raise OperationsError("Unsafe path found in backup archive")

                    parts = normalized_name.split("/")
                    if any(part in {"", ".", ".."} for part in parts):
                        raise OperationsError("Unsafe path found in backup archive")

                    normalized = PurePosixPath(normalized_name).as_posix()
                    if not any(
                        normalized == root or normalized.startswith(root + "/")
                        for root in expected_roots
                    ):
                        raise OperationsError(
                            f"Unexpected path in backup archive: {member.name}"
                        )

                    if normalized in seen:
                        raise OperationsError(
                            f"Duplicate path in backup archive: {member.name}"
                        )
                    seen.add(normalized)

                    if member.issym() or member.islnk() or member.isdev():
                        raise OperationsError(
                            f"Unsupported file type in backup archive: {member.name}"
                        )

                    if not (member.isdir() or member.isfile()):
                        raise OperationsError(
                            f"Unsupported file type in backup archive: {member.name}"
                        )

                    if member.size < 0:
                        raise OperationsError(
                            f"Invalid file size in backup archive: {member.name}"
                        )

                    member_types[normalized] = "dir" if member.isdir() else "file"

                for root in required_roots:
                    if member_types.get(root) != "dir":
                        raise OperationsError(
                            f"Required directory missing or invalid in backup: {root}"
                        )

                if include_manifest:
                    manifest_root = (ROOT / "aether" / "instances" / f"{_service_id(service)}.json").relative_to(ROOT).as_posix()
                    if member_types.get(manifest_root) != "file":
                        raise OperationsError("Removal backup is missing the instance manifest")

                for root in expected_roots - required_roots:
                    if root in member_types and member_types[root] != "file":
                        raise OperationsError(
                            f"Optional file root has an invalid type: {root}"
                        )

                for path in member_types:
                    parent = PurePosixPath(path).parent
                    while parent.parts:
                        parent_name = parent.as_posix()
                        if member_types.get(parent_name) == "file":
                            raise OperationsError(
                                f"File/directory conflict in backup archive: {path}"
                            )
                        parent = parent.parent

                for member in members:
                    if not member.isfile():
                        continue
                    source = archive.extractfile(member)
                    if source is None:
                        raise OperationsError(
                            f"Could not read backup member: {member.name}"
                        )

                    with source:
                        total = 0
                        while True:
                            chunk = source.read(1024 * 1024)
                            if not chunk:
                                break
                            total += len(chunk)

                    if total != member.size:
                        raise OperationsError(
                            f"Incomplete file in backup archive: {member.name}"
                        )

                if include_manifest:
                    manifest_name = (ROOT / "aether" / "instances" / f"{_service_id(service)}.json").relative_to(ROOT).as_posix()
                    manifest_info = archive.getmember(manifest_name)
                    manifest_stream = archive.extractfile(manifest_info)
                    if manifest_stream is None:
                        raise OperationsError("Could not read manifest from removal backup")
                    with manifest_stream:
                        try:
                            manifest_data = json.load(manifest_stream)
                        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                            raise OperationsError("Removal backup contains invalid manifest JSON") from exc
                    if not isinstance(manifest_data, dict) or manifest_data.get("id") != _service_id(service):
                        raise OperationsError("Removal backup manifest ID does not match its service")

    except OperationsError:
        raise
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise OperationsError(
            f"Backup archive validation failed: {exc}"
        ) from exc

    return members


def cmd_backup_verify(args: argparse.Namespace) -> int:
    records = _backup_inventory()
    if args.backup_id:
        records = [record for record in records if record[0] == args.backup_id]
        if not records:
            raise OperationsError(f"Backup not found: {args.backup_id}")
    failed = 0
    for backup_id, metadata, error in records:
        if metadata is None:
            print(f"{backup_id}: INVALID ({error})")
            failed += 1
            continue
        try:
            validate_snapshot_archive(
                BACKUP_DIR / metadata["archive"],
                metadata["service"],
                include_manifest=metadata.get("reason") == "instance-removal",
            )
            print(f"{backup_id}: checksum, archive structure and full payload verified")
        except (tarfile.TarError, OSError, EOFError, OperationsError) as exc:
            print(f"{backup_id}: INVALID archive ({exc})")
            failed += 1
    return 1 if failed else 0


def cmd_backup_prune(args: argparse.Namespace) -> int:
    if args.keep < 1:
        raise OperationsError("--keep must be at least 1")
    by_service: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    unsafe_backup_ids: list[str] = []
    for backup_id, metadata, _ in _backup_inventory():
        # Invalid files and every operational safety/update snapshot are protected.
        if metadata is None or metadata.get("reason") != "manual-backup":
            continue
        service = metadata.get("service")
        if not isinstance(service, str):
            continue
        archive_path = BACKUP_DIR / metadata["archive"]
        if archive_path.is_symlink():
            unsafe_backup_ids.append(backup_id)
            continue
        try:
            validate_snapshot_archive(archive_path, service, include_manifest=metadata.get("reason") == "instance-removal")
        except (OperationsError, OSError, tarfile.TarError, EOFError) as exc:
            print(f"Protecting invalid manual backup {backup_id}; it does not count toward retention: {exc}")
            continue
        by_service.setdefault(service, []).append((backup_id, metadata))
    candidates = []
    for items in by_service.values():
        items.sort(key=lambda item: str(item[1].get("created_at", "")), reverse=True)
        candidates.extend(backup_id for backup_id, _ in items[args.keep:])
    if not candidates:
        print("No manual backups are eligible for pruning.")
        return 0
    print(("Deleting" if args.apply else "Dry run; would delete") + " these old manual backups:")
    for backup_id in candidates:
        print(f"  {backup_id}")
    if not args.apply:
        print("No files were changed. Re-run with --apply to delete these archives and metadata.")
        return 0
    confirm("PRUNE MANUAL BACKUPS", args.yes)
    for backup_id in unsafe_backup_ids:
        archive_path = BACKUP_DIR / f"{backup_id}.tar.gz"
        if archive_path.is_symlink():
            raise OperationsError(f"Refusing to prune symlinked backup: {backup_id}")
    deletion_targets: list[tuple[str, Path, Path]] = []
    for backup_id in candidates:
        metadata_path = BACKUP_DIR / f"{backup_id}.json"
        archive_path = BACKUP_DIR / f"{backup_id}.tar.gz"
        if metadata_path.is_symlink() or archive_path.is_symlink():
            raise OperationsError(f"Refusing to prune symlinked backup: {backup_id}")
        if not metadata_path.is_file() or not archive_path.is_file():
            raise OperationsError(f"Refusing to prune incomplete backup: {backup_id}")
        deletion_targets.append((backup_id, metadata_path, archive_path))

    # Move every selected pair into a private quarantine first. If staging
    # any file fails, move everything already staged back to its original path.
    quarantine_dir = BACKUP_DIR / f".prune-{uuid.uuid4().hex}"
    quarantine_dir.mkdir(mode=0o700)
    staged: list[tuple[Path, Path]] = []
    try:
        for _backup_id, metadata_path, archive_path in deletion_targets:
            for original in (metadata_path, archive_path):
                quarantined = quarantine_dir / original.name
                os.replace(original, quarantined)
                staged.append((original, quarantined))
    except OSError as stage_error:
        recovery_errors: list[str] = []
        for original, quarantined in reversed(staged):
            try:
                os.replace(quarantined, original)
            except OSError as recovery_error:
                recovery_errors.append(f"{original.name}: {recovery_error}")
        if not recovery_errors:
            quarantine_dir.rmdir()
            raise OperationsError(
                f"Could not stage backups for pruning: {stage_error}. "
                "All staged files were returned to their original locations; no backup was deleted."
            ) from stage_error
        raise OperationsError(
            f"Could not stage backups for pruning: {stage_error}. "
            f"Some files remain in {quarantine_dir}; recovery errors: {'; '.join(recovery_errors)}"
        ) from stage_error

    try:
        shutil.rmtree(quarantine_dir)
    except OSError as cleanup_error:
        raise OperationsError(
            f"Backups were moved to private quarantine {quarantine_dir}, "
            f"but quarantine cleanup failed: {cleanup_error}. "
            "Preserve that directory; do not delete it manually until its contents are reviewed."
        ) from cleanup_error
    print(f"Pruned {len(deletion_targets)} manual backup(s).")
    return 0


def expected_image_repository(service: str) -> str:
    component = "x-ui" if service == "x-ui" else "aether"
    repository = stack.load_lock()["components"][component].get("repository")
    if not isinstance(repository, str) or not repository:
        raise OperationsError(f"No trusted image repository is configured for {component}")
    return repository


def validate_image_for_service(service: str, image: str) -> None:
    repository = expected_image_repository(service)
    prefix = repository + "@"
    if not image.startswith(prefix) or not DIGEST_RE.fullmatch(image[len(prefix):]):
        raise OperationsError(f"Image reference is not an approved digest-pinned {service} image")


def create_snapshot(service: str, image: str, reason: str, *, include_manifest: bool = False) -> dict[str, Any]:
    validate_image_for_service(service, image)
    if service == "x-ui":
        # On the first backup/update after introducing the persistent cron
        # volume, import the old container-layer crontab before snapshotting.
        stack._prepare_runtime_for_services(["x-ui"], root=ROOT)
    roots = service_roots(service)
    if include_manifest:
        if not service.startswith("aether-"):
            raise OperationsError("Only Aether instances can include a manifest in a removal snapshot")
        roots = [*roots, ROOT / "aether" / "instances" / f"{_service_id(service)}.json"]
    required = set(required_mount_roots(service))
    allow_empty_missing_runtime = include_manifest and service.startswith("aether-")
    for path in required:
        if not path.is_dir():
            if allow_empty_missing_runtime and not path.exists() and not path.is_symlink():
                continue
            raise OperationsError(f"Required runtime directory is missing: {path.relative_to(ROOT)}")
    for path in roots:
        _assert_no_symlinks(path)
        # Never follow a symlink in the runtime path's parent chain.
        relative_parent = path.relative_to(ROOT).parent
        cursor = ROOT
        for part in relative_parent.parts:
            cursor = cursor / part
            if cursor.is_symlink():
                raise OperationsError(f"Backup refused: symlink in runtime path: {cursor}")

    if BACKUP_DIR.is_symlink():
        raise OperationsError("Backup directory must not be a symlink")
    BACKUP_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        os.chmod(BACKUP_DIR, 0o700)
    except OSError as exc:
        raise OperationsError(
            "Could not secure backup directory permissions (required mode: 0700)"
        ) from exc
    require_backup_space(roots)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup_id = f"{stamp}-{service}-{uuid.uuid4().hex[:8]}"
    archive_path = BACKUP_DIR / f"{backup_id}.tar.gz"
    temporary_archive = BACKUP_DIR / f".{backup_id}.{uuid.uuid4().hex}.tmp"
    metadata_path = BACKUP_DIR / f"{backup_id}.json"

    try:
        with tarfile.open(temporary_archive, mode="w:gz", format=tarfile.PAX_FORMAT) as archive:
            for path in roots:
                if path.exists():
                    archive.add(path, arcname=path.relative_to(ROOT).as_posix(), recursive=True)
                elif allow_empty_missing_runtime and path in required:
                    # A newly created but never-started Aether container may not
                    # have caused Docker to create its bind-mounted data directory.
                    # Store an explicit empty directory so the removal snapshot
                    # remains structurally valid and can be restored safely.
                    member = tarfile.TarInfo(path.relative_to(ROOT).as_posix() + "/")
                    member.type = tarfile.DIRTYPE
                    member.mode = 0o700
                    archive.addfile(member)
        os.chmod(temporary_archive, 0o600)
        os.replace(temporary_archive, archive_path)
        os.chmod(archive_path, 0o600)
    except Exception:
        temporary_archive.unlink(missing_ok=True)
        archive_path.unlink(missing_ok=True)
        raise

    metadata: dict[str, Any] = {
        "schema": BACKUP_SCHEMA,
        "backup_id": backup_id,
        "service": service,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "reason": reason,
        "image": image,
        "roots": _relative_roots(service, include_manifest=include_manifest),
        "archive": archive_path.name,
        "archive_sha256": sha256_file(archive_path),
        "restorable": True,
    }
    try:
        write_metadata(metadata_path, metadata)
    except Exception as publication_error:
        cleanup_errors: list[str] = []
        # Metadata publication can fail after its atomic rename (for example,
        # if the final permission adjustment fails). Remove both possible
        # artifacts so an incomplete snapshot is not left looking valid.
        for artifact in (metadata_path, archive_path):
            try:
                artifact.unlink(missing_ok=True)
            except OSError as cleanup_error:
                cleanup_errors.append(f"{artifact.name}: {cleanup_error}")
        if cleanup_errors:
            raise OperationsError(
                f"Snapshot publication failed: {publication_error}. "
                "Could not remove every incomplete snapshot artifact; preserve: "
                + "; ".join(cleanup_errors)
            ) from publication_error
        raise
    return metadata


def write_metadata(path: Path, metadata: dict[str, Any]) -> None:
    if path.parent != BACKUP_DIR:
        raise OperationsError("Metadata path must be inside the backup directory")
    if BACKUP_DIR.is_symlink():
        raise OperationsError("Backup directory must not be a symlink")
    BACKUP_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        os.chmod(BACKUP_DIR, 0o700)
    except OSError as exc:
        raise OperationsError(
            "Could not secure backup directory permissions (required mode: 0700)"
        ) from exc
    temporary = path.with_name(path.name + f".{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("x", encoding="utf-8") as handle:
            json.dump(metadata, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
        os.chmod(path, 0o600)
    finally:
        temporary.unlink(missing_ok=True)


def load_backup(backup_id: str) -> tuple[dict[str, Any], Path, Path]:
    if not BACKUP_ID_RE.fullmatch(backup_id):
        raise OperationsError("Invalid backup ID")
    if BACKUP_DIR.is_symlink():
        raise OperationsError("Backup directory must not be a symlink")
    metadata_path = BACKUP_DIR / f"{backup_id}.json"
    archive_path = BACKUP_DIR / f"{backup_id}.tar.gz"
    if metadata_path.is_symlink() or archive_path.is_symlink():
        raise OperationsError("Backup files must not be symlinks")
    if not metadata_path.exists():
        raise OperationsError(f"Backup not found: {backup_id}")
    try:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        metadata_fd = os.open(metadata_path, flags)
    except FileNotFoundError as exc:
        raise OperationsError(f"Backup not found: {backup_id}") from exc
    except OSError as exc:
        raise OperationsError("Backup metadata must be a regular, non-symlink file") from exc
    try:
        if not stat.S_ISREG(os.fstat(metadata_fd).st_mode):
            raise OperationsError("Backup metadata must be a regular file")
        with os.fdopen(metadata_fd, "r", encoding="utf-8") as handle:
            metadata_fd = -1
            metadata = json.load(handle)
    except json.JSONDecodeError as exc:
        raise OperationsError("Backup metadata is invalid JSON") from exc
    finally:
        if metadata_fd >= 0:
            os.close(metadata_fd)
    if not isinstance(metadata, dict) or metadata.get("schema") != BACKUP_SCHEMA:
        raise OperationsError("Unsupported backup metadata schema")
    if metadata.get("backup_id") != backup_id:
        raise OperationsError("Backup metadata ID does not match its filename")
    service = metadata.get("service")
    _service_id(service if isinstance(service, str) else "")
    include_manifest = metadata.get("reason") == "instance-removal"
    if metadata.get("roots") != _relative_roots(service, include_manifest=include_manifest):
        raise OperationsError("Backup paths do not match the expected service runtime paths")
    if metadata.get("archive") != archive_path.name or not archive_path.is_file():
        raise OperationsError("Backup archive is missing or has an unexpected name")
    if metadata.get("restorable") is not True:
        raise OperationsError("This backup is not marked as restorable")
    image = metadata.get("image")
    if not isinstance(image, str):
        raise OperationsError("Backup does not contain an image reference")
    validate_image_for_service(service, image)
    recorded_digest = metadata.get("archive_sha256")
    if not isinstance(recorded_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", recorded_digest):
        raise OperationsError("Backup archive checksum is missing or invalid")
    if sha256_file(archive_path) != recorded_digest:
        raise OperationsError("Backup archive checksum mismatch; refusing to restore")
    return metadata, metadata_path, archive_path


def _safe_remove(path: Path) -> None:
    if path.is_symlink():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)
    elif path.exists():
        path.unlink()


def restore_snapshot(backup_id: str) -> dict[str, Any]:
    metadata, _, archive_path = load_backup(backup_id)
    # Keep one verified file descriptor for checksum revalidation, structural
    # validation, and extraction. Never reopen the archive path after validation.
    with _open_regular_file(archive_path, description="Backup archive") as archive_file:
        digest = hashlib.sha256()
        for chunk in iter(lambda: archive_file.read(1024 * 1024), b""):
            digest.update(chunk)
        if digest.hexdigest() != metadata.get("archive_sha256"):
            raise OperationsError("Backup archive checksum mismatch; refusing to restore")
        archive_file.seek(0)
        return _restore_snapshot_from_archive(metadata, archive_file)


def _restore_snapshot_from_archive(
    metadata: dict[str, Any],
    archive_file: Any,
) -> dict[str, Any]:
    service = metadata["service"]
    include_manifest = metadata.get("reason") == "instance-removal"
    expected_roots = set(_relative_roots(service, include_manifest=include_manifest))
    # Validate and later extract through the same already-open file descriptor.
    validation_options = {"include_manifest": True} if include_manifest else {}
    members = validate_snapshot_archive(
        None,
        service,
        archive_file=archive_file,
        **validation_options,
    )

    # Check capacity before deleting any current runtime data. The existing roots
    # are counted as reclaimable space because extraction starts only after removal.
    expanded_bytes = sum(member.size for member in members if member.isfile())
    current_bytes = estimate_snapshot_bytes([ROOT / relative for relative in expected_roots])
    try:
        free_bytes = shutil.disk_usage(ROOT).free
    except OSError as exc:
        raise OperationsError("Could not determine free disk space for restore") from exc
    required_free = expanded_bytes + BACKUP_MIN_FREE_BYTES
    if free_bytes + current_bytes < required_free:
        raise OperationsError(
            f"Insufficient disk space for restore: need {required_free} bytes after replacing "
            f"current runtime data, have at most {free_bytes + current_bytes} bytes; "
            "current runtime data was not modified"
        )

    # Phase 2: Check runtime parent paths before removing existing data.
    for relative in expected_roots:
        cursor = ROOT
        for part in Path(relative).parent.parts:
            cursor = cursor / part
            if cursor.is_symlink():
                raise OperationsError(
                    f"Restore refused: symlink in runtime path: {cursor}"
                )

    # Phase 3: Only now is it safe to remove the previous runtime roots.
    for relative in expected_roots:
        _safe_remove(ROOT / relative)

    # Phase 4: Extract the already validated archive.
    try:
        archive_file.seek(0)
        with tarfile.open(fileobj=archive_file, mode="r:gz") as archive:
            for member in archive.getmembers():
                relative = PurePosixPath(member.name.rstrip("/"))
                destination = ROOT.joinpath(*relative.parts)

                if member.isdir():
                    destination.mkdir(
                        mode=0o700,
                        parents=True,
                        exist_ok=True,
                    )
                    try:
                        os.chmod(destination, 0o700)
                    except OSError:
                        pass
                    continue

                destination.parent.mkdir(
                    mode=0o700,
                    parents=True,
                    exist_ok=True,
                )

                source = archive.extractfile(member)
                if source is None:
                    raise OperationsError(
                        f"Could not read backup member: {member.name}"
                    )

                with source, destination.open("xb") as target:
                    shutil.copyfileobj(source, target)

                try:
                    os.chmod(destination, member.mode & 0o700 or 0o600)
                except OSError:
                    pass

    except OperationsError:
        raise
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise OperationsError(
            f"Backup extraction failed: {exc}"
        ) from exc

    return metadata


def confirm(phrase: str, yes: bool) -> None:
    if yes:
        return
    print("This operation changes a running service and may cause downtime.")
    try:
        entered = input(f"Type exactly '{phrase}' to continue: ").strip()
    except EOFError as exc:
        raise OperationsError("Confirmation required; rerun interactively or use --yes") from exc
    if entered != phrase:
        raise OperationsError("Confirmation did not match; no action was taken")


@contextmanager
def image_override(service: str, image: str) -> Iterator[Path]:
    validate_image_for_service(service, image)
    directory = ROOT / ".generated" / "overrides"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / f"{service}-{uuid.uuid4().hex}.json"
    document = {"services": {service: {"image": image}}}
    try:
        with path.open("x", encoding="utf-8") as handle:
            json.dump(document, handle, indent=2)
            handle.write("\n")
        os.chmod(path, 0o600)
        yield path
    finally:
        path.unlink(missing_ok=True)


def candidate_image(component: str) -> tuple[str, str]:
    if not CANDIDATE_FILE.is_file():
        raise OperationsError("No candidate lock found. Run: python3 scripts/releases.py stage")
    try:
        candidate = json.loads(CANDIDATE_FILE.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise OperationsError("Candidate lock is invalid JSON") from exc
    item = (candidate.get("components") or {}).get(component)
    current = (stack.load_lock().get("components") or {}).get(component)
    if not isinstance(item, dict) or not isinstance(current, dict):
        raise OperationsError(f"Candidate is missing component {component}")
    repository = current.get("repository")
    digest = item.get("digest")
    image = item.get("image")
    if item.get("repository") != repository or not isinstance(digest, str) or not DIGEST_RE.fullmatch(digest):
        raise OperationsError("Candidate repository or digest does not match the active lock")
    expected_image = f"{repository}@{digest}"
    if image != expected_image:
        raise OperationsError("Candidate image does not match its repository and digest")
    version = item.get("version")
    if not isinstance(version, str) or not version:
        raise OperationsError("Candidate version is missing")
    policy = json.loads((ROOT / "versions.policy.json").read_text(encoding="utf-8"))
    upstream_repo = (policy.get(component) or {}).get("github_repo")
    release_url = item.get("release_url")
    if (
        not isinstance(upstream_repo, str)
        or not isinstance(release_url, str)
        or not release_url.startswith(f"https://github.com/{upstream_repo}/releases/")
    ):
        raise OperationsError("Candidate release URL does not match the configured upstream repository")
    return image, version


def validate_aether_lock_item(item: dict[str, Any]) -> None:
    repository = expected_image_repository("aether")
    digest = item.get("digest")
    image = item.get("image")
    version = item.get("version")
    release_url = item.get("release_url")
    policy = json.loads((ROOT / "versions.policy.json").read_text(encoding="utf-8"))
    upstream_repo = (policy.get("aether") or {}).get("github_repo")
    if (
        item.get("repository") != repository
        or not isinstance(digest, str)
        or not DIGEST_RE.fullmatch(digest)
        or image != f"{repository}@{digest}"
        or not isinstance(version, str)
        or not version
        or not isinstance(upstream_repo, str)
        or not isinstance(release_url, str)
        or not release_url.startswith(f"https://github.com/{upstream_repo}/releases/")
    ):
        raise OperationsError("Aether lock entry is invalid for the configured upstream")


def write_aether_lock_item(item: dict[str, Any]) -> None:
    """Atomically replace only the Aether component in versions.lock.json."""
    validate_aether_lock_item(item)

    repository = item["repository"]
    digest = item["digest"]
    image = item["image"]
    version = item["version"]

    lock = stack.load_lock()
    lock["components"]["aether"] = {
        "repository": repository,
        "version": version,
        "digest": digest,
        "image": image,
        "release_url": item.get("release_url", ""),
    }
    path = stack.LOCK_FILE
    temporary = path.with_name(path.name + f".{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("x", encoding="utf-8") as handle:
            json.dump(lock, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, path.stat().st_mode & 0o777)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _container_running(container: dict[str, Any]) -> bool:
    return bool((container.get("State") or {}).get("Running"))


def _verify_aether_image_matches_lock(
    container: dict[str, Any], *, candidate_image_ref: str | None = None
) -> str:
    locked = stack.load_lock()["components"]["aether"]["image"]
    actual = (container.get("Config") or {}).get("Image")
    allowed = {locked}
    if candidate_image_ref is not None:
        validate_image_for_service("aether-h2", candidate_image_ref)
        allowed.add(candidate_image_ref)
    if actual not in allowed:
        raise OperationsError(
            "Running image matches neither the active Aether lock nor the validated staged candidate. "
            f"Allowed={sorted(allowed)}; running={actual}"
        )
    return actual


def ensure_image_available(image: str) -> None:
    """Require an exact image reference to exist locally; never pull during rollback."""
    try:
        result = subprocess.run(
            ["docker", "image", "inspect", image],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
    except FileNotFoundError as exc:
        raise OperationsError("Docker CLI not found; cannot verify the cached rollback image") from exc
    except subprocess.TimeoutExpired as exc:
        raise OperationsError("Timed out checking the locally cached rollback image") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "image not found").strip().splitlines()
        suffix = f": {detail[-1][:180]}" if detail else ""
        raise OperationsError(
            f"Rollback image is not present in the local Docker image cache{suffix}. "
            "No service was stopped; restore the image before retrying rollback."
        )


def _start_with_image(service: str, image: str, env_file: Path) -> None:
    with image_override(service, image) as override:
        run_compose(
            service,
            ["up", "-d", "--no-deps", "--force-recreate", "--pull", "never", service],
            env_file,
            override,
        )


def _restart_if_stopped(service: str, image: str, env_file: Path) -> None:
    current = inspect_container_optional(service)
    if current is None:
        raise OperationsError(f"{service} container disappeared; cannot automatically restart it")
    validate_container_scope(service, current)
    if not _container_running(current):
        _start_with_image(service, image, env_file)



def _ensure_stopped(service: str, env_file: Path) -> dict[str, Any]:
    current = inspect_container_optional(service)

    if current is None:
        raise OperationsError(
            f"{service} container does not exist; refusing to continue"
        )

    # Validate ownership before issuing any Docker command.
    validate_container_scope(service, current)

    # No need to stop an already-stopped container.
    if not _container_running(current):
        return current

    run_compose(service, ["stop", service], env_file, check=False)

    stopped = inspect_container_optional(service)

    if stopped is None:
        raise OperationsError(
            f"{service} disappeared while stopping; refusing to continue"
        )

    validate_container_scope(service, stopped)

    if _container_running(stopped):
        raise OperationsError(
            f"Could not stop {service}; runtime data was not changed"
        )

    return stopped


def _verify_started_aether(service: str) -> None:
    """Verify local recovery only; external egress is checked separately and may be offline."""
    container = inspect_container(service)
    if not _container_running(container):
        raise OperationsError(f"{service} did not return to the running state")
    port = _instance_host_port(service)
    if not wait_for_tcp(port):
        raise OperationsError(f"{service} listener 127.0.0.1:{port} did not recover")


def _verify_started_xui() -> None:
    """Wait for the panel's TCP, database, and private HTTP health checks."""
    deadline = time.monotonic() + 120
    last_detail = "panel has not completed startup"
    while time.monotonic() < deadline:
        container = inspect_container("x-ui")
        if not _container_running(container):
            raise OperationsError("x-ui-panel did not return to the running state")
        try:
            panel_port = int(_panel_env_value("XUI_PORT", "20530"))
            subscription_port = int(_panel_env_value("XUI_SUB_PORT", "18443"))
            base_path = _panel_env_value("XUI_INIT_WEB_BASE_PATH", "")
            status, detail = panel_application_health(
                panel_port, subscription_port, RUNTIME_DIR / "3xui" / "x-ui.db", base_path
            )
            if status == "HEALTHY":
                return
            last_detail = f"{status}: {detail}"
        except (ValueError, OperationsError) as exc:
            last_detail = str(exc)
        time.sleep(2)
    raise OperationsError(f"x-ui-panel did not pass health checks before timeout: {last_detail}")


def _verify_started_service(service: str) -> None:
    if service == "x-ui":
        _verify_started_xui()
    else:
        _verify_started_aether(service)


def _recover_from_safety_snapshot(
    service: str,
    safety_backup_id: str,
    safety_image: str,
    env_file: Path,
) -> None:
    _ensure_stopped(service, env_file)
    restore_snapshot(safety_backup_id)
    _start_with_image(service, safety_image, env_file)
    _verify_started_service(service)


def _auto_rollback(service: str, backup_id: str, previous_image: str, env_file: Path) -> str:
    """Restore the old image/data using its local cached image; no network dependency."""
    ensure_image_available(previous_image)
    current = _ensure_stopped(service, env_file)
    current_image = ((current or {}).get("Config") or {}).get("Image")
    if not isinstance(current_image, str):
        raise OperationsError("Could not identify the failed container image; refusing to restore data")
    try:
        safety = create_snapshot(service, current_image, "pre-auto-rollback")
    except Exception as snapshot_error:
        try:
            _start_with_image(service, current_image, env_file)
            _verify_started_service(service)
        except Exception as recovery_error:
            raise OperationsError(
                f"Safety snapshot failed: {snapshot_error}; "
                f"failed to restart {service} on its current image: {recovery_error}. "
                "Runtime data was not restored."
            ) from snapshot_error

        raise OperationsError(
            f"Safety snapshot failed: {snapshot_error}. "
            f"{service} was restarted on its current image; "
            "no runtime data was restored."
        ) from snapshot_error
    try:
        restore_snapshot(backup_id)
        _start_with_image(service, previous_image, env_file)
        _verify_started_service(service)
    except Exception as rollback_error:
        try:
            _recover_from_safety_snapshot(service, safety["backup_id"], current_image, env_file)
        except Exception as recovery_error:
            print(
                f"AUTOMATIC ROLLBACK RECOVERY ALSO FAILED; preserve safety backup {safety['backup_id']}: "
                f"{recovery_error}",
                file=sys.stderr,
            )
        raise OperationsError(f"Automatic rollback failed: {rollback_error}; safety backup={safety['backup_id']}") from rollback_error
    return safety["backup_id"]


def _run_instance_docker_action(action: str, container_name: str) -> None:
    result = subprocess.run(["docker", "container", action, container_name], capture_output=True, text=True, check=False, timeout=60)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise OperationsError(f"Docker could not {action} {container_name}: {detail[:240]}")


def _recover_removed_instance(service: str, backup_id: str) -> None:
    restore_snapshot(backup_id)
    stack.render()
    xray.render()
    result = subprocess.run([sys.executable, str(SCRIPT_DIR / "stack.py"), "up", _service_id(service)], cwd=ROOT, capture_output=True, text=True, check=False, timeout=180)
    if result.returncode != 0:
        raise OperationsError(f"Snapshot restored but instance restart failed: {(result.stderr or result.stdout)[:300]}")


def cmd_remove_instance(args: argparse.Namespace) -> int:
    """Remove one Aether instance only after publishing a verified recovery archive."""
    stack.render()
    service = args.service
    if not service.startswith("aether-"):
        raise OperationsError("remove-instance accepts Aether services only")
    instance_id = _service_id(service)
    if len(stack.load_instances()) <= 1:
        raise OperationsError("Cannot remove the final Aether instance; at least one manifest is currently required")
    manifest_path = ROOT / "aether" / "instances" / f"{instance_id}.json"
    if not manifest_path.is_file() or manifest_path.is_symlink():
        raise OperationsError("A regular instance manifest is required")
    container = inspect_container(service)
    image = (container.get("Config") or {}).get("Image")
    if not isinstance(image, str):
        raise OperationsError("Container image metadata is missing")
    validate_image_for_service(service, image)
    was_running = _container_running(container)
    roots = [*service_roots(service), manifest_path]
    for path in roots:
        _assert_no_symlinks(path)
    container_name = stack.compose_document()["services"][service].get("container_name")
    if not isinstance(container_name, str) or not container_name:
        raise OperationsError("The instance has no fixed Compose container name")
    confirm(f"REMOVE INSTANCE {instance_id}", args.yes)

    backup_id: str | None = None
    container_removed = False
    try:
        # Quiesce the service before copying its state so the recovery archive is consistent.
        if was_running:
            _run_instance_docker_action("stop", container_name)

        metadata = create_snapshot(service, image, "instance-removal", include_manifest=True)
        backup_id = metadata["backup_id"]
        load_backup(backup_id)
        validate_snapshot_archive(
            BACKUP_DIR / metadata["archive"],
            service,
            include_manifest=True,
        )

        _run_instance_docker_action("rm", container_name)
        container_removed = True
        for path in roots:
            _safe_remove(path)
        stack.render()
        xray.render()
        if manifest_path.exists() or any(path.exists() for path in service_roots(service)):
            raise OperationsError("Instance files remain after removal")

        print(f"Removed instance: {instance_id}")
        print("Generated Xray outbound removed from .generated/xray-outbounds.json")
        print(f"Recovery archive: backups/{metadata['archive']}")
        print(f"Backup ID: {backup_id}")
        print("Any outbound/routing copied manually into the live 3x-ui database must be removed there separately.")
        return 0
    except Exception as removal_error:
        try:
            if container_removed and backup_id:
                _recover_removed_instance(service, backup_id)
            elif was_running:
                _run_instance_docker_action("start", container_name)
        except Exception as recovery_error:
            retained = f" Preserve backup {backup_id}." if backup_id else ""
            raise OperationsError(
                f"Removal failed: {removal_error}. Service recovery also failed: {recovery_error}.{retained}"
            ) from removal_error
        if container_removed and backup_id:
            raise OperationsError(
                f"Removal failed; {instance_id} was restored from backup {backup_id}: {removal_error}"
            ) from removal_error
        raise OperationsError(
            f"Removal stopped before deleting the container; original service state was recovered: {removal_error}"
        ) from removal_error


def cmd_restore_removed_instance(args: argparse.Namespace) -> int:
    metadata, _, _ = load_backup(args.backup_id)
    if metadata.get("reason") != "instance-removal":
        raise OperationsError("restore-removed-instance accepts only instance-removal backups")
    service = metadata["service"]
    instance_id = _service_id(service)
    manifest_path = ROOT / "aether" / "instances" / f"{instance_id}.json"
    if manifest_path.exists() or manifest_path.is_symlink():
        raise OperationsError("An instance manifest already exists; refusing to overwrite an existing instance")
    container_name = f"aether-{instance_id}"
    probe = subprocess.run(
        ["docker", "inspect", container_name],
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )
    if probe.returncode == 0:
        raise OperationsError(f"Container {container_name} already exists; inspect it before restoring")
    detail = (probe.stderr or probe.stdout or "").lower()
    if "no such object" not in detail and "no such container" not in detail:
        raise OperationsError("Could not confirm that the old container is absent; restore was not started")
    confirm(f"RESTORE REMOVED INSTANCE {instance_id}", args.yes)
    restore_snapshot(args.backup_id)
    stack.render()
    xray.render()
    result = subprocess.run(
        [sys.executable, str(SCRIPT_DIR / "stack.py"), "up", instance_id],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=180,
    )
    if result.returncode != 0:
        raise OperationsError(
            f"Instance files were restored from {args.backup_id}, but deployment failed: "
            f"{(result.stderr or result.stdout)[:300]}. The restored manifest and data were retained."
        )
    status = subprocess.run(
        ["docker", "inspect", "--format", "{{.State.Status}}", container_name],
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )
    if status.returncode != 0 or status.stdout.strip() != "running":
        raise OperationsError(
            f"Instance files were restored from {args.backup_id}, but the container is not confirmed running"
        )
    print(f"Restored instance: {instance_id}")
    print(f"Original recovery backup retained: backups/{metadata['archive']}")
    return 0


def cmd_backup(args: argparse.Namespace) -> int:
    stack.render()
    service = args.service
    container = inspect_container(service)
    env_file = env_file_for(service)
    image = (container.get("Config") or {}).get("Image")
    if not isinstance(image, str):
        raise OperationsError("Container image metadata is missing")
    validate_image_for_service(service, image)
    confirm(f"BACKUP {service}", args.yes)
    was_running = _container_running(container)
    require_backup_space(service_roots(service))
    if was_running:
        try:
            run_compose(service, ["stop", service], env_file)
        except Exception:
            try:
                _restart_if_stopped(service, image, env_file)
            except Exception as recovery_error:
                print(f"Could not verify/restart {service} after stop failure: {recovery_error}", file=sys.stderr)
            raise
    try:
        metadata = create_snapshot(service, image, "manual-backup")
    except Exception as snapshot_error:
        if was_running:
            try:
                run_compose(service, ["start", service], env_file)
            except Exception as restart_error:
                raise OperationsError(
                    f"Backup snapshot failed for {service}: {snapshot_error}. "
                    f"Restart also failed: {restart_error}. "
                    "Inspect the service state before further operations."
                ) from snapshot_error
        raise

    if was_running:
        try:
            run_compose(service, ["start", service], env_file)
        except Exception as restart_error:
            raise OperationsError(
                f"Backup {metadata['backup_id']} was created and retained, but "
                f"{service} failed to restart: {restart_error}. "
                "Inspect the service state before further operations."
            ) from restart_error

    print(f"Backup created: {metadata['backup_id']}")
    print(f"Archive: backups/{metadata['archive']} (mode 0600)")
    return 0


def cmd_restore_backup(args: argparse.Namespace) -> int:
    metadata, _, _ = load_backup(args.backup_id)
    if metadata.get("reason") not in (
        "manual-backup",
        "pre-restore",
        "pre-rollback",
        "pre-auto-rollback",
        "pre-release-rollback",
    ):
        raise OperationsError("restore-backup accepts manual/safety backups only; use rollback for pre-update snapshots")
    service = metadata["service"]
    container = inspect_container(service)
    current_image = (container.get("Config") or {}).get("Image")
    if current_image != metadata.get("image"):
        raise OperationsError(
            "Backup image differs from the running container. Restore is blocked to avoid a data-schema mismatch."
        )
    env_file = env_file_for(service)
    was_running = _container_running(container)
    confirm(f"RESTORE {args.backup_id}", args.yes)

    if was_running:
        try:
            run_compose(service, ["stop", service], env_file)
        except Exception as stop_error:
            try:
                _restart_if_stopped(service, current_image, env_file)
            except Exception as recovery_error:
                message = (
                    f"Failed to stop {service}: {stop_error}. "
                    f"Recovery restart also failed: {recovery_error}. "
                    "Inspect the service state before further operations."
                )
                print(message, file=sys.stderr)
                raise OperationsError(message) from recovery_error
            raise

    try:
        safety = create_snapshot(service, current_image, "pre-restore")
    except Exception as snapshot_error:
        if was_running:
            try:
                _start_with_image(service, current_image, env_file)
                recovered = inspect_container(service)
                if not _container_running(recovered):
                    raise OperationsError(
                        "Service did not return to running state"
                    )
                _verify_started_service(service)
            except Exception as recovery_error:
                message = (
                    f"Safety snapshot creation failed: {snapshot_error}. "
                    f"Restart recovery also failed: {recovery_error}. "
                    "No requested restore was performed. "
                    "Inspect the service state before further operations."
                )
                print(message, file=sys.stderr)
                raise OperationsError(message) from recovery_error
        raise

    try:
        restore_snapshot(args.backup_id)
        if was_running:
            _start_with_image(service, current_image, env_file)
            restored_container = inspect_container(service)
            if not _container_running(restored_container):
                raise OperationsError("Service did not reach the running state after restore")
            _verify_started_service(service)
    except Exception as restore_error:
        print(f"Restore failed: {restore_error}", file=sys.stderr)
        try:
            run_compose(service, ["stop", service], env_file, check=False)
            current = inspect_container_optional(service)
            if current is not None:
                validate_container_scope(service, current)
                if _container_running(current):
                    raise OperationsError("Could not stop service before restoring the safety snapshot")
            restore_snapshot(safety["backup_id"])
            if was_running:
                _start_with_image(service, current_image, env_file)
                recovered = inspect_container(service)
                if not _container_running(recovered):
                    raise OperationsError("Safety snapshot restored but service did not return to running")
                _verify_started_service(service)
        except Exception as recovery_error:
            print(
                f"SAFETY RESTORE ALSO FAILED: {recovery_error}",
                file=sys.stderr,
            )
            print(
                f"Preserve both backups: requested={args.backup_id}, "
                f"safety={safety['backup_id']}",
                file=sys.stderr,
            )
            raise OperationsError(
                f"Backup restore failed: {restore_error}. "
                f"Safety recovery also failed: {recovery_error}. "
                f"Preserve both backups: requested={args.backup_id}, "
                f"safety={safety['backup_id']}."
            ) from recovery_error

        raise OperationsError(
            f"Backup restore failed: {restore_error}. "
            "The original safety snapshot was restored."
        ) from restore_error

    print(f"Restored {service} from backup {args.backup_id}")
    print(f"Pre-restore safety snapshot: {safety['backup_id']}")
    if not was_running:
        print("The service was stopped before restore and remains stopped.")
    return 0


def cmd_update_aether(args: argparse.Namespace) -> int:
    stack.render()
    service = args.service
    if not service.startswith("aether-"):
        raise OperationsError("This staged updater currently supports Aether instances only; 3x-ui upgrades are deliberately gated")
    new_image, new_version = candidate_image("aether")
    container = inspect_container(service)
    if not _container_running(container):
        raise OperationsError(f"{service} is not running; start and verify it before updating")
    previous_image = _verify_aether_image_matches_lock(container, candidate_image_ref=new_image)
    port = _instance_host_port(service)
    if not tcp_listener_open(port):
        raise OperationsError(f"Current listener 127.0.0.1:{port} is not reachable; fix the service before updating")
    _require_aether_egress(service)
    if new_image == previous_image:
        print(f"{service} already uses candidate image {new_image}; no action taken")
        return 0

    previous_lock = dict(stack.load_lock()["components"]["aether"])
    env_file = env_file_for(service)
    confirm(f"UPDATE {service}", args.yes)
    with image_override(service, new_image) as override:
        # Pull is performed before downtime and is scoped to this one Compose service.
        run_compose(service, ["pull", service], env_file, override)
        try:
            run_compose(service, ["stop", service], env_file)
        except Exception:
            try:
                _restart_if_stopped(service, previous_image, env_file)
            except Exception as recovery_error:
                print(f"Could not verify/restart {service} after stop failure: {recovery_error}", file=sys.stderr)
            raise
        try:
            backup = create_snapshot(service, previous_image, "pre-update")
            backup["previous_lock"] = previous_lock
            write_metadata(BACKUP_DIR / f"{backup['backup_id']}.json", backup)
        except Exception:
            # No snapshot exists yet, so preserve the old data and simply restart the old image.
            _start_with_image(service, previous_image, env_file)
            raise
        backup_id = backup["backup_id"]
        try:
            run_compose(
                service,
                ["up", "-d", "--no-deps", "--force-recreate", "--pull", "never", service],
                env_file,
                override,
            )
            updated_container = inspect_container(service)
            if not _container_running(updated_container):
                raise OperationsError("Updated container did not reach the running state")
            if not wait_for_tcp(port):
                raise OperationsError(f"Updated listener 127.0.0.1:{port} did not become reachable")
            _require_aether_egress(service)
        except EgressUnverifiedError as update_error:
            # The candidate is running and its local listener passed. A transient
            # external network failure is inconclusive, not proof the candidate is bad.
            # Keep it running, retain the pre-update snapshot, and require a later
            # successful egress check before promotion.
            backup["update_result"] = "updated-egress-unverified"
            backup["updated_image"] = new_image
            backup["updated_version"] = new_version
            backup["egress_verification"] = "inconclusive"
            backup["egress_verification_detail"] = str(update_error)[:500]
            write_metadata(BACKUP_DIR / f"{backup_id}.json", backup)
            print(
                f"Candidate {new_version} is running and its local listener is reachable, "
                "but external egress could not be verified due to a transient network failure.",
                file=sys.stderr,
            )
            print("No automatic rollback was performed. The pre-update backup is retained.", file=sys.stderr)
            print(f"Pre-update backup: {backup_id}", file=sys.stderr)
            raise OperationsError(
                f"{service} was deployed as {new_version}, but egress verification is INCONCLUSIVE. "
                f"The candidate remains running; retry health verification when the network recovers. "
                f"Manual rollback remains available with backup {backup_id}."
            ) from update_error
        except Exception as update_error:
            print(f"Update failed: {update_error}", file=sys.stderr)
            try:
                safety_backup_id = _auto_rollback(service, backup_id, previous_image, env_file)
                backup["update_result"] = "auto-rolled-back"
                backup["updated_image"] = new_image
                backup["updated_version"] = new_version
                backup["auto_rollback_safety_backup_id"] = safety_backup_id
                write_metadata(BACKUP_DIR / f"{backup_id}.json", backup)
                print(
                    f"Automatic rollback succeeded. Pre-update={backup_id}; failed-state safety={safety_backup_id}",
                    file=sys.stderr,
                )
            except Exception as rollback_error:
                print(f"AUTOMATIC ROLLBACK ALSO FAILED: {rollback_error}", file=sys.stderr)
                print(f"Preserve backup {backup_id}; do not delete runtime data.", file=sys.stderr)
            raise OperationsError("Update did not pass its SOCKS5 end-to-end smoke test") from update_error

    backup["update_result"] = "updated"
    backup["updated_image"] = new_image
    backup["updated_version"] = new_version
    write_metadata(BACKUP_DIR / f"{backup_id}.json", backup)
    print(f"Updated only {service} to {new_version} ({new_image})")
    print(f"Rollback snapshot retained: {backup_id}")
    print("The active versions.lock.json was not changed.")
    return 0


def cmd_update_xui(args: argparse.Namespace) -> int:
    """Update the single 3x-ui service from a digest-pinned candidate with a paired rollback."""
    stack.render()
    service = "x-ui"
    new_image, new_version = candidate_image("x-ui")
    container = inspect_container(service)
    if not _container_running(container):
        raise OperationsError("x-ui-panel is not running; start and verify it before updating")
    previous_image = (container.get("Config") or {}).get("Image")
    locked_image = stack.load_lock()["components"]["x-ui"]["image"]
    if previous_image != locked_image:
        raise OperationsError("Running 3x-ui image does not match the active lock; refusing an untracked upgrade")
    validate_image_for_service(service, previous_image)
    _verify_started_xui()
    runtime_layout_current = _panel_runtime_layout_current(container)
    if new_image == previous_image and runtime_layout_current:
        stack._prepare_runtime_for_services(["x-ui"], root=ROOT)
        print(f"x-ui already uses candidate image and managed runtime layout {new_image}; no action taken")
        return 0

    previous_lock = dict(stack.load_lock()["components"]["x-ui"])
    env_file = env_file_for(service)
    confirm("UPDATE x-ui", args.yes)
    # Import the old root crontab before stopping or recreating the panel.
    stack._prepare_runtime_for_services(["x-ui"], root=ROOT)
    with image_override(service, new_image) as override:
        run_compose(service, ["pull", service], env_file, override)
        try:
            run_compose(service, ["stop", service], env_file)
        except Exception:
            try:
                _restart_if_stopped(service, previous_image, env_file)
                _verify_started_xui()
            except Exception as recovery_error:
                print(f"Could not verify/restart x-ui after stop failure: {recovery_error}", file=sys.stderr)
            raise
        try:
            backup = create_snapshot(service, previous_image, "pre-update")
            backup["previous_lock"] = previous_lock
            write_metadata(BACKUP_DIR / f"{backup['backup_id']}.json", backup)
        except Exception:
            _start_with_image(service, previous_image, env_file)
            _verify_started_xui()
            raise
        backup_id = backup["backup_id"]
        try:
            run_compose(
                service,
                ["up", "-d", "--no-deps", "--force-recreate", "--pull", "never", service],
                env_file, override,
            )
            _verify_started_xui()
        except Exception as update_error:
            print(f"3x-ui update failed: {update_error}", file=sys.stderr)
            # Keep the pre-update snapshot manually rollback-eligible if automatic
            # recovery itself fails; cmd_rollback will still require the candidate image
            # to be the one currently running before it touches runtime data.
            backup["update_result"] = "updated"
            backup["updated_image"] = new_image
            backup["updated_version"] = new_version
            write_metadata(BACKUP_DIR / f"{backup_id}.json", backup)
            try:
                safety_backup_id = _auto_rollback(service, backup_id, previous_image, env_file)
                backup["update_result"] = "auto-rolled-back"
                backup["updated_image"] = new_image
                backup["updated_version"] = new_version
                backup["auto_rollback_safety_backup_id"] = safety_backup_id
                write_metadata(BACKUP_DIR / f"{backup_id}.json", backup)
                print(
                    f"Automatic 3x-ui rollback succeeded. Pre-update={backup_id}; failed-state safety={safety_backup_id}",
                    file=sys.stderr,
                )
            except Exception as rollback_error:
                print(f"AUTOMATIC 3x-ui ROLLBACK ALSO FAILED: {rollback_error}", file=sys.stderr)
                print(f"Preserve backup {backup_id}; do not delete runtime data.", file=sys.stderr)
            raise OperationsError("3x-ui update did not pass panel health checks") from update_error

    backup["update_result"] = "updated"
    backup["updated_image"] = new_image
    backup["updated_version"] = new_version
    write_metadata(BACKUP_DIR / f"{backup_id}.json", backup)
    print(f"Updated only x-ui to {new_version} ({new_image})")
    print(f"Rollback snapshot retained: {backup_id}")
    print("The active versions.lock.json was not changed; promote it only after verification.")
    return 0


def _write_lock_component(component: str, item: dict[str, Any]) -> None:
    """Atomically update one component lock after a verified service rollback."""
    path = ROOT / "versions.lock.json"
    lock = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(lock.get("components"), dict) or component not in lock["components"]:
        raise OperationsError(f"Active lock is missing component {component}")
    lock["components"][component] = item
    temporary = path.with_name(path.name + f".{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("x", encoding="utf-8") as handle:
            json.dump(lock, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def cmd_rollback(args: argparse.Namespace) -> int:
    metadata, metadata_path, _ = load_backup(args.backup_id)
    service = metadata["service"]
    if service != "x-ui" and not service.startswith("aether-"):
        raise OperationsError("This backup does not belong to a supported update service")
    if metadata.get("reason") != "pre-update" or not metadata.get("updated_image"):
        raise OperationsError("This backup was not created by a completed service update")
    if metadata.get("update_result") not in {"updated", "updated-egress-unverified"}:
        raise OperationsError("This update is not in a rollback-eligible state")
    component = "x-ui" if service == "x-ui" else "aether"
    validate_image_for_service(service, metadata["updated_image"])
    container = inspect_container(service)
    current_image = (container.get("Config") or {}).get("Image")
    if current_image != metadata.get("updated_image"):
        raise OperationsError("Running image does not match this backup's updated image; refusing to overwrite current state")
    env_file = env_file_for(service)
    previous_image = metadata["image"]
    previous_lock = metadata.get("previous_lock")
    if not isinstance(previous_lock, dict) or previous_lock.get("image") != previous_image:
        raise OperationsError("Update backup does not contain a valid previous lock item")
    validate_image_for_service(service, previous_image)
    active_image = stack.load_lock()["components"][component]["image"]
    if component == "aether" and active_image != previous_image:
        raise OperationsError(
            "The shared Aether lock has already changed. Per-instance rollback is blocked; "
            "use rollback-release with the pre-update backup IDs for every updated Aether instance."
        )
    if component == "x-ui" and active_image not in {previous_image, metadata["updated_image"]}:
        raise OperationsError("The active 3x-ui lock is neither the previous nor the updated release; refusing rollback")
    ensure_image_available(previous_image)
    confirm(f"ROLLBACK {args.backup_id}", args.yes)
    _ensure_stopped(service, env_file)
    try:
        safety = create_snapshot(service, current_image, "pre-rollback")
    except Exception:
        _start_with_image(service, current_image, env_file)
        _verify_started_service(service)
        raise
    try:
        restore_snapshot(args.backup_id)
        _start_with_image(service, previous_image, env_file)
        _verify_started_service(service)
        if component == "x-ui" and active_image == metadata["updated_image"]:
            _write_lock_component(component, previous_lock)
    except Exception as rollback_error:
        print(f"Rollback failed: {rollback_error}", file=sys.stderr)
        try:
            _recover_from_safety_snapshot(service, safety["backup_id"], current_image, env_file)
        except Exception as recovery_error:
            print(f"SAFETY RECOVERY FAILED: {recovery_error}; preserve safety backup {safety['backup_id']}", file=sys.stderr)
        raise OperationsError(f"Rollback did not complete; current-state safety backup={safety['backup_id']}") from rollback_error
    metadata["update_result"] = "rolled-back"
    metadata["rolled_back_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    metadata["rollback_safety_backup_id"] = safety["backup_id"]
    write_metadata(metadata_path, metadata)
    print(f"Rolled back {service} to {previous_image}")
    print(f"Current-state safety snapshot retained: {safety['backup_id']}")
    if component == "x-ui" and active_image == metadata["updated_image"]:
        print("The active 3x-ui lock was restored to its previous image.")
    else:
        print("The active versions.lock.json was not changed.")
    return 0


def cmd_rollback_release(args: argparse.Namespace) -> int:
    """Roll back every currently-updated Aether instance as one guarded release operation."""
    stack.render()
    backups_by_service: dict[str, tuple[dict[str, Any], Path]] = {}
    for backup_id in args.backup_ids:
        metadata, metadata_path, _ = load_backup(backup_id)
        service = metadata.get("service")
        if not isinstance(service, str) or not service.startswith("aether-"):
            raise OperationsError(f"Backup {backup_id} is not an Aether update snapshot")
        if service in backups_by_service:
            raise OperationsError(f"More than one backup was supplied for {service}")
        if metadata.get("reason") != "pre-update" or metadata.get("update_result") not in ("updated", "updated-egress-unverified"):
            raise OperationsError(f"Backup {backup_id} is not a completed, not-yet-rolled-back update")
        updated_image = metadata.get("updated_image")
        previous_image = metadata.get("image")
        validate_image_for_service(service, updated_image if isinstance(updated_image, str) else "")
        validate_image_for_service(service, previous_image if isinstance(previous_image, str) else "")
        previous_lock = metadata.get("previous_lock")
        if not isinstance(previous_lock, dict) or previous_lock.get("image") != previous_image:
            raise OperationsError(f"Backup {backup_id} has no valid previous lock metadata")
        validate_aether_lock_item(previous_lock)
        backups_by_service[service] = (metadata, metadata_path)

    if not backups_by_service:
        raise OperationsError("At least one pre-update backup ID is required")

    candidate_images = {item[0].get("updated_image") for item in backups_by_service.values()}
    previous_images = {item[0].get("image") for item in backups_by_service.values()}
    previous_locks = {json.dumps(item[0]["previous_lock"], sort_keys=True) for item in backups_by_service.values()}
    if len(candidate_images) != 1 or len(previous_images) != 1 or len(previous_locks) != 1:
        raise OperationsError("All supplied backups must belong to the same Aether release transition")
    candidate_ref = next(iter(candidate_images))
    previous_ref = next(iter(previous_images))
    previous_lock = json.loads(next(iter(previous_locks)))
    validate_image_for_service("aether-h2", candidate_ref)
    validate_image_for_service("aether-h2", previous_ref)

    active_lock_item = stack.load_lock()["components"]["aether"]
    active_image = active_lock_item["image"]
    if active_image not in (previous_ref, candidate_ref):
        raise OperationsError("Active Aether lock is neither the previous nor the candidate release")

    # Preflight every declared instance. A service running the candidate must have
    # its own update backup; services already on the previous digest need no backup.
    updated_services: list[str] = []
    env_files: dict[str, Path] = {}
    for service in service_names():
        if not service.startswith("aether-"):
            continue
        container = inspect_container(service)
        if not _container_running(container):
            raise OperationsError(f"{service} is not running; release rollback preflight failed")
        running_image = (container.get("Config") or {}).get("Image")
        if running_image == candidate_ref:
            if service not in backups_by_service:
                raise OperationsError(f"Missing update backup for candidate-running instance {service}")
            if not tcp_listener_open(_instance_host_port(service)):
                raise OperationsError(f"{service} listener is unreachable; refusing release rollback")
            updated_services.append(service)
            env_files[service] = env_file_for(service)
        elif running_image == previous_ref:
            if service in backups_by_service:
                raise OperationsError(f"{service} already runs the previous image; do not reuse its update backup")
        else:
            raise OperationsError(f"{service} runs an unexpected image {running_image!r}; refusing release rollback")

    if set(backups_by_service) != set(updated_services):
        raise OperationsError("Supplied backup IDs must match exactly the instances currently running the candidate")
    if not updated_services:
        raise OperationsError("No Aether instances are currently running the candidate image")
    if active_image == candidate_ref and len(updated_services) != len(
        [name for name in service_names() if name.startswith("aether-")]
    ):
        raise OperationsError("Active lock is promoted, but not every declared Aether instance runs the candidate")

    confirm("ROLLBACK AETHER RELEASE", args.yes)

    # Verify every previous image is already cached before taking any service down.
    # Rollback must not depend on a working Internet connection.
    ensure_image_available(previous_ref)

    # First create and validate a recovery snapshot for every candidate instance,
    # restarting each one before moving to the next. No old data is restored yet.
    safety_by_service: dict[str, str] = {}
    for service in updated_services:
        env_file = env_files[service]
        _ensure_stopped(service, env_file)

        try:
            safety = create_snapshot(
                service, candidate_ref, "pre-release-rollback"
            )
            safety_backup_id = safety.get("backup_id")
            if not isinstance(safety_backup_id, str) or not safety_backup_id:
                raise OperationsError(
                    f"Invalid safety snapshot metadata for {service}"
                )
            safety_by_service[service] = safety_backup_id

        except Exception as snapshot_error:
            preserved_safety = ", ".join(
                f"{name}={backup_id}"
                for name, backup_id in safety_by_service.items()
            )
            preserve_note = (
                f" Previously created safety backups: {preserved_safety}."
                if preserved_safety
                else " Preserve all existing backups."
            )
            try:
                _start_with_image(service, candidate_ref, env_file)
                _verify_started_aether(service)
            except Exception as restart_error:
                raise OperationsError(
                    f"Safety snapshot failed for {service}: {snapshot_error}; "
                    f"restart also failed: {restart_error}. "
                    "No previous-release data was restored."
                    f"{preserve_note}"
                ) from snapshot_error

            raise OperationsError(
                f"Safety snapshot failed for {service}: {snapshot_error}. "
                f"{service} was restarted on the candidate image; "
                "no previous-release data was restored."
                f"{preserve_note}"
            ) from snapshot_error

        try:
            _start_with_image(service, candidate_ref, env_file)
            _verify_started_aether(service)
        except Exception as restart_error:
            try:
                _recover_from_safety_snapshot(
                    service,
                    safety_backup_id,
                    candidate_ref,
                    env_file,
                )
            except Exception as recovery_error:
                raise OperationsError(
                    f"{service} failed to restart after its safety snapshot: "
                    f"{restart_error}; safety recovery also failed: "
                    f"{recovery_error}. Preserve safety backup "
                    f"{safety_backup_id}."
                ) from restart_error

            raise OperationsError(
                f"{service} failed to restart after its safety snapshot: "
                f"{restart_error}. Runtime was recovered from safety backup "
                f"{safety_backup_id}. Release rollback did not begin."
            ) from restart_error

    try:
        for service in updated_services:
            env_file = env_files[service]
            _ensure_stopped(service, env_file)
            backup = backups_by_service[service][0]
            restore_snapshot(backup["backup_id"])
            _start_with_image(service, previous_ref, env_file)
            _verify_started_aether(service)
        # Update the lock only after every service has returned to the previous
        # image and passed its SOCKS5 smoke test.
        if active_image == candidate_ref:
            write_aether_lock_item(previous_lock)
    except Exception as rollback_error:
        print(f"Release rollback failed: {rollback_error}", file=sys.stderr)
        recovery_errors: list[str] = []
        for service in updated_services:
            try:
                _recover_from_safety_snapshot(
                    service,
                    safety_by_service[service],
                    candidate_ref,
                    env_files[service],
                )
            except Exception as recovery_error:
                recovery_errors.append(
                    f"{service} (safety backup {safety_by_service[service]}): "
                    f"{recovery_error}"
                )
        if recovery_errors:
            print("SAFETY RECOVERY INCOMPLETE: " + " | ".join(recovery_errors), file=sys.stderr)
        print("Preserve all pre-update and pre-release-rollback backups.", file=sys.stderr)
        raise OperationsError("Release rollback did not complete; the active lock was not changed") from rollback_error

    original_metadata = {
        service: dict(metadata)
        for service, (metadata, _) in backups_by_service.items()
    }

    attempted_writes: list[str] = []

    try:
        for service, (_, metadata_path) in backups_by_service.items():
            updated_metadata = dict(original_metadata[service])
            updated_metadata["update_result"] = "rolled-back"
            updated_metadata["rolled_back_at"] = datetime.now(
                timezone.utc
            ).isoformat(timespec="seconds")
            updated_metadata["release_rollback_safety_backup_id"] = (
                safety_by_service[service]
            )

            # Include the current file in recovery even if write_metadata
            # fails after replacing it.
            attempted_writes.append(service)
            write_metadata(metadata_path, updated_metadata)

    except Exception as metadata_error:
        recovery_errors: list[str] = []

        for service in reversed(attempted_writes):
            try:
                _, metadata_path = backups_by_service[service]
                write_metadata(metadata_path, original_metadata[service])
            except Exception as recovery_error:
                recovery_errors.append(
                    f"{service}: {recovery_error}"
                )

        if recovery_errors:
            raise OperationsError(
                "Release rollback completed, but metadata finalization "
                f"failed: {metadata_error}. Metadata recovery was "
                "incomplete: " + " | ".join(recovery_errors)
                + ". Preserve all backups and inspect metadata files."
            ) from metadata_error

        raise OperationsError(
            "Release rollback completed successfully, but metadata "
            f"finalization failed: {metadata_error}. "
            "Original metadata was restored."
        ) from metadata_error

    print(f"Rolled back {len(updated_services)} Aether instance(s) to {previous_ref}")
    print("Every supplied backup and pre-release safety snapshot was retained.")
    print("The active Aether lock matches the previous release.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Inspect and safely operate individual services")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("health", help="Read-only container, TCP listener, and SOCKS5 egress checks")
    p.add_argument("service", nargs="?", choices=service_names())
    p.set_defaults(func=cmd_health)

    p = sub.add_parser("restore-removed-instance", help="Restore an instance from its removal recovery archive")
    p.add_argument("backup_id")
    p.add_argument("--yes", action="store_true", help="Skip the exact-text confirmation prompt")
    p.set_defaults(func=cmd_restore_removed_instance)

    p = sub.add_parser("remove-instance", help="Remove one Aether instance after a verified recovery snapshot")
    p.add_argument("service", choices=[name for name in service_names() if name.startswith("aether-")])
    p.add_argument("--yes", action="store_true", help="Skip the exact-text confirmation prompt")
    p.set_defaults(func=cmd_remove_instance)

    p = sub.add_parser("backup", help="Stop one service briefly and create a private runtime snapshot")
    p.add_argument("service", choices=service_names())
    p.add_argument("--yes", action="store_true", help="Skip the exact-text confirmation prompt")
    p.set_defaults(func=cmd_backup)

    p = sub.add_parser("backup-list", help="List backups and verify their metadata/checksums")
    p.set_defaults(func=cmd_backup_list)

    p = sub.add_parser("backup-verify", help="Verify one backup or every known backup")
    p.add_argument("backup_id", nargs="?")
    p.set_defaults(func=cmd_backup_verify)

    p = sub.add_parser("backup-prune", help="Preview or explicitly prune old manual backups")
    p.add_argument("--keep", type=int, default=5, help="Manual backups to retain per service (default: 5)")
    p.add_argument("--apply", action="store_true", help="Actually delete eligible old manual backups")
    p.add_argument("--yes", action="store_true", help="Skip the exact-text confirmation prompt")
    p.set_defaults(func=cmd_backup_prune)

    p = sub.add_parser("restore-backup", help="Restore a manual backup after creating a safety snapshot")
    p.add_argument("backup_id")
    p.add_argument("--yes", action="store_true", help="Skip the exact-text confirmation prompt")
    p.set_defaults(func=cmd_restore_backup)

    p = sub.add_parser("update-aether", help="Update one Aether instance from versions.lock.candidate.json")
    p.add_argument("service", choices=[name for name in service_names() if name.startswith("aether-")])
    p.add_argument("--yes", action="store_true", help="Skip the exact-text confirmation prompt")
    p.set_defaults(func=cmd_update_aether)

    p = sub.add_parser("update-x-ui", help="Update 3x-ui from versions.lock.candidate.json with snapshot and rollback")
    p.add_argument("--yes", action="store_true", help="Skip the exact-text confirmation prompt")
    p.set_defaults(func=cmd_update_xui)

    p = sub.add_parser("rollback", help="Restore the snapshot and image from a previous service update")
    p.add_argument("backup_id")
    p.add_argument("--yes", action="store_true", help="Skip the exact-text confirmation prompt")
    p.set_defaults(func=cmd_rollback)

    p = sub.add_parser(
        "rollback-release",
        help="Roll back all currently candidate-running Aether instances from their update backup IDs",
    )
    p.add_argument("backup_ids", nargs="+", help="One pre-update backup ID for each instance running the candidate")
    p.add_argument("--yes", action="store_true", help="Skip the exact-text confirmation prompt")
    p.set_defaults(func=cmd_rollback_release)
    return parser


def main() -> int:
    try:
        args = build_parser().parse_args()
        return args.func(args)
    except (OperationsError, stack.StackError, OSError, tarfile.TarError, json.JSONDecodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
