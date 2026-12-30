from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from panel_settings import PanelSettingsError, ensure_subscription_port


class PanelSettingsTests(unittest.TestCase):
    def test_creates_fresh_database_with_v3120_schema_and_port(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "runtime" / "3xui" / "x-ui.db"
            self.assertTrue(ensure_subscription_port(db, 18443))
            with sqlite3.connect(db) as connection:
                value = connection.execute(
                    "SELECT value FROM settings WHERE key = 'subPort'"
                ).fetchone()[0]
                listen_ip = connection.execute(
                    "SELECT value FROM settings WHERE key = 'webListen'"
                ).fetchone()[0]
                indexes = {
                    row[1] for row in connection.execute("PRAGMA index_list(settings)")
                }
                columns = {
                    row[1] for row in connection.execute("PRAGMA table_info(settings)")
                }
            self.assertEqual(value, "18443")
            self.assertEqual(listen_ip, "127.0.0.1")
            self.assertTrue({"id", "key", "value"}.issubset(columns))
            self.assertIn("idx_settings_key", indexes)
            self.assertEqual(db.stat().st_mode & 0o777, 0o600)
            self.assertEqual(db.parent.stat().st_mode & 0o777, 0o700)

    def test_is_idempotent_when_existing_value_matches(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "x-ui.db"
            self.assertTrue(ensure_subscription_port(db, 18443))
            self.assertFalse(ensure_subscription_port(db, 18443))
            with sqlite3.connect(db) as connection:
                value = connection.execute(
                    "SELECT value FROM settings WHERE key = 'subPort'"
                ).fetchone()[0]
            self.assertEqual(value, "18443")

    def test_refuses_to_overwrite_existing_subscription_port(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "x-ui.db"
            with sqlite3.connect(db) as connection:
                connection.execute(
                    "CREATE TABLE settings (id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT, value TEXT)"
                )
                connection.execute(
                    "CREATE INDEX idx_settings_key ON settings(key)"
                )
                connection.execute(
                    "INSERT INTO settings(key, value) VALUES ('subPort', '2096')"
                )
            with self.assertRaisesRegex(PanelSettingsError, "refusing to overwrite"):
                ensure_subscription_port(db, 18443)
            with sqlite3.connect(db) as connection:
                value = connection.execute(
                    "SELECT value FROM settings WHERE key = 'subPort'"
                ).fetchone()[0]
            self.assertEqual(value, "2096")

    def test_refuses_existing_database_without_subscription_setting(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "x-ui.db"
            with sqlite3.connect(db) as connection:
                connection.execute(
                    "CREATE TABLE settings (id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT, value TEXT)"
                )
                connection.execute(
                    "INSERT INTO settings(key, value) VALUES ('webPort', '2053')"
                )
            with self.assertRaisesRegex(PanelSettingsError, "no subPort setting"):
                ensure_subscription_port(db, 18443)
            with sqlite3.connect(db) as connection:
                value = connection.execute(
                    "SELECT value FROM settings WHERE key = 'webPort'"
                ).fetchone()[0]
            self.assertEqual(value, "2053")

    def test_rejects_duplicate_subscription_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "x-ui.db"
            with sqlite3.connect(db) as connection:
                connection.execute(
                    "CREATE TABLE settings (id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT, value TEXT)"
                )
                connection.executemany(
                    "INSERT INTO settings(key, value) VALUES ('subPort', ?)",
                    [("2096",), ("18443",)],
                )
            with self.assertRaisesRegex(PanelSettingsError, "duplicate subPort"):
                ensure_subscription_port(db, 18443)

    def test_rejects_unexpected_schema(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "x-ui.db"
            with sqlite3.connect(db) as connection:
                connection.execute(
                    "CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT)"
                )
            with self.assertRaisesRegex(PanelSettingsError, "unexpected schema"):
                ensure_subscription_port(db, 18443)

    def test_rejects_existing_database_without_settings_table(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "x-ui.db"
            with sqlite3.connect(db) as connection:
                connection.execute("CREATE TABLE unrelated (id INTEGER PRIMARY KEY)")
            with self.assertRaisesRegex(PanelSettingsError, "no settings table"):
                ensure_subscription_port(db, 18443)

    def test_rejects_invalid_ports(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "x-ui.db"
            for port in (0, 65536, True, "18443"):
                with self.subTest(port=port):
                    with self.assertRaises(PanelSettingsError):
                        ensure_subscription_port(db, port)


if __name__ == "__main__":
    unittest.main()
