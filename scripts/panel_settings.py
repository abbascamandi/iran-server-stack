#!/usr/bin/env python3
"""Initialize safe 3x-ui listener settings in a fresh SQLite DB."""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path


class PanelSettingsError(Exception):
    """Raised when the panel database cannot be prepared safely."""


def ensure_subscription_port(db_path: Path, port: int) -> bool:
    """Ensure ``subPort`` equals *port* without rewriting an existing DB.

    A new/empty SQLite file receives the v3.12.0 ``settings`` table, its
    ``idx_settings_key`` index, and one ``subPort`` row. An existing panel
    database is only accepted when it already contains exactly the requested
    value. Missing, duplicate, or different values are rejected so rerunning
    the first-deploy installer cannot silently alter an existing panel.

    Returns True when a fresh database was initialized, otherwise False.
    """
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        raise PanelSettingsError("Subscription port must be an integer from 1 to 65535")

    db_path = Path(db_path)
    if db_path.is_symlink():
        raise PanelSettingsError(
            f"Refusing to follow a symbolic link for panel database: {db_path}"
        )

    created = False
    expected = str(port)
    try:
        db_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Secure the containing directory before SQLite creates the database.
        os.chmod(db_path.parent, 0o700)
        if not db_path.exists():
            try:
                fd = os.open(db_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                # Another installer created it; never claim ownership of that file.
                pass
            else:
                os.close(fd)
                created = True
        if db_path.is_symlink():
            raise PanelSettingsError(
                f"Refusing to follow a symbolic link for panel database: {db_path}"
            )
        with sqlite3.connect(str(db_path), timeout=15) as connection:
            connection.execute("PRAGMA busy_timeout = 15000")
            connection.execute("BEGIN IMMEDIATE")

            objects = connection.execute(
                "SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
            ).fetchall()
            if not objects:
                # Exact v3.12.0 model.Setting shape: Id (PK/autoincrement),
                # Key (indexed as idx_settings_key), and Value.
                connection.execute(
                    """CREATE TABLE settings (
                           id INTEGER PRIMARY KEY AUTOINCREMENT,
                           key TEXT,
                           value TEXT
                       )"""
                )
                connection.execute(
                    "CREATE INDEX idx_settings_key ON settings(key)"
                )
                connection.executemany(
                    "INSERT INTO settings(key, value) VALUES (?, ?)",
                    [
                        ("subPort", expected),
                        # The admin UI is intentionally SSH-tunnel-only.
                        ("webListen", "127.0.0.1"),
                    ],
                )
                initialized = True
            else:
                table_names = {
                    name for object_type, name in objects if object_type == "table"
                }
                if "settings" not in table_names:
                    raise PanelSettingsError(
                        "Existing panel database has no settings table; refusing to initialize it"
                    )

                columns = {
                    row[1]
                    for row in connection.execute("PRAGMA table_info(settings)").fetchall()
                }
                if not {"id", "key", "value"}.issubset(columns):
                    raise PanelSettingsError(
                        "The 3x-ui settings table has an unexpected schema; refusing to modify it"
                    )

                rows = connection.execute(
                    "SELECT id, value FROM settings WHERE key = ? ORDER BY id",
                    ("subPort",),
                ).fetchall()
                if len(rows) > 1:
                    raise PanelSettingsError(
                        "The 3x-ui database contains duplicate subPort settings; manual repair is required"
                    )
                if not rows:
                    raise PanelSettingsError(
                        "Existing panel database has no subPort setting; refusing to change its effective default"
                    )
                if rows[0][1] != expected:
                    raise PanelSettingsError(
                        f"Existing panel database uses subPort={rows[0][1]!r}, "
                        f"but XUI_SUB_PORT is {expected}; refusing to overwrite the database"
                    )
                initialized = False

        # The panel database contains credentials and client configuration.
        os.chmod(db_path.parent, 0o700)
        os.chmod(db_path, 0o600)
        return initialized
    except PanelSettingsError:
        if created:
            db_path.unlink(missing_ok=True)
        raise
    except (OSError, sqlite3.Error) as exc:
        if created:
            db_path.unlink(missing_ok=True)
        raise PanelSettingsError(
            f"Could not safely prepare 3x-ui database: {exc}"
        ) from exc
