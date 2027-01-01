"""The library on a drive: its marker file, SQLite catalog, thumbnails and tag store.

Layout (all inside <drive>\\_PhotoLibrary, or a per-drive folder on this computer):

    library.json        name, unique id, version
    catalog.sqlite      every photo/video, tags, people, events
    thumbs\\ab\\<id>.jpg  512px previews
    faces.sqlite        small crops of every face found (see faces.py)
    claude-tags\\*.json  tag batches written by Claude's nightly runs
    known-places.json   places the family has taught Claude
    plans\\              plan files (proposed moves/renames) and undo files

All file paths in the catalog are relative to the drive root with forward slashes,
so the same drive works whatever computer it's plugged into.
"""
from __future__ import annotations

import functools
import os
import re
import sqlite3
import sys
import threading
import time
import unicodedata
import uuid
from datetime import datetime

from . import diag, paths, tagkinds

SCHEMA_VERSION = 1


def _plain_text(s: str) -> str:
    return re.sub("[\u2018\u2019\u02bc]", "'", unicodedata.normalize("NFC", s).lower())


@functools.lru_cache(maxsize=64)
def _phrase_rx(phrase: str) -> re.Pattern:
    p = _plain_text(phrase).strip()
    rx = r"\s+".join(re.escape(w) for w in p.split())
    # "_" separates words in file names (IMG_1001), so only letters and digits next to the phrase make it part of a longer word
    return re.compile((r"(?<![^\W_])" if p[:1].isalnum() else "") + rx + (r"(?![^\W_])" if p[-1:].isalnum() else ""))


def has_phrase(text, phrase: str) -> bool:
    """Does the text say exactly this, as whole words? Capitals, the kind of apostrophe and extra spaces don't matter.
    Also a SQL function on every catalog connection, for searches in "quotes"."""
    return bool(text) and _phrase_rx(phrase).search(_plain_text(str(text))) is not None


def _search_text(s: str) -> str:
    """Small letters without accents or apostrophes, so "jose" is in "José" and "grandmas" in "Grandma's"."""
    s = s.lower()
    if not s.isascii():
        s = "".join(ch for ch in unicodedata.normalize("NFD", s) if not unicodedata.combining(ch))
    return re.sub("['\u2018\u2019\u02bc]", "", s)


@functools.lru_cache(maxsize=256)
def _says_rx(words: str, how: str) -> re.Pattern:
    # hyphens are optional ("tshirt", "t-shirt"), and words may be split by anything ("bar harbor", "Bar_Harbor")
    rx = r"[\W_]*".join("-?".join(re.escape(ch) for ch in w) for w in _search_text(words).split())
    if how != "part":  # a digit beside a letter begins a new word: "2005Christmas"
        first, last = words.strip()[:1], words.strip()[-1:]
        rx = (r"(?<!\d)" if first.isdigit() else r"(?<![^\W\d_])") + rx
        if how == "word":
            rx += r"(?!\d)" if last.isdigit() else r"(?:e?s)?(?![^\W\d_])"
    return re.compile(rx)


def says(text, words: str, how: str) -> bool:
    """Are these words in the text? `how`: "part" anywhere, "start" where a word begins ("email" in "Emailed pictures"),
    "word" only as whole words (their plural too). Also a SQL function on every catalog connection (search.py)."""
    return bool(text) and _says_rx(words, how).search(_search_text(str(text))) is not None


SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS photos (
    id INTEGER PRIMARY KEY,
    path TEXT NOT NULL UNIQUE,          -- relative to drive root, forward slashes
    folder TEXT NOT NULL,
    filename TEXT NOT NULL,
    ext TEXT NOT NULL,
    kind TEXT NOT NULL,                 -- photo | video | document
    size INTEGER,
    mtime REAL,
    quick_hash TEXT,                    -- size + first/last 64KB; for duplicate hints
    sha1 TEXT,                          -- full-file SHA1 when known: what phones compare (knownsums.py)
    width INTEGER, height INTEGER,
    taken_at TEXT,                      -- ISO local time
    date_source TEXT,                   -- exif|xmp|video|filename|phone|claude|user|folder|file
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
CREATE INDEX IF NOT EXISTS ix_photos_folder_counts ON photos(folder, status, kind);

CREATE TABLE IF NOT EXISTS tags (
    id INTEGER PRIMARY KEY,
    grp TEXT NOT NULL,                  -- one of tagkinds.KINDS
    name TEXT NOT NULL,                 -- Places use a path: USA/Maine/Bar Harbor
    UNIQUE (grp, name)
);
CREATE TABLE IF NOT EXISTS photo_tags (
    photo_id INTEGER NOT NULL REFERENCES photos(id) ON DELETE CASCADE,
    tag_id INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    source TEXT NOT NULL,               -- file | claude | user | face | pet
    confidence REAL NOT NULL DEFAULT 1.0,
    status TEXT NOT NULL DEFAULT 'ok',  -- ok | review | rejected
    note TEXT,
    updated_at TEXT,
    PRIMARY KEY (photo_id, tag_id)
);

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
    status TEXT NOT NULL DEFAULT 'untagged',  -- untagged | tagged | review | confirmed
    keep_whole INTEGER NOT NULL DEFAULT 0     -- somebody said "Keep together": never offered to be split
);

