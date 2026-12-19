"""The library on a drive: its marker file, SQLite catalog, thumbnails and tag store.

Layout (all inside <drive>\\_PhotoLibrary, or a per-drive folder on this computer):

    library.json        name, unique id, version
    catalog.sqlite      every photo/video, tags, people, events
    thumbs\\ab\\<id>.jpg  512px previews
    claude-tags\\*.json  tag batches written by Claude's nightly runs
    known-places.json   places the family has taught Claude
    plans\\              plan files (proposed moves/renames) and undo files

All file paths in the catalog are relative to the drive root with forward slashes,
so the same drive works whatever letter Windows gives it.
"""
from __future__ import annotations

import os
import sqlite3
import threading
import uuid
from datetime import datetime

from . import paths

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS photos (
    id INTEGER PRIMARY KEY,
    path TEXT NOT NULL UNIQUE,          -- relative to drive root, forward slashes
    folder TEXT NOT NULL,
    filename TEXT NOT NULL,
    ext TEXT NOT NULL,
    kind TEXT NOT NULL,                 -- photo | video
    size INTEGER,
    mtime REAL,
    quick_hash TEXT,                    -- size + first/last 64KB; for duplicate hints
    width INTEGER, height INTEGER,
    taken_at TEXT,                      -- ISO local time
    date_source TEXT,                   -- exif|xmp|video|filename|claude|user|folder|file
    camera_make TEXT, camera_model TEXT,
    lat REAL, lon REAL,
    orientation INTEGER,
    thumb TEXT,                         -- relative to library dir
    event_id INTEGER,
    status TEXT NOT NULL DEFAULT 'ok',  -- ok | missing | damaged
    error TEXT,
    added_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_photos_taken ON photos(taken_at);
CREATE INDEX IF NOT EXISTS ix_photos_folder ON photos(folder);
CREATE INDEX IF NOT EXISTS ix_photos_hash ON photos(quick_hash);
CREATE INDEX IF NOT EXISTS ix_photos_event ON photos(event_id);

CREATE TABLE IF NOT EXISTS tags (
    id INTEGER PRIMARY KEY,
    grp TEXT NOT NULL,                  -- People, Places, Events, Occasions, Activities, Things, Setting, Keywords
    name TEXT NOT NULL,                 -- Places use a path: USA/Maine/Bar Harbor
    UNIQUE (grp, name)
);
CREATE TABLE IF NOT EXISTS photo_tags (
    photo_id INTEGER NOT NULL REFERENCES photos(id) ON DELETE CASCADE,
    tag_id INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    source TEXT NOT NULL,               -- file | claude | user | face
    confidence REAL NOT NULL DEFAULT 1.0,
    status TEXT NOT NULL DEFAULT 'ok',  -- ok | review | rejected
    note TEXT,
    updated_at TEXT,
    PRIMARY KEY (photo_id, tag_id)
);
CREATE INDEX IF NOT EXISTS ix_pt_tag ON photo_tags(tag_id);

CREATE TABLE IF NOT EXISTS people (
    name TEXT PRIMARY KEY,              -- matches a People tag name
    birth_date TEXT,                    -- YYYY-MM-DD (or YYYY)
    aliases TEXT,                       -- comma-separated nicknames
    notes TEXT
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    folder TEXT NOT NULL,
    name TEXT,                          -- set by Claude or the family
    place TEXT,
    start_at TEXT, end_at TEXT,
    photo_count INTEGER,
    source TEXT NOT NULL DEFAULT 'auto',
    status TEXT NOT NULL DEFAULT 'untagged'  -- untagged | tagged | review | confirmed
);

CREATE TABLE IF NOT EXISTS imports (
    filename TEXT PRIMARY KEY,
    imported_at TEXT,
    summary TEXT
);
"""


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class Library:
    """An opened photo library for one drive."""

    def __init__(self, drive_root: str, lib_dir: str):
        self.drive_root = drive_root
        self.lib_dir = lib_dir
        self.db_path = os.path.join(lib_dir, "catalog.sqlite")
        self._local = threading.local()
        self.info = paths.read_json(os.path.join(lib_dir, "library.json"), {}) or {}

    # ---- lifecycle
    @classmethod
    def create(cls, drive_root: str, lib_dir: str, name: str, volume_id: str, location: str) -> "Library":
        os.makedirs(lib_dir, exist_ok=True)
        marker = os.path.join(lib_dir, "library.json")
        info = paths.read_json(marker) or {
            "app": "Family Photos",
            "id": str(uuid.uuid4()),
            "name": name or "Family Photos",
            "created": now(),
            "version": SCHEMA_VERSION,
        }
        info["volume_id"] = volume_id
        info["stored_on"] = location
        paths.write_json(marker, info)
        for sub in ("thumbs", "claude-tags", "plans"):
            os.makedirs(os.path.join(lib_dir, sub), exist_ok=True)
        kp = os.path.join(lib_dir, "known-places.json")
        if not os.path.exists(kp):
            paths.write_json(kp, {"version": 1, "places": []})
        readme = os.path.join(lib_dir, "README.txt")
        if not os.path.exists(readme):
            with open(readme, "w", encoding="utf-8") as f:
                f.write(
                    "This folder holds the Family Photos catalog for this drive: tags, people,\n"
                    "events and small previews. Keep it with the photos. Copying the whole drive\n"
                    "(including this folder) to a new drive keeps every tag.\n\n"
                    "To browse, double-click 'Family Photos.exe' at the top of the drive.\n"
                )
        lib = cls(drive_root, lib_dir)
        lib.conn()  # creates the schema
        return lib

    def conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is None:
            c = sqlite3.connect(self.db_path, timeout=30)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA foreign_keys = ON")
            c.executescript(SCHEMA)
            c.execute(
                "INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),)
            )
            c.commit()
            self._local.conn = c
        return c

    def close(self) -> None:
        c = getattr(self._local, "conn", None)
        if c is not None:
            c.close()
            self._local.conn = None

    def abs_path(self, rel: str) -> str:
        return os.path.join(self.drive_root, *rel.split("/"))

    def meta_get(self, key: str, default=None):
        r = self.conn().execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return r[0] if r else default

    def meta_set(self, key: str, value) -> None:
        c = self.conn()
        c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (key, str(value)))
        c.commit()

    # ---- tags
    def tag_id(self, grp: str, name: str, create: bool = True) -> int | None:
        c = self.conn()
        name = name.strip().strip("/")
        r = c.execute("SELECT id FROM tags WHERE grp=? AND name=? COLLATE NOCASE", (grp, name)).fetchone()
        if r:
            return r[0]
        if not create:
            return None
        cur = c.execute("INSERT INTO tags(grp, name) VALUES (?, ?)", (grp, name))
        return cur.lastrowid

    def set_tag(
        self,
        photo_id: int,
        grp: str,
        name: str,
        source: str,
        confidence: float = 1.0,
        status: str = "ok",
        note: str | None = None,
    ) -> int:
        """Attach a tag. A family member's choice ('user') is never overwritten by Claude or a rescan."""
        c = self.conn()
        tid = self.tag_id(grp, name)
        existing = c.execute(
            "SELECT source, status FROM photo_tags WHERE photo_id=? AND tag_id=?", (photo_id, tid)
        ).fetchone()
        if existing and existing["source"] == "user" and source != "user":
            return tid
        c.execute(
            "INSERT OR REPLACE INTO photo_tags(photo_id, tag_id, source, confidence, status, note, updated_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (photo_id, tid, source, confidence, status, note, now()),
        )
        if grp == "People":
            c.execute("INSERT OR IGNORE INTO people(name) VALUES (?)", (name,))
        return tid

    def photo_tags(self, photo_id: int) -> list[dict]:
        rows = self.conn().execute(
            "SELECT t.id, t.grp, t.name, pt.source, pt.confidence, pt.status, pt.note"
            " FROM photo_tags pt JOIN tags t ON t.id = pt.tag_id WHERE pt.photo_id=?"
            " ORDER BY t.grp, t.name",
            (photo_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    # ---- people
    def people(self) -> list[dict]:
        c = self.conn()
        rows = c.execute(
            "SELECT t.name, COUNT(pt.photo_id) AS n, p.birth_date, p.aliases"
            " FROM tags t LEFT JOIN photo_tags pt ON pt.tag_id=t.id AND pt.status!='rejected'"
            " LEFT JOIN people p ON p.name = t.name COLLATE NOCASE"
            " WHERE t.grp='People' GROUP BY t.id ORDER BY n DESC, t.name"
        ).fetchall()
        return [dict(r) for r in rows]

    def set_person(self, name: str, birth_date: str | None, aliases: str | None) -> None:
        c = self.conn()
        self.tag_id("People", name)
        c.execute(
            "INSERT INTO people(name, birth_date, aliases) VALUES (?,?,?)"
            " ON CONFLICT(name) DO UPDATE SET birth_date=excluded.birth_date, aliases=excluded.aliases",
            (name, birth_date or None, aliases or None),
        )
        c.commit()

    # ---- summary
    def stats(self) -> dict:
        c = self.conn()
        r = c.execute(
            "SELECT COUNT(*) n, SUM(kind='photo') photos, SUM(kind='video') videos, SUM(size) bytes,"
            " SUM(date_source IN ('folder','file')) uncertain, SUM(lat IS NOT NULL) gps,"
            " MIN(substr(taken_at,1,4)) first_year, MAX(substr(taken_at,1,4)) last_year"
            " FROM photos WHERE status!='missing'"
        ).fetchone()
        out = dict(r)
        out["tagged"] = c.execute("SELECT COUNT(DISTINCT photo_id) FROM photo_tags WHERE status!='rejected'").fetchone()[0]
        out["review"] = c.execute("SELECT COUNT(*) FROM photo_tags WHERE status='review'").fetchone()[0]
        out["events"] = c.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        out["events_untagged"] = c.execute("SELECT COUNT(*) FROM events WHERE status='untagged'").fetchone()[0]
        out["missing"] = c.execute("SELECT COUNT(*) FROM photos WHERE status='missing'").fetchone()[0]
        out["damaged"] = c.execute("SELECT COUNT(*) FROM photos WHERE status='damaged'").fetchone()[0]
        return out

    def describe(self) -> dict:
        return {
            "id": self.info.get("id"),
            "name": self.info.get("name"),
            "stored_on": self.info.get("stored_on"),
            "drive_root": self.drive_root,
            "lib_dir": self.lib_dir,
            "last_scan": self.meta_get("last_scan"),
            "organize": self.meta_get("organize", "0") == "1",
            "stats": self.stats(),
        }
