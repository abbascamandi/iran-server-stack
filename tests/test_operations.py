import importlib.util
import json
import sys
import tempfile
import unittest
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
ops_spec = importlib.util.spec_from_file_location("operations", SCRIPTS / "operations.py")
operations = importlib.util.module_from_spec(ops_spec)
assert ops_spec.loader is not None
ops_spec.loader.exec_module(operations)


class OperationsTests(unittest.TestCase):
    def test_container_scope_requires_project_service_and_expected_mount(self):
        expected = operations.required_mount_roots("aether-h2")[0]
        container = {
            "Config": {
                "Labels": {
                    "com.docker.compose.project": operations.PROJECT_NAME,
                    "com.docker.compose.service": "aether-h2",
                }
            },
            "Mounts": [{"Type": "bind", "Source": str(expected), "Destination": "/data"}],
            "NetworkSettings": {"Ports": {"1819/tcp": [{"HostIp": "127.0.0.1", "HostPort": "1819"}]}},
        }
        operations.validate_container_scope("aether-h2", container)

    def test_container_scope_rejects_unrelated_project(self):
        expected = operations.required_mount_roots("aether-h2")[0]
        container = {
            "Config": {
                "Labels": {
                    "com.docker.compose.project": "aether-xray",
                    "com.docker.compose.service": "aether-h2",
                }
            },
            "Mounts": [{"Source": str(expected), "Destination": "/data"}],
        }
        with self.assertRaises(operations.OperationsError):
            operations.validate_container_scope("aether-h2", container)

    def test_container_scope_rejects_public_aether_port_binding(self):
        expected = operations.required_mount_roots("aether-h2")[0]
        container = {
            "Config": {
                "Labels": {
                    "com.docker.compose.project": operations.PROJECT_NAME,
                    "com.docker.compose.service": "aether-h2",
                }
            },
            "Mounts": [{"Type": "bind", "Source": str(expected), "Destination": "/data"}],
            "NetworkSettings": {"Ports": {"1819/tcp": [{"HostIp": "0.0.0.0", "HostPort": "1819"}]}},
        }
        with self.assertRaises(operations.OperationsError):
            operations.validate_container_scope("aether-h2", container)

    def test_container_scope_rejects_wrong_runtime_mount(self):
        container = {
            "Config": {
                "Labels": {
                    "com.docker.compose.project": operations.PROJECT_NAME,
                    "com.docker.compose.service": "aether-h2",
                }
            },
            "Mounts": [{"Type": "bind", "Source": "/opt/aether-xray/data/aether/h2", "Destination": "/data"}],
            "NetworkSettings": {"Ports": {"1819/tcp": [{"HostIp": "127.0.0.1", "HostPort": "1819"}]}},
        }
        with self.assertRaises(operations.OperationsError):
            operations.validate_container_scope("aether-h2", container)

    def test_snapshot_restores_aether_data_and_private_env(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            runtime = root / "runtime"
            data = runtime / "aether" / "h2"
            env_dir = runtime / "env"
            data.mkdir(parents=True)
            env_dir.mkdir(parents=True)
            (data / "identity.dat").write_text("original-state", encoding="utf-8")
            (env_dir / "h2.env").write_text("AETHER_MASQUE_SNI=private-value\n", encoding="utf-8")
            backups = root / "backups"

            with patch.object(operations, "ROOT", root), \
                 patch.object(operations, "RUNTIME_DIR", runtime), \
                 patch.object(operations, "BACKUP_DIR", backups):
                metadata = operations.create_snapshot(
                    "aether-h2",
                    "ghcr.io/cluvexstudio/aether@sha256:" + "a" * 64,
                    "unit-test",
                )
                (data / "identity.dat").write_text("changed-state", encoding="utf-8")
                (env_dir / "h2.env").unlink()
                operations.restore_snapshot(metadata["backup_id"])
                self.assertEqual((data / "identity.dat").read_text(encoding="utf-8"), "original-state")
                self.assertEqual(
                    (env_dir / "h2.env").read_text(encoding="utf-8"),
                    "AETHER_MASQUE_SNI=private-value\n",
                )
                self.assertEqual((backups / f"{metadata['backup_id']}.tar.gz").stat().st_mode & 0o777, 0o600)

    def test_panel_snapshot_covers_database_acme_and_certificates(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            runtime = root / "runtime"
            content = {
                runtime / "3xui" / "db.sqlite": "database-state",
                runtime / "acme" / "account.conf": "acme-state",
                runtime / "certs" / "panel.crt": "certificate-state",
            }
            for path, value in content.items():
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(value, encoding="utf-8")
            with patch.object(operations, "ROOT", root), \
                 patch.object(operations, "RUNTIME_DIR", runtime), \
                 patch.object(operations, "BACKUP_DIR", root / "backups"):
                metadata = operations.create_snapshot(
                    "x-ui",
                    "ghcr.io/mhsanaei/3x-ui@sha256:" + "f" * 64,
                    "unit-test",
                )
                for path in content:
                    path.write_text("changed", encoding="utf-8")
                operations.restore_snapshot(metadata["backup_id"])
                for path, expected in content.items():
                    self.assertEqual(path.read_text(encoding="utf-8"), expected)

    def test_snapshot_refuses_symlinks(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            runtime = root / "runtime"
            data = runtime / "aether" / "h2"
            data.mkdir(parents=True)
            (data / "outside-link").symlink_to(root / "somewhere-else")
            with patch.object(operations, "ROOT", root), \
                 patch.object(operations, "RUNTIME_DIR", runtime), \
                 patch.object(operations, "BACKUP_DIR", root / "backups"):
                with self.assertRaises(operations.OperationsError):
                    operations.create_snapshot(
                        "aether-h2",
                        "ghcr.io/cluvexstudio/aether@sha256:" + "b" * 64,
                        "unit-test",
                    )

    def test_snapshot_checksum_detects_archive_tampering(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            runtime = root / "runtime"
            data = runtime / "aether" / "h2"
            data.mkdir(parents=True)
            (data / "state.txt").write_text("state", encoding="utf-8")
            with patch.object(operations, "ROOT", root), \
                 patch.object(operations, "RUNTIME_DIR", runtime), \
                 patch.object(operations, "BACKUP_DIR", root / "backups"):
                metadata = operations.create_snapshot(
                    "aether-h2",
                    "ghcr.io/cluvexstudio/aether@sha256:" + "e" * 64,
                    "unit-test",
                )
                archive = root / "backups" / metadata["archive"]
                with archive.open("ab") as handle:
                    handle.write(b"tamper")
                with self.assertRaises(operations.OperationsError):
                    operations.load_backup(metadata["backup_id"])

    def _run_mocked_trace(self, body, expected_warp, *, returncode=0, stderr="", status="200"):
        output = body + f"\n{operations.TRACE_STATUS_MARKER}{status}\n"
        with patch.object(operations.shutil, "which", return_value="/usr/bin/curl"), \
             patch.object(operations.subprocess, "run", return_value=SimpleNamespace(
                 returncode=returncode, stdout=output, stderr=stderr
             )) as run:
            result = operations.socks5_egress_check(1819, expected_warp)
        return result, run

    def test_socks5_egress_accepts_h2_warp_on(self):
        result, run = self._run_mocked_trace(
            "fl=abc\nhttp=http/2\ntls=TLSv1.3\nloc=IR\ncolo=FRA\nwarp=on",
            "on",
        )
        self.assertTrue(result[0], result[1])
        self.assertIn("warp=on", result[1])
        command = run.call_args.args[0]
        self.assertIn("socks5h://127.0.0.1:1819", command)
        self.assertIn("--noproxy", command)

    def test_socks5_egress_accepts_psiphon_warp_off(self):
        result, _ = self._run_mocked_trace(
            "http=http/2\ntls=TLSv1.3\nloc=US\ncolo=EWR\nwarp=off",
            "off",
        )
        self.assertTrue(result[0], result[1])
        self.assertIn("loc=US", result[1])

    def test_socks5_egress_rejects_unexpected_warp_state(self):
        result, _ = self._run_mocked_trace("loc=US\ncolo=EWR\nwarp=off", "on")
        self.assertFalse(result[0])
        self.assertIn("expects warp=on", result[1])

    def test_socks5_egress_rejects_non_200_response(self):
        result, _ = self._run_mocked_trace(
            "loc=IR\ncolo=FRA\nwarp=on", "on", status="503"
        )
        self.assertFalse(result[0])
        self.assertIn("HTTP 503", result[1])

    def test_socks5_egress_rejects_malformed_trace(self):
        result, _ = self._run_mocked_trace("loc=US\ncolo=EWR", "off")
        self.assertFalse(result[0])
        self.assertIn("warp=on/off", result[1])

    def test_socks5_egress_reports_missing_curl(self):
        with patch.object(operations.shutil, "which", return_value=None):
            result = operations.socks5_egress_check(1819, "on")
        self.assertFalse(result[0])
        self.assertIn("curl is not installed", result[1])

    def test_candidate_image_must_match_repo_and_digest(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            candidate_path = Path(temp_dir) / "versions.lock.candidate.json"
            image = "ghcr.io/cluvexstudio/aether@sha256:" + "c" * 64
            candidate_path.write_text(json.dumps({
                "components": {
                    "aether": {
                        "repository": "ghcr.io/cluvexstudio/aether",
                        "version": "v9.9.9",
                        "digest": "sha256:" + "c" * 64,
                        "image": image,
                    }
                }
            }), encoding="utf-8")
            with patch.object(operations, "CANDIDATE_FILE", candidate_path):
                self.assertEqual(operations.candidate_image("aether"), (image, "v9.9.9"))


if __name__ == "__main__":
    unittest.main()
