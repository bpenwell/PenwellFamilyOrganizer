"""Tag a whole set of look-alikes at once (Duplicates › "Tag all 16", web/together.js): pages of a diary look the same to the
app but aren't duplicates, and share their tags, date, event and story.

`server.tag_together` makes the changes, the same way as for one photo; this module remembers what the photos had before, so that all of it
is one Undo. That is kept in memory only: on the drive it would still name a photo that was hidden later."""
from __future__ import annotations

import itertools
import threading

from . import datefix
from .catalog import Library

KEEP = 20  # the last changes that can still be undone
_runs: dict[int, dict] = {}
_ids = itertools.count(1)
_lock = threading.Lock()

# what a change can touch of a photo: table -> (column with the photo's id, the rest of its key, the other columns)
TABLES = {
    "photo_tags": ("photo_id", ("tag_id",), ("source", "confidence", "status", "note", "updated_at")),
    "photo_dates": ("photo_id", ("day",), ()),
    "date_fixes": ("photo_id", (), ("taken_at", "fixed_at", "prev_taken_at", "prev_source", "prev_more")),
    "photos": ("id", (), ("taken_at", "date_source", "event_id")),
}


def live(lib: Library, ids) -> list[int]:
    """The ones of `ids` that are still in the library, in the order they came."""
    c = lib.conn()
    return [i for i in dict.fromkeys(int(i) for i in ids)
            if c.execute("SELECT 1 FROM photos WHERE id=? AND status NOT IN ('missing','archived')", (i,)).fetchone()]


def _rows(c, ids: list[int]) -> dict:
    out = {}
    for table, (pid, more, rest) in TABLES.items():
        key = (pid, *more)
        for i in ids:
            for r in c.execute(f"SELECT {', '.join(key + rest)} FROM {table} WHERE {pid}=?", (i,)):
                out[(table, *r[:len(key)])] = tuple(r[len(key):])
    return out


class Before:
    """What the photos had. Made before the change; `keep` afterwards remembers what became different."""

    def __init__(self, lib: Library, ids: list[int]):
        c = lib.conn()
        datefix.ensure_schema(c)
        self.lib_dir, self.ids, self.rows = lib.lib_dir, ids, _rows(c, ids)
        self.tags = {r[0] for r in c.execute("SELECT id FROM tags")}
        self.people = {r[0] for r in c.execute("SELECT name FROM people")}
        self.events = {r["id"]: (r["source"], r["status"]) for r in c.execute("SELECT id, source, status FROM events")}

    def keep(self, lib: Library, stories: list[int], hidden: str | None) -> int:
        c = lib.conn()
        after = _rows(c, self.ids)
        changed = {k: (self.rows.get(k), after.get(k)) for k in self.rows.keys() | after.keys() if self.rows.get(k) != after.get(k)}
        events = {}  # the ones the photos came from or went to: how each was, None for a new one
        for (table, *_), (was, is_) in changed.items():
            if table == "photos":
                events.update({e: self.events.get(e) for e in (was[2], is_[2]) if e})
        run = {"lib_dir": self.lib_dir, "ids": self.ids, "changed": changed, "events": events, "stories": stories, "hidden": hidden,
               "tags": [r[0] for r in c.execute("SELECT id FROM tags") if r[0] not in self.tags],
               "people": [r[0] for r in c.execute("SELECT name FROM people") if r[0] not in self.people]}
        with _lock:
            n = next(_ids)
            _runs[n] = run
            for old in sorted(_runs)[:-KEEP]:
                del _runs[old]
        return n


def undo(lib: Library, n: int) -> dict | None:
    """Puts everything of one change back, apart from what somebody changed again since. None: it can't be undone any more."""
    from .scanner import _event_span

    with _lock:
        run = _runs.get(n)
        if not run or run["lib_dir"] != lib.lib_dir:
            return None
        del _runs[n]
    c = lib.conn()
    here = _rows(c, run["ids"])
    dated = []
    for key, (was, is_) in run["changed"].items():
        table, i, *more = key
        pid, names, rest = TABLES[table]
        if here.get(key) != is_ or ("photos", i) not in here:
            continue
        cols = (pid, *names)
        if table == "photos":
            c.execute("UPDATE photos SET taken_at=?, date_source=?, event_id=? WHERE id=?", (*was, i))
            if was[:2] != is_[:2]:
                dated.append(i)
        elif was is None:
            c.execute(f"DELETE FROM {table} WHERE {' AND '.join(x + '=?' for x in cols)}", (i, *more))
        else:
            c.execute(f"INSERT OR REPLACE INTO {table}({', '.join(cols + rest)}) VALUES ({','.join('?' * len(cols + rest))})", (i, *more, *was))
    c.executemany("DELETE FROM stories WHERE id=?", [(s,) for s in run["stories"]])
    for eid, was in run["events"].items():
        _event_span(c, eid)
        if was is None:
            c.execute("DELETE FROM events WHERE id=? AND photo_count=0", (eid,))
        else:
            c.execute("UPDATE events SET source=?, status=? WHERE id=?", (*was, eid))
    # names that were new with this change (perhaps a typing mistake) don't stay in the lists
    c.executemany("DELETE FROM tags WHERE id=? AND id NOT IN (SELECT tag_id FROM photo_tags)", [(t,) for t in run["tags"]])
    c.executemany("DELETE FROM people WHERE name=? AND birth_date IS NULL AND aliases IS NULL AND notes IS NULL"
                  " AND name NOT IN (SELECT name FROM tags WHERE grp='People')", [(p,) for p in run["people"]])
    c.commit()
    if run["stories"]:
        lib.export_stories()
    return {"ids": run["ids"], "dated": dated, "hidden": run["hidden"]}
