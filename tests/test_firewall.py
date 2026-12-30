from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import firewall


def completed(command, stdout="", returncode=0, stderr=""):
    return subprocess.CompletedProcess(command, returncode, stdout, stderr)


class FirewallParsingTests(unittest.TestCase):
    def test_detects_ssh_listener_port(self):
        output = 'LISTEN 0 4096 0.0.0.0:2222 0.0.0.0:* users:(("sshd",pid=123,fd=3))\n'
        runner = lambda command, **kwargs: completed(command, output)
        self.assertEqual(firewall.discover_ssh_ports({}, runner), [2222])

    def test_uses_explicit_ssh_port_only_when_listener_exists(self):
        output = 'LISTEN 0 4096 [::]:2222 [::]:* users:(("sshd",pid=123,fd=3))\n'
        runner = lambda command, **kwargs: completed(command, output)
        self.assertEqual(firewall.discover_ssh_ports({"FIREWALL_SSH_PORT": "2222"}, runner), [2222])
        with self.assertRaisesRegex(firewall.FirewallError, "not currently listening"):
            firewall.discover_ssh_ports({"FIREWALL_SSH_PORT": "22"}, runner)

    def test_refuses_to_guess_ssh_port(self):
        runner = lambda command, **kwargs: completed(command, "LISTEN 0 4096 0.0.0.0:22 0.0.0.0:*\n")
        with self.assertRaisesRegex(firewall.FirewallError, "Could not identify an active sshd"):
            firewall.discover_ssh_ports({}, runner)

    def test_rejects_duplicate_environment_settings(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / ".env"
            path.write_text("XUI_PORT=20530\nXUI_PORT=20531\n")
            with self.assertRaisesRegex(firewall.FirewallError, "Duplicate setting"):
                firewall.read_env(path)

    def test_rejects_env_symlink_even_when_target_is_missing(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / ".env"
            path.symlink_to(Path(temp) / "missing")
            with self.assertRaisesRegex(firewall.FirewallError, "symbolic link"):
                firewall.read_env(path)

    def test_parses_and_validates_port_lists(self):
        self.assertEqual(firewall.parse_port_list("443, 8443", "ports"), [443, 8443])
        with self.assertRaises(firewall.FirewallError):
            firewall.parse_port_list("443,443", "ports")
        with self.assertRaises(firewall.FirewallError):
            firewall.parse_port_list("443/tcp", "ports")

    def test_build_plan_adds_panel_and_explicit_xray_ports(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            env = root / ".env"
            env.write_text(
                "XUI_PORT=20530\nXUI_SUB_PORT=18443\n"
                "FIREWALL_EXTRA_TCP_PORTS=443,8443\n"
                "FIREWALL_EXTRA_UDP_PORTS=443,51820\n"
            )
            db = root / "runtime" / "3xui" / "x-ui.db"
            db.parent.mkdir(parents=True)
            db.touch()
            ss = 'LISTEN 0 4096 0.0.0.0:22 0.0.0.0:* users:(("sshd",pid=1,fd=1))\n'
            runner = lambda command, **kwargs: completed(command, ss)
            rules, has_panel = firewall.build_plan(root, runner)
            self.assertTrue(has_panel)
            self.assertEqual(
                {(r.port, r.protocol) for r in rules},
                {(22, "tcp"), (20530, "tcp"), (18443, "tcp"),
                 (443, "tcp"), (8443, "tcp"), (443, "udp"), (51820, "udp")},
            )

    def test_does_not_open_panel_ports_when_panel_database_is_absent(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / ".env").write_text("")
            ss = 'LISTEN 0 4096 0.0.0.0:22 0.0.0.0:* users:(("sshd",pid=1,fd=1))\n'
            runner = lambda command, **kwargs: completed(command, ss)
            rules, has_panel = firewall.build_plan(root, runner)
            self.assertFalse(has_panel)
            self.assertEqual([(r.port, r.protocol) for r in rules], [(22, "tcp")])


class FirewallApplyTests(unittest.TestCase):
    def test_ipv6_must_be_enabled(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "ufw"
            path.write_text("IPV6=no\n")
            with self.assertRaisesRegex(firewall.FirewallError, "IPV6=yes"):
                firewall.check_ipv6_enabled(path)

    def test_rejects_unowned_existing_rules(self):
        with self.assertRaisesRegex(firewall.FirewallError, "not owned by this project"):
            firewall.validate_existing_rules(["ufw allow 22/tcp"], [firewall.Rule(22, "tcp", "SSH")])

    def test_rejects_stale_project_managed_rules(self):
        stale = "ufw allow 2222/tcp comment 'iran-server-stack: SSH'"
        with self.assertRaisesRegex(firewall.FirewallError, "stale"):
            firewall.validate_existing_rules([stale], [firewall.Rule(22, "tcp", "SSH")])

    def test_rejects_active_firewall_with_permissive_defaults(self):
        status = "Status: active\nLogging: on\nDefault: allow (incoming), allow (outgoing), disabled (routed)\n"
        with self.assertRaisesRegex(firewall.FirewallError, "different default policy"):
            firewall.validate_active_defaults(status)

    def test_applies_rules_in_safe_order_and_enables_last(self):
        calls = []

        def runner(command, **kwargs):
            calls.append(list(command))
            if command == ["ufw", "status", "verbose"]:
                return completed(command, "Status: inactive\n")
            if command == ["ufw", "show", "added"]:
                return completed(command, "Added user rules:\n")
            return completed(command)

        firewall.apply_plan([firewall.Rule(2222, "tcp", "SSH"), firewall.Rule(20530, "tcp", "3x-ui-management")], runner)
        self.assertEqual(calls[:4], [
            ["ufw", "status", "verbose"],
            ["ufw", "show", "added"],
            ["ufw", "default", "deny", "incoming"],
            ["ufw", "default", "allow", "outgoing"],
        ])
        self.assertEqual(calls[4], ["ufw", "allow", "2222/tcp", "comment", "iran-server-stack: SSH"])
        self.assertEqual(calls[5], ["ufw", "allow", "20530/tcp", "comment", "iran-server-stack: 3x-ui-management"])
        self.assertEqual(calls[-1], ["ufw", "--force", "enable"])

    def test_active_firewall_is_not_reset(self):
        calls = []

        def runner(command, **kwargs):
            calls.append(list(command))
            if command == ["ufw", "status", "verbose"]:
                return completed(command, "Status: active\nDefault: deny (incoming), allow (outgoing), disabled (routed)\n")
            if command == ["ufw", "show", "added"]:
                return completed(command, "Added user rules:\nufw allow 2222/tcp comment 'iran-server-stack: SSH'\n")
            return completed(command)

        firewall.apply_plan([firewall.Rule(2222, "tcp", "SSH")], runner)
        self.assertNotIn(["ufw", "--force", "reset"], calls)
        self.assertNotIn(["ufw", "--force", "enable"], calls)
        self.assertEqual(len(calls), 2)


if __name__ == "__main__":
    unittest.main()
