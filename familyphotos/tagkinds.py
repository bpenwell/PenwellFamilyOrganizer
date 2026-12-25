"""The kinds of tag, and carrying tags of a kind that is gone over into the one that took its place.

There were three kinds for "what was going on": Events, Occasions and Activities. Nobody could tell them apart, so Occasions
became part of Events. Two are left:

* **Events**: what was going on (Christmas, a birthday, a trip, a game). If it would go on a calendar, it's an event.
* **Activities**: what people are doing in the photo (swimming, opening presents).

Old kinds keep arriving for good: from tag files, photo files, another drive's library, hidden photos, a spare copy of the
catalog, or an older version of the app on the same drive. `kind` renames them on their way in, and `fold_old_kinds` runs
whenever a catalog is opened (one look in an index when there is nothing to do).
"""
from __future__ import annotations

import json
import sqlite3

from . import diag

KINDS = ("People", "Pets", "Places", "Events", "Activities", "Things", "Setting", "Keywords")
MERGED = {"Occasions": "Events"}  # a kind that is gone -> the kind its tags are now


def kind(grp: str) -> str:
    return MERGED.get(grp, grp)


def rank(r) -> tuple:
    """Which of two tags with the same name on one photo stays: the family's word first, then kept before unsure before "not this"."""
    return (r["source"] == "user", {"ok": 2, "review": 1}.get(r["status"], 0), r["confidence"] or 0)


def fold_old_kinds(c: sqlite3.Connection) -> int:
    """Move the tags of kinds that are gone. All of it is saved, or nothing. A catalog that is busy or can't be written stays as
    it is until it's opened the next time. Returns how many tags moved."""
    old_kinds = ",".join("?" * len(MERGED))
    look = f"SELECT id, grp, name FROM tags WHERE grp IN ({old_kinds})"
    try:
        if c.execute(look + " LIMIT 1", list(MERGED)).fetchone() is None:
            return 0
        c.execute("PRAGMA busy_timeout = 3000")  # somebody else is saving: opening the library doesn't wait long for this
        c.execute("BEGIN IMMEDIATE")
        rows = c.execute(look, list(MERGED)).fetchall()
        joined: dict[int, int] = {}  # tags whose name the new kind has already: old id -> the id that stays
        for r in rows:
            to = MERGED[r["grp"]]
            same = c.execute("SELECT id FROM tags WHERE grp=? AND name=? COLLATE NOCASE", (to, r["name"])).fetchone()
            if same is None:
                c.execute("UPDATE tags SET grp=? WHERE id=?", (to, r["id"]))  # keeps its id, so everything about it still fits
            else:
                joined[r["id"]] = same["id"]
        for old, new in joined.items():
            _join(c, old, new)
        have = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if joined:
            _follow(c, have, joined)
        if "merge_differs" in have:  # "Compare them": these name the kind in words
            for old, new in MERGED.items():
                mine = "kind='tag' AND json_extract(data, '$.grp')=?"
                c.execute("UPDATE OR IGNORE merge_differs SET data=json_set(data, '$.grp', ?), what=? || substr(what, ?)"
                          f" WHERE {mine}", (new, new.lower(), len(old) + 1, old))
                c.execute(f"DELETE FROM merge_differs WHERE {mine}", (old,))  # the same question about the same tag, asked already
        c.commit()
        return len(rows)
    except (sqlite3.DatabaseError, ValueError, KeyError, TypeError) as e:  # never a reason not to open the library
        if c.in_transaction:
            c.rollback()
        if not isinstance(e, sqlite3.OperationalError):
            diag.record("Joining old kinds of tags", e)
        return 0
    finally:
        c.execute("PRAGMA busy_timeout = 30000")  # as Library.conn opened it


def _join(c: sqlite3.Connection, old: int, new: int) -> None:
    """Two tags become one. A photo that has both keeps the one that says more (`rank`)."""
    for r in c.execute("SELECT * FROM photo_tags WHERE tag_id=?", (old,)).fetchall():
        there = c.execute("SELECT * FROM photo_tags WHERE photo_id=? AND tag_id=?", (r["photo_id"], new)).fetchone()
        if there is None or rank(r) > rank(there):
            c.execute("INSERT OR REPLACE INTO photo_tags(photo_id, tag_id, source, confidence, status, note, updated_at)"
                      " VALUES (?,?,?,?,?,?,?)",
                      (r["photo_id"], new, r["source"], r["confidence"], r["status"], r["note"], r["updated_at"]))
    c.execute("DELETE FROM photo_tags WHERE tag_id=?", (old,))
    c.execute("DELETE FROM tags WHERE id=?", (old,))


def _follow(c: sqlite3.Connection, have: set[str], joined: dict[int, int]) -> None:
    """What was noted about a tag by its number (to undo something, or to put a photo back) follows it to the new number."""
    pairs = [(new, old) for old, new in joined.items()]
    if "tag_undo" in have:
        c.executemany("UPDATE OR IGNORE tag_undo SET tag_id=? WHERE tag_id=?", pairs)
        c.executemany("DELETE FROM tag_undo WHERE tag_id=?", [(old,) for old in joined])
    if "tag_rename_undo" in have:
        c.executemany("UPDATE tag_rename_undo SET old_tag_id=? WHERE old_tag_id=?", pairs)
        c.executemany("UPDATE tag_rename_undo SET new_tag_id=? WHERE new_tag_id=?", pairs)
        c.execute("DELETE FROM tag_rename_undo WHERE old_tag_id=new_tag_id")  # "it's an event, not an occasion": nothing left to undo
    if "merge_undo" in have:
        for r in c.execute("SELECT id, data FROM merge_undo WHERE op IN ('tag','new_tag')").fetchall():
            x = json.loads(r["data"])
            if x.get("tag") in joined:
                c.execute("UPDATE merge_undo SET data=? WHERE id=?", (json.dumps({**x, "tag": joined[x["tag"]]}), r["id"]))
    if "deleted_files" in have:
        for r in c.execute("SELECT id, tags_json FROM deleted_files WHERE tags_json IS NOT NULL").fetchall():
            tags = json.loads(r["tags_json"])
            if any(t["tag_id"] in joined for t in tags):
                best: dict[int, dict] = {}
                for t in tags:
                    t = {**t, "tag_id": joined.get(t["tag_id"], t["tag_id"])}
                    if t["tag_id"] not in best or rank(t) > rank(best[t["tag_id"]]):
                        best[t["tag_id"]] = t
                c.execute("UPDATE deleted_files SET tags_json=? WHERE id=?", (json.dumps(list(best.values())), r["id"]))
