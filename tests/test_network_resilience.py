import importlib.util
import sys
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import operations


class NetworkResilienceTests(unittest.TestCase):
    def test_egress_check_retries_transient_timeout_then_passes(self):
        body = "loc=IR\ncolo=FRA\nwarp=on"
        output = body + f"\n{operations.TRACE_STATUS_MARKER}200\n"
        responses = [
            SimpleNamespace(returncode=28, stdout="", stderr="curl: (28) Connection timed out"),
            SimpleNamespace(returncode=0, stdout=output, stderr=""),
        ]
        with patch.object(operations.shutil, "which", return_value="/usr/bin/curl"), \
             patch.object(operations.subprocess, "run", side_effect=responses) as run, \
             patch.object(operations.time, "sleep"):
            healthy, detail = operations.socks5_egress_check(
                19190, "on", timeout=2, attempts=2, retry_delay=0
            )
        self.assertTrue(healthy, detail)
        self.assertIn("passed on attempt 2/2", detail)
        self.assertEqual(run.call_count, 2)

    def test_egress_check_does_not_retry_configuration_mismatch(self):
        body = "loc=IR\ncolo=FRA\nwarp=off"
        output = body + f"\n{operations.TRACE_STATUS_MARKER}200\n"
        response = SimpleNamespace(returncode=0, stdout=output, stderr="")
        with patch.object(operations.shutil, "which", return_value="/usr/bin/curl"), \
             patch.object(operations.subprocess, "run", return_value=response) as run, \
             patch.object(operations.time, "sleep") as sleep:
            healthy, detail = operations.socks5_egress_check(
                19190, "on", timeout=2, attempts=3, retry_delay=0
            )
        self.assertFalse(healthy)
        self.assertIn("expects warp=on", detail)
        run.assert_called_once()
        sleep.assert_not_called()

    def test_cached_image_preflight_fails_before_any_service_action(self):
        result = SimpleNamespace(returncode=1, stderr="No such image", stdout="")
        with patch.object(operations.subprocess, "run", return_value=result) as run:
            with self.assertRaises(operations.OperationsError):
                operations.ensure_image_available(
                    "ghcr.io/cluvexstudio/aether@sha256:" + "a" * 64
                )
        self.assertEqual(run.call_args.args[0][:3], ["docker", "image", "inspect"])

    def test_recovery_verification_is_local_only(self):
        container = {"State": {"Running": True}}
        with patch.object(operations, "inspect_container", return_value=container), \
             patch.object(operations, "_instance_host_port", return_value=19190), \
             patch.object(operations, "wait_for_tcp", return_value=True), \
             patch.object(operations, "_require_aether_egress", side_effect=AssertionError("must not probe Internet")):
            operations._verify_started_aether("aether-h2-stage")

    def test_automatic_rollback_uses_cached_image_without_pull(self):
        previous = "ghcr.io/cluvexstudio/aether@sha256:" + "1" * 64
        failed = "ghcr.io/cluvexstudio/aether@sha256:" + "2" * 64
        current = {"Config": {"Image": failed}, "State": {"Running": False}}
        with patch.object(operations, "ensure_image_available") as cached, \
             patch.object(operations, "_ensure_stopped", return_value=current), \
             patch.object(operations, "create_snapshot", return_value={"backup_id": "safety-id"}), \
             patch.object(operations, "restore_snapshot"), \
             patch.object(operations, "_start_with_image"), \
             patch.object(operations, "_verify_started_aether"), \
             patch.object(operations, "run_compose") as compose:
            result = operations._auto_rollback(
                "aether-h2-stage", "pre-update-id", previous, Path("/tmp/.env")
            )
        self.assertEqual(result, "safety-id")
        cached.assert_called_once_with(previous)
        compose.assert_not_called()


    def test_require_egress_classifies_transient_failure_as_unverified(self):
        detail = "curl failed with exit code 28: curl: (28) Connection timed out (attempts=2/2)"
        with patch.object(operations, "verify_aether_egress", return_value=(False, detail)):
            with self.assertRaises(operations.EgressUnverifiedError):
                operations._require_aether_egress("aether-h2-stage")

    def test_require_egress_keeps_warp_mismatch_as_deterministic_failure(self):
        detail = "SOCKS5 request reached Cloudflare, but warp=off; this instance expects warp=on"
        with patch.object(operations, "verify_aether_egress", return_value=(False, detail)):
            with self.assertRaises(operations.OperationsError) as caught:
                operations._require_aether_egress("aether-h2-stage")
        self.assertNotIsInstance(caught.exception, operations.EgressUnverifiedError)

    def test_update_preserves_candidate_when_post_deploy_egress_is_unverified(self):
        previous_image = "ghcr.io/cluvexstudio/aether@sha256:" + "1" * 64
        candidate_image = "ghcr.io/cluvexstudio/aether@sha256:" + "2" * 64
        backup = {"backup_id": "20261215T010101Z-aether-h2-stage-1234abcd"}
        container_previous = {"Config": {"Image": previous_image}, "State": {"Running": True}}
        container_candidate = {"Config": {"Image": candidate_image}, "State": {"Running": True}}
        transient = operations.EgressUnverifiedError("temporary network timeout")
        with patch.object(operations.stack, "render"), \
             patch.object(operations.stack, "load_lock", return_value={"components": {"aether": {"image": previous_image}}}), \
             patch.object(operations, "candidate_image", return_value=(candidate_image, "v2.5.0")), \
             patch.object(operations, "inspect_container", side_effect=[container_previous, container_candidate]), \
             patch.object(operations, "_container_running", return_value=True), \
             patch.object(operations, "_verify_aether_image_matches_lock", return_value=previous_image), \
             patch.object(operations, "_instance_host_port", return_value=19190), \
             patch.object(operations, "tcp_listener_open", return_value=True), \
             patch.object(operations, "_require_aether_egress", side_effect=[None, transient]), \
             patch.object(operations, "env_file_for", return_value=Path("/tmp/staging.env")), \
             patch.object(operations, "confirm"), \
             patch.object(operations, "image_override", return_value=nullcontext(Path("/tmp/override.yaml"))), \
             patch.object(operations, "run_compose") as compose, \
             patch.object(operations, "create_snapshot", return_value=backup), \
             patch.object(operations, "wait_for_tcp", return_value=True), \
             patch.object(operations, "write_metadata") as write_metadata, \
             patch.object(operations, "_auto_rollback") as auto_rollback:
            with self.assertRaises(operations.OperationsError) as caught:
                operations.cmd_update_aether(SimpleNamespace(service="aether-h2-stage", yes=True))

        self.assertIn("INCONCLUSIVE", str(caught.exception))
        self.assertEqual(backup["update_result"], "updated-egress-unverified")
        self.assertEqual(backup["updated_image"], candidate_image)
        self.assertEqual(backup["egress_verification"], "inconclusive")
        self.assertEqual(compose.call_count, 3)  # pull, stop, candidate up
        self.assertEqual(write_metadata.call_count, 2)  # pre-update backup + final status
        auto_rollback.assert_not_called()


if __name__ == "__main__":
    unittest.main()
