"""Where a photo came from: its original name, folder and fingerprint, kept through every change.

The family plans two master drives: one of untouched originals and one of polished photos (cropped,
re-dated, renamed, re-filed). To link a polished photo back to its original on the other drive later,
every change the app makes to a file first records what the file was:

    lineage.record(lib, photo_id, reason, new_path=None)   # right before the file is changed
    lineage.after(lib, photo_id)                            # after new bytes are written (crop, date write)

* `origins` keeps the FIRST original of each photo, never overwritten: path, filename, content_key
  (the JPEG image data, see dupes.content_key), sha1, quick_hash, dhash (look), taken_at, size and the
  drive's volume id.
* `file_changes` is the history: reason (crop, rename, move, date-write, delete, restore), paths and
  content keys before and after.
Both travel with merges (merge.py), so the polished drive's catalog still knows each photo's original.
Moves found by a scan (someone re-filed photos in Explorer) are recorded the same way.
"""
from __future__ import annotations

from .catalog import Library, now

SCHEMA = """
CREATE TABLE IF NOT EXISTS origins (
    photo_id INTEGER PRIMARY KEY,
    orig_path TEXT, orig_filename TEXT, orig_folder TEXT,
    content_key TEXT, sha1 TEXT, quick_hash TEXT, dhash TEXT,
    taken_at TEXT, size INTEGER, volume_id TEXT, recorded_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_origins_ckey ON origins(content_key);
CREATE TABLE IF NOT EXISTS file_changes (
    id INTEGER PRIMARY KEY,
    photo_id INTEGER, reason TEXT, from_path TEXT, to_path TEXT,
    content_key_before TEXT, content_key_after TEXT, at TEXT
);
CREATE INDEX IF NOT EXISTS ix_changes_photo ON file_changes(photo_id);
"""

# The id of a photo that comes in, for its INSERT. SQLite would give it the id of the last photo again once that one was deleted, and with it
# that one's original name, folder and history, which stay here for good.
NEW_ID = ("(SELECT 1 + MAX(COALESCE((SELECT MAX(id) FROM photos), 0), COALESCE((SELECT MAX(photo_id) FROM origins), 0),"
          " COALESCE((SELECT MAX(photo_id) FROM file_changes), 0)))")


def ensure_schema(c) -> None:
    c.executescript(SCHEMA)


def _content_key(lib: Library, row) -> str | None:
    if row["content_key"]:
        return row["content_key"]
    from .dupes import content_key

    return content_key(lib.abs_path(row["path"]))


def record(lib: Library, photo_id: int, reason: str, new_path: str | None = None, commit: bool = True) -> dict | None:
    """Call right BEFORE a file is changed, moved or renamed, while the catalog row still describes it."""
    c = lib.conn()
    ensure_schema(c)
    row = c.execute("SELECT * FROM photos WHERE id=?", (photo_id,)).fetchone()
    if not row:
        return None
    keys = row.keys()
    ck = _content_key(lib, row)
    if ck and "content_key" in keys and not row["content_key"]:
        c.execute("UPDATE photos SET content_key=? WHERE id=?", (ck, photo_id))
    c.execute(
        "INSERT OR IGNORE INTO origins (photo_id, orig_path, orig_filename, orig_folder, content_key, sha1, quick_hash,"
        " dhash, taken_at, size, volume_id, recorded_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (photo_id, row["path"], row["filename"], row["folder"], ck, row["sha1"], row["quick_hash"],
         row["dhash"] if "dhash" in keys else None, row["taken_at"], row["size"],
         (lib.info or {}).get("volume_id"), now()),
    )
    if row["sha1"]:  # worked out after its first move: still the same file
        c.execute("UPDATE origins SET sha1=? WHERE photo_id=? AND sha1 IS NULL AND size IS ? AND quick_hash IS ?", (row["sha1"], photo_id, row["size"], row["quick_hash"]))
    c.execute(
        "INSERT INTO file_changes (photo_id, reason, from_path, to_path, content_key_before, at) VALUES (?,?,?,?,?,?)",
        (photo_id, reason, row["path"], new_path or row["path"], ck, now()),
    )
    if commit:
        c.commit()
    return origin(lib, photo_id)


def last_change(c, photo_id: int) -> int | None:
    return c.execute("SELECT MAX(id) FROM file_changes WHERE photo_id=?", (photo_id,)).fetchone()[0]


def unrecord(lib: Library, change_id: int | None) -> None:
    """A change that was written down and then couldn't be made."""
    c = lib.conn()
    c.execute("DELETE FROM file_changes WHERE id=?", (change_id,))
    c.commit()


def after(lib: Library, photo_id: int, commit: bool = True) -> None:
    """Call AFTER new bytes are written: notes the new content key on the latest change."""
    from .dupes import content_key

    c = lib.conn()
    ensure_schema(c)
    row = c.execute("SELECT path FROM photos WHERE id=?", (photo_id,)).fetchone()
    if not row:
        return
    ck = content_key(lib.abs_path(row["path"]))
    last = c.execute("SELECT MAX(id) FROM file_changes WHERE photo_id=?", (photo_id,)).fetchone()[0]
    if last:
        c.execute("UPDATE file_changes SET content_key_after=?, to_path=? WHERE id=?", (ck, row["path"], last))
    if commit:
        c.commit()


def origin(lib: Library, photo_id: int) -> dict | None:
    c = lib.conn()
    ensure_schema(c)
    r = c.execute("SELECT * FROM origins WHERE photo_id=?", (photo_id,)).fetchone()
    return dict(r) if r else None


def history(lib: Library, photo_id: int) -> list[dict]:
    c = lib.conn()
    ensure_schema(c)
    return [dict(r) for r in c.execute("SELECT * FROM file_changes WHERE photo_id=? ORDER BY id", (photo_id,))]


def find_by_original(lib: Library, content_key: str | None = None, filename: str | None = None) -> list[dict]:
    """Photos in this library whose original had this content key or file name (for cross-drive links)."""
    c = lib.conn()
    ensure_schema(c)
    out = []
    if content_key:
        out += [dict(r) for r in c.execute(
            "SELECT p.id, p.path, o.orig_path FROM photos p LEFT JOIN origins o ON o.photo_id=p.id"
            " WHERE o.content_key=? OR p.content_key=?", (content_key, content_key))]
    if filename and not out:
        out += [dict(r) for r in c.execute(
            "SELECT p.id, p.path, o.orig_path FROM photos p LEFT JOIN origins o ON o.photo_id=p.id"
            " WHERE o.orig_filename=? COLLATE NOCASE OR p.filename=? COLLATE NOCASE", (filename, filename))]
    return out
