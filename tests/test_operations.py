import hashlib
import importlib.util
import os
import tarfile
import json
import sys
import tempfile
import unittest
import io
from contextlib import redirect_stdout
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
            "HostConfig": {"PortBindings": {"1819/tcp": [{"HostIp": "127.0.0.1", "HostPort": "1819"}]}},
            "State": {"Running": True},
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
            "HostConfig": {"PortBindings": {"1819/tcp": [{"HostIp": "0.0.0.0", "HostPort": "1819"}]}},
            "State": {"Running": True},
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

    def test_container_scope_accepts_stopped_container_from_host_config_bindings(self):
        expected = operations.required_mount_roots("aether-h2")[0]
        container = {
            "Config": {
                "Labels": {
                    "com.docker.compose.project": operations.PROJECT_NAME,
                    "com.docker.compose.service": "aether-h2",
                }
            },
            "Mounts": [{"Type": "bind", "Source": str(expected), "Destination": "/data"}],
            "HostConfig": {"PortBindings": {"1819/tcp": [{"HostIp": "127.0.0.1", "HostPort": "1819"}]}},
            "State": {"Running": False, "Status": "exited"},
            "NetworkSettings": {"Ports": {"1819/tcp": None}},
        }
        operations.validate_container_scope("aether-h2", container)

    def test_container_scope_rejects_stopped_container_with_public_host_config_binding(self):
        expected = operations.required_mount_roots("aether-h2")[0]
        container = {
            "Config": {
                "Labels": {
                    "com.docker.compose.project": operations.PROJECT_NAME,
                    "com.docker.compose.service": "aether-h2",
                }
            },
            "Mounts": [{"Type": "bind", "Source": str(expected), "Destination": "/data"}],
            "HostConfig": {"PortBindings": {"1819/tcp": [{"HostIp": "0.0.0.0", "HostPort": "1819"}]}},
            "State": {"Running": False, "Status": "exited"},
            "NetworkSettings": {"Ports": {"1819/tcp": None}},
        }
        with self.assertRaises(operations.OperationsError):
            operations.validate_container_scope("aether-h2", container)

    def test_container_scope_rejects_runtime_binding_drift_while_running(self):
        expected = operations.required_mount_roots("aether-h2")[0]
        container = {
            "Config": {
                "Labels": {
                    "com.docker.compose.project": operations.PROJECT_NAME,
                    "com.docker.compose.service": "aether-h2",
                }
            },
            "Mounts": [{"Type": "bind", "Source": str(expected), "Destination": "/data"}],
            "HostConfig": {"PortBindings": {"1819/tcp": [{"HostIp": "127.0.0.1", "HostPort": "1819"}]}},
            "State": {"Running": True},
            "NetworkSettings": {"Ports": {"1819/tcp": [{"HostIp": "0.0.0.0", "HostPort": "1819"}]}},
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
                runtime / "3xui-crontabs" / "root": "cron-state",
                runtime / "acme" / "account.conf": "acme-state",
                runtime / "certs" / "panel.crt": "certificate-state",
            }
            for path, value in content.items():
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(value, encoding="utf-8")
            with patch.object(operations, "ROOT", root), \
                 patch.object(operations, "RUNTIME_DIR", runtime), \
                 patch.object(operations, "BACKUP_DIR", root / "backups"), \
                 patch.object(operations.stack, "_read_existing_panel_crontab", return_value=None):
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

    def test_restore_rejects_archive_missing_required_root_without_deleting_data(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            runtime = root / "runtime"
            data = runtime / "aether" / "h2"
            data.mkdir(parents=True)
            existing_file = data / "identity.dat"
            existing_file.write_text("preserve-this-data", encoding="utf-8")

            archive_path = root / "incomplete.tar.gz"
            with operations.tarfile.open(archive_path, "w:gz"):
                pass

            metadata = {
                "service": "aether-h2",
                "archive_sha256": hashlib.sha256(archive_path.read_bytes()).hexdigest(),
            }

            with patch.object(operations, "ROOT", root), \
                 patch.object(operations, "RUNTIME_DIR", runtime), \
                 patch.object(
                     operations,
                     "load_backup",
                     return_value=(metadata, root / "metadata.json", archive_path),
                 ):
                with self.assertRaisesRegex(
                    operations.OperationsError,
                    "Required directory missing",
                ):
                    operations.restore_snapshot("test-backup")

            self.assertEqual(
                existing_file.read_text(encoding="utf-8"),
                "preserve-this-data",
            )

    def test_restore_rejects_unsafe_archive_path_without_deleting_data(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            runtime = root / "runtime"
            data = runtime / "aether" / "h2"
            data.mkdir(parents=True)
            existing_file = data / "identity.dat"
            existing_file.write_text("preserve-this-data", encoding="utf-8")

            archive_path = root / "unsafe.tar.gz"
            with operations.tarfile.open(archive_path, "w:gz") as archive:
                member = operations.tarfile.TarInfo("../outside")
                member.type = operations.tarfile.DIRTYPE
                archive.addfile(member)

            metadata = {
                "service": "aether-h2",
                "archive_sha256": hashlib.sha256(archive_path.read_bytes()).hexdigest(),
            }

            with patch.object(operations, "ROOT", root), \
                 patch.object(operations, "RUNTIME_DIR", runtime), \
                 patch.object(
                     operations,
                     "load_backup",
                     return_value=(metadata, root / "metadata.json", archive_path),
                 ):
                with self.assertRaisesRegex(
                    operations.OperationsError,
                    "Unsafe path",
                ):
                    operations.restore_snapshot("test-backup")

            self.assertEqual(
                existing_file.read_text(encoding="utf-8"),
                "preserve-this-data",
            )

    def test_restore_rejects_file_directory_conflict_without_deleting_data(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            runtime = root / "runtime"
            data = runtime / "aether" / "h2"
            data.mkdir(parents=True)

            existing_file = data / "identity.dat"
            existing_file.write_text("preserve-this-data", encoding="utf-8")

            archive_path = root / "conflict.tar.gz"
            with operations.tarfile.open(archive_path, "w:gz") as archive:
                required_root = operations.tarfile.TarInfo(
                    "runtime/aether/h2/"
                )
                required_root.type = operations.tarfile.DIRTYPE
                archive.addfile(required_root)

                parent_file = operations.tarfile.TarInfo(
                    "runtime/aether/h2/cache"
                )
                parent_file.size = 4
                archive.addfile(parent_file, io.BytesIO(b"data"))

                child_file = operations.tarfile.TarInfo(
                    "runtime/aether/h2/cache/item"
                )
                child_file.size = 4
                archive.addfile(child_file, io.BytesIO(b"data"))

            metadata = {
                "service": "aether-h2",
                "archive_sha256": hashlib.sha256(archive_path.read_bytes()).hexdigest(),
            }

            with patch.object(operations, "ROOT", root), \
                 patch.object(operations, "RUNTIME_DIR", runtime), \
                 patch.object(
                     operations,
                     "load_backup",
                     return_value=(metadata, root / "metadata.json", archive_path),
                 ):
                with self.assertRaisesRegex(
                    operations.OperationsError,
                    "File/directory conflict",
                ):
                    operations.restore_snapshot("test-backup")

            self.assertEqual(
                existing_file.read_text(encoding="utf-8"),
                "preserve-this-data",
            )

    def test_restore_rejects_truncated_file_without_deleting_data(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            runtime = root / "runtime"
            data = runtime / "aether" / "h2"
            data.mkdir(parents=True)

            existing_file = data / "identity.dat"
            existing_file.write_text("preserve-this-data", encoding="utf-8")

            archive_path = root / "valid.tar.gz"

            with operations.tarfile.open(archive_path, "w:gz") as archive:
                required_root = operations.tarfile.TarInfo(
                    "runtime/aether/h2/"
                )
                required_root.type = operations.tarfile.DIRTYPE
                archive.addfile(required_root)

                member = operations.tarfile.TarInfo(
                    "runtime/aether/h2/identity.dat"
                )
                member.size = 10
                archive.addfile(member, io.BytesIO(b"0123456789"))

            metadata = {
                "service": "aether-h2",
                "archive_sha256": hashlib.sha256(archive_path.read_bytes()).hexdigest(),
            }

            with patch.object(operations, "ROOT", root), \
                 patch.object(operations, "RUNTIME_DIR", runtime), \
                 patch.object(
                     operations,
                     "load_backup",
                     return_value=(metadata, root / "metadata.json", archive_path),
                 ), \
                 patch.object(
                     operations.tarfile.TarFile,
                     "extractfile",
                     return_value=io.BytesIO(b"short"),
                 ):
                with self.assertRaisesRegex(
                    operations.OperationsError,
                    "Incomplete file",
                ):
                    operations.restore_snapshot("test-backup")

            self.assertEqual(
                existing_file.read_text(encoding="utf-8"),
                "preserve-this-data",
            )

    def test_cmd_restore_recovers_safety_snapshot_after_restore_failure(self):
        image = "ghcr.io/cluvexstudio/aether@sha256:" + "a" * 64
        backup_id = "20261215T010101Z-aether-h2-1234abcd"
        metadata = {
            "backup_id": backup_id,
            "service": "aether-h2",
            "reason": "manual-backup",
            "image": image,
        }
        running = {
            "Config": {"Image": image},
            "State": {"Running": True},
        }
        stopped = {"State": {"Running": False}}
        env_file = Path("/tmp/.env")

        with patch.object(
            operations, "load_backup",
            return_value=(metadata, Path("metadata.json"), Path("backup.tar.gz")),
        ), patch.object(
            operations, "inspect_container",
            side_effect=[running, running],
        ), patch.object(
            operations, "inspect_container_optional",
            return_value=stopped,
        ), patch.object(
            operations, "env_file_for",
            return_value=env_file,
        ), patch.object(
            operations, "confirm",
        ), patch.object(
            operations, "run_compose",
        ) as run_compose, patch.object(
            operations, "create_snapshot",
            return_value={"backup_id": "safety-backup"},
        ) as snapshot, patch.object(
            operations, "restore_snapshot",
            side_effect=[RuntimeError("simulated restore failure"), None],
        ) as restore, patch.object(
            operations, "_start_with_image",
        ) as start, patch.object(
            operations, "_verify_started_aether",
        ) as verify, patch.object(
            operations, "validate_container_scope",
        ):
            with self.assertRaisesRegex(
                operations.OperationsError,
                "The original safety snapshot was restored",
            ):
                operations.cmd_restore_backup(
                    SimpleNamespace(backup_id=backup_id, yes=True)
                )

        snapshot.assert_called_once_with(
            "aether-h2", image, "pre-restore"
        )
        self.assertEqual(
            [call.args[0] for call in restore.call_args_list],
            [backup_id, "safety-backup"],
        )
        self.assertEqual(start.call_count, 1)
        start.assert_called_once_with("aether-h2", image, env_file)
        verify.assert_called_once_with("aether-h2")
        self.assertEqual(run_compose.call_count, 2)

    def test_cmd_restore_recovers_runtime_after_partial_restore_mutation(self):
        image = "ghcr.io/cluvexstudio/aether@sha256:" + "a" * 64
        backup_id = "20261215T010101Z-aether-h2-1234abcd"
        safety_id = "20261215T020202Z-aether-h2-5678abcd"
        metadata = {
            "backup_id": backup_id,
            "service": "aether-h2",
            "reason": "manual-backup",
            "image": image,
        }
        running = {
            "Config": {"Image": image},
            "State": {"Running": True},
        }
        stopped = {"State": {"Running": False}}
        env_file = Path("/tmp/.env")

        with tempfile.TemporaryDirectory() as temp_dir:
            runtime_state = Path(temp_dir) / "runtime-state.txt"
            runtime_state.write_text("original-state", encoding="utf-8")

            def simulate_restore(restore_id):
                if restore_id == backup_id:
                    runtime_state.write_text(
                        "partially-restored-state", encoding="utf-8"
                    )
                    raise RuntimeError("simulated extraction failure after mutation")
                if restore_id == safety_id:
                    runtime_state.write_text("original-state", encoding="utf-8")
                    return {"backup_id": safety_id}
                raise AssertionError(f"Unexpected backup restore: {restore_id}")

            with patch.object(
                operations, "load_backup",
                return_value=(metadata, Path("metadata.json"), Path("backup.tar.gz")),
            ), patch.object(
                operations, "inspect_container",
                side_effect=[running, running],
            ), patch.object(
                operations, "inspect_container_optional",
                return_value=stopped,
            ), patch.object(
                operations, "env_file_for",
                return_value=env_file,
            ), patch.object(
                operations, "confirm",
            ), patch.object(
                operations, "run_compose",
            ) as run_compose, patch.object(
                operations, "create_snapshot",
                return_value={"backup_id": safety_id},
            ) as snapshot, patch.object(
                operations, "restore_snapshot",
                side_effect=simulate_restore,
            ) as restore, patch.object(
                operations, "_start_with_image",
            ) as start, patch.object(
                operations, "_verify_started_service",
            ) as verify, patch.object(
                operations, "validate_container_scope",
            ):
                with self.assertRaisesRegex(
                    operations.OperationsError,
                    "The original safety snapshot was restored",
                ):
                    operations.cmd_restore_backup(
                        SimpleNamespace(backup_id=backup_id, yes=True)
                    )

            self.assertEqual(
                runtime_state.read_text(encoding="utf-8"),
                "original-state",
            )
            snapshot.assert_called_once_with("aether-h2", image, "pre-restore")
            self.assertEqual(
                [call.args[0] for call in restore.call_args_list],
                [backup_id, safety_id],
            )
            start.assert_called_once_with("aether-h2", image, env_file)
            verify.assert_called_once_with("aether-h2")
            self.assertEqual(run_compose.call_count, 2)

    def test_cmd_restore_recovers_safety_snapshot_when_service_start_fails(self):
        image = "ghcr.io/cluvexstudio/aether@sha256:" + "a" * 64
        backup_id = "20261215T010101Z-aether-h2-1234abcd"
        safety_id = "20261215T020202Z-aether-h2-5678abcd"
        metadata = {
            "backup_id": backup_id,
            "service": "aether-h2",
            "reason": "manual-backup",
            "image": image,
        }
        running = {
            "Config": {"Image": image},
            "State": {"Running": True},
        }
        stopped = {"State": {"Running": False}}
        env_file = Path("/tmp/.env")

        with patch.object(
            operations, "load_backup",
            return_value=(metadata, Path("metadata.json"), Path("backup.tar.gz")),
        ), patch.object(
            operations, "inspect_container",
            side_effect=[running, running],
        ), patch.object(
            operations, "inspect_container_optional",
            return_value=stopped,
        ), patch.object(
            operations, "env_file_for",
            return_value=env_file,
        ), patch.object(
            operations, "confirm",
        ), patch.object(
            operations, "run_compose",
        ) as run_compose, patch.object(
            operations, "create_snapshot",
            return_value={"backup_id": safety_id},
        ) as snapshot, patch.object(
            operations, "restore_snapshot",
        ) as restore, patch.object(
            operations, "_start_with_image",
            side_effect=[RuntimeError("requested service start failed"), None],
        ) as start, patch.object(
            operations, "_verify_started_service",
        ) as verify, patch.object(
            operations, "validate_container_scope",
        ):
            with self.assertRaisesRegex(
                operations.OperationsError,
                "The original safety snapshot was restored",
            ):
                operations.cmd_restore_backup(
                    SimpleNamespace(backup_id=backup_id, yes=True)
                )

        snapshot.assert_called_once_with("aether-h2", image, "pre-restore")
        self.assertEqual(
            [call.args[0] for call in restore.call_args_list],
            [backup_id, safety_id],
        )
        self.assertEqual(start.call_count, 2)
        start.assert_any_call("aether-h2", image, env_file)
        self.assertEqual(run_compose.call_count, 2)
        run_compose.assert_any_call(
            "aether-h2", ["stop", "aether-h2"], env_file, check=False
        )
        verify.assert_called_once_with("aether-h2")

    def test_cmd_restore_restarts_service_when_safety_snapshot_fails(self):
        image = "ghcr.io/cluvexstudio/aether@sha256:" + "a" * 64
        backup_id = "20261215T010101Z-aether-h2-1234abcd"
        metadata = {
            "backup_id": backup_id,
            "service": "aether-h2",
            "reason": "manual-backup",
            "image": image,
        }
        running = {
            "Config": {"Image": image},
            "State": {"Running": True},
        }
        env_file = Path("/tmp/.env")

        with patch.object(
            operations, "load_backup",
            return_value=(metadata, Path("metadata.json"), Path("backup.tar.gz")),
        ), patch.object(
            operations, "inspect_container",
            return_value=running,
        ), patch.object(
            operations, "env_file_for",
            return_value=env_file,
        ), patch.object(
            operations, "confirm",
        ), patch.object(
            operations, "run_compose",
        ) as run_compose, patch.object(
            operations, "create_snapshot",
            side_effect=RuntimeError("simulated snapshot failure"),
        ) as snapshot, patch.object(
            operations, "_start_with_image",
        )as start, patch.object(
            operations, "_verify_started_aether",
        ) as verify, patch.object(
            operations, "restore_snapshot",
        ) as restore:

            with self.assertRaisesRegex(
                RuntimeError,
                "simulated snapshot failure",
            ):
                operations.cmd_restore_backup(
                    SimpleNamespace(backup_id=backup_id, yes=True)
                )

        snapshot.assert_called_once_with(
            "aether-h2", image, "pre-restore"
        )
        run_compose.assert_called_once_with(
            "aether-h2", ["stop", "aether-h2"], env_file
        )
        start.assert_called_once_with(
            "aether-h2", image, env_file
        )
        verify.assert_called_once_with("aether-h2")
        restore.assert_not_called()

    def test_cmd_restore_keeps_previously_stopped_service_stopped(self):
        image = "ghcr.io/cluvexstudio/aether@sha256:" + "a" * 64
        backup_id = "20261215T010101Z-aether-h2-1234abcd"
        metadata = {
            "backup_id": backup_id,
            "service": "aether-h2",
            "reason": "manual-backup",
            "image": image,
        }
        stopped = {
            "Config": {"Image": image},
            "State": {"Running": False},
        }

        with patch.object(
            operations, "load_backup",
            return_value=(metadata, Path("metadata.json"), Path("backup.tar.gz")),
        ), patch.object(
            operations, "inspect_container",
            return_value=stopped,
        ), patch.object(
            operations, "env_file_for",
            return_value=Path("/tmp/.env"),
        ), patch.object(
            operations, "confirm",
        ), patch.object(
            operations, "run_compose",
        ) as run_compose, patch.object(
            operations, "create_snapshot",
            return_value={"backup_id": "safety-backup"},
        ) as snapshot, patch.object(
            operations, "restore_snapshot",
        ) as restore, patch.object(
            operations, "_start_with_image",
        ) as start, patch.object(
            operations, "_verify_started_aether",
        ) as verify:

            result = operations.cmd_restore_backup(
                SimpleNamespace(backup_id=backup_id, yes=True)
            )

        self.assertEqual(result, 0)
        snapshot.assert_called_once_with(
            "aether-h2", image, "pre-restore"
        )
        restore.assert_called_once_with(backup_id)
        run_compose.assert_not_called()
        start.assert_not_called()
        verify.assert_not_called()

    def test_cmd_restore_reports_both_backups_when_safety_recovery_fails(self):
        image = "ghcr.io/cluvexstudio/aether@sha256:" + "a" * 64
        backup_id = "20261215T010101Z-aether-h2-1234abcd"
        safety_id = "20261215T020202Z-aether-h2-5678abcd"
        metadata = {
            "backup_id": backup_id,
            "service": "aether-h2",
            "reason": "manual-backup",
            "image": image,
        }
        running = {
            "Config": {"Image": image},
            "State": {"Running": True},
        }
        stopped = {"State": {"Running": False}}
        stderr = io.StringIO()

        with patch.object(
            operations, "load_backup",
            return_value=(metadata, Path("metadata.json"), Path("backup.tar.gz")),
        ), patch.object(
            operations, "inspect_container",
            side_effect=[running],
        ), patch.object(
            operations, "inspect_container_optional",
            return_value=stopped,
        ), patch.object(
            operations, "env_file_for",
            return_value=Path("/tmp/.env"),
        ), patch.object(
            operations, "confirm",
        ), patch.object(
            operations, "run_compose",
        ), patch.object(
            operations, "create_snapshot",
            return_value={"backup_id": safety_id},
        ), patch.object(
            operations, "restore_snapshot",
            side_effect=[
                RuntimeError("requested restore failed"),
                RuntimeError("safety recovery failed"),
            ],
        ), patch.object(
            operations, "_start_with_image",
        ), patch.object(
            operations, "validate_container_scope",
        ), patch.object(
            sys, "stderr", stderr,
        ):
            with self.assertRaisesRegex(
                operations.OperationsError,
                "Safety recovery also failed",
            ) as error:
                operations.cmd_restore_backup(
                    SimpleNamespace(backup_id=backup_id, yes=True)
                )

        output = stderr.getvalue()
        self.assertIn("requested restore failed", str(error.exception))
        self.assertIn("safety recovery failed", str(error.exception))
        self.assertIn(safety_id, str(error.exception))
        self.assertIn("SAFETY RESTORE ALSO FAILED", output)
        self.assertIn("safety recovery failed", output)
        self.assertIn(backup_id, output)
        self.assertIn(safety_id, output)

    def test_cmd_restore_recovers_when_initial_stop_fails(self):
        image = "ghcr.io/cluvexstudio/aether@sha256:" + "a" * 64
        backup_id = "20261215T010101Z-aether-h2-1234abcd"
        metadata = {
            "backup_id": backup_id,
            "service": "aether-h2",
            "reason": "manual-backup",
            "image": image,
        }
        running = {
            "Config": {"Image": image},
            "State": {"Running": True},
        }
        env_file = Path("/tmp/.env")

        with patch.object(
            operations, "load_backup",
            return_value=(metadata, Path("metadata.json"), Path("backup.tar.gz")),
        ), patch.object(
            operations, "inspect_container",
            return_value=running,
        ), patch.object(
            operations, "env_file_for",
            return_value=env_file,
        ), patch.object(
            operations, "confirm",
        ), patch.object(
            operations, "run_compose",
            side_effect=RuntimeError("simulated stop failure"),
        ) as run_compose, patch.object(
            operations, "_restart_if_stopped",
        ) as restart, patch.object(
            operations, "create_snapshot",
        ) as snapshot, patch.object(
            operations, "restore_snapshot",
        ) as restore:

            with self.assertRaisesRegex(
                RuntimeError,
                "simulated stop failure",
            ):
                operations.cmd_restore_backup(
                    SimpleNamespace(backup_id=backup_id, yes=True)
                )

        run_compose.assert_called_once_with(
            "aether-h2", ["stop", "aether-h2"], env_file
        )
        restart.assert_called_once_with(
            "aether-h2", image, env_file
        )
        snapshot.assert_not_called()
        restore.assert_not_called()

    def test_cmd_restore_reports_restart_failure_after_initial_stop_failure(self):
        image = "ghcr.io/cluvexstudio/aether@sha256:" + "a" * 64
        backup_id = "20261215T010101Z-aether-h2-1234abcd"
        metadata = {
            "backup_id": backup_id,
            "service": "aether-h2",
            "reason": "manual-backup",
            "image": image,
        }
        running = {
            "Config": {"Image": image},
            "State": {"Running": True},
        }
        env_file = Path("/tmp/.env")

        with patch.object(
            operations, "load_backup",
            return_value=(metadata, Path("metadata.json"), Path("backup.tar.gz")),
        ), patch.object(
            operations, "inspect_container",
            return_value=running,
        ), patch.object(
            operations, "env_file_for",
            return_value=env_file,
        ), patch.object(
            operations, "confirm",
        ), patch.object(
            operations, "run_compose",
            side_effect=RuntimeError("simulated stop failure"),
        ), patch.object(
            operations, "_restart_if_stopped",
            side_effect=RuntimeError("simulated restart failure"),
        ) as restart, patch.object(
            operations, "create_snapshot",
        ) as snapshot, patch.object(
            operations, "restore_snapshot",
        ) as restore:

            with self.assertRaisesRegex(
                operations.OperationsError,
                "Recovery restart also failed",
            ) as error:
                operations.cmd_restore_backup(
                    SimpleNamespace(backup_id=backup_id, yes=True)
                )

        restart.assert_called_once_with(
            "aether-h2", image, env_file
        )
        self.assertIn("simulated stop failure", str(error.exception))
        self.assertIn("simulated restart failure", str(error.exception))
        snapshot.assert_not_called()
        restore.assert_not_called()

    def test_cmd_restore_reports_restart_failure_when_safety_snapshot_fails(self):
        image = "ghcr.io/cluvexstudio/aether@sha256:" + "a" * 64
        backup_id = "20261215T010101Z-aether-h2-1234abcd"
        metadata = {
            "backup_id": backup_id,
            "service": "aether-h2",
            "reason": "manual-backup",
            "image": image,
        }
        running = {
            "Config": {"Image": image},
            "State": {"Running": True},
        }
        env_file = Path("/tmp/.env")

        with patch.object(
            operations, "load_backup",
            return_value=(metadata, Path("metadata.json"), Path("backup.tar.gz")),
        ), patch.object(
            operations, "inspect_container",
            return_value=running,
        ), patch.object(
            operations, "env_file_for",
            return_value=env_file,
        ), patch.object(
            operations, "confirm",
        ), patch.object(
            operations, "run_compose",
        ), patch.object(
            operations, "create_snapshot",
            side_effect=RuntimeError("snapshot disk failure"),
        ), patch.object(
            operations, "_start_with_image",
            side_effect=RuntimeError("restart failure"),
        ) as start, patch.object(
            operations, "restore_snapshot",
        ) as restore:

            with self.assertRaisesRegex(
                operations.OperationsError,
                "Restart recovery also failed",
            ) as error:
                operations.cmd_restore_backup(
                    SimpleNamespace(backup_id=backup_id, yes=True)
                )

        self.assertIn("snapshot disk failure", str(error.exception))
        self.assertIn("restart failure", str(error.exception))
        start.assert_called_once_with(
            "aether-h2", image, env_file
        )
        restore.assert_not_called()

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

    def test_backup_verify_reads_each_archive_payload_completely(self):
        backup_id = "20261226T120000Z-aether-h2-1234abcd"
        metadata = {"archive": backup_id + ".tar.gz", "service": "aether-h2"}

        class FakeArchive:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def getmembers(self):
                return [
                    SimpleNamespace(
                        name="runtime/aether/h2",
                        size=0,
                        isdir=lambda: True,
                        isfile=lambda: False,
                        issym=lambda: False,
                        islnk=lambda: False,
                        isdev=lambda: False,
                    ),
                    SimpleNamespace(
                        name="runtime/aether/h2/state",
                        size=4,
                        isdir=lambda: False,
                        isfile=lambda: True,
                        issym=lambda: False,
                        islnk=lambda: False,
                        isdev=lambda: False,
                    ),
                ]

            def extractfile(self, member):
                return io.BytesIO(b"bad")

        output = io.StringIO()
        with tempfile.TemporaryDirectory() as temp_dir:
            backup_dir = Path(temp_dir)
            archive_path = backup_dir / metadata["archive"]
            archive_path.write_bytes(b"synthetic archive placeholder")
            with (
                patch.object(
                    operations,
                    "_backup_inventory",
                    return_value=[(backup_id, metadata, None)],
                ),
                patch.object(operations, "BACKUP_DIR", backup_dir),
                patch.object(operations.tarfile, "open", return_value=FakeArchive()),
                redirect_stdout(output),
            ):
                result = operations.cmd_backup_verify(SimpleNamespace(backup_id=backup_id))

        self.assertEqual(result, 1)
        self.assertIn("INVALID archive", output.getvalue())
        self.assertIn("Incomplete file in backup archive", output.getvalue())

    def test_backup_verify_rejects_unsafe_archive_path(self):
        backup_id = "20261226T130000Z-aether-h2-1234abcd"
        with tempfile.TemporaryDirectory() as temp_dir:
            archive_path = Path(temp_dir) / f"{backup_id}.tar.gz"
            with operations.tarfile.open(archive_path, "w:gz") as archive:
                unsafe = operations.tarfile.TarInfo("../outside")
                unsafe.type = operations.tarfile.DIRTYPE
                archive.addfile(unsafe)

            metadata = {
                "archive": archive_path.name,
                "service": "aether-h2",
            }
            output = io.StringIO()
            with patch.object(
                operations,
                "_backup_inventory",
                return_value=[(backup_id, metadata, None)],
            ), patch.object(
                operations,
                "BACKUP_DIR",
                Path(temp_dir),
            ), redirect_stdout(output):
                result = operations.cmd_backup_verify(
                    SimpleNamespace(backup_id=backup_id)
                )

        self.assertEqual(result, 1)
        self.assertIn("INVALID archive", output.getvalue())
        self.assertIn("Unsafe path", output.getvalue())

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

    def test_socks5_egress_retries_connection_reset(self):
        with patch.object(
            operations,
            "_socks5_egress_check_once",
            side_effect=[
                (
                    False,
                    "curl failed with exit code 97: "
                    "curl: (97) Recv failure: Connection reset by peer",
                ),
                (True, "HTTPS egress verified; warp=on"),
            ],
        ) as check, patch.object(operations.time, "sleep"):
            healthy, detail = operations.socks5_egress_check(1819, "on")

        self.assertTrue(healthy, detail)
        self.assertIn("passed on attempt 2/2", detail)
        self.assertEqual(check.call_count, 2)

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
                    "release_url": "https://github.com/CluvexStudio/Aether/releases/tag/v9.9.9",
                    }
                }
            }), encoding="utf-8")
            with patch.object(operations, "CANDIDATE_FILE", candidate_path):
                self.assertEqual(operations.candidate_image("aether"), (image, "v9.9.9"))

    def test_update_preflight_accepts_locked_and_staged_images_for_sequential_instances(self):
        locked = "ghcr.io/cluvexstudio/aether@sha256:" + "1" * 64
        staged = "ghcr.io/cluvexstudio/aether@sha256:" + "2" * 64
        with patch.object(operations.stack, "load_lock", return_value={
            "components": {"aether": {"image": locked}}
        }), patch.object(operations, "validate_image_for_service"):
            self.assertEqual(
                operations._verify_aether_image_matches_lock(
                    {"Config": {"Image": locked}}, candidate_image_ref=staged
                ),
                locked,
            )
            self.assertEqual(
                operations._verify_aether_image_matches_lock(
                    {"Config": {"Image": staged}}, candidate_image_ref=staged
                ),
                staged,
            )
            with self.assertRaises(operations.OperationsError):
                operations._verify_aether_image_matches_lock(
                    {"Config": {"Image": "ghcr.io/cluvexstudio/aether@sha256:" + "3" * 64}},
                    candidate_image_ref=staged,
                )

    def test_lock_rollback_updates_only_aether_and_preserves_panel_lock(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            lock_path = Path(temp_dir) / "versions.lock.json"
            lock_path.write_text("{}\n", encoding="utf-8")
            old_image = "ghcr.io/cluvexstudio/aether@sha256:" + "1" * 64
            new_image = "ghcr.io/cluvexstudio/aether@sha256:" + "2" * 64
            panel_image = "ghcr.io/mhsanaei/3x-ui@sha256:" + "f" * 64
            previous_lock = {
                "repository": "ghcr.io/cluvexstudio/aether",
                "version": "v1.0.0",
                "digest": "sha256:" + "1" * 64,
                "image": old_image,
                "release_url": "https://github.com/CluvexStudio/Aether/releases/tag/v1.0.0",
            }
            current_lock = {
                "repository": "ghcr.io/cluvexstudio/aether",
                "version": "v2.0.0",
                "digest": "sha256:" + "2" * 64,
                "image": new_image,
                "release_url": "https://github.com/CluvexStudio/Aether/releases/tag/v2.0.0",
            }
            lock = {"schema": 1, "components": {
                "aether": current_lock,
                "x-ui": {"repository": "ghcr.io/mhsanaei/3x-ui", "version": "v3.12.0",
                         "digest": "sha256:" + "f" * 64, "image": panel_image},
            }}
            with patch.object(operations.stack, "load_lock", return_value=lock), \
                 patch.object(operations.stack, "LOCK_FILE", lock_path):
                operations.write_aether_lock_item(previous_lock)
            written = json.loads(lock_path.read_text(encoding="utf-8"))
            self.assertEqual(written["components"]["aether"], previous_lock)
            self.assertEqual(written["components"]["x-ui"]["image"], panel_image)

    def test_auto_rollback_takes_safety_snapshot_of_failed_update_state(self):
        failed_image = "ghcr.io/cluvexstudio/aether@sha256:" + "2" * 64
        previous_image = "ghcr.io/cluvexstudio/aether@sha256:" + "1" * 64
        current = {"Config": {"Image": failed_image}, "State": {"Running": False}}
        with patch.object(operations, "run_compose"), \
              patch.object(operations, "ensure_image_available"), \
             patch.object(operations, "_ensure_stopped", return_value=current), \
             patch.object(operations, "create_snapshot", return_value={"backup_id": "safety-id"}) as snapshot, \
             patch.object(operations, "restore_snapshot") as restore, \
             patch.object(operations, "_start_with_image") as start, \
             patch.object(operations, "_verify_started_aether"):
            result = operations._auto_rollback("aether-h2", "pre-update-id", previous_image, Path("/tmp/.env"))
        self.assertEqual(result, "safety-id")
        snapshot.assert_called_once_with("aether-h2", failed_image, "pre-auto-rollback")
        restore.assert_called_once_with("pre-update-id")
        start.assert_called_once_with("aether-h2", previous_image, Path("/tmp/.env"))

    def test_auto_rollback_restarts_service_when_safety_snapshot_fails(self):
        failed_image = "ghcr.io/cluvexstudio/aether@sha256:" + "2" * 64
        previous_image = "ghcr.io/cluvexstudio/aether@sha256:" + "1" * 64
        env_file = Path("/tmp/.env")
        current = {"Config": {"Image": failed_image}, "State": {"Running": False}}

        with patch.object(operations, "ensure_image_available"), \
             patch.object(operations, "_ensure_stopped", return_value=current), \
             patch.object(
                 operations,
                 "create_snapshot",
                 side_effect=operations.OperationsError("disk full"),
             ), \
             patch.object(operations, "_start_with_image") as start, \
             patch.object(operations, "_verify_started_aether") as verify:

            with self.assertRaisesRegex(
                operations.OperationsError,
                "no runtime data was restored",
            ):
                operations._auto_rollback(
                    "aether-h2",
                    "pre-update-id",
                    previous_image,
                    env_file,
                )

        start.assert_called_once_with("aether-h2", failed_image, env_file)
        verify.assert_called_once_with("aether-h2")

    def test_auto_rollback_reports_failure_when_service_restart_fails(self):
        failed_image = "ghcr.io/cluvexstudio/aether@sha256:" + "2" * 64
        previous_image = "ghcr.io/cluvexstudio/aether@sha256:" + "1" * 64
        env_file = Path("/tmp/.env")
        current = {"Config": {"Image": failed_image}, "State": {"Running": False}}

        with patch.object(operations, "ensure_image_available"), \
             patch.object(operations, "_ensure_stopped", return_value=current), \
             patch.object(
                 operations,
                 "create_snapshot",
                 side_effect=operations.OperationsError("disk full"),
             ), \
             patch.object(
                 operations,
                 "_start_with_image",
                 side_effect=RuntimeError("start failed"),
             ) as start, \
             patch.object(operations, "_verify_started_aether") as verify:

            with self.assertRaisesRegex(
                operations.OperationsError,
                "failed to restart",
            ):
                operations._auto_rollback(
                    "aether-h2",
                    "pre-update-id",
                    previous_image,
                    env_file,
                )

        start.assert_called_once_with("aether-h2", failed_image, env_file)
        verify.assert_not_called()

    def test_per_instance_rollback_creates_safety_snapshot_before_restore(self):
        previous_image = "ghcr.io/cluvexstudio/aether@sha256:" + "1" * 64
        updated_image = "ghcr.io/cluvexstudio/aether@sha256:" + "2" * 64
        metadata = {
            "backup_id": "20261215T010101Z-aether-h2-1234abcd",
            "service": "aether-h2",
            "reason": "pre-update",
            "image": previous_image,
            "updated_image": updated_image,
            "update_result": "updated",
            "previous_lock": {
                "repository": "ghcr.io/cluvexstudio/aether",
                "version": "v1.0.0",
                "digest": "sha256:" + "1" * 64,
                "image": previous_image,
                "release_url": "https://github.com/CluvexStudio/Aether/releases/tag/v1.0.0",
            },
        }
        container = {"Config": {"Image": updated_image}, "State": {"Running": True}}
        env_file = Path("/tmp/.env")
        with patch.object(operations, "load_backup", return_value=(metadata, Path("metadata.json"), Path("archive.tar.gz"))), \
             patch.object(operations, "validate_image_for_service"), \
             patch.object(operations, "inspect_container", return_value=container), \
             patch.object(operations.stack, "load_lock", return_value={"components": {"aether": {"image": previous_image}}}), \
             patch.object(operations, "env_file_for", return_value=env_file), \
             patch.object(operations, "confirm"), \
             patch.object(operations, "run_compose"), \
              patch.object(operations, "ensure_image_available"), \
             patch.object(operations, "_ensure_stopped"), \
             patch.object(operations, "create_snapshot", return_value={"backup_id": "safety-id"}) as snapshot, \
             patch.object(operations, "restore_snapshot") as restore, \
             patch.object(operations, "_start_with_image") as start, \
             patch.object(operations, "_verify_started_service"), \
             patch.object(operations, "write_metadata") as write:
            result = operations.cmd_rollback(SimpleNamespace(backup_id=metadata["backup_id"], yes=True))
        self.assertEqual(result, 0)
        snapshot.assert_called_once_with("aether-h2", updated_image, "pre-rollback")
        restore.assert_called_once_with(metadata["backup_id"])
        start.assert_called_once_with("aether-h2", previous_image, env_file)
        self.assertEqual(metadata["rollback_safety_backup_id"], "safety-id")
        write.assert_called_once()

    def test_release_rollback_restores_all_instances_and_reverts_lock_last(self):
        previous_image = "ghcr.io/cluvexstudio/aether@sha256:" + "1" * 64
        candidate = "ghcr.io/cluvexstudio/aether@sha256:" + "2" * 64
        previous_lock = {
            "repository": "ghcr.io/cluvexstudio/aether",
            "version": "v1.0.0",
            "digest": "sha256:" + "1" * 64,
            "image": previous_image,
            "release_url": "https://github.com/CluvexStudio/Aether/releases/tag/v1.0.0",
        }
        records = {}
        for service in ("aether-h2", "aether-psiphon"):
            backup_id = f"20261215T010101Z-{service}-1234abcd"
            records[backup_id] = {
                "backup_id": backup_id,
                "service": service,
                "reason": "pre-update",
                "image": previous_image,
                "updated_image": candidate,
                "update_result": "updated-egress-unverified",
                "previous_lock": previous_lock,
            }
        containers = {
            service: {"Config": {"Image": candidate}, "State": {"Running": True}}
            for service in (
                records[list(records)[0]]["service"],
                records[list(records)[1]]["service"],
            )
        }
        env_file = Path("/tmp/.env")
        with patch.object(operations, "stack") as stack_mock, \
             patch.object(operations, "service_names", return_value=["aether-h2", "aether-psiphon", "x-ui"]), \
             patch.object(operations, "load_backup", side_effect=lambda backup_id: (records[backup_id], Path(backup_id + ".json"), Path(backup_id + ".tar.gz"))), \
             patch.object(operations, "validate_image_for_service"), \
             patch.object(operations, "inspect_container", side_effect=lambda service: containers[service]), \
             patch.object(operations, "_instance_host_port", side_effect=[1819, 1821]), \
             patch.object(operations, "tcp_listener_open", return_value=True), \
             patch.object(operations, "_require_aether_egress"), \
             patch.object(operations, "env_file_for", return_value=env_file), \
             patch.object(operations, "confirm"), \
             patch.object(operations, "run_compose"), \
              patch.object(operations, "ensure_image_available"), \
             patch.object(operations, "_ensure_stopped"), \
             patch.object(operations, "create_snapshot", side_effect=[{"backup_id": "safe-h2"}, {"backup_id": "safe-psiphon"}]), \
             patch.object(operations, "_start_with_image") as start, \
             patch.object(operations, "_verify_started_aether"), \
             patch.object(operations, "restore_snapshot") as restore, \
             patch.object(operations, "write_aether_lock_item") as write_lock, \
             patch.object(operations, "write_metadata") as write_metadata:
            stack_mock.render.return_value = None
            stack_mock.load_lock.return_value = {"components": {"aether": {
                "repository": "ghcr.io/cluvexstudio/aether", "image": candidate
            }}}
            stack_mock.StackError = RuntimeError
            result = operations.cmd_rollback_release(SimpleNamespace(backup_ids=list(records), yes=True))
        self.assertEqual(result, 0)
        write_lock.assert_called_once_with(previous_lock)
        self.assertEqual(start.call_count, 4)  # two safety restarts, then two previous-image starts
        self.assertEqual(restore.call_count, 2)
        self.assertEqual(write_metadata.call_count, 2)

    def test_release_rollback_restores_metadata_if_finalization_fails(self):
        previous_image = "ghcr.io/cluvexstudio/aether@sha256:" + "1" * 64
        candidate = "ghcr.io/cluvexstudio/aether@sha256:" + "2" * 64
        previous_lock = {
            "repository": "ghcr.io/cluvexstudio/aether",
            "version": "v1.0.0",
            "digest": "sha256:" + "1" * 64,
            "image": previous_image,
            "release_url": "https://github.com/CluvexStudio/Aether/releases/tag/v1.0.0",
        }
        records = {}
        for service in ("aether-h2", "aether-psiphon"):
            backup_id = f"20261215T010101Z-{service}-1234abcd"
            records[backup_id] = {
                "backup_id": backup_id,
                "service": service,
                "reason": "pre-update",
                "image": previous_image,
                "updated_image": candidate,
                "update_result": "updated",
                "previous_lock": previous_lock,
            }

        containers = {
            service: {"Config": {"Image": candidate}, "State": {"Running": True}}
            for service in ("aether-h2", "aether-psiphon")
        }
        env_file = Path("/tmp/.env")

        with patch.object(operations, "stack") as stack_mock, \
             patch.object(operations, "service_names", return_value=["aether-h2", "aether-psiphon", "x-ui"]), \
             patch.object(operations, "load_backup", side_effect=lambda backup_id: (records[backup_id], Path(backup_id + ".json"), Path(backup_id + ".tar.gz"))), \
             patch.object(operations, "validate_image_for_service"), \
             patch.object(operations, "inspect_container", side_effect=lambda service: containers[service]), \
             patch.object(operations, "_instance_host_port", side_effect=[1819, 1821]), \
             patch.object(operations, "tcp_listener_open", return_value=True), \
             patch.object(operations, "_require_aether_egress"), \
             patch.object(operations, "env_file_for", return_value=env_file), \
             patch.object(operations, "confirm"), \
             patch.object(operations, "run_compose"), \
             patch.object(operations, "ensure_image_available"), \
             patch.object(operations, "_ensure_stopped"), \
             patch.object(operations, "create_snapshot", side_effect=[{"backup_id": "safe-h2"}, {"backup_id": "safe-psiphon"}]), \
             patch.object(operations, "_start_with_image") as start, \
             patch.object(operations, "_verify_started_aether"), \
             patch.object(operations, "restore_snapshot") as restore, \
             patch.object(operations, "write_aether_lock_item") as write_lock, \
             patch.object(
                 operations,
                 "write_metadata",
                 side_effect=[
                     None,
                     RuntimeError("disk full"),
                     None,
                     None,
                 ],
             ) as write_metadata:

            stack_mock.render.return_value = None
            stack_mock.load_lock.return_value = {
                "components": {
                    "aether": {
                        "repository": "ghcr.io/cluvexstudio/aether",
                        "image": candidate,
                    }
                }
            }
            stack_mock.StackError = RuntimeError

            with self.assertRaisesRegex(
                operations.OperationsError,
                "Original metadata was restored",
            ):
                operations.cmd_rollback_release(
                    SimpleNamespace(backup_ids=list(records), yes=True)
                )

        self.assertEqual(write_metadata.call_count, 4)

        for call in write_metadata.call_args_list[2:]:
            restored_metadata = call.args[1]
            self.assertEqual(
                restored_metadata["update_result"],
                "updated",
            )
        self.assertEqual(start.call_count, 4)
        self.assertEqual(restore.call_count, 2)
        write_lock.assert_called_once_with(previous_lock)

    def test_release_rollback_recovers_candidate_state_when_one_instance_fails(self):
        previous_image = "ghcr.io/cluvexstudio/aether@sha256:" + "1" * 64
        candidate = "ghcr.io/cluvexstudio/aether@sha256:" + "2" * 64
        previous_lock = {
            "repository": "ghcr.io/cluvexstudio/aether",
            "version": "v1.0.0",
            "digest": "sha256:" + "1" * 64,
            "image": previous_image,
            "release_url": "https://github.com/CluvexStudio/Aether/releases/tag/v1.0.0",
        }
        records = {}
        for service in ("aether-h2", "aether-psiphon"):
            backup_id = f"20261215T010101Z-{service}-1234abcd"
            records[backup_id] = {
                "backup_id": backup_id, "service": service, "reason": "pre-update",
                "image": previous_image, "updated_image": candidate, "update_result": "updated",
                "previous_lock": previous_lock,
            }
        containers = {service: {"Config": {"Image": candidate}, "State": {"Running": True}}
                      for service in ("aether-h2", "aether-psiphon")}
        # Two candidate-state checks during safety snapshotting succeed, the first
        # rollback health check succeeds, and the second fails. Recovery checks succeed.
        verify_results = [None, None, None, RuntimeError("smoke test failed"), None, None]
        def verify_side_effect(_service):
            result = verify_results.pop(0)
            if isinstance(result, Exception):
                raise result
        with patch.object(operations, "stack") as stack_mock, \
             patch.object(operations, "service_names", return_value=["aether-h2", "aether-psiphon", "x-ui"]), \
             patch.object(operations, "load_backup", side_effect=lambda backup_id: (records[backup_id], Path(backup_id + ".json"), Path(backup_id + ".tar.gz"))), \
             patch.object(operations, "validate_image_for_service"), \
             patch.object(operations, "inspect_container", side_effect=lambda service: containers[service]), \
             patch.object(operations, "_instance_host_port", side_effect=[1819, 1821]), \
             patch.object(operations, "tcp_listener_open", return_value=True), \
             patch.object(operations, "_require_aether_egress"), \
             patch.object(operations, "env_file_for", return_value=Path("/tmp/.env")), \
             patch.object(operations, "confirm"), \
             patch.object(operations, "run_compose"), \
              patch.object(operations, "ensure_image_available"), \
             patch.object(operations, "_ensure_stopped"), \
             patch.object(operations, "create_snapshot", side_effect=[{"backup_id": "safe-h2"}, {"backup_id": "safe-psiphon"}]), \
             patch.object(operations, "_start_with_image"), \
             patch.object(operations, "_verify_started_aether", side_effect=verify_side_effect), \
             patch.object(operations, "restore_snapshot") as restore, \
             patch.object(operations, "write_aether_lock_item") as write_lock:
            stack_mock.render.return_value = None
            stack_mock.load_lock.return_value = {"components": {"aether": {
                "repository": "ghcr.io/cluvexstudio/aether", "image": candidate
            }}}
            stack_mock.StackError = RuntimeError
            with self.assertRaises(operations.OperationsError):
                operations.cmd_rollback_release(SimpleNamespace(backup_ids=list(records), yes=True))
        self.assertEqual(restore.call_count, 4)  # two old snapshots, then two safety snapshots
        restored_ids = [call.args[0] for call in restore.call_args_list]
        self.assertEqual(restored_ids, [records[list(records)[0]]["backup_id"], records[list(records)[1]]["backup_id"], "safe-h2", "safe-psiphon"])
        write_lock.assert_not_called()

    def test_release_rollback_stops_before_restore_when_later_safety_snapshot_fails(self):
        previous_image = "ghcr.io/cluvexstudio/aether@sha256:" + "1" * 64
        candidate = "ghcr.io/cluvexstudio/aether@sha256:" + "2" * 64
        previous_lock = {
            "repository": "ghcr.io/cluvexstudio/aether",
            "version": "v1.0.0",
            "digest": "sha256:" + "1" * 64,
            "image": previous_image,
            "release_url": "https://github.com/CluvexStudio/Aether/releases/tag/v1.0.0",
        }
        records = {}
        for service in ("aether-h2", "aether-psiphon"):
            backup_id = f"20261215T010101Z-{service}-1234abcd"
            records[backup_id] = {
                "backup_id": backup_id,
                "service": service,
                "reason": "pre-update",
                "image": previous_image,
                "updated_image": candidate,
                "update_result": "updated",
                "previous_lock": previous_lock,
            }
        containers = {
            service: {"Config": {"Image": candidate}, "State": {"Running": True}}
            for service in ("aether-h2", "aether-psiphon")
        }
        env_file = Path("/tmp/.env")

        with patch.object(operations, "stack") as stack_mock, \
             patch.object(operations, "service_names", return_value=["aether-h2", "aether-psiphon", "x-ui"]), \
             patch.object(operations, "load_backup", side_effect=lambda backup_id: (records[backup_id], Path(backup_id + ".json"), Path(backup_id + ".tar.gz"))), \
             patch.object(operations, "validate_image_for_service"), \
             patch.object(operations, "inspect_container", side_effect=lambda service: containers[service]), \
             patch.object(operations, "_instance_host_port", side_effect=[1819, 1821]), \
             patch.object(operations, "tcp_listener_open", return_value=True), \
             patch.object(operations, "env_file_for", return_value=env_file), \
             patch.object(operations, "confirm"), \
             patch.object(operations, "ensure_image_available"), \
             patch.object(operations, "_ensure_stopped") as stop, \
             patch.object(operations, "create_snapshot", side_effect=[
                 {"backup_id": "safe-h2"},
                 operations.OperationsError("injected Psiphon snapshot write failure"),
             ]) as snapshot, \
             patch.object(operations, "_start_with_image") as start, \
             patch.object(operations, "_verify_started_aether") as verify, \
             patch.object(operations, "restore_snapshot") as restore, \
             patch.object(operations, "write_aether_lock_item") as write_lock, \
             patch.object(operations, "write_metadata") as write_metadata:
            stack_mock.render.return_value = None
            stack_mock.load_lock.return_value = {
                "components": {
                    "aether": {
                        "repository": "ghcr.io/cluvexstudio/aether",
                        "image": candidate,
                    }
                }
            }
            stack_mock.StackError = RuntimeError

            with self.assertRaisesRegex(
                operations.OperationsError,
                "Safety snapshot failed for aether-psiphon",
            ):
                operations.cmd_rollback_release(
                    SimpleNamespace(backup_ids=list(records), yes=True)
                )

        self.assertEqual(stop.call_count, 2)
        self.assertEqual(snapshot.call_count, 2)
        self.assertEqual(
            [call.args[:2] for call in start.call_args_list],
            [("aether-h2", candidate), ("aether-psiphon", candidate)],
        )
        self.assertEqual(
            [call.args[0] for call in verify.call_args_list],
            ["aether-h2", "aether-psiphon"],
        )
        restore.assert_not_called()
        write_lock.assert_not_called()
        write_metadata.assert_not_called()
        self.assertEqual(records[next(iter(records))]["update_result"], "updated")
        self.assertTrue(snapshot.call_args_list[0].args[0] == "aether-h2")

    def test_release_rollback_reports_prior_safety_backup_when_later_restart_fails(self):
        previous_image = "ghcr.io/cluvexstudio/aether@sha256:" + "1" * 64
        candidate = "ghcr.io/cluvexstudio/aether@sha256:" + "2" * 64
        previous_lock = {
            "repository": "ghcr.io/cluvexstudio/aether",
            "version": "v1.0.0",
            "digest": "sha256:" + "1" * 64,
            "image": previous_image,
            "release_url": "https://github.com/CluvexStudio/Aether/releases/tag/v1.0.0",
        }
        records = {}
        for service in ("aether-h2", "aether-psiphon"):
            backup_id = f"20261215T010101Z-{service}-1234abcd"
            records[backup_id] = {
                "backup_id": backup_id,
                "service": service,
                "reason": "pre-update",
                "image": previous_image,
                "updated_image": candidate,
                "update_result": "updated",
                "previous_lock": previous_lock,
            }
        containers = {
            service: {"Config": {"Image": candidate}, "State": {"Running": True}}
            for service in ("aether-h2", "aether-psiphon")
        }
        stderr = io.StringIO()
        with patch.object(operations, "stack") as stack_mock, \
             patch.object(operations, "service_names", return_value=["aether-h2", "aether-psiphon", "x-ui"]), \
             patch.object(operations, "load_backup", side_effect=lambda backup_id: (records[backup_id], Path(backup_id + ".json"), Path(backup_id + ".tar.gz"))), \
             patch.object(operations, "validate_image_for_service"), \
             patch.object(operations, "inspect_container", side_effect=lambda service: containers[service]), \
             patch.object(operations, "_instance_host_port", side_effect=[1819, 1821]), \
             patch.object(operations, "tcp_listener_open", return_value=True), \
             patch.object(operations, "env_file_for", return_value=Path("/tmp/.env")), \
             patch.object(operations, "confirm"), \
             patch.object(operations, "ensure_image_available"), \
             patch.object(operations, "_ensure_stopped"), \
             patch.object(operations, "create_snapshot", side_effect=[{"backup_id": "safe-h2"}, operations.OperationsError("injected Psiphon snapshot failure")]), \
             patch.object(operations, "_start_with_image", side_effect=[None, RuntimeError("injected candidate restart failure")]) as start, \
             patch.object(operations, "_verify_started_aether") as verify, \
             patch.object(operations, "restore_snapshot") as restore, \
             patch.object(operations, "write_aether_lock_item") as write_lock, \
             patch.object(operations, "write_metadata") as write_metadata, \
             patch.object(sys, "stderr", stderr):
            stack_mock.render.return_value = None
            stack_mock.load_lock.return_value = {
                "components": {
                    "aether": {
                        "repository": "ghcr.io/cluvexstudio/aether",
                        "image": candidate,
                    }
                }
            }
            stack_mock.StackError = RuntimeError

            with self.assertRaisesRegex(
                operations.OperationsError,
                "restart also failed: injected candidate restart failure",
            ) as raised:
                operations.cmd_rollback_release(
                    SimpleNamespace(backup_ids=list(records), yes=True)
                )

        self.assertIn(
            "Previously created safety backups: aether-h2=safe-h2.",
            str(raised.exception),
        )
        self.assertEqual(start.call_count, 2)
        self.assertEqual(verify.call_count, 1)
        restore.assert_not_called()
        write_lock.assert_not_called()
        write_metadata.assert_not_called()


    def test_release_rollback_reports_every_failed_safety_recovery_with_backup_id(self):
        previous_image = "ghcr.io/cluvexstudio/aether@sha256:" + "1" * 64
        candidate = "ghcr.io/cluvexstudio/aether@sha256:" + "2" * 64
        previous_lock = {
            "repository": "ghcr.io/cluvexstudio/aether",
            "version": "v1.0.0",
            "digest": "sha256:" + "1" * 64,
            "image": previous_image,
            "release_url": "https://github.com/CluvexStudio/Aether/releases/tag/v1.0.0",
        }
        records = {}
        for service in ("aether-h2", "aether-psiphon"):
            backup_id = f"20261215T010101Z-{service}-1234abcd"
            records[backup_id] = {
                "backup_id": backup_id,
                "service": service,
                "reason": "pre-update",
                "image": previous_image,
                "updated_image": candidate,
                "update_result": "updated",
                "previous_lock": previous_lock,
            }

        containers = {
            service: {"Config": {"Image": candidate}, "State": {"Running": True}}
            for service in ("aether-h2", "aether-psiphon")
        }
        env_file = Path("/tmp/.env")
        stderr = io.StringIO()
        recoveries = [
            operations.OperationsError("injected h2 safety recovery failure"),
            operations.OperationsError("injected Psiphon safety recovery failure"),
        ]

        with patch.object(operations, "stack") as stack_mock, \
             patch.object(operations, "service_names", return_value=["aether-h2", "aether-psiphon", "x-ui"]), \
             patch.object(operations, "load_backup", side_effect=lambda backup_id: (records[backup_id], Path(backup_id + ".json"), Path(backup_id + ".tar.gz"))), \
             patch.object(operations, "validate_image_for_service"), \
             patch.object(operations, "inspect_container", side_effect=lambda service: containers[service]), \
             patch.object(operations, "_instance_host_port", side_effect=[1819, 1821]), \
             patch.object(operations, "tcp_listener_open", return_value=True), \
             patch.object(operations, "env_file_for", return_value=env_file), \
             patch.object(operations, "confirm"), \
             patch.object(operations, "ensure_image_available"), \
             patch.object(operations, "_ensure_stopped"), \
             patch.object(operations, "create_snapshot", side_effect=[{"backup_id": "safe-h2"}, {"backup_id": "safe-psiphon"}]), \
             patch.object(operations, "_start_with_image"), \
             patch.object(operations, "_verify_started_aether"), \
             patch.object(operations, "restore_snapshot", side_effect=[None, operations.OperationsError("injected requested restore failure")]) as restore, \
             patch.object(operations, "_recover_from_safety_snapshot", side_effect=recoveries) as recover, \
             patch.object(operations, "write_aether_lock_item") as write_lock, \
             patch.object(operations, "write_metadata") as write_metadata, \
             patch.object(operations.sys, "stderr", stderr):
            stack_mock.render.return_value = None
            stack_mock.load_lock.return_value = {
                "components": {
                    "aether": {
                        "repository": "ghcr.io/cluvexstudio/aether",
                        "image": candidate,
                    }
                }
            }
            stack_mock.StackError = RuntimeError

            with self.assertRaisesRegex(
                operations.OperationsError,
                "active lock was not changed",
            ):
                operations.cmd_rollback_release(
                    SimpleNamespace(backup_ids=list(records), yes=True)
                )

        self.assertEqual(restore.call_count, 2)
        self.assertEqual(
            [call.args[:2] for call in recover.call_args_list],
            [("aether-h2", "safe-h2"), ("aether-psiphon", "safe-psiphon")],
        )
        diagnostic = stderr.getvalue()
        self.assertIn(
            "aether-h2 (safety backup safe-h2): injected h2 safety recovery failure",
            diagnostic,
        )
        self.assertIn(
            "aether-psiphon (safety backup safe-psiphon): injected Psiphon safety recovery failure",
            diagnostic,
        )
        self.assertIn("Preserve all pre-update and pre-release-rollback backups.", diagnostic)
        write_lock.assert_not_called()
        write_metadata.assert_not_called()
        for metadata in records.values():
            self.assertEqual(metadata["update_result"], "updated")

    def test_ensure_stopped_rejects_missing_container_before_stop(self):
        with patch.object(
            operations, "inspect_container_optional", return_value=None
        ), patch.object(operations, "run_compose") as run_compose:
            with self.assertRaises(operations.OperationsError):
                operations._ensure_stopped("aether-h2", Path("/tmp/.env"))

        run_compose.assert_not_called()

    def test_ensure_stopped_validates_scope_before_stop(self):
        running = {"State": {"Running": True}}

        with patch.object(
            operations, "inspect_container_optional", return_value=running
        ), patch.object(
            operations,
            "validate_container_scope",
            side_effect=operations.OperationsError("wrong scope"),
        ), patch.object(operations, "run_compose") as run_compose:
            with self.assertRaises(operations.OperationsError):
                operations._ensure_stopped("aether-h2", Path("/tmp/.env"))

        run_compose.assert_not_called()

    def test_ensure_stopped_stops_and_revalidates_running_container(self):
        running = {"State": {"Running": True}}
        stopped = {"State": {"Running": False}}
        env_file = Path("/tmp/.env")

        with patch.object(
            operations,
            "inspect_container_optional",
            side_effect=[running, stopped],
        ), patch.object(
            operations, "validate_container_scope"
        ) as validate_scope, patch.object(
            operations, "run_compose"
        ) as run_compose:
            result = operations._ensure_stopped("aether-h2", env_file)

        self.assertIs(result, stopped)
        self.assertEqual(validate_scope.call_count, 2)
        run_compose.assert_called_once_with(
            "aether-h2", ["stop", "aether-h2"], env_file, check=False
        )


class PanelHealthTests(unittest.TestCase):
    def test_panel_health_is_healthy_when_both_ports_db_and_http_pass(self):
        with patch.object(operations, "tcp_listener_open", return_value=True), \
             patch.object(operations, "_panel_database_subscription_port", return_value="18443"), \
             patch.object(operations, "_panel_http_reachable", return_value=True):
            status, detail = operations.panel_application_health(
                20530, 18443, Path("/private/x-ui.db"), "a" * 40
            )
        self.assertEqual(status, "HEALTHY")
        self.assertIn("database subPort matches", detail)

    def test_panel_health_is_down_when_either_tcp_listener_fails(self):
        with patch.object(operations, "tcp_listener_open", side_effect=[True, False]):
            status, detail = operations.panel_application_health(
                20530, 18443, Path("/private/x-ui.db"), "a" * 40
            )
        self.assertEqual(status, "DOWN")
        self.assertIn("subscription TCP listener", detail)

    def test_panel_health_is_unverified_when_database_cannot_be_read(self):
        with patch.object(operations, "tcp_listener_open", return_value=True), \
             patch.object(operations, "_panel_database_subscription_port", return_value=None):
            status, _ = operations.panel_application_health(
                20530, 18443, Path("/private/x-ui.db"), "a" * 40
            )
        self.assertEqual(status, "UNVERIFIED")

    def test_panel_health_is_degraded_when_database_port_mismatches(self):
        with patch.object(operations, "tcp_listener_open", return_value=True), \
             patch.object(operations, "_panel_database_subscription_port", return_value="2096"):
            status, _ = operations.panel_application_health(
                20530, 18443, Path("/private/x-ui.db"), "a" * 40
            )
        self.assertEqual(status, "DEGRADED")

    def test_panel_health_is_degraded_when_http_endpoint_fails(self):
        with patch.object(operations, "tcp_listener_open", return_value=True), \
             patch.object(operations, "_panel_database_subscription_port", return_value="18443"), \
             patch.object(operations, "_panel_http_reachable", return_value=False):
            status, _ = operations.panel_application_health(
                20530, 18443, Path("/private/x-ui.db"), "a" * 40
            )
        self.assertEqual(status, "DEGRADED")

    def test_panel_http_probe_rejects_invalid_private_path_without_network_access(self):
        with patch.object(operations.socket, "create_connection") as connect:
            self.assertFalse(operations._panel_http_reachable(20530, "../not-a-private-path"))
        connect.assert_not_called()

    def test_panel_database_reader_returns_none_for_symlink(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "real.db"
            target.touch()
            link = Path(temp_dir) / "linked.db"
            link.symlink_to(target)
            self.assertIsNone(operations._panel_database_subscription_port(link))


    def test_require_backup_space_refuses_when_disk_is_full(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            data = root / "runtime" / "aether" / "h2"
            data.mkdir(parents=True)
            (data / "state.bin").write_bytes(b"x" * 1024)
            with patch.object(operations, "BACKUP_DIR", root / "backups"), patch.object(operations.shutil, "disk_usage", return_value=SimpleNamespace(free=1)):
                with self.assertRaisesRegex(operations.OperationsError, "Insufficient disk space"):
                    operations.require_backup_space([data])

    def test_snapshot_removes_temporary_archive_after_write_failure(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            runtime = root / "runtime"
            data = runtime / "aether" / "h2"
            data.mkdir(parents=True)
            (data / "state.txt").write_text("state", encoding="utf-8")
            backup_dir = root / "backups"
            with patch.object(operations, "ROOT", root), patch.object(operations, "RUNTIME_DIR", runtime), patch.object(operations, "BACKUP_DIR", backup_dir), patch.object(operations, "require_backup_space", return_value=1), patch.object(operations.tarfile, "open", side_effect=OSError("disk full")):
                with self.assertRaisesRegex(OSError, "disk full"):
                    operations.create_snapshot("aether-h2", "ghcr.io/cluvexstudio/aether@sha256:" + "b" * 64, "unit-test")
            self.assertEqual(list(backup_dir.iterdir()), [])

    def test_backup_prune_real_inventory_is_dry_run_safe_and_retains_per_service(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            runtime = root / "runtime"
            (runtime / "aether" / "h2").mkdir(parents=True)
            for relative in ("3xui", "3xui-crontabs", "acme", "certs"):
                (runtime / relative).mkdir(parents=True)
            (runtime / "aether" / "h2" / "sentinel.txt").write_text("aether-state", encoding="utf-8")
            (runtime / "3xui" / "sentinel.txt").write_text("panel-state", encoding="utf-8")
            (runtime / "3xui-crontabs" / "root").write_text("cron-state", encoding="utf-8")
            (runtime / "acme" / "sentinel.txt").write_text("acme-state", encoding="utf-8")
            (runtime / "certs" / "sentinel.txt").write_text("certificate-state", encoding="utf-8")
            backup_dir = root / "backups"

            images = {
                "aether-h2": "ghcr.io/cluvexstudio/aether@sha256:" + "a" * 64,
                "x-ui": "ghcr.io/mhsanaei/3x-ui@sha256:" + "f" * 64,
            }

            def create_backup(service, reason, created_at):
                metadata = operations.create_snapshot(service, images[service], reason)
                metadata["created_at"] = created_at
                operations.write_metadata(
                    backup_dir / f"{metadata['backup_id']}.json", metadata
                )
                return metadata["backup_id"]

            with patch.object(operations, "ROOT", root), \
                 patch.object(operations, "RUNTIME_DIR", runtime), \
                 patch.object(operations, "BACKUP_DIR", backup_dir), \
                 patch.object(operations, "require_backup_space", return_value=1), \
                 patch.object(operations.stack, "_read_existing_panel_crontab", return_value=None):
                old_aether = create_backup(
                    "aether-h2", "manual-backup", "2026-12-20T00:00:00+00:00"
                )
                new_aether = create_backup(
                    "aether-h2", "manual-backup", "2026-12-24T00:00:00+00:00"
                )
                old_panel = create_backup(
                    "x-ui", "manual-backup", "2026-12-21T00:00:00+00:00"
                )
                new_panel = create_backup(
                    "x-ui", "manual-backup", "2026-12-25T00:00:00+00:00"
                )
                aether_safety = create_backup(
                    "aether-h2", "pre-restore", "2026-12-26T00:00:00+00:00"
                )
                panel_safety = create_backup(
                    "x-ui", "pre-update", "2026-12-26T01:00:00+00:00"
                )

                # A correctly named but malformed record must be inventoried
                # as invalid and must never become a prune candidate.
                invalid_id = "20261218T000000Z-aether-h2-deadbeef"
                invalid_metadata = backup_dir / f"{invalid_id}.json"
                invalid_archive = backup_dir / f"{invalid_id}.tar.gz"
                invalid_metadata.write_text("{invalid json", encoding="utf-8")
                invalid_archive.write_bytes(b"not-a-valid-backup")
                invalid_metadata.chmod(0o600)
                invalid_archive.chmod(0o600)

                inventory = operations._backup_inventory()
                self.assertIn((invalid_id, None, "Backup metadata is invalid JSON"), inventory)

                before_dry_run = {
                    path.name: path.read_bytes()
                    for path in backup_dir.iterdir()
                    if path.is_file()
                }
                dry_run_output = io.StringIO()
                with redirect_stdout(dry_run_output):
                    result = operations.cmd_backup_prune(
                        SimpleNamespace(keep=1, apply=False, yes=False)
                    )

                self.assertEqual(result, 0)
                self.assertIn("Dry run; would delete these old manual backups:", dry_run_output.getvalue())
                self.assertIn(old_aether, dry_run_output.getvalue())
                self.assertIn(old_panel, dry_run_output.getvalue())
                for protected_id in (
                    new_aether, new_panel, aether_safety, panel_safety, invalid_id
                ):
                    self.assertNotIn(protected_id, dry_run_output.getvalue())
                after_dry_run = {
                    path.name: path.read_bytes()
                    for path in backup_dir.iterdir()
                    if path.is_file()
                }
                self.assertEqual(after_dry_run, before_dry_run)

                with patch.object(operations, "confirm") as confirm:
                    result = operations.cmd_backup_prune(
                        SimpleNamespace(keep=1, apply=True, yes=True)
                    )

                self.assertEqual(result, 0)
                confirm.assert_called_once_with("PRUNE MANUAL BACKUPS", True)

                for pruned_id in (old_aether, old_panel):
                    self.assertFalse((backup_dir / f"{pruned_id}.json").exists())
                    self.assertFalse((backup_dir / f"{pruned_id}.tar.gz").exists())

                for retained_id in (
                    new_aether, new_panel, aether_safety, panel_safety, invalid_id
                ):
                    self.assertTrue((backup_dir / f"{retained_id}.json").is_file())
                    self.assertTrue((backup_dir / f"{retained_id}.tar.gz").is_file())

                # The two service groups each retain one manual backup,
                # independent of the age/count of the other service's backups.
                remaining_manual = [
                    metadata for _backup_id, metadata, error in operations._backup_inventory()
                    if metadata is not None and metadata.get("reason") == "manual-backup"
                ]
                retained_counts = {}
                for metadata in remaining_manual:
                    retained_counts[metadata["service"]] = retained_counts.get(metadata["service"], 0) + 1
                self.assertEqual(retained_counts, {"aether-h2": 1, "x-ui": 1})

    def test_backup_prune_does_not_count_structurally_invalid_backup_toward_retention(self):
        invalid_id = "20261218T000000Z-aether-h2-deadbeef"
        older_valid_id = "20261219T000000Z-aether-h2-aaaabbbb"
        newest_valid_id = "20261220T000000Z-aether-h2-ccccdddd"
        records = [
            (invalid_id, {
                "archive": invalid_id + ".tar.gz",
                "service": "aether-h2",
                "reason": "manual-backup",
                "created_at": "2026-12-26T00:00:00+00:00",
            }, None),
            (older_valid_id, {
                "archive": older_valid_id + ".tar.gz",
                "service": "aether-h2",
                "reason": "manual-backup",
                "created_at": "2026-12-19T00:00:00+00:00",
            }, None),
            (newest_valid_id, {
                "archive": newest_valid_id + ".tar.gz",
                "service": "aether-h2",
                "reason": "manual-backup",
                "created_at": "2026-12-20T00:00:00+00:00",
            }, None),
        ]
        output = io.StringIO()
        with (
            patch.object(operations, "_backup_inventory", return_value=records),
            patch.object(
                operations,
                "validate_snapshot_archive",
                side_effect=[
                    operations.OperationsError("Required directory missing"),
                    None,
                    None,
                ],
            ) as validate,
            redirect_stdout(output),
        ):
            result = operations.cmd_backup_prune(
                SimpleNamespace(keep=1, apply=False, yes=False)
            )

        self.assertEqual(result, 0)
        self.assertIn(invalid_id, output.getvalue())
        self.assertIn("does not count toward retention", output.getvalue())
        self.assertIn(older_valid_id, output.getvalue())
        self.assertNotIn(newest_valid_id, output.getvalue())
        self.assertEqual(validate.call_count, 3)

    def test_backup_prune_rejects_keep_below_one_before_inventory(self):
        with patch.object(operations, "_backup_inventory") as inventory:
            with self.assertRaisesRegex(operations.OperationsError, "--keep must be at least 1"):
                operations.cmd_backup_prune(
                    SimpleNamespace(keep=0, apply=True, yes=True)
                )
        inventory.assert_not_called()

    def test_restore_uses_open_archive_if_path_is_replaced_after_validation(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            runtime = root / "runtime"
            data = runtime / "aether" / "h2"
            data.mkdir(parents=True)
            existing = data / "state.txt"
            existing.write_text("old-state", encoding="utf-8")

            backup_dir = root / "backups"
            backup_dir.mkdir()
            archive_path = backup_dir / "synthetic.tar.gz"

            def write_archive(path, content):
                source = root / ("source-" + content)
                source.mkdir()
                (source / "state.txt").write_text(content, encoding="utf-8")
                with tarfile.open(path, "w:gz") as archive:
                    archive.add(source, arcname="runtime/aether/h2")

            write_archive(archive_path, "original-archive")
            metadata = {
                "backup_id": "synthetic-backup",
                "service": "aether-h2",
                "archive_sha256": hashlib.sha256(archive_path.read_bytes()).hexdigest(),
            }
            original_validator = operations.validate_snapshot_archive

            def validate_then_replace_path(archive, service, *, archive_file=None):
                members = original_validator(
                    archive,
                    service,
                    archive_file=archive_file,
                )
                replacement = root / "replacement.tar.gz"
                write_archive(replacement, "replacement-archive")
                os.replace(replacement, archive_path)
                return members

            with (
                patch.object(operations, "ROOT", root),
                patch.object(operations, "RUNTIME_DIR", runtime),
                patch.object(operations, "BACKUP_DIR", backup_dir),
                patch.object(
                    operations,
                    "load_backup",
                    return_value=(metadata, backup_dir / "synthetic.json", archive_path),
                ),
                patch.object(
                    operations,
                    "validate_snapshot_archive",
                    side_effect=validate_then_replace_path,
                ),
            ):
                operations.restore_snapshot("synthetic-backup")

            self.assertEqual(
                existing.read_text(encoding="utf-8"),
                "original-archive",
            )
            with tarfile.open(archive_path, "r:gz") as replacement_archive:
                replacement_member = replacement_archive.extractfile(
                    "runtime/aether/h2/state.txt"
                )
                self.assertIsNotNone(replacement_member)
                with replacement_member:
                    self.assertEqual(
                        replacement_member.read().decode("utf-8"),
                        "replacement-archive",
                    )

    def test_restore_snapshot_refuses_low_space_before_removing_runtime(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            runtime = root / "runtime"
            data = runtime / "aether" / "h2"
            data.mkdir(parents=True)
            existing = data / "existing.txt"
            existing.write_text("keep-me", encoding="utf-8")
            backup_dir = root / "backups"
            backup_dir.mkdir()
            backup_id = "20261225T010101Z-aether-h2-1234abcd"
            archive_path = backup_dir / f"{backup_id}.tar.gz"
            source_dir = root / "fixture" / "runtime" / "aether" / "h2"
            source_dir.mkdir(parents=True)
            (source_dir / "new.txt").write_bytes(b"n" * 4096)
            with tarfile.open(archive_path, "w:gz") as archive:
                archive.add(source_dir, arcname="runtime/aether/h2")
            metadata = {
                "backup_id": backup_id,
                "service": "aether-h2",
                "roots": ["runtime/aether/h2", "runtime/env/h2.env"],
                "archive_sha256": hashlib.sha256(archive_path.read_bytes()).hexdigest(),
            }
            with patch.object(operations, "ROOT", root), patch.object(operations, "RUNTIME_DIR", runtime), patch.object(operations, "BACKUP_DIR", backup_dir), patch.object(operations, "load_backup", return_value=(metadata, backup_dir / f"{backup_id}.json", archive_path)), patch.object(operations.shutil, "disk_usage", return_value=SimpleNamespace(free=1)):
                with self.assertRaisesRegex(operations.OperationsError, "Insufficient disk space for restore"):
                    operations.restore_snapshot(backup_id)
            self.assertEqual(existing.read_text(encoding="utf-8"), "keep-me")


    def test_panel_container_scope_accepts_verified_legacy_mounts_for_migration(self):
        roots = operations.required_mount_mapping("x-ui")
        legacy_mounts = [
            {"Type": "bind", "Source": str(source), "Destination": destination}
            for source, destination in roots.items()
            if destination != "/etc/crontabs"
        ]
        container = {
            "Config": {"Labels": {
                "com.docker.compose.project": operations.PROJECT_NAME,
                "com.docker.compose.service": "x-ui",
            }},
            "Mounts": legacy_mounts,
            "HostConfig": {"NetworkMode": "host"},
        }
        operations.validate_container_scope("x-ui", container)

    def test_panel_container_scope_requires_host_network(self):
        roots = operations.required_mount_mapping("x-ui")
        self.assertEqual(roots[operations.RUNTIME_DIR / "3xui-crontabs"], "/etc/crontabs")
        self.assertIn(operations.RUNTIME_DIR / "3xui-crontabs", operations.service_roots("x-ui"))
        container = {
            "Config": {
                "Labels": {
                    "com.docker.compose.project": operations.PROJECT_NAME,
                    "com.docker.compose.service": "x-ui",
                }
            },
            "Mounts": [
                {"Type": "bind", "Source": str(source), "Destination": destination}
                for source, destination in roots.items()
            ] + [{
                "Type": "bind",
                "Source": str(operations.ROOT / "x-ui" / "docker-entrypoint-wrapper.sh"),
                "Destination": "/usr/local/bin/iran-stack-3xui-entrypoint.sh",
            }],
            "HostConfig": {"NetworkMode": "bridge"},
        }
        with self.assertRaises(operations.OperationsError):
            operations.validate_container_scope("x-ui", container)

    def test_update_xui_uses_snapshot_candidate_and_panel_health(self):
        previous = {
            "repository": "ghcr.io/mhsanaei/3x-ui",
            "version": "v3.12.0",
            "digest": "sha256:" + "a" * 64,
            "image": "ghcr.io/mhsanaei/3x-ui@sha256:" + "a" * 64,
            "release_url": "https://github.com/MHSanaei/3x-ui/releases/tag/v3.12.0",
        }
        candidate = "ghcr.io/mhsanaei/3x-ui@sha256:" + "b" * 64
        container = {"Config": {"Image": previous["image"]}, "State": {"Running": True}}
        backup = {"backup_id": "20261225T120000Z-x-ui-1234abcd"}
        with patch.object(operations.stack, "render"), \
             patch.object(operations.stack, "load_lock", return_value={"components": {"x-ui": previous}}), \
             patch.object(operations, "candidate_image", return_value=(candidate, "v3.13.5")), \
             patch.object(operations, "inspect_container", return_value=container), \
             patch.object(operations, "_verify_started_xui") as health, \
             patch.object(operations, "env_file_for", return_value=Path("/tmp/private.env")), \
             patch.object(operations, "confirm"), \
             patch.object(operations.stack, "_prepare_runtime_for_services"), \
             patch.object(operations, "image_override", return_value=__import__("contextlib").nullcontext(Path("/tmp/override.json"))), \
             patch.object(operations, "run_compose") as compose, \
             patch.object(operations, "create_snapshot", return_value=backup) as snapshot, \
             patch.object(operations, "write_metadata") as metadata, \
             patch.object(operations, "BACKUP_DIR", Path("/tmp/backup-fixture")):
            result = operations.cmd_update_xui(SimpleNamespace(yes=True))
        self.assertEqual(result, 0)
        snapshot.assert_called_once_with("x-ui", previous["image"], "pre-update")
        self.assertEqual(health.call_count, 2)
        self.assertEqual(compose.call_count, 3)
        self.assertEqual(compose.call_args_list[0].args[1][:2], ["pull", "x-ui"])
        self.assertEqual(compose.call_args_list[1].args[1][:2], ["stop", "x-ui"])
        self.assertEqual(compose.call_args_list[2].args[1][-1], "x-ui")
        self.assertEqual(metadata.call_args.args[1]["updated_version"], "v3.13.5")

    def test_update_xui_reconciles_legacy_mounts_when_image_already_matches_lock(self):
        previous = {
            "repository": "ghcr.io/mhsanaei/3x-ui",
            "version": "v3.13.5",
            "digest": "sha256:" + "b" * 64,
            "image": "ghcr.io/mhsanaei/3x-ui@sha256:" + "b" * 64,
            "release_url": "https://github.com/MHSanaei/3x-ui/releases/tag/v3.13.5",
        }
        container = {"Config": {"Image": previous["image"]}, "State": {"Running": True}, "Mounts": []}
        backup = {"backup_id": "20261230T120000Z-x-ui-1234abcd"}
        with (
            patch.object(operations.stack, "render"),
            patch.object(operations.stack, "load_lock", return_value={"components": {"x-ui": previous}}),
            patch.object(operations, "candidate_image", return_value=(previous["image"], "v3.13.5")),
            patch.object(operations, "inspect_container", return_value=container),
            patch.object(operations, "_verify_started_xui"),
            patch.object(operations, "env_file_for", return_value=Path("/tmp/private.env")),
            patch.object(operations, "confirm"),
            patch.object(operations.stack, "_prepare_runtime_for_services") as prepare,
            patch.object(operations, "image_override", return_value=__import__("contextlib").nullcontext(Path("/tmp/override.json"))),
            patch.object(operations, "run_compose") as compose,
            patch.object(operations, "create_snapshot", return_value=backup) as snapshot,
            patch.object(operations, "write_metadata"),
            patch.object(operations, "BACKUP_DIR", Path("/tmp/backup-fixture")),
        ):
            self.assertEqual(operations.cmd_update_xui(SimpleNamespace(yes=True)), 0)
        prepare.assert_called_once_with(["x-ui"], root=operations.ROOT)
        snapshot.assert_called_once_with("x-ui", previous["image"], "pre-update")
        self.assertEqual(compose.call_count, 3)

    def test_update_xui_health_failure_invokes_automatic_rollback(self):
        previous = {
            "repository": "ghcr.io/mhsanaei/3x-ui",
            "version": "v3.12.0",
            "digest": "sha256:" + "a" * 64,
            "image": "ghcr.io/mhsanaei/3x-ui@sha256:" + "a" * 64,
            "release_url": "https://github.com/MHSanaei/3x-ui/releases/tag/v3.12.0",
        }
        candidate = "ghcr.io/mhsanaei/3x-ui@sha256:" + "b" * 64
        container = {"Config": {"Image": previous["image"]}, "State": {"Running": True}}
        backup = {"backup_id": "20261225T120000Z-x-ui-1234abcd"}
        with patch.object(operations.stack, "render"), \
             patch.object(operations.stack, "load_lock", return_value={"components": {"x-ui": previous}}), \
             patch.object(operations, "candidate_image", return_value=(candidate, "v3.13.5")), \
             patch.object(operations, "inspect_container", return_value=container), \
             patch.object(operations, "_verify_started_xui", side_effect=[None, operations.OperationsError("candidate unhealthy")]), \
             patch.object(operations, "env_file_for", return_value=Path("/tmp/private.env")), \
             patch.object(operations, "confirm"), \
             patch.object(operations.stack, "_prepare_runtime_for_services"), \
             patch.object(operations, "image_override", return_value=__import__("contextlib").nullcontext(Path("/tmp/override.json"))), \
             patch.object(operations, "run_compose"), \
             patch.object(operations, "create_snapshot", return_value=backup), \
             patch.object(operations, "write_metadata") as metadata, \
             patch.object(operations, "_auto_rollback", return_value="20261225T120100Z-x-ui-5678abcd") as rollback, \
             patch.object(operations, "BACKUP_DIR", Path("/tmp/backup-fixture")):
            with self.assertRaises(operations.OperationsError):
                operations.cmd_update_xui(SimpleNamespace(yes=True))
        rollback.assert_called_once_with(
            "x-ui", backup["backup_id"], previous["image"], Path("/tmp/private.env")
        )
        self.assertEqual(metadata.call_args.args[1]["update_result"], "auto-rolled-back")

    def test_update_xui_keeps_manual_rollback_metadata_when_auto_recovery_fails(self):
        previous = {
            "repository": "ghcr.io/mhsanaei/3x-ui",
            "version": "v3.12.0",
            "digest": "sha256:" + "a" * 64,
            "image": "ghcr.io/mhsanaei/3x-ui@sha256:" + "a" * 64,
            "release_url": "https://github.com/MHSanaei/3x-ui/releases/tag/v3.12.0",
        }
        candidate = "ghcr.io/mhsanaei/3x-ui@sha256:" + "b" * 64
        container = {"Config": {"Image": previous["image"]}, "State": {"Running": True}}
        backup = {"backup_id": "20261225T120000Z-x-ui-1234abcd"}
        with patch.object(operations.stack, "render"), \
             patch.object(operations.stack, "load_lock", return_value={"components": {"x-ui": previous}}), \
             patch.object(operations, "candidate_image", return_value=(candidate, "v3.13.5")), \
             patch.object(operations, "inspect_container", return_value=container), \
             patch.object(operations, "_verify_started_xui", side_effect=[None, operations.OperationsError("candidate unhealthy")]), \
             patch.object(operations, "env_file_for", return_value=Path("/tmp/private.env")), \
             patch.object(operations, "confirm"), \
             patch.object(operations.stack, "_prepare_runtime_for_services"), \
             patch.object(operations, "image_override", return_value=__import__("contextlib").nullcontext(Path("/tmp/override.json"))), \
             patch.object(operations, "run_compose"), \
             patch.object(operations, "create_snapshot", return_value=backup), \
             patch.object(operations, "write_metadata") as metadata, \
             patch.object(operations, "_auto_rollback", side_effect=operations.OperationsError("rollback failed")), \
             patch.object(operations, "BACKUP_DIR", Path("/tmp/backup-fixture")):
            with self.assertRaises(operations.OperationsError):
                operations.cmd_update_xui(SimpleNamespace(yes=True))
        self.assertEqual(metadata.call_args.args[1]["update_result"], "updated")
        self.assertEqual(metadata.call_args.args[1]["updated_image"], candidate)


    def test_rollback_xui_restores_previous_lock_after_promoted_release(self):
        previous = {
            "repository": "ghcr.io/mhsanaei/3x-ui",
            "version": "v3.12.0",
            "digest": "sha256:" + "a" * 64,
            "image": "ghcr.io/mhsanaei/3x-ui@sha256:" + "a" * 64,
            "release_url": "https://github.com/MHSanaei/3x-ui/releases/tag/v3.12.0",
        }
        updated = "ghcr.io/mhsanaei/3x-ui@sha256:" + "b" * 64
        metadata = {
            "service": "x-ui", "reason": "pre-update", "update_result": "updated",
            "image": previous["image"], "updated_image": updated,
            "previous_lock": previous,
        }
        container = {"Config": {"Image": updated}, "State": {"Running": True}}
        safety = {"backup_id": "20261225T120100Z-x-ui-5678abcd"}
        with patch.object(operations, "load_backup", return_value=(metadata, Path("/tmp/backup.json"), Path("/tmp/backup.tar.gz"))), \
             patch.object(operations, "validate_image_for_service"), \
             patch.object(operations, "inspect_container", return_value=container), \
             patch.object(operations, "env_file_for", return_value=Path("/tmp/private.env")), \
             patch.object(operations.stack, "load_lock", return_value={"components": {"x-ui": {"image": updated}}}), \
             patch.object(operations, "ensure_image_available"), \
             patch.object(operations, "confirm"), \
             patch.object(operations, "_ensure_stopped"), \
             patch.object(operations, "create_snapshot", return_value=safety), \
             patch.object(operations, "restore_snapshot") as restore, \
             patch.object(operations, "_start_with_image") as start, \
             patch.object(operations, "_verify_started_service") as verify, \
             patch.object(operations, "_write_lock_component") as write_lock, \
             patch.object(operations, "write_metadata") as write_metadata:
            result = operations.cmd_rollback(SimpleNamespace(backup_id="20261225T120000Z-x-ui-1234abcd", yes=True))
        self.assertEqual(result, 0)
        restore.assert_called_once_with("20261225T120000Z-x-ui-1234abcd")
        start.assert_called_once_with("x-ui", previous["image"], Path("/tmp/private.env"))
        verify.assert_called_once_with("x-ui")
        write_lock.assert_called_once_with("x-ui", previous)
        self.assertEqual(metadata["update_result"], "rolled-back")
        write_metadata.assert_called_once()


    def test_rollback_xui_recovers_candidate_state_when_previous_restore_fails(self):
        previous = {
            "repository": "ghcr.io/mhsanaei/3x-ui",
            "version": "v3.12.0",
            "digest": "sha256:" + "a" * 64,
            "image": "ghcr.io/mhsanaei/3x-ui@sha256:" + "a" * 64,
            "release_url": "https://github.com/MHSanaei/3x-ui/releases/tag/v3.12.0",
        }
        updated = "ghcr.io/mhsanaei/3x-ui@sha256:" + "b" * 64
        backup_id = "20261226T120000Z-x-ui-1234abcd"
        safety_id = "20261226T120100Z-x-ui-5678abcd"
        metadata = {
            "service": "x-ui", "reason": "pre-update", "update_result": "updated",
            "image": previous["image"], "updated_image": updated,
            "previous_lock": previous,
        }
        container = {"Config": {"Image": updated}, "State": {"Running": True}}
        env_file = Path("/tmp/private.env")
        stderr = io.StringIO()
        with patch.object(
            operations, "load_backup",
            return_value=(metadata, Path("/tmp/backup.json"), Path("/tmp/backup.tar.gz")),
        ), patch.object(
            operations, "validate_image_for_service",
        ), patch.object(
            operations, "inspect_container", return_value=container,
        ), patch.object(
            operations, "env_file_for", return_value=env_file,
        ), patch.object(
            operations.stack, "load_lock",
            return_value={"components": {"x-ui": {"image": updated}}},
        ), patch.object(
            operations, "ensure_image_available",
        ), patch.object(
            operations, "confirm",
        ), patch.object(
            operations, "_ensure_stopped",
        ), patch.object(
            operations, "create_snapshot", return_value={"backup_id": safety_id},
        ) as snapshot, patch.object(
            operations, "restore_snapshot",
            side_effect=[
                operations.OperationsError("injected requested snapshot restore failure"),
                None,
            ],
        ) as restore, patch.object(
            operations, "_start_with_image",
        ) as start, patch.object(
            operations, "_verify_started_service",
        ) as verify, patch.object(
            operations, "_write_lock_component",
        ) as write_lock, patch.object(
            operations, "write_metadata",
        ) as write_metadata, patch.object(
            sys, "stderr", stderr,
        ):
            with self.assertRaisesRegex(
                operations.OperationsError,
                f"Rollback did not complete; current-state safety backup={safety_id}",
            ):
                operations.cmd_rollback(SimpleNamespace(backup_id=backup_id, yes=True))

        snapshot.assert_called_once_with("x-ui", updated, "pre-rollback")
        self.assertEqual([entry.args[0] for entry in restore.call_args_list], [backup_id, safety_id])
        start.assert_called_once_with("x-ui", updated, env_file)
        verify.assert_called_once_with("x-ui")
        write_lock.assert_not_called()
        write_metadata.assert_not_called()
        self.assertEqual(metadata["update_result"], "updated")
        self.assertIn("Rollback failed: injected requested snapshot restore failure", stderr.getvalue())

    def test_rollback_xui_reports_safety_backup_when_safety_recovery_also_fails(self):
        previous = {
            "repository": "ghcr.io/mhsanaei/3x-ui",
            "version": "v3.12.0",
            "digest": "sha256:" + "a" * 64,
            "image": "ghcr.io/mhsanaei/3x-ui@sha256:" + "a" * 64,
            "release_url": "https://github.com/MHSanaei/3x-ui/releases/tag/v3.12.0",
        }
        updated = "ghcr.io/mhsanaei/3x-ui@sha256:" + "b" * 64
        backup_id = "20261226T120000Z-x-ui-1234abcd"
        safety_id = "20261226T120100Z-x-ui-5678abcd"
        metadata = {
            "service": "x-ui", "reason": "pre-update", "update_result": "updated",
            "image": previous["image"], "updated_image": updated,
            "previous_lock": previous,
        }
        container = {"Config": {"Image": updated}, "State": {"Running": True}}
        stderr = io.StringIO()
        with patch.object(
            operations, "load_backup",
            return_value=(metadata, Path("/tmp/backup.json"), Path("/tmp/backup.tar.gz")),
        ), patch.object(
            operations, "validate_image_for_service",
        ), patch.object(
            operations, "inspect_container", return_value=container,
        ), patch.object(
            operations, "env_file_for", return_value=Path("/tmp/private.env"),
        ), patch.object(
            operations.stack, "load_lock",
            return_value={"components": {"x-ui": {"image": updated}}},
        ), patch.object(
            operations, "ensure_image_available",
        ), patch.object(
            operations, "confirm",
        ), patch.object(
            operations, "_ensure_stopped",
        ), patch.object(
            operations, "create_snapshot", return_value={"backup_id": safety_id},
        ), patch.object(
            operations, "restore_snapshot",
            side_effect=[
                operations.OperationsError("injected requested snapshot restore failure"),
                operations.OperationsError("injected safety snapshot restore failure"),
            ],
        ), patch.object(
            operations, "_start_with_image",
        ), patch.object(
            operations, "_verify_started_service",
        ), patch.object(
            operations, "_write_lock_component",
        ) as write_lock, patch.object(
            operations, "write_metadata",
        ) as write_metadata, patch.object(
            sys, "stderr", stderr,
        ):
            with self.assertRaisesRegex(
                operations.OperationsError,
                f"Rollback did not complete; current-state safety backup={safety_id}",
            ):
                operations.cmd_rollback(SimpleNamespace(backup_id=backup_id, yes=True))

        self.assertIn(f"SAFETY RECOVERY FAILED: injected safety snapshot restore failure; preserve safety backup {safety_id}", stderr.getvalue())
        write_lock.assert_not_called()
        write_metadata.assert_not_called()
        self.assertEqual(metadata["update_result"], "updated")




    def test_backup_reports_snapshot_and_restart_failures_together(self):
        container = {
            "Config": {"Image": "ghcr.io/example/aether@sha256:" + "a" * 64},
            "State": {"Running": True},
        }
        with __import__("contextlib").ExitStack() as stack:
            stack.enter_context(patch.object(operations.stack, "render"))
            stack.enter_context(patch.object(operations, "inspect_container", return_value=container))
            stack.enter_context(patch.object(operations, "env_file_for", return_value=Path("/tmp/private.env")))
            stack.enter_context(patch.object(operations, "validate_image_for_service"))
            stack.enter_context(patch.object(operations, "confirm"))
            stack.enter_context(patch.object(operations, "_container_running", return_value=True))
            stack.enter_context(patch.object(operations, "require_backup_space"))
            compose = stack.enter_context(patch.object(operations, "run_compose", side_effect=[None, operations.OperationsError("restart failed")]))
            stack.enter_context(patch.object(operations, "create_snapshot", side_effect=operations.OperationsError("snapshot failed")))
            with self.assertRaisesRegex(operations.OperationsError,
                "Backup snapshot failed for aether-h2: snapshot failed. Restart also failed: restart failed"):
                operations.cmd_backup(SimpleNamespace(service="aether-h2", yes=True))
        self.assertEqual(compose.call_count, 2)
        self.assertEqual(compose.call_args_list[0].args[1], ["stop", "aether-h2"])
        self.assertEqual(compose.call_args_list[1].args[1], ["start", "aether-h2"])

    def test_backup_reports_retained_backup_when_restart_fails(self):
        container = {
            "Config": {"Image": "ghcr.io/example/aether@sha256:" + "a" * 64},
            "State": {"Running": True},
        }
        metadata = {"backup_id": "20261226T120000Z-aether-h2-1234abcd", "archive": "backup.tar.gz"}
        with __import__("contextlib").ExitStack() as stack:
            stack.enter_context(patch.object(operations.stack, "render"))
            stack.enter_context(patch.object(operations, "inspect_container", return_value=container))
            stack.enter_context(patch.object(operations, "env_file_for", return_value=Path("/tmp/private.env")))
            stack.enter_context(patch.object(operations, "validate_image_for_service"))
            stack.enter_context(patch.object(operations, "confirm"))
            stack.enter_context(patch.object(operations, "_container_running", return_value=True))
            stack.enter_context(patch.object(operations, "require_backup_space"))
            compose = stack.enter_context(patch.object(operations, "run_compose", side_effect=[None, operations.OperationsError("restart failed")]))
            stack.enter_context(patch.object(operations, "create_snapshot", return_value=metadata))
            with self.assertRaisesRegex(operations.OperationsError,
                "Backup 20261226T120000Z-aether-h2-1234abcd was created and retained, but aether-h2 failed to restart"):
                operations.cmd_backup(SimpleNamespace(service="aether-h2", yes=True))
        self.assertEqual(compose.call_count, 2)
    def test_backup_prune_preflights_all_candidates_before_deleting_any(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            backup_dir = Path(temp_dir)
            valid_id = "20261220T000000Z-aether-h2-11111111"
            invalid_id = "20261219T000000Z-aether-h2-22222222"
            retained_id = "20261221T000000Z-aether-h2-33333333"
            for backup_id in (valid_id, invalid_id, retained_id):
                (backup_dir / f"{backup_id}.json").write_text("{}", encoding="utf-8")
            (backup_dir / f"{valid_id}.tar.gz").write_bytes(b"valid archive placeholder")
            (backup_dir / "invalid-target.tar.gz").write_bytes(b"outside target")
            (backup_dir / f"{invalid_id}.tar.gz").symlink_to(
                backup_dir / "invalid-target.tar.gz"
            )
            (backup_dir / f"{retained_id}.tar.gz").write_bytes(b"retained archive")

            inventory = [
                (valid_id, {"service": "aether-h2", "reason": "manual-backup", "created_at": "2026-12-20T00:00:00+00:00", "archive": f"{valid_id}.tar.gz"}, None),
                (invalid_id, {"service": "aether-h2", "reason": "manual-backup", "created_at": "2026-12-19T00:00:00+00:00", "archive": f"{invalid_id}.tar.gz"}, None),
                (retained_id, {"service": "aether-h2", "reason": "manual-backup", "created_at": "2026-12-21T00:00:00+00:00", "archive": f"{retained_id}.tar.gz"}, None),
            ]
            with (
                patch.object(operations, "BACKUP_DIR", backup_dir),
                patch.object(operations, "_backup_inventory", return_value=inventory),
                patch.object(operations, "validate_snapshot_archive", return_value=[]),
                patch.object(operations, "confirm") as confirm,
            ):
                with self.assertRaisesRegex(
                    operations.OperationsError,
                    f"Refusing to prune symlinked backup: {invalid_id}",
                ):
                    operations.cmd_backup_prune(
                        SimpleNamespace(keep=1, apply=True, yes=True)
                    )

            confirm.assert_called_once_with("PRUNE MANUAL BACKUPS", True)
            self.assertTrue((backup_dir / f"{valid_id}.json").is_file())
            self.assertTrue((backup_dir / f"{valid_id}.tar.gz").is_file())
            self.assertTrue((backup_dir / f"{invalid_id}.json").is_file())
            self.assertTrue((backup_dir / f"{invalid_id}.tar.gz").is_symlink())
            self.assertTrue((backup_dir / f"{retained_id}.json").is_file())
            self.assertTrue((backup_dir / f"{retained_id}.tar.gz").is_file())


    def test_backup_prune_restores_staged_files_when_quarantine_move_fails(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            backup_dir = Path(temp_dir)
            candidate_id = "20261219T000000Z-aether-h2-11111111"
            retained_id = "20261220T000000Z-aether-h2-22222222"
            for backup_id in (candidate_id, retained_id):
                (backup_dir / f"{backup_id}.json").write_text("{}", encoding="utf-8")
                (backup_dir / f"{backup_id}.tar.gz").write_bytes(b"archive")
            inventory = [
                (candidate_id, {"service": "aether-h2", "reason": "manual-backup", "created_at": "2026-12-19", "archive": f"{candidate_id}.tar.gz"}, None),
                (retained_id, {"service": "aether-h2", "reason": "manual-backup", "created_at": "2026-12-20", "archive": f"{retained_id}.tar.gz"}, None),
            ]
            real_replace = operations.os.replace
            calls = 0

            def fail_second_move(source, destination):
                nonlocal calls
                calls += 1
                if calls == 2:
                    raise OSError("simulated archive rename failure")
                return real_replace(source, destination)

            with (
                patch.object(operations, "BACKUP_DIR", backup_dir),
                patch.object(operations, "_backup_inventory", return_value=inventory),
                patch.object(operations, "validate_snapshot_archive", return_value=[]),
                patch.object(operations, "confirm"),
                patch.object(operations.os, "replace", side_effect=fail_second_move),
            ):
                with self.assertRaisesRegex(operations.OperationsError, "All staged files were returned"):
                    operations.cmd_backup_prune(SimpleNamespace(keep=1, apply=True, yes=True))

            self.assertTrue((backup_dir / f"{candidate_id}.json").is_file())
            self.assertTrue((backup_dir / f"{candidate_id}.tar.gz").is_file())
            self.assertEqual(list(backup_dir.glob(".prune-*")), [])

    def test_backup_prune_reports_quarantine_when_cleanup_fails(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            backup_dir = Path(temp_dir)
            candidate_id = "20261219T000000Z-aether-h2-33333333"
            retained_id = "20261220T000000Z-aether-h2-44444444"
            for backup_id in (candidate_id, retained_id):
                (backup_dir / f"{backup_id}.json").write_text("{}", encoding="utf-8")
                (backup_dir / f"{backup_id}.tar.gz").write_bytes(b"archive")
            inventory = [
                (candidate_id, {"service": "aether-h2", "reason": "manual-backup", "created_at": "2026-12-19", "archive": f"{candidate_id}.tar.gz"}, None),
                (retained_id, {"service": "aether-h2", "reason": "manual-backup", "created_at": "2026-12-20", "archive": f"{retained_id}.tar.gz"}, None),
            ]
            with (
                patch.object(operations, "BACKUP_DIR", backup_dir),
                patch.object(operations, "_backup_inventory", return_value=inventory),
                patch.object(operations, "validate_snapshot_archive", return_value=[]),
                patch.object(operations, "confirm"),
                patch.object(operations.shutil, "rmtree", side_effect=OSError("simulated cleanup failure")),
            ):
                with self.assertRaisesRegex(operations.OperationsError, "private quarantine"):
                    operations.cmd_backup_prune(SimpleNamespace(keep=1, apply=True, yes=True))

            quarantine_dirs = list(backup_dir.glob(".prune-*"))
            self.assertEqual(len(quarantine_dirs), 1)
            self.assertTrue((quarantine_dirs[0] / f"{candidate_id}.json").is_file())
            self.assertTrue((quarantine_dirs[0] / f"{candidate_id}.tar.gz").is_file())
            self.assertFalse((backup_dir / f"{candidate_id}.json").exists())
            self.assertFalse((backup_dir / f"{candidate_id}.tar.gz").exists())


    def test_snapshot_publication_failure_removes_published_metadata_and_archive(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            runtime = root / "runtime"
            data = runtime / "aether" / "h2"
            env_dir = runtime / "env"
            data.mkdir(parents=True)
            env_dir.mkdir(parents=True)
            (data / "identity.dat").write_text("synthetic-state", encoding="utf-8")
            (env_dir / "h2.env").write_text("SYNTHETIC=1\n", encoding="utf-8")
            backups = root / "backups"
            real_write_metadata = operations.write_metadata

            def publish_then_fail(path, metadata):
                real_write_metadata(path, metadata)
                raise OSError("simulated post-rename permission failure")

            with (
                patch.object(operations, "ROOT", root),
                patch.object(operations, "RUNTIME_DIR", runtime),
                patch.object(operations, "BACKUP_DIR", backups),
                patch.object(operations, "write_metadata", side_effect=publish_then_fail),
            ):
                with self.assertRaisesRegex(OSError, "post-rename permission failure"):
                    operations.create_snapshot(
                        "aether-h2",
                        "ghcr.io/cluvexstudio/aether@sha256:" + "a" * 64,
                        "unit-test",
                    )

            self.assertEqual(list(backups.glob("*.json")), [])
            self.assertEqual(list(backups.glob("*.tar.gz")), [])
            self.assertEqual(list(backups.iterdir()), [])


    def test_snapshot_fails_closed_when_backup_directory_permissions_cannot_be_secured(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            runtime = root / "runtime"
            data = runtime / "aether" / "h2"
            env_dir = runtime / "env"
            data.mkdir(parents=True)
            env_dir.mkdir(parents=True)
            (data / "identity.dat").write_text("synthetic-state", encoding="utf-8")
            (env_dir / "h2.env").write_text("SYNTHETIC=1\n", encoding="utf-8")
            backups = root / "backups"

            with (
                patch.object(operations, "ROOT", root),
                patch.object(operations, "RUNTIME_DIR", runtime),
                patch.object(operations, "BACKUP_DIR", backups),
                patch.object(operations.os, "chmod", side_effect=PermissionError("simulated chmod failure")),
                patch.object(operations, "require_backup_space") as require_space,
            ):
                with self.assertRaisesRegex(
                    operations.OperationsError,
                    "Could not secure backup directory permissions",
                ):
                    operations.create_snapshot(
                        "aether-h2",
                        "ghcr.io/cluvexstudio/aether@sha256:" + "a" * 64,
                        "unit-test",
                    )

            require_space.assert_not_called()
            self.assertTrue(backups.is_dir())
            self.assertEqual(list(backups.iterdir()), [])


    def test_load_backup_uses_no_follow_when_opening_metadata(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            backup_dir = Path(temp_dir) / "backups"
            backup_dir.mkdir()
            backup_id = "20261226T120000Z-aether-h2-1234abcd"
            metadata_path = backup_dir / f"{backup_id}.json"
            metadata_path.write_text("{}", encoding="utf-8")
            with (
                patch.object(operations, "BACKUP_DIR", backup_dir),
                patch.object(operations.os, "open", wraps=os.open) as open_file,
            ):
                with self.assertRaises(operations.OperationsError):
                    operations.load_backup(backup_id)
            flags = open_file.call_args.args[1]
            self.assertTrue(flags & getattr(os, "O_NOFOLLOW", 0))
            self.assertTrue(flags & getattr(os, "O_NONBLOCK", 0))


    def test_validate_snapshot_archive_rejects_symlink(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            target = root / "target.tar.gz"
            link = root / "backup.tar.gz"
            target.write_bytes(b"synthetic archive")
            link.symlink_to(target)
            with self.assertRaisesRegex(
                operations.OperationsError,
                "Backup archive must be a regular, non-symlink file",
            ):
                operations.validate_snapshot_archive(link, "aether-h2")

    def test_validate_snapshot_archive_rejects_fifo_without_blocking(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            fifo = Path(temp_dir) / "backup.tar.gz"
            os.mkfifo(fifo)
            with self.assertRaisesRegex(
                operations.OperationsError,
                "Backup archive must be a regular file",
            ):
                operations.validate_snapshot_archive(fifo, "aether-h2")


    def test_sha256_file_rejects_symlink_without_reading_target(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            target = root / "target.bin"
            link = root / "archive.tar.gz"
            target.write_bytes(b"synthetic archive")
            link.symlink_to(target)
            with self.assertRaisesRegex(
                operations.OperationsError,
                "File to checksum must be a regular, non-symlink file",
            ):
                operations.sha256_file(link)

    def test_sha256_file_rejects_fifo_without_blocking(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            fifo = Path(temp_dir) / "archive.tar.gz"
            os.mkfifo(fifo)
            with self.assertRaisesRegex(
                operations.OperationsError,
                "File to checksum must be a regular file",
            ):
                operations.sha256_file(fifo)


    def test_load_backup_reports_missing_metadata_as_not_found(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            backup_dir = Path(temp_dir) / "backups"
            backup_dir.mkdir()
            backup_id = "20261226T120000Z-aether-h2-1234abcd"
            with patch.object(operations, "BACKUP_DIR", backup_dir):
                with self.assertRaisesRegex(
                    operations.OperationsError,
                    f"Backup not found: {backup_id}",
                ):
                    operations.load_backup(backup_id)


    def test_load_backup_rejects_non_regular_metadata_without_reading_it(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            backup_dir = Path(temp_dir) / "backups"
            backup_dir.mkdir()
            backup_id = "20261226T120000Z-aether-h2-1234abcd"
            metadata_path = backup_dir / f"{backup_id}.json"
            import os
            os.mkfifo(metadata_path)
            with patch.object(operations, "BACKUP_DIR", backup_dir):
                with self.assertRaisesRegex(
                    operations.OperationsError,
                    "Backup metadata must be a regular file",
                ):
                    operations.load_backup(backup_id)
            self.assertTrue(metadata_path.exists())


    def test_write_metadata_fails_closed_when_backup_directory_permissions_cannot_be_secured(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            backup_dir = Path(temp_dir) / "backups"
            backup_dir.mkdir(mode=0o755)
            metadata_path = backup_dir / "synthetic-backup.json"
            with (
                patch.object(operations, "BACKUP_DIR", backup_dir),
                patch.object(
                    operations.os,
                    "chmod",
                    side_effect=PermissionError("simulated chmod failure"),
                ) as chmod,
            ):
                with self.assertRaisesRegex(
                    operations.OperationsError,
                    "Could not secure backup directory permissions",
                ):
                    operations.write_metadata(metadata_path, {"synthetic": True})

            chmod.assert_called_once_with(backup_dir, 0o700)
            self.assertEqual(list(backup_dir.iterdir()), [])


    def test_write_metadata_rejects_path_outside_backup_directory(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            backup_dir = root / "backups"
            backup_dir.mkdir()
            outside_path = root / "outside.json"
            with patch.object(operations, "BACKUP_DIR", backup_dir):
                with self.assertRaisesRegex(
                    operations.OperationsError,
                    "Metadata path must be inside the backup directory",
                ):
                    operations.write_metadata(outside_path, {"synthetic": True})
            self.assertFalse(outside_path.exists())
            self.assertEqual(list(backup_dir.iterdir()), [])


    def test_write_metadata_rejects_symlinked_backup_directory(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            real_dir = root / "real-backups"
            real_dir.mkdir()
            backup_link = root / "backups"
            backup_link.symlink_to(real_dir, target_is_directory=True)
            with patch.object(operations, "BACKUP_DIR", backup_link):
                with self.assertRaisesRegex(
                    operations.OperationsError,
                    "Backup directory must not be a symlink",
                ):
                    operations.write_metadata(
                        backup_link / "synthetic-backup.json",
                        {"synthetic": True},
                    )
            self.assertEqual(list(real_dir.iterdir()), [])


    def test_instance_removal_snapshot_preserves_manifest_runtime_and_private_env(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            runtime = root / "runtime"
            data = runtime / "aether" / "demo"
            env_dir = runtime / "env"
            manifest = root / "aether" / "instances" / "demo.json"
            data.mkdir(parents=True)
            env_dir.mkdir(parents=True)
            manifest.parent.mkdir(parents=True)
            (data / "identity.dat").write_text("identity-state", encoding="utf-8")
            (env_dir / "demo.env").write_text("AETHER_MASQUE_SNI=private.example\n", encoding="utf-8")
            manifest.write_text(json.dumps({"id": "demo", "host_port": 19091}), encoding="utf-8")
            backup_dir = root / "backups"

            with patch.object(operations, "ROOT", root), \
                 patch.object(operations, "RUNTIME_DIR", runtime), \
                 patch.object(operations, "BACKUP_DIR", backup_dir):
                metadata = operations.create_snapshot(
                    "aether-demo",
                    "ghcr.io/cluvexstudio/aether@sha256:" + "a" * 64,
                    "instance-removal",
                    include_manifest=True,
                )
                operations.load_backup(metadata["backup_id"])
                operations.validate_snapshot_archive(
                    backup_dir / metadata["archive"],
                    "aether-demo",
                    include_manifest=True,
                )
                operations._safe_remove(data)
                operations._safe_remove(env_dir / "demo.env")
                manifest.unlink()
                operations.restore_snapshot(metadata["backup_id"])

                self.assertEqual((data / "identity.dat").read_text(encoding="utf-8"), "identity-state")
                self.assertEqual((env_dir / "demo.env").read_text(encoding="utf-8"), "AETHER_MASQUE_SNI=private.example\n")
                self.assertEqual(json.loads(manifest.read_text(encoding="utf-8"))["id"], "demo")
                self.assertEqual((backup_dir / f"{metadata['backup_id']}.tar.gz").stat().st_mode & 0o777, 0o600)

    def test_instance_removal_archive_requires_manifest(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            runtime = root / "runtime"
            data = runtime / "aether" / "demo"
            data.mkdir(parents=True)
            archive_path = root / "missing-manifest.tar.gz"
            with operations.tarfile.open(archive_path, "w:gz") as archive:
                archive.add(data, arcname="runtime/aether/demo")
            with patch.object(operations, "ROOT", root), patch.object(operations, "RUNTIME_DIR", runtime):
                with self.assertRaisesRegex(operations.OperationsError, "missing the instance manifest"):
                    operations.validate_snapshot_archive(
                        archive_path,
                        "aether-demo",
                        include_manifest=True,
                    )

    def test_remove_instance_snapshots_then_removes_only_selected_instance(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            runtime = root / "runtime"
            selected_data = runtime / "aether" / "demo"
            selected_env = runtime / "env" / "demo.env"
            other_data = runtime / "aether" / "keep"
            manifest = root / "aether" / "instances" / "demo.json"
            selected_data.mkdir(parents=True)
            selected_env.parent.mkdir(parents=True)
            other_data.mkdir(parents=True)
            manifest.parent.mkdir(parents=True)
            (selected_data / "identity.dat").write_text("remove-me", encoding="utf-8")
            selected_env.write_text("PRIVATE=1\n", encoding="utf-8")
            (other_data / "identity.dat").write_text("keep-me", encoding="utf-8")
            manifest.write_text(json.dumps({"id": "demo"}), encoding="utf-8")
            events = []
            metadata = {"backup_id": "20261229T120000Z-aether-demo-1234abcd", "archive": "archive.tar.gz"}

            with patch.object(operations, "ROOT", root), \
                 patch.object(operations, "RUNTIME_DIR", runtime), \
                 patch.object(operations, "BACKUP_DIR", root / "backups"), \
                 patch.object(operations.stack, "render"), \
                 patch.object(operations.stack, "load_instances", return_value=[{"id": "demo"}, {"id": "keep"}]), \
                 patch.object(operations.stack, "compose_document", return_value={"services": {"aether-demo": {"container_name": "aether-demo"}}}), \
                 patch.object(operations, "inspect_container", return_value={"Config": {"Image": "ghcr.io/cluvexstudio/aether@sha256:" + "a" * 64}, "State": {"Running": True}}), \
                 patch.object(operations, "_container_running", return_value=True), \
                 patch.object(operations, "validate_image_for_service"), \
                 patch.object(operations, "confirm"), \
                 patch.object(operations, "create_snapshot", side_effect=lambda *a, **k: (events.append("snapshot") or metadata)), \
                 patch.object(operations, "load_backup"), \
                 patch.object(operations, "validate_snapshot_archive"), \
                 patch.object(operations, "_run_instance_docker_action", side_effect=lambda action, _name: events.append(action)), \
                 patch.object(operations.xray, "render"):
                result = operations.cmd_remove_instance(SimpleNamespace(service="aether-demo", yes=True))

            self.assertEqual(result, 0)
            self.assertEqual(events, ["stop", "snapshot", "rm"])
            self.assertFalse(manifest.exists())
            self.assertFalse(selected_data.exists())
            self.assertFalse(selected_env.exists())
            self.assertEqual((other_data / "identity.dat").read_text(encoding="utf-8"), "keep-me")

    def test_instance_removal_snapshot_supports_missing_runtime_directory(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            runtime = root / "runtime"
            (runtime / "aether").mkdir(parents=True)
            manifest = root / "aether" / "instances" / "demo.json"
            manifest.parent.mkdir(parents=True)
            manifest.write_text(json.dumps({"id": "demo"}), encoding="utf-8")
            data = runtime / "aether" / "demo"
            backups = root / "backups"

            with patch.object(operations, "ROOT", root), \
                 patch.object(operations, "RUNTIME_DIR", runtime), \
                 patch.object(operations, "BACKUP_DIR", backups):
                self.assertFalse(data.exists())
                metadata = operations.create_snapshot(
                    "aether-demo",
                    "ghcr.io/cluvexstudio/aether@sha256:" + "a" * 64,
                    "instance-removal",
                    include_manifest=True,
                )
                operations.load_backup(metadata["backup_id"])
                operations.validate_snapshot_archive(
                    backups / metadata["archive"],
                    "aether-demo",
                    include_manifest=True,
                )

                operations.restore_snapshot(metadata["backup_id"])

                self.assertTrue(data.is_dir())
                self.assertEqual(list(data.iterdir()), [])
                self.assertEqual(
                    json.loads(manifest.read_text(encoding="utf-8"))["id"],
                    "demo",
                )

if __name__ == "__main__":
    unittest.main()
