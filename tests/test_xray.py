import json
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import xray


class XrayRenderTests(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)

        self.instances_dir = self.root / "instances"
        self.instances_dir.mkdir()

        manifest = {
            "id": "h2",
            "host_port": 1819,
        }

        (self.instances_dir / "h2.json").write_text(
            json.dumps(manifest),
            encoding="utf-8",
        )

        self.output = self.root / "generated" / "outbounds.json"
        self.patcher = patch.object(
            xray,
            "INSTANCES_DIR",
            self.instances_dir,
        )
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.temp_dir.cleanup()

    def test_render_writes_valid_json_with_restricted_permissions(self):
        result = xray.render(self.output)

        self.assertEqual(result, self.output)
        self.assertTrue(self.output.is_file())

        data = json.loads(self.output.read_text(encoding="utf-8"))

        self.assertEqual(len(data["outbounds"]), 1)
        self.assertEqual(data["outbounds"][0]["tag"], "aether-h2")
        self.assertEqual(
            data["outbounds"][0]["settings"]["servers"][0]["address"],
            "127.0.0.1",
        )
        self.assertEqual(
            data["outbounds"][0]["settings"]["servers"][0]["port"],
            1819,
        )

        mode = stat.S_IMODE(self.output.stat().st_mode)
        self.assertEqual(mode, 0o600)

    def test_render_preserves_existing_file_when_replace_fails(self):
        self.output.parent.mkdir(parents=True)
        self.output.write_text("original-content", encoding="utf-8")

        with patch.object(
            xray.os,
            "replace",
            side_effect=OSError("simulated replace failure"),
        ):
            with self.assertRaises(OSError):
                xray.render(self.output)

        self.assertEqual(
            self.output.read_text(encoding="utf-8"),
            "original-content",
        )

        temporary_files = list(
            self.output.parent.glob(f".{self.output.name}.*.tmp")
        )
        self.assertEqual(temporary_files, [])


if __name__ == "main":
    unittest.main()
