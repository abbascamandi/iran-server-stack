import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
release_spec = importlib.util.spec_from_file_location("releases", SCRIPTS / "releases.py")
releases = importlib.util.module_from_spec(release_spec)
assert release_spec.loader is not None
release_spec.loader.exec_module(releases)


class ReleaseTests(unittest.TestCase):
    def test_promote_updates_only_aether_lock_component(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            lock_path = root / "versions.lock.json"
            candidate_path = root / "versions.lock.candidate.json"
            repository = "ghcr.io/cluvexstudio/aether"
            digest = "sha256:" + "d" * 64
            lock = {
                "schema": 1,
                "components": {
                    "aether": {
                        "repository": repository,
                        "version": "v1",
                        "digest": "sha256:" + "a" * 64,
                        "image": repository + "@sha256:" + "a" * 64,
                        "release_url": "https://github.com/CluvexStudio/Aether/releases/tag/v1",
                    },
                    "x-ui": {"version": "v3", "image": "keep-this"},
                },
            }
            candidate = {
                "components": {
                    "aether": {
                        "repository": repository,
                        "version": "v2",
                        "digest": digest,
                        "image": repository + "@" + digest,
                        "release_url": "https://github.com/CluvexStudio/Aether/releases/tag/v2",
                    }
                }
            }
            lock_path.write_text(json.dumps(lock), encoding="utf-8")
            candidate_path.write_text(json.dumps(candidate), encoding="utf-8")
            with patch.object(releases, "ROOT", root), \
                 patch.object(releases, "LOCK_FILE", lock_path), \
                 patch.object(releases, "CANDIDATE_FILE", candidate_path), \
                 patch.object(releases, "verify_aether_instances_deployed") as verify, \
                 patch("builtins.input", return_value="PROMOTE aether"):
                releases.promote_candidate("aether")
                verify.assert_called_once_with(repository + "@" + digest)
            result = json.loads(lock_path.read_text(encoding="utf-8"))
            self.assertEqual(result["components"]["aether"]["version"], "v2")
            self.assertEqual(result["components"]["x-ui"], lock["components"]["x-ui"])

    def test_promote_rejects_candidate_from_different_repository(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            lock_path = root / "versions.lock.json"
            candidate_path = root / "versions.lock.candidate.json"
            lock_path.write_text(json.dumps({"components": {"aether": {
                "repository": "ghcr.io/cluvexstudio/aether",
                "image": "ghcr.io/cluvexstudio/aether@sha256:" + "a" * 64,
            }}}), encoding="utf-8")
            candidate_path.write_text(json.dumps({"components": {"aether": {
                "repository": "attacker.invalid/other",
                "version": "v2",
                "digest": "sha256:" + "b" * 64,
                "image": "attacker.invalid/other@sha256:" + "b" * 64,
                "release_url": "https://example.invalid/release",
            }}}), encoding="utf-8")
            with patch.object(releases, "LOCK_FILE", lock_path), \
                 patch.object(releases, "CANDIDATE_FILE", candidate_path):
                with self.assertRaises(releases.ReleaseError):
                    releases.promote_candidate("aether")

    def test_deployment_verifier_accepts_all_expected_runtime_bindings(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            manifest_dir = root / "aether" / "instances"
            manifest_dir.mkdir(parents=True)
            (manifest_dir / "h2.json").write_text(json.dumps({
                "id": "h2", "host_port": 1819, "container_port": 1819,
            }), encoding="utf-8")
            candidate = "ghcr.io/cluvexstudio/aether@sha256:" + "c" * 64
            container = {
                "Config": {
                    "Image": candidate,
                    "Labels": {
                        "com.docker.compose.project": "iran-server-stack",
                        "com.docker.compose.service": "aether-h2",
                    },
                },
                "State": {"Running": True},
                "Mounts": [{"Source": str(root / "runtime" / "aether" / "h2"), "Destination": "/data"}],
                "NetworkSettings": {"Ports": {"1819/tcp": [{"HostIp": "127.0.0.1", "HostPort": "1819"}]}},
            }
            result = SimpleNamespace(returncode=0, stdout=json.dumps([container]), stderr="")
            fake_socket = MagicMock()
            with patch.object(releases, "ROOT", root), \
                 patch.object(releases.subprocess, "run", return_value=result), \
                 patch.object(releases.socket, "create_connection", return_value=fake_socket):
                releases.verify_aether_instances_deployed(candidate)

    def test_deployment_verifier_rejects_wrong_compose_project(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            manifest_dir = root / "aether" / "instances"
            manifest_dir.mkdir(parents=True)
            (manifest_dir / "h2.json").write_text(json.dumps({
                "id": "h2", "host_port": 1819, "container_port": 1819,
            }), encoding="utf-8")
            container = {
                "Config": {
                    "Image": "ghcr.io/cluvexstudio/aether@sha256:" + "c" * 64,
                    "Labels": {
                        "com.docker.compose.project": "other-project",
                        "com.docker.compose.service": "aether-h2",
                    },
                },
                "State": {"Running": True},
                "Mounts": [{"Source": str(root / "runtime" / "aether" / "h2"), "Destination": "/data"}],
                "NetworkSettings": {"Ports": {"1819/tcp": [{"HostIp": "127.0.0.1", "HostPort": "1819"}]}},
            }
            result = SimpleNamespace(returncode=0, stdout=json.dumps([container]))
            with patch.object(releases, "ROOT", root), \
                 patch.object(releases.subprocess, "run", return_value=result):
                with self.assertRaises(releases.ReleaseError):
                    releases.verify_aether_instances_deployed(
                        "ghcr.io/cluvexstudio/aether@sha256:" + "c" * 64
                    )


if __name__ == "__main__":
    unittest.main()
