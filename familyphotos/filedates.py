"""The date a phone or camera wrote inside a photo or video, against the date the library shows for it (Manage › Dates, web/filedates.js).

A photo can be here under the wrong date although its file knows better: an import that went by the phone's list of files (photos put on a new phone
all have that day), a folder's name, a file name, or a video that was saved again. `Check` reads every photo and video whose date isn't
from its own file and keeps what it finds in `file_dates`. Files are only read, and no date changes until somebody presses the button (`use`). Then the
photos move to the folders of their new dates like any other fixed date, and `undo` gives them the date they had.

The date in the file goes before a folder's name. The exception is one that may be the day a print was scanned or a picture was edited
(`metadata.read_metadata`'s doubt): it's offered without a tick, unless the photo came from a phone, where nobody gave the folder its name.
A date somebody set by hand is never offered another one.
"""
from __future__ import annotations

import os
import threading

from . import datefix, diag, drives, jobs, lineage, metadata, tooearly
from .catalog import Library, now

SHOWN = 60
VERSION = 1  # raise it when metadata.py learns to read more dates: every photo is looked at again
LIVE = "p.status NOT IN ('missing','archived') AND p.kind IN ('photo','video')"
# "exif" and "xmp" came out of the file itself. "video" did too, but older versions read the day of the export in some
ASKED = f"{LIVE} AND COALESCE(p.date_source,'') NOT IN ('user','exif','xmp')"
LEFT = (f" FROM photos p LEFT JOIN file_dates d ON d.photo_id=p.id WHERE {ASKED}"
        f" AND (d.photo_id IS NULL OR d.version<{VERSION} OR COALESCE(d.quick_hash,'')!=COALESCE(p.quick_hash,''))")
WAITING = f" FROM file_dates d JOIN photos p ON p.id=d.photo_id WHERE d.date IS NOT NULL AND d.answer IS NULL AND {ASKED} AND substr(d.date,1,10)!=substr(COALESCE(p.taken_at,''),1,10)"

SCHEMA = """
CREATE TABLE IF NOT EXISTS file_dates (
    photo_id INTEGER PRIMARY KEY REFERENCES photos(id) ON DELETE CASCADE,
    quick_hash TEXT, version INTEGER,
    date TEXT, source TEXT,             -- what the file says; NULL: nothing, or what the library has already
    sure INTEGER,
    answer TEXT,                        -- 'no': keep the date it has; 'used'
    was_at TEXT, was_source TEXT,       -- the date it had before 'used'
    used_at TEXT
);
"""


def ensure_schema(c) -> None:
    c.executescript(SCHEMA)


def to_check(lib: Library) -> int:
    return lib.conn().execute("SELECT COUNT(*)" + LEFT).fetchone()[0]


def waiting(lib: Library) -> int:
    return lib.conn().execute("SELECT COUNT(*)" + WAITING).fetchone()[0]


def _from_phones(c) -> set[str]:
    """Where photos from a phone were first put: the app named those folders, so their names say nothing."""
    if not c.execute("SELECT 1 FROM sqlite_master WHERE name='phone_imports'").fetchone():
        return set()
    return {r[0] for r in c.execute("SELECT path FROM phone_imports WHERE outcome='added' AND path IS NOT NULL AND device NOT LIKE 'drive:%'")}


class Check:
    """Background: reads the dates inside the files. What was read stays, so a check that was stopped goes on where it was."""

    def __init__(self, lib: Library, busy=lambda: False):
        self.lib = Library(lib.drive_root, lib.lib_dir)
        self.stop = threading.Event()
        self.ctl = jobs.Job("filedates", "Reading the dates in your files", stop=self.stop, unit="photos", busy=busy)
        self.found = 0
        self.unread = 0
        self.error_id = None
        self.thread = threading.Thread(target=self._run, name="file-dates", daemon=True)

    def start(self) -> "Check":
        jobs.register(self.ctl)
        self.thread.start()
        return self

    def running(self) -> bool:
        return self.thread.is_alive()

    def status(self) -> dict:
        return {**self.ctl.status(), "found": self.found, "unread": self.unread, "error_id": self.error_id}

    def _run(self) -> None:
        try:
            self._look()
            self.ctl.finish("done")
        except jobs.Stopped:
            self.ctl.finish("stopped", "Stopped")
        except Exception as e:  # noqa: BLE001
            self.error_id = diag.record("Reading the dates in the files", e)
            self.ctl.finish("failed", diag.plain(e))
        finally:
            self.lib.close()

    def _look(self) -> None:
        lib, c = self.lib, self.lib.conn()
        lineage.ensure_schema(c)
        ids = [r[0] for r in c.execute("SELECT p.id" + LEFT + " ORDER BY p.path")]
        phoned = _from_phones(c)
        self.ctl.progress(0, len(ids))

        def read(pid: int):
            if not self.ctl.checkpoint():
                return None
            r = lib.conn().execute("SELECT p.*, COALESCE(o.orig_path, p.path) first FROM photos p LEFT JOIN origins o ON o.photo_id=p.id WHERE p.id=?", (pid,)).fetchone()
            if r is None:
                return None
            path = lib.abs_path(r["path"])
            if not os.path.isfile(path):
                return r, None
            return r, metadata.read_metadata(path, r["first"])["embedded"] or ()

        for n, got in enumerate(jobs.prefetch(read, ids, self.ctl, workers=4 if drives.spins(lib.drive_root) is False else 1), 1):
            self.ctl.check()
            if got and got[1] is None:
                if not os.path.isdir(lib.lib_dir):
                    raise OSError("the photo drive is gone")
                self.unread += 1  # it was moved meanwhile, or is gone: looked at the next time
            elif got:
                self._keep(c, *got, phoned)
            self.ctl.progress(n)

    def _keep(self, c, r, inside: tuple, phoned: set[str]) -> None:
        when, source, doubt = inside or (None, None, "clock")
        if doubt == "clock" or (when or "")[:10] == (r["taken_at"] or "")[:10]:
            when = source = None
        if when and doubt and (r["taken_at"] or "9") <= when:
            when = source = None  # maybe the day it was scanned or edited, and later than what is known: no better
        sure = bool(when) and (not doubt or (doubt == "edit" and r["first"] in phoned)) and not tooearly.who(c, r["id"], when)
        c.execute("INSERT OR REPLACE INTO file_dates(photo_id, quick_hash, version, date, source, sure) SELECT id,?,?,?,?,? FROM photos WHERE id=?",
                  (r["quick_hash"], VERSION, when, source, int(sure), r["id"]))
        c.commit()
        self.found += bool(when)


