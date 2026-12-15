import importlib.util
import json
import sys
import tempfile
import unittest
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
