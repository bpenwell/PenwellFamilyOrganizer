"""Events that hold photos from different times (the panel on top of Events, web/splitevents.js): `look` shows how each would be split,
`split` does it (`scanner.regroup_events`) and `undo` puts all of it back. No photo file is touched, only which event a photo is in.

What `undo` needs is kept in memory only, like together.py: on the drive it would still name a photo that was hidden later."""
from __future__ import annotations

import itertools
import threading

from .catalog import Library
from .scanner import _event_span, regroup_events

KEEP = 5  # the last splits that can still be undone
_runs: dict[int, dict] = {}
_ids = itertools.count(1)
_lock = threading.Lock()


def look(lib: Library) -> dict:
    report = regroup_events(lib)
    report["events"].sort(key=lambda e: -sum(p["count"] for p in e["parts"] if not p["stays"]))  # the most to gain first
    return report


def split(lib: Library, ids=None) -> dict:
    """Split these events (none given: every one `look` lists)."""
    journal: list[dict] = []
    report = regroup_events(lib, apply=True, only=None if ids is None else {int(i) for i in ids}, journal=journal)
    if journal:
        with _lock:
            report["run"] = next(_ids)
            _runs[report["run"]] = {"lib_dir": lib.lib_dir, "events": journal}
            for old in sorted(_runs)[:-KEEP]:
                del _runs[old]
    return report


def undo(lib: Library, run: int) -> dict | None:
    """Puts the photos back in the event they came from, with the tags the AI gave it. An event that somebody, or the AI, named
    since stays as it is (`left` counts those). None: it can't be undone any more."""
    with _lock:
        r = _runs.get(run)
        if not r or r["lib_dir"] != lib.lib_dir:
            return None
        del _runs[run]
    c = lib.conn()
    back = left = 0
    for e in r["events"]:
        old = c.execute("SELECT name, place, status FROM events WHERE id=?", (e["event"],)).fetchone()
        same = old is not None and tuple(old) == tuple(e["was"])
        moved: set[int] = set()
        kept = False
        for new, photos in e["made"]:
            ev = c.execute("SELECT name, place, status FROM events WHERE id=?", (new,)).fetchone()
            told = c.execute("SELECT 1 FROM stories WHERE target='event' AND target_key=?", (str(new),)).fetchone()
            if not same or ev is None or tuple(ev) != (None, None, "untagged") or told:
                kept = True
                continue
            for i in photos:  # one that somebody put in another event since stays there
                if c.execute("UPDATE photos SET event_id=? WHERE id=? AND event_id=?", (e["event"], i, new)).rowcount:
                    moved.add(i)
            if c.execute("SELECT 1 FROM photos WHERE event_id=?", (new,)).fetchone():
                _event_span(c, new)  # photos that came in since
            else:
                c.execute("DELETE FROM events WHERE id=?", (new,))
        for t in e["tags"]:
            if t[0] in moved:  # a tag somebody set on the photo since goes before the AI's
                c.execute("INSERT OR IGNORE INTO photo_tags(photo_id, tag_id, source, confidence, status, note, updated_at)"
                          " SELECT ?,?,?,?,?,?,? WHERE EXISTS (SELECT 1 FROM tags WHERE id=?)", (*t, t[1]))
        if moved:
            _event_span(c, e["event"])
        left += kept
        back += not kept
    c.commit()
    return {"events": back, "left": left}


def keep_together(lib: Library, event: int, on: bool = True) -> None:
    """ "Keep together": this event is never offered to be split again."""
    c = lib.conn()
    c.execute("UPDATE events SET keep_whole=? WHERE id=?", (int(on), event))
    c.commit()
