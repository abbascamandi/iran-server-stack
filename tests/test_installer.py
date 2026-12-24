from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import installer


class InstallerTests(unittest.TestCase):
    def make_repo(self, root: Path, modules: tuple[str, ...] = ("h2", "psiphon")) -> None:
        instances = root / "aether" / "instances"
        instances.mkdir(parents=True)
        for index, module in enumerate(modules, start=1):
            (instances / f"{module}.json").write_text(
                '{"id":"%s","host_port":%d}' % (module, 19000 + index),
                encoding="utf-8",
            )
        (root / "versions.lock.json").write_text(
            '{"components":{'
            '"aether":{"image":"ghcr.io/example/aether@sha256:%s"},'
            '"x-ui":{"image":"ghcr.io/example/panel@sha256:%s"}}}' % ("a" * 64, "b" * 64),
            encoding="utf-8",
        )
        (root / ".env.example").write_text(
            "# private path\nXUI_INIT_WEB_BASE_PATH=REPLACE_WITH_A_LONG_RANDOM_PATH\n"
            "XUI_PORT=2053\nXUI_SUB_PORT=18443\n",
            encoding="utf-8",
        )

    def test_load_modules_discovers_instances_and_panel(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.make_repo(root)
            self.assertEqual(installer.load_modules(root), ["h2", "psiphon", "panel"])

    def test_load_modules_rejects_duplicate_host_ports(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.make_repo(root)
            (root / "aether" / "instances" / "psiphon.json").write_text(
                '{"id":"psiphon","host_port":19001}', encoding="utf-8"
            )
            with self.assertRaisesRegex(installer.InstallerError, "Duplicate Aether host port"):
                installer.load_modules(root)

    def test_load_modules_rejects_filename_id_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.make_repo(root, ("h2",))
            (root / "aether" / "instances" / "h2.json").write_text(
                '{"id":"wrong","host_port":19001}', encoding="utf-8"
            )
            with self.assertRaisesRegex(installer.InstallerError, "filename must match"):
                installer.load_modules(root)

    def test_validate_lock_requires_digest_pins(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.make_repo(root)
            path = root / "versions.lock.json"
            path.write_text(
                '{"components":{"aether":{"image":"latest"},"x-ui":{"image":"x@sha256:%s"}}}' % ("b" * 64),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(installer.InstallerError, "digest"):
                installer.validate_lock(root)

    def test_select_modules_deduplicates_and_preserves_order(self):
        self.assertEqual(
            installer.select_modules(["panel", "h2", "panel"], False, ["h2", "psiphon", "panel"]),
            ["panel", "h2"],
        )

    def test_select_modules_rejects_unknown_module(self):
        with self.assertRaisesRegex(installer.InstallerError, "Unknown module"):
            installer.select_modules(["missing"], False, ["h2", "panel"])

    def test_select_modules_rejects_conflicting_all_option(self):
        with self.assertRaisesRegex(installer.InstallerError, "either --all or --modules"):
            installer.select_modules(["h2"], True, ["h2", "panel"])

    def test_select_all_returns_all_available_modules(self):
        self.assertEqual(
            installer.select_modules(None, True, ["h2", "psiphon", "panel"]),
            ["h2", "psiphon", "panel"],
        )

    def test_interactive_selection_accepts_all(self):
        self.assertEqual(
            installer.interactive_selection(["h2", "panel"], lambda _prompt: "all"),
            ["h2", "panel"],
        )

    def test_platform_accepts_ubuntu_2404_amd64(self):
        self.assertEqual(
            installer.check_platform({"ID": "ubuntu", "VERSION_ID": "24.04"}, "x86_64"),
            "24.04",
        )

    def test_platform_rejects_ubuntu_2204_for_first_deploy(self):
        with self.assertRaisesRegex(installer.InstallerError, "currently supports Ubuntu 24.04"):
            installer.check_platform({"ID": "ubuntu", "VERSION_ID": "22.04"}, "x86_64")

    def test_platform_rejects_non_amd64(self):
        with self.assertRaisesRegex(installer.InstallerError, "linux/amd64"):
            installer.check_platform({"ID": "ubuntu", "VERSION_ID": "24.04"}, "aarch64")

    def test_container_name_mapping(self):
        self.assertEqual(installer.container_name_for("h2"), "aether-h2")
        self.assertEqual(installer.container_name_for("panel"), "x-ui-panel")

    def test_conflict_check_rejects_container_from_other_project(self):
        labels = {
            "com.docker.compose.project": "aether-xray",
            "com.docker.compose.project.working_dir": "/opt/aether-xray",
            "com.docker.compose.service": "aether-h2",
        }
        with patch.object(installer, "_inspect_container_labels", return_value=labels):
            with self.assertRaisesRegex(installer.InstallerError, "not owned"):
                installer.check_container_conflicts(["h2"], Path("/opt/iran-server-stack"))

    def test_conflict_check_accepts_container_from_same_checkout(self):
        root = Path("/opt/iran-server-stack")
        labels = {
            "com.docker.compose.project": "iran-server-stack",
            "com.docker.compose.project.working_dir": str(root),
            "com.docker.compose.service": "aether-h2",
        }
        with patch.object(installer, "_inspect_container_labels", return_value=labels):
            installer.check_container_conflicts(["h2"], root)

    def test_conflict_check_rejects_missing_working_directory_label(self):
        labels = {
            "com.docker.compose.project": "iran-server-stack",
            "com.docker.compose.service": "aether-h2",
        }
        with patch.object(installer, "_inspect_container_labels", return_value=labels):
            with self.assertRaisesRegex(installer.InstallerError, "not owned"):
                installer.check_container_conflicts(["h2"], Path.cwd())

    def test_ensure_env_creates_private_file_and_hides_value(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.make_repo(root, ("h2",))
            generated = "A" * 48
            created = installer.ensure_env(root, token_factory=lambda: generated)
            env_path = root / ".env"
            self.assertTrue(created)
            self.assertEqual(env_path.stat().st_mode & 0o777, 0o600)
            self.assertIn(f"XUI_INIT_WEB_BASE_PATH={generated}", env_path.read_text(encoding="utf-8"))

    def test_ensure_env_does_not_overwrite_valid_existing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.make_repo(root, ("h2",))
            env_path = root / ".env"
            original = "XUI_INIT_WEB_BASE_PATH=" + "z" * 48 + "\nCUSTOM=value\n"
            env_path.write_text(original, encoding="utf-8")
            env_path.chmod(0o644)
            created = installer.ensure_env(root, token_factory=lambda: self.fail("must not generate"))
            self.assertFalse(created)
            self.assertEqual(env_path.read_text(encoding="utf-8"), original)
            self.assertEqual(env_path.stat().st_mode & 0o777, 0o600)

    def test_ensure_env_rejects_placeholder_without_overwriting(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.make_repo(root, ("h2",))
            env_path = root / ".env"
            original = "XUI_INIT_WEB_BASE_PATH=REPLACE_WITH_A_LONG_RANDOM_PATH\n"
            env_path.write_text(original, encoding="utf-8")
            with self.assertRaisesRegex(installer.InstallerError, "placeholder"):
                installer.ensure_env(root)
            self.assertEqual(env_path.read_text(encoding="utf-8"), original)

    def test_ensure_env_refuses_short_generated_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.make_repo(root, ("h2",))
            with self.assertRaisesRegex(installer.InstallerError, "minimum safety"):
                installer.ensure_env(root, token_factory=lambda: "short")
            self.assertFalse((root / ".env").exists())

    def test_configured_subscription_port_uses_default_and_env_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.make_repo(root, ("h2",))
            self.assertEqual(installer.configured_subscription_port(root), 18443)

            (root / ".env").write_text(
                "XUI_INIT_WEB_BASE_PATH=" + "x" * 48 + "\nXUI_SUB_PORT=19443\n",
                encoding="utf-8",
            )
            self.assertEqual(installer.configured_subscription_port(root), 19443)

    def test_configured_subscription_port_rejects_duplicate_or_invalid_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.make_repo(root, ("h2",))
            env = root / ".env"
            env.write_text(
                "XUI_INIT_WEB_BASE_PATH=" + "x" * 48 + "\n"
                "XUI_SUB_PORT=19443\nXUI_SUB_PORT=19444\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(installer.InstallerError, "defined more than once"):
                installer.configured_subscription_port(root)

            env.write_text(
                "XUI_INIT_WEB_BASE_PATH=" + "x" * 48 + "\nXUI_SUB_PORT=65536\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(installer.InstallerError, "integer from 1 to 65535"):
                installer.configured_subscription_port(root)

    def test_prepare_panel_settings_uses_configured_port(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.make_repo(root, ("h2",))
            with patch.object(
                installer.panel_settings,
                "ensure_subscription_port",
                return_value=True,
            ) as prepare:
                installer.prepare_panel_settings(root)
            prepare.assert_called_once_with(root / "runtime" / "3xui" / "x-ui.db", 18443)

    def test_deploy_prepares_panel_database_only_when_panel_selected(self):
        for modules, should_prepare in ((["h2"], False), (["panel"], True)):
            with self.subTest(modules=modules), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                with patch.object(installer, "check_container_conflicts"), \
                     patch.object(installer, "check_host_port_conflicts"), \
                     patch.object(installer, "ensure_env", return_value=False), \
                     patch.object(installer, "prepare_panel_settings") as prepare, \
                     patch.object(installer, "_run_visible"), \
                     patch.object(installer, "_run_capture", return_value=Mock(returncode=0, stdout="running")):
                    installer.deploy(modules, root)
                self.assertEqual(prepare.called, should_prepare)

    def test_docker_port_check_ignores_stopped_containers(self):
        containers = [
            {
                "Name": "/running-container",
                "State": {"Status": "running"},
                "HostConfig": {
                    "PortBindings": {
                        "80/tcp": [
                            {"HostIp": "0.0.0.0", "HostPort": "19001"}
                        ]
                    }
                },
                "NetworkSettings": {"Ports": {}},
            },
            {
                "Name": "/stopped-container",
                "State": {"Status": "exited"},
                "HostConfig": {
                    "PortBindings": {
                        "80/tcp": [
                            {"HostIp": "0.0.0.0", "HostPort": "19002"}
                        ]
                    }
                },
                "NetworkSettings": {"Ports": {}},
            },
        ]

        listing = Mock(
            returncode=0,
            stdout="container1\ncontainer2\n",
            stderr="",
        )
        inspected = Mock(
            returncode=0,
            stdout=installer.json.dumps(containers),
            stderr="",
        )

        with patch.object(
            installer,
            "_run_capture",
            side_effect=[listing, inspected],
        ):
            result = installer._read_docker_published_tcp_ports()

        self.assertIn(19001, result)
        self.assertNotIn(19002, result)
        self.assertIn("running-container", result[19001][0])

    def test_port_check_rejects_host_listener(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.make_repo(root, ("h2",))

            with patch.object(
                installer,
                "_read_host_listening_tcp_ports",
                return_value={19001: ["tcp:LISTEN"]},
            ), patch.object(
                installer,
                "_read_docker_published_tcp_ports",
                return_value={},
            ):
                with self.assertRaisesRegex(
                    installer.InstallerError,
                    "already listening on host",
                ):
                    installer.check_host_port_conflicts(["h2"], root)

    def test_port_check_rejects_docker_published_port(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.make_repo(root, ("h2",))

            with patch.object(
                installer,
                "_read_host_listening_tcp_ports",
                return_value={},
            ), patch.object(
                installer,
                "_read_docker_published_tcp_ports",
                return_value={
                    19001: ["other-container publishes 80/tcp on 0.0.0.0:19001"]
                },
            ):
                with self.assertRaisesRegex(
                    installer.InstallerError,
                    "already published by Docker",
                ):
                    installer.check_host_port_conflicts(["h2"], root)

    def test_port_check_rejects_internal_module_conflict(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.make_repo(root, ("h2",))

            manifest = root / "aether" / "instances" / "h2.json"
            manifest.write_text(
                '{"id":"h2","host_port":2053}',
                encoding="utf-8",
            )

            with patch.object(
                installer,
                "_read_host_listening_tcp_ports",
            ) as host_ports, patch.object(
                installer,
                "_read_docker_published_tcp_ports",
            ) as docker_ports:
                with self.assertRaisesRegex(
                    installer.InstallerError,
                    "Internal port conflict",
                ):
                    installer.check_host_port_conflicts(["h2", "panel"], root)

                host_ports.assert_not_called()
                docker_ports.assert_not_called()

    def test_panel_port_check_rejects_subscription_listener(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.make_repo(root, ("h2",))

            with patch.object(
                installer,
                "_read_host_listening_tcp_ports",
                return_value={18443: ["tcp:LISTEN"]},
            ), patch.object(
                installer,
                "_read_docker_published_tcp_ports",
                return_value={},
            ):
                with self.assertRaisesRegex(
                    installer.InstallerError,
                    "already listening on host",
                ):
                    installer.check_host_port_conflicts(["panel"], root)

    def test_panel_port_check_uses_custom_subscription_port(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.make_repo(root, ("h2",))
            (root / ".env").write_text(
                "XUI_INIT_WEB_BASE_PATH=" + "x" * 48 + "\nXUI_SUB_PORT=19443\n",
                encoding="utf-8",
            )

            with patch.object(
                installer,
                "_read_host_listening_tcp_ports",
                return_value={19443: ["tcp:LISTEN"]},
            ), patch.object(
                installer,
                "_read_docker_published_tcp_ports",
                return_value={},
            ):
                with self.assertRaisesRegex(
                    installer.InstallerError,
                    "already listening on host",
                ):
                    installer.check_host_port_conflicts(["panel"], root)

    def test_parser_supports_modules_all_and_check(self):
        parser = installer.build_parser()
        self.assertEqual(parser.parse_args(["--modules", "h2", "panel"]).modules, ["h2", "panel"])
        self.assertTrue(parser.parse_args(["--all"]).all)
        self.assertTrue(parser.parse_args(["--check"]).check)

    def test_cancelled_bootstrap_does_not_run_bootstrap_or_deploy(self):
        with patch.object(installer, "check_platform", return_value="24.04"), \
             patch.object(installer, "load_modules", return_value=["h2", "psiphon", "panel"]), \
             patch.object(installer, "validate_lock"), \
             patch.object(installer.os, "geteuid", return_value=0), \
             patch.object(installer.shutil, "which", return_value=None), \
             patch.object(installer, "run_bootstrap_prerequisites") as bootstrap, \
             patch.object(installer, "deploy") as deploy, \
             patch.object(installer, "check_host_port_conflicts"), \
             patch("builtins.input", return_value="CANCEL"):

            result = installer.main(["--with-prerequisites", "--modules", "h2"])

        self.assertEqual(result, 1)
        bootstrap.assert_not_called()
        deploy.assert_not_called()

    def test_confirmed_bootstrap_runs_after_confirmation(self):
        events = []

        with patch.object(installer, "check_platform", return_value="24.04"), \
             patch.object(installer, "load_modules", return_value=["h2", "psiphon", "panel"]), \
             patch.object(installer, "validate_lock"), \
             patch.object(installer.os, "geteuid", return_value=0), \
             patch.object(installer.shutil, "which", return_value=None), \
             patch.object(installer, "run_bootstrap_prerequisites",
                          side_effect=lambda: events.append("bootstrap")), \
             patch.object(installer, "check_prerequisites",
                          side_effect=lambda: events.append("prerequisites") or []), \
             patch.object(installer, "check_container_conflicts",
                          side_effect=lambda modules: events.append("conflicts")), \
             patch.object(installer, "check_host_port_conflicts"), \
             patch.object(installer, "validate_existing_env",
                          side_effect=lambda: events.append("env") or False), \
             patch.object(installer, "_run_visible",
                          side_effect=lambda command: events.append("compose")), \
             patch.object(installer, "deploy",
                          side_effect=lambda modules: events.append("deploy")), \
             patch("builtins.input",
                   side_effect=lambda prompt:
                   events.append("confirmation") or
                   "INSTALL PREREQUISITES AND DEPLOY h2"):

            result = installer.main(["--with-prerequisites", "--modules", "h2"])

        self.assertEqual(result, 0)
        self.assertEqual(events, [
            "confirmation",
            "bootstrap",
            "prerequisites",
            "conflicts",
            "env",
            "compose",
            "compose",
            "deploy",
        ])

if __name__ == "__main__":
    unittest.main()
