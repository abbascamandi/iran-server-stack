#!/usr/bin/env python3
"""Plan and safely apply a default-deny UFW policy for this stack."""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence

ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = ROOT / ".env"
MARKER = "iran-server-stack"


class FirewallError(Exception):
    """A safe, actionable firewall configuration error."""


@dataclass(frozen=True)
class Rule:
    port: int
    protocol: str
    purpose: str

    @property
    def command(self) -> str:
        return f"ufw allow {self.port}/{self.protocol} comment '{MARKER}: {self.purpose}'"

    @property
    def argv(self) -> list[str]:
        return ["ufw", "allow", f"{self.port}/{self.protocol}", "comment", f"{MARKER}: {self.purpose}"]


def run(command: Sequence[str], *, timeout: int = 15) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(list(command), capture_output=True, text=True, check=False, timeout=timeout)
    except FileNotFoundError as exc:
        raise FirewallError(f"Required command not found: {command[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise FirewallError(f"Command timed out: {command[0]}") from exc


def read_env(path: Path = ENV_FILE) -> dict[str, str]:
    values: dict[str, str] = {}
    if path.is_symlink():
        raise FirewallError(f"Refusing to read a symbolic link as .env: {path}")
    if not path.exists():
        return values
    try:
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            value = value.split("#", 1)[0].strip().strip('"').strip("'")
            normalized_key = key.strip()
            if normalized_key in values:
                raise FirewallError(f"Duplicate setting in .env: {normalized_key}")
            values[normalized_key] = value
    except OSError as exc:
        raise FirewallError(f"Cannot read {path}: {exc}") from exc
    return values


def parse_port(value: str, label: str) -> int:
    if not value.isdecimal():
        raise FirewallError(f"{label} must contain a decimal TCP/UDP port")
    port = int(value)
    if not 1 <= port <= 65535:
        raise FirewallError(f"{label} must be between 1 and 65535")
    return port


def parse_port_list(value: str, label: str) -> list[int]:
    if not value.strip():
        return []
    result: list[int] = []
    for item in value.split(","):
        item = item.strip()
        port = parse_port(item, label)
        if port in result:
            raise FirewallError(f"{label} contains duplicate port {port}")
        result.append(port)
    return result


def listening_tcp_ports(ss_output: str) -> set[int]:
    ports: set[int] = set()
    for line in ss_output.splitlines():
        fields = line.split()
        if len(fields) < 4:
            continue
        local = fields[3]
        try:
            port = int(local.rsplit(":", 1)[1])
        except (IndexError, ValueError):
            continue
        if 1 <= port <= 65535:
            ports.add(port)
    return ports


def discover_ssh_ports(env: dict[str, str], runner: Callable[..., subprocess.CompletedProcess[str]] = run) -> list[int]:
    ss = runner(["ss", "-H", "-ltnp"])
    if ss.returncode != 0:
        raise FirewallError("Cannot inspect listening TCP sockets with 'ss -H -ltnp'; refusing to risk locking out SSH")
    all_listeners = listening_tcp_ports(ss.stdout)
    override = env.get("FIREWALL_SSH_PORT", "").strip()
    if override:
        port = parse_port(override, "FIREWALL_SSH_PORT")
        if port not in all_listeners:
            raise FirewallError(f"FIREWALL_SSH_PORT={port} is not currently listening; refusing to apply firewall")
        return [port]

    ssh_ports: set[int] = set()
    for line in ss.stdout.splitlines():
        if "sshd" not in line.lower():
            continue
        fields = line.split()
        if len(fields) < 4:
            continue
        try:
            port = int(fields[3].rsplit(":", 1)[1])
        except (IndexError, ValueError):
            continue
        if 1 <= port <= 65535:
            ssh_ports.add(port)
    if not ssh_ports:
        raise FirewallError(
            "Could not identify an active sshd listener. Set FIREWALL_SSH_PORT in .env "
            "to the verified SSH TCP port and rerun the plan."
        )
    return sorted(ssh_ports)


def build_plan(
    root: Path = ROOT,
    runner: Callable[..., subprocess.CompletedProcess[str]] = run,
) -> tuple[list[Rule], bool]:
    env = read_env(root / ".env")
    rules = [Rule(port, "tcp", "SSH") for port in discover_ssh_ports(env, runner)]
    panel_db = root / "runtime" / "3xui" / "x-ui.db"
    if panel_db.is_symlink():
        raise FirewallError("Refusing to follow a symbolic link for runtime/3xui/x-ui.db")
    if panel_db.exists():
        for key, default, purpose in (
            ("XUI_PORT", "20530", "3x-ui-management"),
            ("XUI_SUB_PORT", "18443", "3x-ui-subscription"),
        ):
            value = env.get(key, default).strip() or default
            rules.append(Rule(parse_port(value, key), "tcp", purpose))
    for key, protocol, purpose in (
        ("FIREWALL_EXTRA_TCP_PORTS", "tcp", "extra-tcp"),
        ("FIREWALL_EXTRA_UDP_PORTS", "udp", "extra-udp"),
    ):
        for port in parse_port_list(env.get(key, ""), key):
            rules.append(Rule(port, protocol, purpose))
    unique: dict[tuple[int, str], Rule] = {}
    for rule in rules:
        unique.setdefault((rule.port, rule.protocol), rule)
    return list(unique.values()), panel_db.exists()


def check_ipv6_enabled(path: Path = Path("/etc/default/ufw")) -> None:
    if not path.is_file():
        raise FirewallError("Cannot verify UFW IPv6 policy; refusing to apply an incomplete firewall")
    text = path.read_text(encoding="utf-8", errors="replace")
    matches = re.findall(r"(?m)^\s*IPV6\s*=\s*['\"]?(yes|no)['\"]?\s*$", text, re.I)
    if not matches or matches[-1].lower() != "yes":
        raise FirewallError("UFW IPv6 support must be enabled (IPV6=yes in /etc/default/ufw) before applying rules")


def ufw_state(runner: Callable[..., subprocess.CompletedProcess[str]] = run) -> tuple[bool, str, str]:
    result = runner(["ufw", "status", "verbose"])
    if result.returncode != 0:
        raise FirewallError(f"Could not read UFW status: {(result.stderr or result.stdout).strip()}")
    text = result.stdout
    active = bool(re.search(r"(?m)^Status:\s+active\s*$", text, re.I))
    return active, text, result.stdout + "\n" + result.stderr


def existing_rules(runner: Callable[..., subprocess.CompletedProcess[str]] = run) -> list[str]:
    result = runner(["ufw", "show", "added"])
    if result.returncode != 0:
        raise FirewallError(f"Could not inspect existing UFW rules: {(result.stderr or result.stdout).strip()}")
    return [line.strip() for line in result.stdout.splitlines() if line.strip().startswith("ufw ")]


def validate_existing_rules(rules: list[str], planned: list[Rule]) -> None:
    unexpected = [line for line in rules if MARKER not in line]
    if unexpected:
        raise FirewallError(
            "Existing UFW rules not owned by this project were found. No changes were made; "
            "review/reconcile them manually before using this automation."
        )
    desired = {rule.command for rule in planned}
    stale = [line for line in rules if line not in desired]
    if stale:
        raise FirewallError(
            "Existing project-managed UFW rules are not present in the current plan. "
            "No changes were made; review/remove stale rules manually after verifying access."
        )


def validate_active_defaults(status: str) -> None:
    match = re.search(r"(?m)^Default:\s*(.+)$", status)
    if not match:
        raise FirewallError("Could not verify UFW default policies")
    defaults = match.group(1).lower()
    for expected in ("deny (incoming)", "allow (outgoing)"):
        if expected not in defaults:
            raise FirewallError(
                "UFW is already active with a different default policy. No changes were made; "
                "review the existing firewall manually."
            )


def plan_text(rules: list[Rule]) -> str:
    lines = [
        "UFW policy:",
        "  default incoming: deny",
        "  default outgoing: allow",
        "  default routed: unchanged (Docker networking is not modified)",
        "  IPv4 and IPv6: enabled",
        "  existing unowned UFW rules: cause a safe refusal; no reset or deletion is attempted",
        "Allow rules:",
    ]
    lines.extend(f"  - TCP/{r.port}: {r.purpose}" if r.protocol == "tcp" else f"  - UDP/{r.port}: {r.purpose}" for r in rules)
    lines.extend([
        "  - All other unsolicited inbound traffic: denied",
        "  - Aether SOCKS ports are loopback-only and are not opened publicly",
        "  - Xray inbound ports are included only through FIREWALL_EXTRA_TCP_PORTS / FIREWALL_EXTRA_UDP_PORTS",
    ])
    return "\n".join(lines)


def cmd_plan(_: argparse.Namespace) -> int:
    rules, _ = build_plan()
    if Path("/etc/default/ufw").is_file():
        check_ipv6_enabled()
    else:
        print("NOTE: UFW is not installed yet; apply requires UFW and IPv6 support.")
    print(plan_text(rules))
    print("\nNo firewall rules were changed.")
    return 0


def confirm(expected: str) -> None:
    response = input(f"Type exactly '{expected}' to continue: ").strip()
    if response != expected:
        raise FirewallError("Confirmation did not match; no firewall changes were made")


def apply_plan(rules: list[Rule], runner: Callable[..., subprocess.CompletedProcess[str]] = run) -> None:
    active, status, _ = ufw_state(runner)
    added = existing_rules(runner)
    validate_existing_rules(added, rules)
    if active:
        validate_active_defaults(status)
    else:
        for command in (
            ["ufw", "default", "deny", "incoming"],
            ["ufw", "default", "allow", "outgoing"],
        ):
            result = runner(command)
            if result.returncode != 0:
                raise FirewallError(f"Failed to set UFW default policy: {' '.join(command)}")

    existing = set(added)
    for rule in rules:
        command = rule.command
        if command in existing:
            continue
        result = runner(rule.argv)
        if result.returncode != 0:
            raise FirewallError(f"Failed to add firewall rule for {rule.protocol}/{rule.port}")
    if not active:
        result = runner(["ufw", "--force", "enable"])
        if result.returncode != 0:
            raise FirewallError("UFW rules were prepared but the firewall could not be enabled; inspect 'sudo ufw status verbose' before retrying")


def cmd_apply(_: argparse.Namespace) -> int:
    if os.geteuid() != 0:
        raise FirewallError("Run firewall apply as root, for example: sudo python3 scripts/firewall.py apply")
    if shutil.which("ufw") is None:
        raise FirewallError("UFW is not installed. Install it first with: sudo apt-get update && sudo apt-get install ufw")
    check_ipv6_enabled()
    rules, _ = build_plan()
    print(plan_text(rules))
    print("\nThis will set default-deny incoming, allow outgoing, add the listed ports, and enable UFW. Routed/Docker forwarding policy is left unchanged.")
    confirm("APPLY FIREWALL")
    apply_plan(rules)
    print("\nUFW firewall applied. Verify from a second SSH session before closing the current one.")
    return 0


def cmd_status(_: argparse.Namespace) -> int:
    if shutil.which("ufw") is None:
        raise FirewallError("UFW is not installed")
    result = run(["ufw", "status", "verbose"])
    print(result.stdout, end="")
    if result.returncode != 0:
        print(result.stderr, file=sys.stderr, end="")
        return result.returncode
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Plan and safely apply the stack's UFW allowlist")
    sub = parser.add_subparsers(dest="command", required=True)
    plan = sub.add_parser("plan", help="Show detected SSH/panel ports and planned firewall rules; read-only")
    plan.set_defaults(func=cmd_plan)
    apply = sub.add_parser("apply", help="Apply default-deny UFW rules after exact-text confirmation")
    apply.set_defaults(func=cmd_apply)
    status = sub.add_parser("status", help="Show the current UFW status; read-only")
    status.set_defaults(func=cmd_status)
    return parser


def main() -> int:
    try:
        args = build_parser().parse_args()
        return args.func(args)
    except (FirewallError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
