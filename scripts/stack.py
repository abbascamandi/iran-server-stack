#!/usr/bin/env python3
"""Render and operate the declarative Aether + 3x-ui Docker Compose stack."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
INSTANCES_DIR = ROOT / "aether" / "instances"
LOCK_FILE = ROOT / "versions.lock.json"
GENERATED_DIR = ROOT / ".generated"
COMPOSE_FILE = GENERATED_DIR / "compose.yaml"
ENV_FILE = ROOT / ".env"
ENV_EXAMPLE = ROOT / ".env.example"
ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
SECRET_KEY_RE = re.compile(r"(PASS|PASSWORD|TOKEN|SECRET|PRIVATE|CREDENTIAL|API_KEY)", re.I)
PANEL_ROOT_CRONTAB = """# do daily/weekly/monthly maintenance
# min   hour    day     month   weekday command
*/15    *       *       *       *       run-parts /etc/periodic/15min
0       *       *       *       *       run-parts /etc/periodic/hourly
0       2       *       *       *       run-parts /etc/periodic/daily
0       3       *       *       6       run-parts /etc/periodic/weekly
0       5       1       *       *       run-parts /etc/periodic/monthly
19 * * * * /bin/sh /usr/local/sbin/panel-ip-renewal.sh # x-ui managed IP certificate
"""


class StackError(Exception):
    pass


def read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise StackError(f"Missing file: {path.relative_to(ROOT)}") from exc
    except json.JSONDecodeError as exc:
        raise StackError(f"Invalid JSON in {path.relative_to(ROOT)}: {exc}") from exc
    if not isinstance(data, dict):
        raise StackError(f"Expected a JSON object in {path.relative_to(ROOT)}")
    return data


def load_lock() -> dict[str, Any]:
    lock = read_json(LOCK_FILE)
    components = lock.get("components")
    if not isinstance(components, dict):
        raise StackError("versions.lock.json must contain a components object")
    for name in ("aether", "x-ui"):
        item = components.get(name)
        if not isinstance(item, dict) or not isinstance(item.get("image"), str):
            raise StackError(f"Missing locked image reference for component: {name}")
        if "@sha256:" not in item["image"]:
            raise StackError(f"Image for {name} is not digest-locked")
    return lock


def load_instances() -> list[dict[str, Any]]:
    files = sorted(INSTANCES_DIR.glob("*.json"))
    if not files:
        raise StackError(f"No instance manifests found in {INSTANCES_DIR}")

    instances: list[dict[str, Any]] = []
    ids: set[str] = set()
    ports: set[int] = set()
    for path in files:
        item = read_json(path)
        instance_id = item.get("id")
        if not isinstance(instance_id, str) or not ID_RE.fullmatch(instance_id):
            raise StackError(f"Invalid id in {path.name}; use lowercase letters, digits, '-' or '_'")
        if path.stem != instance_id:
            raise StackError(f"Filename must match id in {path.name}: expected {instance_id}.json")
        if instance_id in ids:
            raise StackError(f"Duplicate Aether instance id: {instance_id}")
        ids.add(instance_id)

        for field in ("host_port", "container_port"):
            value = item.get(field)
            if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 65535:
                raise StackError(f"{path.name}: {field} must be an integer from 1 to 65535")
        if item["host_port"] in ports:
            raise StackError(f"Duplicate Aether host port: {item['host_port']}")
        ports.add(item["host_port"])

        env = item.get("environment")
        if not isinstance(env, dict) or not env:
            raise StackError(f"{path.name}: environment must be a non-empty object")
        for key, value in env.items():
            if not isinstance(key, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]*", key):
                raise StackError(f"{path.name}: invalid environment variable name: {key!r}")
            if SECRET_KEY_RE.search(key):
                raise StackError(f"{path.name}: secret-like variable {key} must not be committed in a manifest")
            if not isinstance(value, str):
                raise StackError(f"{path.name}: environment value for {key} must be a string")
        if "AETHER_SOCKS" not in env:
            raise StackError(f"{path.name}: AETHER_SOCKS is required")
        healthcheck = item.get("healthcheck")
        if not isinstance(healthcheck, dict) or healthcheck.get("type") != "cloudflare-trace":
            raise StackError(f"{path.name}: healthcheck.type must be 'cloudflare-trace'")
        if healthcheck.get("expected_warp") not in ("on", "off"):
            raise StackError(f"{path.name}: healthcheck.expected_warp must be 'on' or 'off'")
        item["_source"] = path.name
        instances.append(item)
    return instances


def compose_document() -> dict[str, Any]:
    lock = load_lock()
    instances = load_instances()
    images = lock["components"]
    services: dict[str, Any] = {}

    for item in instances:
        instance_id = item["id"]
        service_name = f"aether-{instance_id}"
        services[service_name] = {
            "image": images["aether"]["image"],
            "container_name": service_name,
            "restart": "unless-stopped",
            "init": True,
            "environment": item["environment"],
            # Optional, per-instance runtime-only overrides (for example a custom SNI).
            # Compose 2.24+ supports required:false for absent env files.
            "env_file": [{
                "path": f"../runtime/env/{instance_id}.env",
                "required": False
            }],
            "ports": [f"127.0.0.1:{item['host_port']}:{item['container_port']}/tcp"],
            "volumes": [f"./runtime/aether/{instance_id}:/data"],
            "labels": {
                "io.iran-server-stack.component": "aether",
                "io.iran-server-stack.instance": instance_id
            }
        }

    services["x-ui"] = {
        "image": images["x-ui"]["image"],
        "container_name": "x-ui-panel",
        "profiles": ["panel"],
        "network_mode": "host",
        "restart": "unless-stopped",
        "tty": True,
        "environment": {
            "TZ": "Asia/Tehran",
            "XRAY_VMESS_AEAD_FORCED": "false",
            "XUI_ENABLE_FAIL2BAN": "false",
            "XUI_INIT_WEB_BASE_PATH": "${XUI_INIT_WEB_BASE_PATH:?Set XUI_INIT_WEB_BASE_PATH in .env}",
            "XUI_PORT": "${XUI_PORT:-20530}"
        },
        "entrypoint": ["/bin/sh", "/usr/local/bin/iran-stack-entrypoint.sh"],
        "volumes": [
            "./x-ui/docker-entrypoint-wrapper.sh:/usr/local/bin/iran-stack-entrypoint.sh:ro",
            "./x-ui/panel-ip-renewal.sh:/usr/local/sbin/panel-ip-renewal.sh:ro",
            "./runtime/3xui:/etc/x-ui",
            "./runtime/3xui-crontabs:/etc/crontabs",
            "./runtime/acme:/root/.acme.sh",
            "./runtime/certs:/root/cert"
        ],
        "labels": {"io.iran-server-stack.component": "x-ui"}
    }

    return {
        "name": "iran-server-stack",
        "services": services
    }


def render() -> Path:
    document = compose_document()
    GENERATED_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    COMPOSE_FILE.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    try:
        os.chmod(GENERATED_DIR, 0o700)
        os.chmod(COMPOSE_FILE, 0o600)
    except OSError:
        pass
    return COMPOSE_FILE


def compose_base(env_file: Path) -> list[str]:
    if not COMPOSE_FILE.exists():
        render()
    if not shutil.which("docker"):
        raise StackError("Docker CLI not found")
    return [
        "docker", "compose",
        "--project-directory", str(ROOT),
        "--env-file", str(env_file),
        "-f", str(COMPOSE_FILE)
    ]


def run_compose(args: list[str], env_file: Path) -> int:
    command = compose_base(env_file) + args
    print("$ " + " ".join(command))
    return subprocess.run(command, cwd=ROOT, check=False).returncode


def check_env_for_deploy() -> None:
    if not ENV_FILE.is_file():
        raise StackError(".env not found. Copy .env.example to .env and set a fresh XUI_INIT_WEB_BASE_PATH first.")
    text = ENV_FILE.read_text(encoding="utf-8", errors="replace")
    if "REPLACE_WITH_A_LONG_RANDOM_PATH" in text or "XUI_INIT_WEB_BASE_PATH=" not in text:
        raise StackError(".env still contains the placeholder or has no XUI_INIT_WEB_BASE_PATH")
    try:
        os.chmod(ENV_FILE, 0o600)
    except OSError:
        pass


def cmd_render(_: argparse.Namespace) -> int:
    path = render()
    print(f"Rendered {path.relative_to(ROOT)}")
    print(f"Aether instances: {len(load_instances())}")
    print("No containers were started, stopped, or changed.")
    return 0


def cmd_validate(args: argparse.Namespace) -> int:
    render()
    env_file = ENV_FILE if ENV_FILE.exists() else ENV_EXAMPLE
    if not env_file.exists():
        raise StackError("Neither .env nor .env.example exists")
    return run_compose(["config", "--quiet"], env_file)


def resolve_target_services(
    targets: list[str],
    *,
    all_modules: bool = False,
    default_all_aether: bool = False,
    include_panel: bool = False,
) -> list[str]:
    """Resolve manifest instance IDs and the optional panel to Compose service names."""
    instances = load_instances()
    instance_ids = [item["id"] for item in instances]
    requested = list(dict.fromkeys(targets or []))

    if all_modules and requested:
        raise StackError("--all cannot be combined with individual module targets")

    if all_modules:
        selected_ids = instance_ids
        include_panel = True
    elif not requested:
        if not default_all_aether:
            raise StackError("Specify one or more module IDs, 'panel', or --all")
        # Backward-compatible default: start every Aether instance, but not the panel.
        selected_ids = instance_ids
    else:
        unknown = [item for item in requested if item != "panel" and item not in instance_ids]
        if unknown:
            available = ", ".join([*instance_ids, "panel"])
            raise StackError(
                f"Unknown module target(s): {', '.join(unknown)}. Available targets: {available}"
            )
        selected_ids = [item for item in requested if item in instance_ids]
        include_panel = include_panel or "panel" in requested

    services = [f"aether-{instance_id}" for instance_id in selected_ids]
    if include_panel:
        services.append("x-ui")
    if not services:
        raise StackError("No services were selected")
    return services


def _prepare_runtime_for_services(services: list[str]) -> None:
    for service in services:
        if service.startswith("aether-"):
            instance_id = service.removeprefix("aether-")
            (ROOT / "runtime" / "aether" / instance_id).mkdir(
                mode=0o700, parents=True, exist_ok=True
            )
        elif service == "x-ui":
            for name in ("3xui", "3xui-crontabs", "acme", "certs", "env"):
                (ROOT / "runtime" / name).mkdir(
                    mode=0o700, parents=True, exist_ok=True
                )
            cron_dir = ROOT / "runtime" / "3xui-crontabs"
            if cron_dir.is_symlink():
                raise StackError("Refusing to use a symlink as the persistent 3x-ui crontab directory")
            cron_file = cron_dir / "root"
            if cron_file.is_symlink():
                raise StackError("Refusing to use a symlink as the persistent 3x-ui root crontab")
            if cron_file.exists():
                try:
                    content = cron_file.read_text(encoding="utf-8")
                except OSError as exc:
                    raise StackError(f"Cannot read persistent 3x-ui crontab: {exc}") from exc
            else:
                content = PANEL_ROOT_CRONTAB
            renewal_job = "/usr/local/sbin/panel-ip-renewal.sh"
            if renewal_job not in content:
                content = content.rstrip() + f"\n19 * * * * /bin/sh {renewal_job} # x-ui managed IP certificate\n"
            temporary_path: Path | None = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="w",
                    encoding="utf-8",
                    dir=cron_dir,
                    prefix=".root.",
                    delete=False,
                ) as temporary:
                    temporary.write(content)
                    temporary.flush()
                    os.fsync(temporary.fileno())
                    temporary_path = Path(temporary.name)
                os.chmod(temporary_path, 0o600)
                os.replace(temporary_path, cron_file)
            except OSError as exc:
                if temporary_path is not None:
                    temporary_path.unlink(missing_ok=True)
                raise StackError(f"Cannot prepare persistent 3x-ui crontab: {exc}") from exc


def _compose_profile_args(services: list[str]) -> list[str]:
    return ["--profile", "panel"] if "x-ui" in services else []


def cmd_up(args: argparse.Namespace) -> int:
    check_env_for_deploy()
    render()
    services = resolve_target_services(
        getattr(args, "targets", []),
        all_modules=getattr(args, "all", False),
        default_all_aether=True,
        include_panel=getattr(args, "panel", False),
    )
    _prepare_runtime_for_services(services)
    command = _compose_profile_args(services) + ["up", "-d", "--no-deps", *services]
    return run_compose(command, ENV_FILE)


def cmd_stop(args: argparse.Namespace) -> int:
    check_env_for_deploy()
    services = resolve_target_services(
        getattr(args, "targets", []), all_modules=getattr(args, "all", False)
    )
    command = _compose_profile_args(services) + ["stop", *services]
    return run_compose(command, ENV_FILE)


def cmd_restart(args: argparse.Namespace) -> int:
    check_env_for_deploy()
    services = resolve_target_services(
        getattr(args, "targets", []), all_modules=getattr(args, "all", False)
    )
    command = _compose_profile_args(services) + ["restart", *services]
    return run_compose(command, ENV_FILE)


def cmd_status(_: argparse.Namespace) -> int:
    env_file = ENV_FILE if ENV_FILE.exists() else ENV_EXAMPLE
    return run_compose(["ps", "-a"], env_file)


def cmd_logs(args: argparse.Namespace) -> int:
    env_file = ENV_FILE if ENV_FILE.exists() else ENV_EXAMPLE
    command = ["logs", "--tail", str(args.tail), "-f"]
    if args.service:
        command.append(args.service)
    return run_compose(command, env_file)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Manage the declarative Iran server stack")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("render", help="Generate Compose from all Aether instance manifests; does not touch containers")
    p.set_defaults(func=cmd_render)
    p = sub.add_parser("validate", help="Validate the generated Compose configuration")
    p.set_defaults(func=cmd_validate)
    p = sub.add_parser("up", help="Start selected Aether instances and/or the optional panel")
    p.add_argument(
        "targets", nargs="*", metavar="MODULE",
        help="Aether instance ID(s) from aether/instances/, and/or 'panel'. "
             "Without targets, starts all Aether instances (legacy behavior).",
    )
    p.add_argument("--all", action="store_true", help="Start every Aether instance and the panel")
    p.add_argument(
        "--panel", action="store_true",
        help="Also start the panel; with no targets, starts all Aether instances too",
    )
    p.set_defaults(func=cmd_up)
    p = sub.add_parser("stop", help="Stop only the selected module(s); data is preserved")
    p.add_argument("targets", nargs="*", metavar="MODULE", help="Aether instance ID(s) and/or 'panel'")
    p.add_argument("--all", action="store_true", help="Stop every Aether instance and the panel")
    p.set_defaults(func=cmd_stop)
    p = sub.add_parser("restart", help="Restart only the selected module(s)")
    p.add_argument("targets", nargs="*", metavar="MODULE", help="Aether instance ID(s) and/or 'panel'")
    p.add_argument("--all", action="store_true", help="Restart every Aether instance and the panel")
    p.set_defaults(func=cmd_restart)
    p = sub.add_parser("status", help="Show containers belonging to this project")
    p.set_defaults(func=cmd_status)
    p = sub.add_parser("logs", help="Follow container logs")
    p.add_argument("service", nargs="?", help="Optional Compose service name, e.g. aether-h2")
    p.add_argument("--tail", type=int, default=100)
    p.set_defaults(func=cmd_logs)
    return parser


def main() -> int:
    try:
        args = build_parser().parse_args()
        return args.func(args)
    except StackError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