# --------------------------------------------------------------------------- the list on the Dates page
def listing(lib: Library, limit: int = SHOWN) -> dict:
    c = lib.conn()
    total, sure = c.execute("SELECT COUNT(*), COALESCE(SUM(d.sure),0)" + WAITING).fetchone()
    photos = [{**dict(r), "sure": bool(r["sure"]), "label": datefix.describe_typed(r["date"][:10]), "early": [x["name"] for x in tooearly.who(c, r["id"], r["date"])]}
              for r in c.execute("SELECT p.id, p.filename, p.path, p.thumb, p.kind, p.taken_at, p.date_source, d.date, d.sure" + WAITING +
                                 " ORDER BY d.sure DESC, p.folder, p.filename LIMIT ?", (limit,)).fetchall()]
    used = c.execute(f"SELECT COUNT(*) FROM file_dates d JOIN photos p ON p.id=d.photo_id WHERE d.answer='used' AND p.taken_at=d.date AND {LIVE}").fetchone()[0]
    return {"waiting": total, "sure": sure, "photos": photos, "used": used}


def _regroup(lib: Library, c, ids: list[int]) -> None:
    """Photos of many years that came in on one day were one event."""
    from .scanner import _event_span, regroup_events

    events = {r[0] for i in ids for r in c.execute("SELECT event_id FROM photos WHERE id=? AND event_id IS NOT NULL", (i,))}
    for e in events:
        _event_span(c, e)
    c.commit()
    regroup_events(lib, apply=True, only=events)


def use(lib: Library, ids=None) -> list[int]:
    """These photos get the date in their file (no ids: every one that is sure)."""
    c = lib.conn()
    want = None if ids is None else set(ids)
    rows = [r for r in c.execute("SELECT p.id, p.taken_at, p.date_source, d.date, d.source, d.sure" + WAITING).fetchall()
            if (r["sure"] if want is None else r["id"] in want)]
    at = now()
    for r in rows:
        # one the app wasn't sure of is from now on what somebody said
        c.execute("UPDATE photos SET taken_at=?, date_source=? WHERE id=?", (r["date"], "user" if r["source"] == "suspect" else r["source"], r["id"]))
        c.execute("UPDATE file_dates SET answer='used', was_at=?, was_source=?, used_at=? WHERE photo_id=?", (r["taken_at"], r["date_source"], at, r["id"]))
    c.commit()
    done = [r["id"] for r in rows]
    _regroup(lib, c, done)
    return done


def undo(lib: Library, ids=None) -> list[int]:
    """The dates these photos had before (no ids: all of them). One that got yet another date since keeps that."""
    c = lib.conn()
    want = None if ids is None else set(ids)
    rows = [r for r in c.execute("SELECT p.id, d.was_at, d.was_source FROM file_dates d JOIN photos p ON p.id=d.photo_id"
                                 f" WHERE d.answer='used' AND p.taken_at=d.date AND {LIVE}").fetchall() if want is None or r["id"] in want]
    for r in rows:
        c.execute("UPDATE photos SET taken_at=?, date_source=? WHERE id=?", (r["was_at"], r["was_source"], r["id"]))
        c.execute("UPDATE file_dates SET answer=NULL WHERE photo_id=?", (r["id"],))
    c.commit()
    done = [r["id"] for r in rows]
    _regroup(lib, c, done)
    return done


def dismiss(lib: Library, ids) -> int:
    c = lib.conn()
    n = c.executemany("UPDATE file_dates SET answer='no' WHERE photo_id=? AND answer IS NULL", [(int(i),) for i in ids]).rowcount
    c.commit()
    return n