-- Stories: the family's own words about a photo, an event, a person or a place.
-- Photos are keyed by path (not row id) so a story survives a rebuilt catalog.
CREATE TABLE IF NOT EXISTS stories (
    id INTEGER PRIMARY KEY,
    target TEXT NOT NULL,               -- photo | event | person | place
    target_key TEXT NOT NULL,           -- photo path, event id, person name, place name
    title TEXT,
    body TEXT NOT NULL,
    author TEXT,
    created_at TEXT, updated_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_stories_target ON stories(target, target_key);

CREATE TABLE IF NOT EXISTS imports (
    filename TEXT PRIMARY KEY,
    imported_at TEXT,
    summary TEXT
);
"""


# Indexes for the questions the app asks all the time (see tools/bench_catalog.py). Added to old catalogs
# when they're opened; the ones they replace (same leading columns) are dropped.
INDEXES = """
CREATE INDEX IF NOT EXISTS ix_photos_hash_status ON photos(quick_hash, status);
CREATE INDEX IF NOT EXISTS ix_photos_event_taken ON photos(event_id, taken_at);
CREATE INDEX IF NOT EXISTS ix_pt_tag_status ON photo_tags(tag_id, status, photo_id);
CREATE INDEX IF NOT EXISTS ix_pt_photo_status ON photo_tags(photo_id, status, tag_id);
CREATE INDEX IF NOT EXISTS ix_pt_review ON photo_tags(tag_id) WHERE status='review';
CREATE INDEX IF NOT EXISTS ix_photos_thumb ON photos(thumb);
CREATE INDEX IF NOT EXISTS ix_photos_documents ON photos(folder, filename, status, ext, size, taken_at) WHERE kind='document';
CREATE INDEX IF NOT EXISTS ix_people_nocase ON people(name COLLATE NOCASE);
DROP INDEX IF EXISTS ix_photos_hash;
DROP INDEX IF EXISTS ix_photos_event;
DROP INDEX IF EXISTS ix_pt_tag;
"""

MAPPED_READS = 268435456  # 256 MB, only where the drive can't be pulled out


def mapped_reads(path: str) -> int:
    """How much of a database file may be read through memory mapping.

    A mapped file on a drive that is pulled out ends the whole app the next time a page is touched, where a
    normal read is an error the app can explain. Windows calls most USB disks "fixed", so only the computer's
    own system drive counts as one that stays."""
    from . import portable

    if sys.platform == "win32":
        root = os.path.splitdrive(os.path.abspath(path))[0] + "\\"
        return MAPPED_READS if portable.is_system_drive(root) else 0
    try:
        return MAPPED_READS if os.stat(os.path.dirname(os.path.abspath(path))).st_dev == os.stat(
            portable.system_drive_root()).st_dev else 0
    except OSError:
        return 0


LOOKS = (0.1, 0.4, 1.0)  # seconds to wait before each new look at a catalog that was read as damaged


def look_again(open_it, db_path: str):
    """`open_it()`, asked again before one bad answer makes the catalog a damaged one.

    Believed at once, such an answer stops the job that asked and offers the family to start their library over. A file
    that is really damaged reads the same every time, so a new connection looks again first. When that works, what the
    file looked like both times goes into Report problem: it says whether the file or only the reading was wrong.
    (Made after a test on Windows found a damaged catalog. That one really was damaged, by the test run: pytest.ini.)"""
    from .snapshots import is_damage

    first, saw = None, ""
    for wait in (*LOOKS, None):
        try:
            got = open_it()
        except sqlite3.DatabaseError as e:
            if not is_damage(e):
                raise
            if first is None:
                first, saw = e, _file_facts(db_path)
            if wait is None:
                raise first
            time.sleep(wait)
            continue
        if first is not None:
            diag.record("Opening the library's file", first,
                        message=f"{first}, but it opened when tried again. Then: {saw}. Now: {_file_facts(db_path)}")
        return got


def _file_facts(db_path: str) -> str:
    """Sizes, and whether the file starts the way a catalog does (nothing of what's in it)."""
    out = []
    for suffix in ("", "-wal", "-shm"):
        try:
            out.append(f"{suffix or 'file'} {os.path.getsize(db_path + suffix)}")
        except OSError:
            out.append(f"{suffix or 'file'} none")
    if sys.platform != "win32":  # elsewhere, closing a file here lets go of the locks SQLite holds on it in this process
        return ", ".join(out)
    try:
        with open(db_path, "rb") as f:
            head = f.read(100)
        out.append("start " + ("right" if head.startswith(b"SQLite format 3\0") else "empty" if not head.strip(b"\0") else "wrong"))
    except OSError as e:
        out.append(f"start unreadable ({e.errno})")
    return ", ".join(out)


_schema_lock = threading.Lock()


def add_column(c: sqlite3.Connection, table: str, column: str) -> bool:
    """Add a column ("v INTEGER") an older catalog doesn't have yet. False when another thread or another copy of the app added it
    since the caller looked: SQLite has no "IF NOT EXISTS" for columns, so whoever comes second gets an error."""
    try:
        c.execute(f"ALTER TABLE {table} ADD COLUMN {column}")
    except sqlite3.OperationalError as e:
        if "duplicate column name" not in str(e).lower():
            raise
        return False
    return True
_indexed: set[str] = set()  # catalogs whose indexes were checked by this process


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def story_rows(c: sqlite3.Connection) -> list[dict]:
    """Every story, as it's written to stories.json: readable without the catalog."""
    rows = []
    for r in c.execute("SELECT * FROM stories ORDER BY created_at"):
        d = dict(r)
        if d["target"] == "event":
            ev = c.execute("SELECT name, folder, start_at FROM events WHERE id=?", (d["target_key"],)).fetchone()
            if ev:
                d["event"] = dict(ev)
        rows.append(d)
    return rows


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
            "app": "Kinshelf",  # marker only; kept from before the rename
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
                    "This folder holds the Hand-Down Drive catalog for this drive: tags, people,\n"
                    "events and small previews. Keep it with the photos. Copying the whole drive\n"
                    "(including this folder) to a new drive keeps every tag.\n\n"
                    "To browse on Windows, double-click 'HandDownDrive.exe' at the top of the drive\n"
                    "(older copies of the app are called 'Kinshelf.exe' or 'Family Photos.exe').\n"
                    "For a Mac or a Linux computer, get the app at https://handdowndrive.com\n"
                )
        lib = cls(drive_root, lib_dir)
        lib.conn()  # creates the schema
        return lib

    def _open(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.db_path, timeout=30, factory=diag.Conn)
        try:
            diag.watch(c)  # notes who is saving, so a "database is locked" can say what held the catalog
            c.row_factory = sqlite3.Row
            c.create_function("has_phrase", 2, has_phrase, deterministic=True)
            c.create_function("says", 3, says, deterministic=True)
            c.execute("PRAGMA foreign_keys = ON")
            # fewer trips to a slow external drive: big page cache; memory-mapped reads only on this computer's own drive
            c.execute("PRAGMA cache_size = -16384")
            c.execute(f"PRAGMA mmap_size = {mapped_reads(self.db_path)}")
            c.execute("PRAGMA temp_store = MEMORY")
            c.execute("PRAGMA journal_size_limit = 33554432")  # the second file (-wal) shrinks again after a long wait made it big
            c.execute("PRAGMA secure_delete = ON")  # text that is replaced or deleted is zeroed: a hidden photo leaves no old path
            return c
        except BaseException:
            c.close()  # not left to the garbage collector: Windows keeps the file in use until then
            raise

    def conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is None:
            c = look_again(self._open, self.db_path)
            try:
                # in WAL mode, NORMAL skips a disk flush on every commit and still can't corrupt the catalog
                # (a power cut can lose only the last moments). It lets background jobs commit after every
                # photo, so they never hold the write lock while the family edits something.
                if str(c.execute("PRAGMA journal_mode").fetchone()[0]).lower() == "wal":
                    c.execute("PRAGMA synchronous = NORMAL")
            except sqlite3.DatabaseError:
                pass
            with _schema_lock:
                have = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if not {"photos", "stories", "meta"} <= have:
                    try:  # readers keep working while a scan writes
                        c.execute("PRAGMA journal_mode = WAL")
                    except sqlite3.DatabaseError:
                        pass
                    c.executescript(SCHEMA + INDEXES)
                    c.execute(
                        "INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),)
                    )
                    c.commit()
                cols = {r[1] for r in c.execute("PRAGMA table_info(photos)")}
                if "sha1" not in cols:  # catalogs made by v0.1.0
                    add_column(c, "photos", "sha1 TEXT")
                    c.commit()
                c.execute("CREATE INDEX IF NOT EXISTS ix_photos_sha1 ON photos(sha1)")
                if not {"faces", "face_scans", "person_refs"} <= have:  # catalogs made before faces, or before shared pictures of people
                    from .faces import ensure_schema

                    ensure_schema(c)
                elif not {"unknown", "background", "familiar", "turns", "clear", "by_hand"} <= {r[1] for r in c.execute("PRAGMA table_info(faces)")}:
                    from .faces import ensure_schema  # catalogs made before "don't know yet", "in the background", strangers, faces in turned photos, the second look and ones added by hand

                    ensure_schema(c)
                if not {"pets", "pet_scans"} <= have:
                    from .pets import ensure_schema as _pets_schema

                    _pets_schema(c)
                elif "look" not in {r[1] for r in c.execute("PRAGMA table_info(pet_scans)")}:
                    from .pets import ensure_schema as _pets_schema  # catalogs made before the second look and pets lying on their side

                    _pets_schema(c)
                if "photo_dates" not in have:  # a photo with more than one date
                    from .datefix import ensure_schema as _dates_schema

                    _dates_schema(c)
                    c.commit()
                if "spans" not in {r[1] for r in c.execute("PRAGMA table_info(printed_dates)")}:  # none yet, or made before videos were read
                    from .printed import ensure_schema as _printed_schema

                    _printed_schema(c)
                if not {"origins", "file_changes"} <= have:  # where each photo came from; every new photo's id is worked out from them (lineage.NEW_ID)
                    from .lineage import ensure_schema as _lineage_schema

                    _lineage_schema(c)
                    c.commit()
                if "early_ok" not in have:  # "the date is right" for a photo from before somebody in it was born
                    from .tooearly import ensure_schema as _early_schema

                    _early_schema(c)
                    c.commit()
                if "file_dates" not in have:  # the dates inside the files, where they differ from the library's
                    from .filedates import ensure_schema as _file_dates_schema

                    _file_dates_schema(c)
                    c.commit()
                from .people import ensure_schema as _people_schema  # details and relationships (v2.3)

                _people_schema(c)
                if "dhash" not in cols:  # look-alike hash for duplicates (v0.7.0)
                    add_column(c, "photos", "dhash TEXT")
                    c.commit()
                if "content_key" not in cols:  # picture identity that survives date writes and renames (v1.0.0)
                    add_column(c, "photos", "content_key TEXT")
                    c.execute("CREATE INDEX IF NOT EXISTS ix_photos_ckey ON photos(content_key)")
                    c.commit()
                if "look" not in cols:  # finer look-alike check (v2.3)
                    from .dupes import ensure_schema as _dupes_schema

                    _dupes_schema(c)
                if "sharpness" not in cols or "blur_ok" not in cols or "sharp_v" not in cols:  # blurry photos (v0.9.0, v2.3)
                    from .blur import ensure_schema as _blur_schema

                    _blur_schema(c)
                if "shot" not in cols or "shot_note" not in cols:  # screenshots
                    from .screenshots import ensure_schema as _shots_schema

                    _shots_schema(c)
                if "broken" not in cols or "broken_ok" not in cols:  # damaged files
                    from .broken import ensure_schema as _broken_schema

                    _broken_schema(c)
                if "transcript_segments" not in have:  # speech to text for videos (v1.6.0)
                    from .transcribe import ensure_schema as _speech_schema

                    _speech_schema(c)
                if "view_turns" not in cols:  # a photo turned for viewing only, file untouched (v2.3)
                    add_column(c, "photos", "view_turns INTEGER NOT NULL DEFAULT 0")
                    c.commit()
                if "priority" not in cols:  # favorites (1) and low priority (-1) for searches (v2.6)
                    add_column(c, "photos", "priority INTEGER NOT NULL DEFAULT 0")
                    c.commit()
                if "keep_whole" not in {r[1] for r in c.execute("PRAGMA table_info(events)")}:  # "Keep together" on the Events page
                    add_column(c, "events", "keep_whole INTEGER NOT NULL DEFAULT 0")
                    c.commit()
                if "live" not in cols:  # iPhone Live Photos: the photo has a short clip beside it (v2.7)
                    from .livephotos import ensure_schema as _live_schema

                    _live_schema(c)
                if "archived_from" not in cols:  # Archive tab (v2.1)
                    from .archive import ensure_schema as _archive_schema

                    _archive_schema(c)
                tagkinds.fold_old_kinds(c)  # Occasions became Events; also after an older version of the app used this drive
                c.execute("CREATE TABLE IF NOT EXISTS enhanced (id INTEGER PRIMARY KEY, photo_id INTEGER UNIQUE,"
                          " source_id INTEGER, kind TEXT, model TEXT, made TEXT)")  # AI copies (sharpen.py)
                if self.db_path not in _indexed:
                    try:  # a one-off few seconds on a big old catalog; skipped if it's busy or read-only
                        c.executescript(INDEXES + "CREATE INDEX IF NOT EXISTS ix_enhanced_source ON enhanced(source_id);")
                        _indexed.add(self.db_path)
                    except sqlite3.DatabaseError:
                        pass
            self._local.conn = c
        return c

    def undo_unsaved(self) -> None:
        """A change on this thread failed halfway: take back what isn't committed. Without this the connection keeps the catalog
        locked for as long as its thread lives, and nobody else can save."""
        c = getattr(self._local, "conn", None)
        if c is not None and c.in_transaction:
            try:
                c.rollback()
            except sqlite3.Error:  # the drive is gone: closing lets go of it
                self.close()

    def close(self) -> None:
        c = getattr(self._local, "conn", None)
        if c is not None:
            c.close()
            self._local.conn = None

    def hold(self) -> "Library":
        """Keep one idle connection open while this is the library on screen. Each request closes its own
        connection; without this, the last one to close makes SQLite delete and the next one re-create
        the -wal and -shm files on the drive, which is slow on a USB stick or disk."""
        if getattr(self, "_anchor", None) is None:
            self.conn()  # schema first
            a = sqlite3.connect(self.db_path, timeout=30, check_same_thread=False)
            a.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchall()  # opens the WAL; no transaction kept
            self._anchor = a
        return self

    def release(self) -> None:
        """Let go of the drive: this thread's connection and the one hold() kept."""
        self.close()
        a = getattr(self, "_anchor", None)
        if a is not None:
            self._anchor = None
            a.close()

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
        grp, name = tagkinds.kind(grp), name.strip().strip("/")
        r = c.execute("SELECT id FROM tags WHERE grp=? AND name=? COLLATE NOCASE", (grp, name)).fetchone()
        if r:
            return r[0]
        if not create:
            return None
        cur = c.execute("INSERT OR IGNORE INTO tags(grp, name) VALUES (?, ?)", (grp, name))
        if cur.rowcount > 0:
            return cur.lastrowid
        # another thread added it since we looked, while this one waited for its turn to save
        return c.execute("SELECT id FROM tags WHERE grp=? AND name=? COLLATE NOCASE", (grp, name)).fetchone()[0]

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
            "SELECT t.name, COUNT(pt.photo_id) AS n, p.birth_date, p.aliases, p.relation"
            " FROM tags t LEFT JOIN photo_tags pt ON pt.tag_id=t.id AND pt.status!='rejected'"
            " AND NOT EXISTS (SELECT 1 FROM photos lp WHERE lp.id=pt.photo_id AND lp.status IN ('missing','archived'))"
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

    # ---- stories
    STORY_TARGETS = ("photo", "event", "person", "place")

    def stories_for_photo(self, photo_id: int) -> list[dict]:
        """Stories on the photo itself, its event, and the people and places tagged in it."""
        c = self.conn()
        p = c.execute("SELECT path, event_id FROM photos WHERE id=?", (photo_id,)).fetchone()
        if not p:
            return []
        keys = [("photo", p["path"])]
        if p["event_id"]:
            keys.append(("event", str(p["event_id"])))
        for t in self.photo_tags(photo_id):
            if t["status"] == "rejected":
                continue
            if t["grp"] == "People":
                keys.append(("person", t["name"]))
            elif t["grp"] == "Places":
                keys.append(("place", t["name"].split("/")[-1]))
        out = []
        for target, key in keys:
            for r in c.execute(
                "SELECT * FROM stories WHERE target=? AND target_key=? COLLATE NOCASE ORDER BY created_at", (target, key)
            ):
                out.append(dict(r))
        return out

    def stories(self, target: str | None = None, key: str | None = None) -> list[dict]:
        sql, args = "SELECT * FROM stories", []
        if target:
            sql += " WHERE target=?"
            args.append(target)
            if key is not None:
                sql += " AND target_key=? COLLATE NOCASE"
                args.append(key)
        return [dict(r) for r in self.conn().execute(sql + " ORDER BY created_at DESC", args)]

    def save_story(self, target: str, key: str, body: str, title: str = "", author: str = "",
                   story_id: int | None = None, export: bool = True) -> int:
        if target not in self.STORY_TARGETS:
            raise ValueError("Stories belong to a photo, event, person or place.")
        body = (body or "").strip()
        if not body:
            raise ValueError("Write something first.")
        c = self.conn()
        if story_id:
            c.execute("UPDATE stories SET title=?, body=?, author=COALESCE(NULLIF(?, ''), author), updated_at=? WHERE id=?",
                      (title or None, body, author, now(), story_id))
            sid = story_id
        else:
            sid = c.execute(
                "INSERT INTO stories(target, target_key, title, body, author, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
                (target, str(key), title or None, body, author or None, now(), now()),
            ).lastrowid
        c.commit()
        if export:
            self.export_stories()
        return sid

    def delete_story(self, story_id: int) -> None:
        c = self.conn()
        c.execute("DELETE FROM stories WHERE id=?", (story_id,))
        c.commit()
        self.export_stories()

    def export_stories(self) -> None:
        """Keep a plain, human-readable copy of every story next to the catalog."""
        paths.write_json(os.path.join(self.lib_dir, "stories.json"), {"version": 1, "stories": story_rows(self.conn())})

    # ---- summary
    def stats(self) -> dict:
        c = self.conn()
        r = c.execute(
            "SELECT COUNT(*) n, SUM(kind='photo') photos, SUM(kind='video') videos, SUM(kind='document') documents, SUM(size) bytes,"
            " SUM(date_source IN ('folder','suspect','file')) uncertain, SUM(lat IS NOT NULL) gps,"
            " MIN(substr(taken_at,1,4)) first_year, MAX(substr(taken_at,1,4)) last_year"
            " FROM photos WHERE status NOT IN ('missing','archived')"
        ).fetchone()
        out = dict(r)
        # (one look at an index instead of looking up a photo for every tag, which took a hard disk many seconds; archived and missing photos
        # aren't asked about in Review)
        out["tagged"], review = c.execute(
            "SELECT COUNT(DISTINCT photo_id), SUM(status='review') FROM photo_tags WHERE status!='rejected'"
            " AND photo_id NOT IN (SELECT id FROM photos WHERE status IN ('missing','archived'))").fetchone()
        out["review"] = review or 0
        out["stories"] = c.execute("SELECT COUNT(*) FROM stories").fetchone()[0]
        # an event whose photos are all archived isn't listed, so it isn't counted
        out["events"] = c.execute("SELECT COUNT(*) FROM events WHERE photo_count > 0").fetchone()[0]
        out["events_untagged"] = c.execute("SELECT COUNT(*) FROM events WHERE status='untagged' AND photo_count > 0").fetchone()[0]
        n = {r[0]: r[1] for r in c.execute("SELECT status, COUNT(*) FROM photos GROUP BY status")}
        out.update({k: n.get(k, 0) for k in ("missing", "damaged", "archived")})
        return out

    def describe(self) -> dict:
        return {
            "id": self.info.get("id"),
            "name": self.info.get("name"),
            "stored_on": self.info.get("stored_on"),
            "handed_down": bool(self.info.get("cloned_from")),  # a copy made for someone (clone.py)
            "note": self.info.get("note") or "",  # what they wrote for whoever gets it
            "drive_root": self.drive_root,
            "lib_dir": self.lib_dir,
            "last_scan": self.meta_get("last_scan"),
            "organize": self.meta_get("organize", "0") == "1",
            "stats": self.stats(),
        }
