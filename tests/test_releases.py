
import importlib.util
import json
import sys
import tempfile
import unittest
import io
from types import SimpleNamespace
from pathlib import Path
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


    def test_latest_stable_tag_returns_release_tag_and_url(self):
        payload = {
            "tag_name": "v2.6.0",
            "html_url": "https://github.com/CluvexStudio/Aether/releases/tag/v2.6.0",
            "prerelease": False,
            "draft": False,
        }
        response = io.BytesIO(json.dumps(payload).encode("utf-8"))

        with patch.object(
            releases.urllib.request,
            "urlopen",
            return_value=response,
        ):
            tag, url = releases.latest_stable_tag("CluvexStudio/Aether")

        self.assertEqual(tag, "v2.6.0")
        self.assertEqual(url, payload["html_url"])

    def test_latest_stable_tag_rejects_prerelease_draft_and_missing_tag(self):
        invalid_payloads = [
            {"tag_name": "v2.6.0-beta", "prerelease": True, "draft": False},
            {"tag_name": "v2.6.0", "prerelease": False, "draft": True},
            {"prerelease": False, "draft": False},
        ]

        for payload in invalid_payloads:
            response = io.BytesIO(json.dumps(payload).encode("utf-8"))
            with patch.object(
                releases.urllib.request,
                "urlopen",
                return_value=response,
            ):
                with self.subTest(payload=payload):
                    with self.assertRaises(releases.ReleaseError):
                        releases.latest_stable_tag("CluvexStudio/Aether")

    def test_resolve_digest_returns_valid_sha256_digest(self):
        expected = "sha256:" + "a" * 64
        result = SimpleNamespace(
            stdout=f"Name: example/image\nDigest: {expected}\n",
            stderr="",
            returncode=0,
        )

        with patch.object(releases.subprocess, "run", return_value=result):
            digest = releases.resolve_digest("ghcr.io/example/image", "v1.0.0")

        self.assertEqual(digest, expected)


    def test_resolve_digest_rejects_invalid_digest_output(self):
        result = SimpleNamespace(
            stdout="Name: example/image\nDigest: invalid-digest\n",
            stderr="",
            returncode=0,
        )

        with patch.object(releases.subprocess, "run", return_value=result):
            with self.assertRaises(releases.ReleaseError):
                releases.resolve_digest("ghcr.io/example/image", "v1.0.0")

    def test_resolve_digest_handles_docker_execution_errors(self):
        failures = [
            FileNotFoundError("docker not found"),
            releases.subprocess.TimeoutExpired(
                cmd="docker",
                timeout=90,
            ),
            releases.subprocess.CalledProcessError(
                1,
                "docker",
                stderr="registry access denied",
            ),
        ]

        for error in failures:
            with self.subTest(error=type(error).__name__):
                with patch.object(
                    releases.subprocess,
                    "run",
                    side_effect=error,
                ):
                    with self.assertRaises(releases.ReleaseError):
                        releases.resolve_digest(
                            "ghcr.io/example/image",
                            "v1.0.0",
                        )
    def test_collect_locked_policy_preserves_existing_component(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            policy_path = root / "policy.json"
            lock_path = root / "lock.json"

            policy = {
                "aether": {"mode": "locked"}
            }
            lock = {
                "components": {
                    "aether": {
                        "version": "v2.5.0",
                        "digest": "sha256:" + "a" * 64,
                        "image": "ghcr.io/example/aether@sha256:" + "a" * 64,
                    },
                    "x-ui": {
                        "version": "v3.12.0",
                        "image": "keep-this",
                    },
                }
            }

            policy_path.write_text(json.dumps(policy), encoding="utf-8")
            lock_path.write_text(json.dumps(lock), encoding="utf-8")

            with patch.object(releases, "POLICY_FILE", policy_path), \
                 patch.object(releases, "LOCK_FILE", lock_path), \
                 patch.object(releases, "latest_stable_tag") as latest, \
                 patch.object(releases, "resolve_digest") as resolve:
                candidate = releases.collect()

            latest.assert_not_called()
            resolve.assert_not_called()
            self.assertEqual(candidate, lock)

    def test_collect_latest_stable_updates_only_selected_component(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            policy_path = root / "policy.json"
            lock_path = root / "lock.json"

            repository = "ghcr.io/example/aether"
            digest = "sha256:" + "b" * 64

            policy = {
                "aether": {
                    "mode": "latest-stable",
                    "github_repo": "CluvexStudio/Aether",
                    "image_repository": repository,
                }
            }
            lock = {
                "components": {
                    "aether": {
                        "version": "v2.5.0",
                        "digest": "sha256:" + "a" * 64,
                        "image": repository + "@sha256:" + "a" * 64,
                    },
                    "x-ui": {
                        "version": "v3.12.0",
                        "image": "keep-this",
                    },
                }
            }

            policy_path.write_text(json.dumps(policy), encoding="utf-8")
            lock_path.write_text(json.dumps(lock), encoding="utf-8")

            with patch.object(releases, "POLICY_FILE", policy_path), \
                 patch.object(releases, "LOCK_FILE", lock_path), \
                 patch.object(
                     releases, "latest_stable_tag",
                     return_value=("v2.6.0", "https://github.com/CluvexStudio/Aether/releases/tag/v2.6.0")
                 ) as latest, \
                 patch.object(releases, "resolve_digest", return_value=digest) as resolve:
                candidate = releases.collect()

            latest.assert_called_once_with("CluvexStudio/Aether")
            resolve.assert_called_once_with(repository, "v2.6.0")

            self.assertEqual(candidate["components"]["aether"]["version"], "v2.6.0")
            self.assertEqual(candidate["components"]["aether"]["digest"], digest)
            self.assertEqual(
                candidate["components"]["aether"]["image"],
                repository + "@" + digest,
            )
            self.assertEqual(
                candidate["components"]["x-ui"],
                lock["components"]["x-ui"],
            )
    def test_collect_pinned_policy_uses_configured_tag(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            policy_path = root / "policy.json"
            lock_path = root / "lock.json"

            repository = "ghcr.io/example/aether"
            digest = "sha256:" + "c" * 64

            policy = {
                "aether": {
                    "mode": "pinned",
                    "github_repo": "CluvexStudio/Aether",
                    "image_repository": repository,
                    "tag": "v2.5.0",
                }
            }
            lock = {"components": {"aether": {"version": "v2.4.0"}}}

            policy_path.write_text(json.dumps(policy), encoding="utf-8")
            lock_path.write_text(json.dumps(lock), encoding="utf-8")

            with patch.object(releases, "POLICY_FILE", policy_path), \
                 patch.object(releases, "LOCK_FILE", lock_path), \
                 patch.object(releases, "latest_stable_tag") as latest, \
                 patch.object(releases, "resolve_digest", return_value=digest) as resolve:
                candidate = releases.collect()

            latest.assert_not_called()
            resolve.assert_called_once_with(repository, "v2.5.0")
            self.assertEqual(candidate["components"]["aether"]["version"], "v2.5.0")
            self.assertEqual(candidate["components"]["aether"]["digest"], digest)
    def test_collect_rejects_unknown_policy_mode(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            policy_path = root / "policy.json"
            lock_path = root / "lock.json"

            policy = {
                "aether": {
                    "mode": "automatic",
                    "github_repo": "CluvexStudio/Aether",
                    "image_repository": "ghcr.io/example/aether",
                }
            }
            lock = {"components": {"aether": {"version": "v2.5.0"}}}

            policy_path.write_text(json.dumps(policy), encoding="utf-8")
            lock_path.write_text(json.dumps(lock), encoding="utf-8")

            with patch.object(releases, "POLICY_FILE", policy_path), \
                 patch.object(releases, "LOCK_FILE", lock_path), \
                 patch.object(releases, "latest_stable_tag") as latest, \
                 patch.object(releases, "resolve_digest") as resolve:
                with self.assertRaises(releases.ReleaseError):
                    releases.collect()

            latest.assert_not_called()
            resolve.assert_not_called()

    def test_xui_promotion_updates_only_panel_lock_after_deployment_verification(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            lock_path = root / "versions.lock.json"
            candidate_path = root / "versions.lock.candidate.json"
            policy_path = root / "versions.policy.json"
            repository = "ghcr.io/mhsanaei/3x-ui"
            digest = "sha256:" + "d" * 64
            old_aether = {"version": "v2.5.0", "image": "keep-aether"}
            lock = {"components": {
                "aether": old_aether,
                "x-ui": {"repository": repository, "version": "v3.12.0",
                         "digest": "sha256:" + "a" * 64,
                         "image": repository + "@sha256:" + "a" * 64},
            }}
            candidate = {"components": {"x-ui": {
                "repository": repository, "version": "v3.13.0", "digest": digest,
                "image": repository + "@" + digest,
                "release_url": "https://github.com/MHSanaei/3x-ui/releases/tag/v3.13.0",
            }}}
            lock_path.write_text(json.dumps(lock), encoding="utf-8")
            candidate_path.write_text(json.dumps(candidate), encoding="utf-8")
            policy_path.write_text(json.dumps({"x-ui": {"github_repo": "MHSanaei/3x-ui"}}), encoding="utf-8")
            with patch.object(releases, "ROOT", root), \
                 patch.object(releases, "LOCK_FILE", lock_path), \
                 patch.object(releases, "CANDIDATE_FILE", candidate_path), \
                 patch.object(releases, "POLICY_FILE", policy_path), \
                 patch.object(releases, "verify_xui_deployed") as verify, \
                 patch("builtins.input", return_value="PROMOTE x-ui"):
                releases.promote_candidate("x-ui")
            verify.assert_called_once_with(repository + "@" + digest)
            result = json.loads(lock_path.read_text(encoding="utf-8"))
            self.assertEqual(result["components"]["x-ui"]["version"], "v3.13.0")
            self.assertEqual(result["components"]["aether"], old_aether)

    def test_xui_deployment_verifier_requires_host_network_and_all_runtime_mounts(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            for relative in ("runtime/3xui", "runtime/3xui-crontabs", "runtime/acme", "runtime/certs"):
                (root / relative).mkdir(parents=True)
            (root / "x-ui").mkdir()
            (root / "x-ui" / "docker-entrypoint-wrapper.sh").write_text("#!/bin/sh\\n", encoding="utf-8")
            (root / "x-ui" / "panel-ip-renewal.sh").write_text("#!/bin/sh\\n", encoding="utf-8")
            image = "ghcr.io/mhsanaei/3x-ui@sha256:" + "d" * 64
            container = {
                "Config": {"Image": image, "Labels": {
                    "com.docker.compose.project": "iran-server-stack",
                    "com.docker.compose.service": "x-ui",
                }},
                "State": {"Running": True},
                "HostConfig": {"NetworkMode": "host"},
                "Mounts": [
                    {"Type": "bind", "Source": str(root / "runtime/3xui"), "Destination": "/etc/x-ui"},
                    {"Type": "bind", "Source": str(root / "runtime/3xui-crontabs"), "Destination": "/etc/crontabs"},
                    {"Type": "bind", "Source": str(root / "runtime/acme"), "Destination": "/root/.acme.sh"},
                    {"Type": "bind", "Source": str(root / "runtime/certs"), "Destination": "/root/cert"},
                    {"Type": "bind", "Source": str(root / "x-ui" / "docker-entrypoint-wrapper.sh"), "Destination": "/usr/local/bin/iran-stack-entrypoint.sh"},
                    {"Type": "bind", "Source": str(root / "x-ui" / "panel-ip-renewal.sh"), "Destination": "/usr/local/sbin/panel-ip-renewal.sh"},
                ],
            }
            inspect = SimpleNamespace(returncode=0, stdout=json.dumps([container]), stderr="")
            health = SimpleNamespace(returncode=0, stdout="x-ui: HEALTHY", stderr="")
            with patch.object(releases, "ROOT", root), \
                 patch.object(releases.subprocess, "run", side_effect=[inspect, health]) as run:
                releases.verify_xui_deployed(image)
            self.assertEqual(run.call_count, 2)

    def test_xui_deployment_verifier_rejects_non_host_network(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            image = "ghcr.io/mhsanaei/3x-ui@sha256:" + "d" * 64
            container = {
                "Config": {"Image": image, "Labels": {
                    "com.docker.compose.project": "iran-server-stack",
                    "com.docker.compose.service": "x-ui",
                }},
                "State": {"Running": True},
                "HostConfig": {"NetworkMode": "bridge"},
                "Mounts": [],
            }
            inspect = SimpleNamespace(returncode=0, stdout=json.dumps([container]), stderr="")
            with patch.object(releases, "ROOT", root), \
                 patch.object(releases.subprocess, "run", return_value=inspect) as run:
                with self.assertRaises(releases.ReleaseError):
                    releases.verify_xui_deployed(image)
            self.assertEqual(run.call_count, 1)


if __name__ == "__main__":
    unittest.main()
