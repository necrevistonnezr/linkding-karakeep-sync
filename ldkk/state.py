"""Local sync state (SQLite).

The state database is a cache, not the source of truth: everything in it can be
rebuilt from the two servers (bookmarks via Karakeep's check-url, assets via the
`_ld<id>` marker in the uploaded filenames). Deleting it costs time, not data.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from typing import Iterator

SCHEMA_VERSION = 1

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS bookmarks (
    ld_id            INTEGER PRIMARY KEY,
    kk_id            TEXT NOT NULL,
    url              TEXT NOT NULL,
    ld_date_modified TEXT,
    archived         INTEGER NOT NULL DEFAULT 0,
    synced_at        TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_bookmarks_kk ON bookmarks (kk_id);

CREATE TABLE IF NOT EXISTS assets (
    ld_asset_id    INTEGER PRIMARY KEY,
    ld_bookmark_id INTEGER NOT NULL,
    kk_asset_id    TEXT NOT NULL,
    kk_asset_type  TEXT NOT NULL,
    filename       TEXT NOT NULL,
    size           INTEGER,
    sha256         TEXT,
    synced_at      TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_assets_bookmark ON assets (ld_bookmark_id);

CREATE TABLE IF NOT EXISTS skipped_assets (
    ld_asset_id    INTEGER PRIMARY KEY,
    ld_bookmark_id INTEGER NOT NULL,
    reason         TEXT NOT NULL,
    noted_at       TEXT NOT NULL
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class State:
    def __init__(self, path: str) -> None:
        self.path = path
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(_SCHEMA)
        self.db.execute(
            "INSERT OR IGNORE INTO meta (key, value) VALUES ('schema_version', ?)",
            (str(SCHEMA_VERSION),),
        )
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> "State":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- bookmarks --------------------------------------------------------

    def get_bookmark(self, ld_id: int) -> sqlite3.Row | None:
        with closing(self.db.execute(
            "SELECT * FROM bookmarks WHERE ld_id = ?", (ld_id,)
        )) as cur:
            return cur.fetchone()

    def record_bookmark(
        self, ld_id: int, kk_id: str, url: str, date_modified: str | None, archived: bool
    ) -> None:
        self.db.execute(
            """
            INSERT INTO bookmarks (ld_id, kk_id, url, ld_date_modified, archived, synced_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(ld_id) DO UPDATE SET
                kk_id = excluded.kk_id,
                url = excluded.url,
                ld_date_modified = excluded.ld_date_modified,
                archived = excluded.archived,
                synced_at = excluded.synced_at
            """,
            (ld_id, kk_id, url, date_modified, int(archived), _now()),
        )
        self.db.commit()

    def forget_bookmark(self, ld_id: int) -> None:
        self.db.execute("DELETE FROM bookmarks WHERE ld_id = ?", (ld_id,))
        self.db.execute("DELETE FROM assets WHERE ld_bookmark_id = ?", (ld_id,))
        self.db.commit()

    # -- assets -----------------------------------------------------------

    def assets_for(self, ld_bookmark_id: int) -> list[sqlite3.Row]:
        with closing(self.db.execute(
            "SELECT * FROM assets WHERE ld_bookmark_id = ?", (ld_bookmark_id,)
        )) as cur:
            return cur.fetchall()

    def record_asset(
        self,
        ld_asset_id: int,
        ld_bookmark_id: int,
        kk_asset_id: str,
        kk_asset_type: str,
        filename: str,
        size: int | None,
        sha256: str | None,
    ) -> None:
        self.db.execute(
            """
            INSERT INTO assets (ld_asset_id, ld_bookmark_id, kk_asset_id,
                                kk_asset_type, filename, size, sha256, synced_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(ld_asset_id) DO UPDATE SET
                ld_bookmark_id = excluded.ld_bookmark_id,
                kk_asset_id = excluded.kk_asset_id,
                kk_asset_type = excluded.kk_asset_type,
                filename = excluded.filename,
                size = excluded.size,
                sha256 = excluded.sha256,
                synced_at = excluded.synced_at
            """,
            (
                ld_asset_id,
                ld_bookmark_id,
                kk_asset_id,
                kk_asset_type,
                filename,
                size,
                sha256,
                _now(),
            ),
        )
        self.db.commit()

    def set_asset_type(self, ld_asset_id: int, kk_asset_type: str) -> None:
        self.db.execute(
            "UPDATE assets SET kk_asset_type = ?, synced_at = ? WHERE ld_asset_id = ?",
            (kk_asset_type, _now(), ld_asset_id),
        )
        self.db.commit()

    def drop_asset(self, ld_asset_id: int) -> None:
        self.db.execute("DELETE FROM assets WHERE ld_asset_id = ?", (ld_asset_id,))
        self.db.commit()

    def record_skip(self, ld_asset_id: int, ld_bookmark_id: int, reason: str) -> None:
        self.db.execute(
            """
            INSERT INTO skipped_assets (ld_asset_id, ld_bookmark_id, reason, noted_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(ld_asset_id) DO UPDATE SET
                reason = excluded.reason, noted_at = excluded.noted_at
            """,
            (ld_asset_id, ld_bookmark_id, reason, _now()),
        )
        self.db.commit()

    def skipped(self) -> list[sqlite3.Row]:
        with closing(self.db.execute(
            "SELECT * FROM skipped_assets ORDER BY ld_bookmark_id"
        )) as cur:
            return cur.fetchall()

    # -- misc -------------------------------------------------------------

    def counts(self) -> dict[str, int]:
        def one(sql: str) -> int:
            with closing(self.db.execute(sql)) as cur:
                return int(cur.fetchone()[0])

        return {
            "bookmarks": one("SELECT COUNT(*) FROM bookmarks"),
            "archived": one("SELECT COUNT(*) FROM bookmarks WHERE archived = 1"),
            "assets": one("SELECT COUNT(*) FROM assets"),
            "skipped_assets": one("SELECT COUNT(*) FROM skipped_assets"),
        }

    def all_bookmarks(self) -> Iterator[sqlite3.Row]:
        with closing(self.db.execute("SELECT * FROM bookmarks ORDER BY ld_id")) as cur:
            yield from cur.fetchall()

    def get_meta(self, key: str) -> str | None:
        with closing(self.db.execute(
            "SELECT value FROM meta WHERE key = ?", (key,)
        )) as cur:
            row = cur.fetchone()
            return row[0] if row else None

    def set_meta(self, key: str, value: str) -> None:
        self.db.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        self.db.commit()
