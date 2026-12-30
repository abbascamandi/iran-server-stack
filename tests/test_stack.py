import importlib.util
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("stack", ROOT / "scripts" / "stack.py")
stack = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(stack)

xray_spec = importlib.util.spec_from_file_location("xray", ROOT / "scripts" / "xray.py")
xray = importlib.util.module_from_spec(xray_spec)
assert xray_spec.loader is not None
xray_spec.loader.exec_module(xray)

importer_spec = importlib.util.spec_from_file_location("import_aether_sni", ROOT / "scripts" / "import_aether_sni.py")
importer = importlib.util.module_from_spec(importer_spec)
assert importer_spec.loader is not None
importer_spec.loader.exec_module(importer)


class StackTests(unittest.TestCase):
    def test_lock_uses_digest_pins(self):
        lock = stack.load_lock()
        for component in ("aether", "x-ui"):
            self.assertIn("@sha256:", lock["components"][component]["image"])

    def test_instances_have_unique_ids_and_ports(self):
        items = stack.load_instances()
        self.assertEqual(len(items), 2)
        self.assertEqual({item["id"] for item in items}, {"h2", "psiphon"})
        self.assertEqual(len({item["host_port"] for item in items}), len(items))

    def test_instance_requires_explicit_cloudflare_trace_expectation(self):
        probe = stack.INSTANCES_DIR / "temporary-test.json"
        payload = {
            "id": "temporary-test",
            "host_port": 18991,
            "container_port": 18991,
            "environment": {"AETHER_SOCKS": "0.0.0.0:18991"},
        }
        probe.write_text(json.dumps(payload), encoding="utf-8")
        try:
            with self.assertRaises(stack.StackError):
                stack.load_instances()
        finally:
            probe.unlink(missing_ok=True)

    def test_compose_ports_are_loopback_only(self):
        document = stack.compose_document()
        for name, service in document["services"].items():
            if name.startswith("aether-"):
                self.assertTrue(service["ports"][0].startswith("127.0.0.1:"))
                self.assertEqual(service["volumes"][0].split(":")[1], "/data")


    def test_manager_discovers_additional_instances_without_code_changes(self):
        probe = stack.INSTANCES_DIR / "temporary-test.json"
        probe.write_text(json.dumps({
            "id": "temporary-test",
            "host_port": 18991,
            "container_port": 18991,
            "environment": {"AETHER_SOCKS": "0.0.0.0:18991"},
            "healthcheck": {"type": "cloudflare-trace", "expected_warp": "off"}
        }), encoding="utf-8")
        try:
            services = stack.compose_document()["services"]
            self.assertIn("aether-temporary-test", services)
            self.assertEqual(services["aether-temporary-test"]["ports"], ["127.0.0.1:18991:18991/tcp"])
        finally:
            probe.unlink(missing_ok=True)

    def test_aether_has_optional_private_runtime_env_file(self):
        services = stack.compose_document()["services"]
        self.assertEqual(
            services["aether-h2"]["env_file"],
            [{"path": "../runtime/env/h2.env", "required": False}],
        )
        self.assertEqual(
            services["aether-psiphon"]["env_file"],
            [{"path": "../runtime/env/psiphon.env", "required": False}],
        )

    def test_xray_fragment_uses_host_loopback_and_all_instances(self):
        fragment = xray.build_fragment()
        self.assertEqual(len(fragment["outbounds"]), 2)
        by_tag = {item["tag"]: item for item in fragment["outbounds"]}
        self.assertEqual(by_tag["aether-h2"]["protocol"], "socks")
        self.assertEqual(by_tag["aether-h2"]["settings"]["servers"], [
            {"address": "127.0.0.1", "port": 1819}
        ])
        self.assertEqual(by_tag["aether-psiphon"]["settings"]["servers"], [
            {"address": "127.0.0.1", "port": 1821}
        ])

    def test_sni_importer_copies_only_the_allowlisted_variable(self):
        import tempfile
        with tempfile.TemporaryDirectory() as temp_dir:
            source = Path(temp_dir) / "aether-h2.env"
            source.write_text(
                "AETHER_PROTOCOL=masque\nAETHER_MASQUE_SNI=example.invalid,edge.invalid\nAETHER_ACCESS_TOKEN=do-not-copy\n",
                encoding="utf-8",
            )
            value = importer.read_setting(source)
            destination = Path(temp_dir) / "runtime" / "h2.env"
            importer.update_env_file(destination, value)
            text = destination.read_text(encoding="utf-8")
            self.assertIn("AETHER_MASQUE_SNI=example.invalid,edge.invalid", text)
            self.assertNotIn("AETHER_ACCESS_TOKEN", text)
            self.assertNotIn("AETHER_PROTOCOL", text)
            self.assertEqual(destination.stat().st_mode & 0o777, 0o600)

    def test_panel_is_optional_and_host_networked(self):
        panel = stack.compose_document()["services"]["x-ui"]
        self.assertEqual(panel["profiles"], ["panel"])
        self.assertEqual(panel["network_mode"], "host")
        self.assertEqual(panel["environment"]["XUI_PORT"], "${XUI_PORT:-20530}")
        self.assertEqual(panel["environment"]["IRAN_SERVER_STACK_DOCKER"], "1")
        self.assertEqual(panel["entrypoint"], ["/bin/sh", "/usr/local/bin/iran-stack-3xui-entrypoint.sh"])
        self.assertIn("./x-ui/docker-entrypoint-wrapper.sh:/usr/local/bin/iran-stack-3xui-entrypoint.sh:ro", panel["volumes"])
        self.assertIn("./runtime/3xui-crontabs:/etc/crontabs", panel["volumes"])
        self.assertIn("./runtime/3xui:/etc/x-ui", panel["volumes"])
        self.assertIn("./runtime/acme:/root/.acme.sh", panel["volumes"])
        self.assertIn("./runtime/certs:/root/cert", panel["volumes"])

    def test_up_starts_only_selected_aether_instance(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        import tempfile
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            args = SimpleNamespace(targets=["h2"], all=False, panel=False)
            with patch.object(stack, "ROOT", root), patch.object(stack, "_read_existing_panel_crontab", return_value=None), patch.object(stack, "check_env_for_deploy"), patch.object(stack, "render"), patch.object(stack, "run_compose", return_value=0) as run:
                self.assertEqual(stack.cmd_up(args), 0)
            self.assertEqual(run.call_args.args[0], ["up", "-d", "--no-deps", "aether-h2"])
            self.assertTrue((root / "runtime/aether/h2").is_dir())
            self.assertFalse((root / "runtime/aether/psiphon").exists())
            self.assertFalse((root / "runtime/3xui").exists())

    def test_panel_runtime_prepares_persistent_crontab_directory(self):
        import tempfile
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            with patch.object(stack, "ROOT", root), patch.object(
                stack, "_read_existing_panel_crontab", return_value=None
            ):
                stack._prepare_runtime_for_services(["x-ui"])
            self.assertTrue((root / "runtime/3xui-crontabs").is_dir())
            cron_file = root / "runtime/3xui-crontabs/root"
            self.assertTrue(cron_file.is_file())
            self.assertIn("run-parts /etc/periodic/hourly", cron_file.read_text(encoding="utf-8"))
            self.assertEqual(cron_file.stat().st_mode & 0o777, 0o600)
            self.assertTrue((root / "runtime/3xui").is_dir())
            self.assertFalse((root / "runtime/aether").exists())

    def test_panel_runtime_refuses_to_import_crontab_from_foreign_container(self):
        import json
        import tempfile
        from types import SimpleNamespace
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            runtime = root / "runtime"
            for name in ("3xui", "acme", "certs"):
                (runtime / name).mkdir(parents=True)
            container = {
                "Config": {"Labels": {
                    "com.docker.compose.project": "some-other-project",
                    "com.docker.compose.service": "x-ui",
                    "com.docker.compose.project.working_dir": str(root),
                }},
                "HostConfig": {"NetworkMode": "host"},
                "Mounts": [
                    {"Type": "bind", "Source": str(runtime / "3xui"), "Destination": "/etc/x-ui"},
                    {"Type": "bind", "Source": str(runtime / "acme"), "Destination": "/root/.acme.sh"},
                    {"Type": "bind", "Source": str(runtime / "certs"), "Destination": "/root/cert"},
                ],
            }
            fake = SimpleNamespace(returncode=0, stdout=json.dumps([container]), stderr="")
            with patch.object(stack.subprocess, "run", return_value=fake):
                with self.assertRaises(stack.StackError):
                    stack._prepare_runtime_for_services(["x-ui"], root=root)
            self.assertFalse((runtime / "3xui-crontabs" / "root").exists())

    def test_panel_runtime_never_overwrites_existing_host_crontab(self):
        import tempfile
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            cron_file = root / "runtime" / "3xui-crontabs" / "root"
            cron_file.parent.mkdir(parents=True)
            cron_file.write_text("existing-custom-job\\n", encoding="utf-8")
            with patch.object(stack, "ROOT", root), patch.object(
                stack, "_read_existing_panel_crontab"
            ) as migrate:
                stack._prepare_runtime_for_services(["x-ui"])
            migrate.assert_not_called()
            self.assertEqual(cron_file.read_text(encoding="utf-8"), "existing-custom-job\\n")

    def test_panel_runtime_imports_existing_owned_container_crontab_before_mount(self):
        import json
        import tempfile
        from types import SimpleNamespace
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            runtime = root / "runtime"
            for name in ("3xui", "acme", "certs"):
                (runtime / name).mkdir(parents=True)
            container = {
                "Config": {"Labels": {
                    "com.docker.compose.project": "iran-server-stack",
                    "com.docker.compose.service": "x-ui",
                    "com.docker.compose.project.working_dir": str(root),
                }},
                "HostConfig": {"NetworkMode": "host"},
                "Mounts": [
                    {"Type": "bind", "Source": str(runtime / "3xui"), "Destination": "/etc/x-ui"},
                    {"Type": "bind", "Source": str(runtime / "acme"), "Destination": "/root/.acme.sh"},
                    {"Type": "bind", "Source": str(runtime / "certs"), "Destination": "/root/cert"},
                ],
            }
            def fake_docker(command, **kwargs):
                if command[:2] == ["docker", "inspect"]:
                    return SimpleNamespace(returncode=0, stdout=json.dumps([container]), stderr="")
                if command[:2] == ["docker", "cp"]:
                    Path(command[-1]).write_text("19 * * * * /root/cert/ip/renew-v1\\n", encoding="utf-8")
                    return SimpleNamespace(returncode=0, stdout="", stderr="")
                raise AssertionError("Unexpected Docker command")
            with patch.object(stack.subprocess, "run", side_effect=fake_docker):
                stack._prepare_runtime_for_services(["x-ui"], root=root)
            imported = runtime / "3xui-crontabs" / "root"
            self.assertEqual(imported.read_text(encoding="utf-8"), "19 * * * * /root/cert/ip/renew-v1\\n")
            self.assertEqual(imported.stat().st_mode & 0o777, 0o600)

    def test_up_can_start_panel_without_starting_aether(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        import tempfile
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            args = SimpleNamespace(targets=["panel"], all=False, panel=False)
            with patch.object(stack, "ROOT", root), patch.object(stack, "check_env_for_deploy"), patch.object(stack, "render"), patch.object(stack, "run_compose", return_value=0) as run:
                self.assertEqual(stack.cmd_up(args), 0)
            self.assertEqual(run.call_args.args[0], ["--profile", "panel", "up", "-d", "--no-deps", "x-ui"])
            self.assertTrue((root / "runtime/3xui").is_dir())
            self.assertFalse((root / "runtime/aether").exists())

    def test_up_without_targets_preserves_legacy_all_aether_behavior(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        import tempfile
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            args = SimpleNamespace(targets=[], all=False, panel=False)
            with patch.object(stack, "ROOT", root), patch.object(stack, "check_env_for_deploy"), patch.object(stack, "render"), patch.object(stack, "run_compose", return_value=0) as run:
                self.assertEqual(stack.cmd_up(args), 0)
            self.assertEqual(run.call_args.args[0], ["up", "-d", "--no-deps", "aether-h2", "aether-psiphon"])

    def test_up_all_includes_panel_and_all_aether_instances(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        import tempfile
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            args = SimpleNamespace(targets=[], all=True, panel=False)
            with patch.object(stack, "ROOT", root), patch.object(stack, "check_env_for_deploy"), patch.object(stack, "render"), patch.object(stack, "run_compose", return_value=0) as run:
                self.assertEqual(stack.cmd_up(args), 0)
            self.assertEqual(run.call_args.args[0], ["--profile", "panel", "up", "-d", "--no-deps", "aether-h2", "aether-psiphon", "x-ui"])

    def test_up_rejects_unknown_target_before_compose(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        import tempfile
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            args = SimpleNamespace(targets=["does-not-exist"], all=False, panel=False)
            with patch.object(stack, "ROOT", root), patch.object(stack, "check_env_for_deploy"), patch.object(stack, "render"), patch.object(stack, "run_compose") as run:
                with self.assertRaises(stack.StackError):
                    stack.cmd_up(args)
                run.assert_not_called()

    def test_stop_targets_only_selected_module(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        args = SimpleNamespace(targets=["psiphon"], all=False)
        with patch.object(stack, "check_env_for_deploy"), patch.object(stack, "run_compose", return_value=0) as run:
            self.assertEqual(stack.cmd_stop(args), 0)
        self.assertEqual(run.call_args.args[0], ["stop", "aether-psiphon"])

    def test_restart_targets_only_panel(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        args = SimpleNamespace(targets=["panel"], all=False)
        with patch.object(stack, "check_env_for_deploy"), patch.object(stack, "run_compose", return_value=0) as run:
            self.assertEqual(stack.cmd_restart(args), 0)
        self.assertEqual(run.call_args.args[0], ["--profile", "panel", "restart", "x-ui"])

    def test_stop_requires_explicit_target_or_all(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        args = SimpleNamespace(targets=[], all=False)
        with patch.object(stack, "check_env_for_deploy"), patch.object(stack, "run_compose") as run:
            with self.assertRaises(stack.StackError):
                stack.cmd_stop(args)
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
