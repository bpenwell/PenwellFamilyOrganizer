"""What happens to photos right after Import from phone put them on the drive: they show up under their years and are
sorted into the family's folders, without anyone pressing anything (the family asked for this).

`phones.py` saves each file into "From phones/<phone>/<month>/" and notes it here (`queue`). Then the app
(`server._settle`) does, in this order:

1. a scan of just those folders: dates, previews, events, and the name of the phone as a tag (`tag_phones`). `fix_dates` runs before the events are made: a picture without
   a date of its own (a screenshot, a saved message) gets the date the phone had for it, instead of 1 January;
2. `sort_plan`: the same plan file as Sort photos, for these photos only, with the layout picked there
   (or its first choice: year, then month). `reorganize.Reorganizer` applies it, with its undo file, so an import can be
   put back from that page like any other sorting;
3. `done`: the photos leave the queue, and faces are looked for.

A photo whose date is fixed by hand goes the same way: `follow_dates` puts it in the queue and it moves to the folder of its
new date (`server._dates_changed`). `names_again` reads dates from file and folder names once more after an update.

The queue is in the catalog, so an import the app was closed in the middle of is finished the next time the drive opens.
Without it such photos were on the drive, but in no year, and the phone was told they were here already.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta

from . import lineage, metadata, ownfolders, reorganize
from .catalog import Library, now

FRESH = timedelta(days=2)  # a phone's date this close to the import may only be the day it was sent
_READY: set[str] = set()


def ensure_schema(c, db_path: str = "") -> None:
    if db_path and db_path in _READY:
        return
    if not c.execute("SELECT 1 FROM sqlite_master WHERE name='to_sort'").fetchone():
        c.execute("CREATE TABLE IF NOT EXISTS to_sort (path TEXT PRIMARY KEY)")
        if c.execute("SELECT 1 FROM sqlite_master WHERE name='phone_imports'").fetchone():
            # what earlier versions imported and nobody moved since: those photos get the same treatment once
            c.execute("INSERT OR IGNORE INTO to_sort SELECT path FROM phone_imports WHERE outcome='added'"
                      " AND path IS NOT NULL")
            if c.execute("SELECT 1 FROM sqlite_master WHERE name='origins'").fetchone():
                c.execute("DELETE FROM to_sort WHERE path IN (SELECT orig_path FROM origins)")
        c.commit()
    if db_path:
        _READY.add(db_path)


def queue(c, path: str) -> None:
    """A photo or video an import just saved (the caller commits)."""
    if metadata.kind_for(path) in ("photo", "video"):
        c.execute("INSERT OR IGNORE INTO to_sort(path) VALUES (?)", (path,))


def pending(lib: Library) -> list[str]:
    c = lib.conn()
    ensure_schema(c, lib.db_path)
    return [r[0] for r in c.execute("SELECT path FROM to_sort ORDER BY path")]


def in_library(lib: Library, path: str) -> bool:
    return lib.conn().execute("SELECT 1 FROM photos WHERE path=?", (path,)).fetchone() is not None


def done(lib: Library, paths: list[str]) -> None:
    c = lib.conn()
    c.executemany("DELETE FROM to_sort WHERE path=?", [(p,) for p in paths])
    c.commit()


def folders_of(paths: list[str]) -> list[str]:
    return sorted({p.rpartition("/")[0] for p in paths})


def fix_dates(lib: Library) -> int:
    """Imported photos without a date of their own: the import folder's name only says the month, which the scan reads as
    its first day. The phone's date is on the file (`Placer.place`). It counts as sure when it is clearly older than the
    import (`phone`); a date from the day of the import may just be when it was sent, so that stays approximate. A date inside the
    file that may be the day it was edited or scanned is still better than a later one from the phone: nobody named that folder."""
    c = lib.conn()
    ensure_schema(c, lib.db_path)
    rows = c.execute("SELECT p.id, p.path, p.event_id, p.date_source, MIN(i.at) at FROM to_sort q JOIN photos p ON p.path=q.path"
                     " JOIN phone_imports i ON i.path=q.path AND i.outcome='added'"
                     " WHERE p.date_source IN ('folder','file','suspect') AND i.device NOT LIKE 'drive:%' GROUP BY p.id").fetchall()
    n, events = 0, set()
    for r in rows:
        try:
            taken, scanned = datetime.fromtimestamp(os.path.getmtime(lib.abs_path(r["path"]))), False
            fresh = datetime.fromisoformat(r["at"]) - FRESH
            sure = taken < fresh and taken.year >= 1990
            inside, _, doubt = metadata.read_metadata(lib.abs_path(r["path"]), r["path"])["embedded"] or (None, None, "clock")
            if doubt != "clock" and (inside := datetime.fromisoformat(inside)) < min(taken, fresh):
                taken, sure, scanned = inside, doubt != "scan", doubt == "scan"
            elif r["date_source"] == "suspect" and not sure:
                continue
        except (OSError, ValueError, OverflowError, TypeError):
            continue
        c.execute("UPDATE photos SET taken_at=?, date_source=? WHERE id=? AND date_source IN ('folder','file','suspect')",
                  (taken.isoformat(timespec="seconds"), "phone" if sure else "suspect" if scanned else "file", r["id"]))
        n += 1
        if r["event_id"]:
            events.add(r["event_id"])
    if events:
        from .scanner import _event_span

        for e in events:
            _event_span(c, e)
    c.commit()
    return n


def tag_phones(lib: Library) -> int:
    """Photos from a phone that somebody gave a name ("Mom's phone") keep that name as a tag, so they can be found by it."""
    from . import phones

    c = lib.conn()
    ensure_schema(c, lib.db_path)
    if not c.execute("SELECT 1 FROM sqlite_master WHERE name='phone_imports'").fetchone():
        return 0
    rows = c.execute("SELECT DISTINCT p.id, i.device FROM to_sort q JOIN photos p ON p.path=q.path JOIN phone_imports i ON i.path=q.path"
                     " AND i.outcome='added' WHERE i.device LIKE 'wifi:%'").fetchall()
    named = phones.phone_names(lib)
    n = 0
    for pid, device in rows:
        if device in named:
            n += c.execute("INSERT OR IGNORE INTO photo_tags(photo_id, tag_id, source, confidence, status, note, updated_at)"
                           " VALUES (?,?,'file',1.0,'ok','phone',?)", (pid, lib.tag_id("Keywords", named[device]), now())).rowcount
    c.commit()
    return n


def before_events(lib: Library) -> None:
    fix_dates(lib)
    tag_phones(lib)


def follow_dates(lib: Library, ids: list[int]) -> list[str]:
    """These photos got another date: put the ones in sorted folders in the queue, so the file follows. A library that
    was never sorted keeps its own folders."""
    if reorganize.can_apply(lib) or not ids:
        return []
    c = lib.conn()
    ensure_schema(c, lib.db_path)
    o = {**reorganize.default_options(), **(reorganize.saved_options(lib) or {})}
    places, out = ownfolders.Places(lib), []
    for pid in ids:
        r = c.execute("SELECT path FROM photos WHERE id=? AND status NOT IN ('missing','archived')", (pid,)).fetchone()
        mine = places.own(r["path"].rpartition("/")[0]) if r else None
        if mine and not mine["layout"]:
            continue  # in a folder of its own, which doesn't go by date
        if r and (mine or o.get("applied") or r["path"].lower().startswith(o["dest"].lower() + "/")):
            out.append(r["path"])
            queue(c, r["path"])
    c.commit()
    return out


NAMES_VERSION = "2"  # raise it when metadata.named_date learns another way to write a date (2: the 1024 of a small copy isn't October 24)


def names_again(lib: Library) -> int:
    """Once after an update that reads more dates from names: photos without a sure date whose file or folder is named after one
    ("July 4 1994.jpg", "1994-07 Lake") get it, and those under "Date unknown" are queued to move out of there. Photos whose number
    and width were taken for a date ("DSC_1959_1024.jpg") get the next best one, and move along with it."""
    c = lib.conn()
    ensure_schema(c, lib.db_path)
    if lib.meta_get("names_read", "") == NAMES_VERSION:
        return 0
    lineage.ensure_schema(c)
    phoned = set()
    if c.execute("SELECT 1 FROM sqlite_master WHERE name='phone_imports'").fetchone():
        phoned = {r[0] for r in c.execute("SELECT path FROM phone_imports WHERE outcome='added' AND device NOT LIKE 'drive:%'")}
    latest = (datetime.now() + FRESH).isoformat(timespec="seconds")
    found = []
    for r in c.execute("SELECT p.id, p.taken_at, p.date_source, COALESCE(o.orig_path, p.path) path FROM photos p LEFT JOIN origins o"
                       " ON o.photo_id=p.id WHERE p.date_source IN ('folder','suspect','file') AND p.status NOT IN ('missing','archived')"):
        taken, source = metadata.date_from_filename(r["path"]), "filename"
        if not taken:
            day = None if r["path"] in phoned else metadata.folder_date(r["path"].rpartition("/")[0])
            taken, source = metadata._iso_day(*day) if day else None, "folder"
        if taken and taken <= latest and (taken, source) != (r["taken_at"], r["date_source"]):
            found.append((taken, source, r["id"]))
    misread = []
    for r in c.execute("SELECT p.id, p.path, p.taken_at, COALESCE(o.orig_path, p.path) orig_path FROM photos p LEFT JOIN origins o ON o.photo_id=p.id"
                       " WHERE p.date_source='filename' AND p.taken_at LIKE '____-10-24T%' AND p.status NOT IN ('missing','archived')").fetchall():
        stem = os.path.splitext(r["orig_path"].rpartition("/")[2])[0]
        if metadata.WIDTH_IN_NAME.search(stem) and metadata.date_from_filename(r["orig_path"]) != r["taken_at"]:
            info = metadata.read_metadata(lib.abs_path(r["path"]), r["orig_path"])  # the folder it was in first: now it's in one named after the wrong year
            if info["taken_at"]:
                misread.append((info["taken_at"], info["date_source"], r["id"]))
    found += misread
    for taken, source, pid in found:
        c.execute("UPDATE photos SET taken_at=?, date_source=? WHERE id=? AND date_source IN ('folder','suspect','file','filename')", (taken, source, pid))
    c.commit()
    if found:
        from .scanner import _event_span

        qs = {r[0] for _, _, pid in found for r in c.execute("SELECT event_id FROM photos WHERE id=? AND event_id IS NOT NULL", (pid,))}
        for e in qs:
            _event_span(c, e)
        c.commit()
    o = {**reorganize.default_options(), **(reorganize.saved_options(lib) or {})}
    unknown = f"{o['dest']}/{reorganize.NO_DATE}/".lower()
    follow_dates(lib, [r[0] for r in c.execute("SELECT id, path FROM photos WHERE status NOT IN ('missing','archived')").fetchall()
                       if r[1].lower().startswith(unknown)] + [pid for _, _, pid in misread])
    lib.meta_set("names_read", NAMES_VERSION)
    return len(found)


def sort_plan(lib: Library, paths: list[str], quiet: bool = False) -> dict | None:
    """The moves for these photos, with the layout the family picked. None: nothing to move."""
    if reorganize.can_apply(lib):
        return None
    c = lib.conn()
    ids = {r[0] for p in paths for r in c.execute("SELECT id FROM photos WHERE path=?", (p,))}
    if not ids:
        return None
    try:
        p = reorganize.plan(lib, reorganize.saved_options(lib), ids=ids, quiet=quiet)
    except reorganize.CantReorganize:  # the main folder was marked as work or private: they stay where they came in
        return None
    return p if p["moves"] else None


def would_move(lib: Library, paths: list[str]) -> set[str]:
    """Which of these photos aren't in the folder the layout has for them. Nothing is written."""
    if reorganize.can_apply(lib):
        return set()
    ids = {r[0] for p in paths for r in lib.conn().execute("SELECT id FROM photos WHERE path=?", (p,))}
    try:
        return {m["from"] for m in reorganize.plan(lib, reorganize.saved_options(lib), ids=ids, write=False)["moves"]} if ids else set()
    except reorganize.CantReorganize:
        return set()


def shown(lib: Library, paths: list[str], since: str) -> dict:
    """Where an import's photos are now, for its finish screen: how many in each year (`about`: how many of those
    dates are a guess), how many can't be shown, and the moment the first was added (`search`'s `since`)."""
    c = lib.conn()
    years: dict[str, dict] = {}
    n = hidden = 0
    first = None
    for path in dict.fromkeys(paths):
        r = c.execute("SELECT taken_at, date_source, added_at FROM photos WHERE path=? AND status NOT IN ('missing','archived')",
                      (path,)).fetchone()
        if r is None:
            hidden += metadata.kind_for(path) == "photo"  # a video without a row is a Live Photo's clip
            continue
        n += 1
        y = years.setdefault((r["taken_at"] or "")[:4], {"n": 0, "about": 0})
        y["n"] += 1
        y["about"] += r["date_source"] in metadata.UNCERTAIN_SOURCES
        if r["added_at"] and r["added_at"] >= since and (first is None or r["added_at"] < first):
            first = r["added_at"]
    return {"shown": n, "not_shown": hidden, "since": first,
            "years": [{"y": y, **v} for y, v in sorted(years.items(), reverse=True)]}
