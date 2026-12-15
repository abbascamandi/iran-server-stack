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
        self.assertIn("./runtime/3xui:/etc/x-ui", panel["volumes"])
        self.assertIn("./runtime/acme:/root/.acme.sh", panel["volumes"])
        self.assertIn("./runtime/certs:/root/cert", panel["volumes"])


if __name__ == "__main__":
    unittest.main()
