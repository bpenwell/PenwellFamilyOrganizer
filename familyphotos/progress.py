"""Manage › Progress: what was done on this drive so far, led by the people who can be found now (web/progress.js).

What was done is counted from what the catalog keeps anyway (deletes in `file_changes`, named faces, fixed dates...), so
the weeks before this page existed count too. Photos that were hidden take their rows along into the vault, so they are
in none of these numbers. For the same reason a total of the library is never saved here: a total that is one more than
the photos there would tell that one is hidden. `upto` is the last photo's id instead, and the counting happens anew.

`progress_marks` keeps how it all began, on the drive: one row when the first photos are in and one for every import
after it, with what was waiting then (`copies`, `blurry`, `face_groups`, filled in as each check finishes). It can't be worked out later.
`base` is what was done before the first row: only in a copy handed down (clone.py), which begins a record of its own.
`about` marks a beginning that was worked out afterwards, on a drive from before this existed.

"That's enough" (`set_enough`): the family decides when a step is finished, and photos that come later don't undo it.
Read-only apart from its own table and meta key."""
from __future__ import annotations

import datetime as _dt
import json

from . import growing
from .catalog import Library, now

SCHEMA = """
CREATE TABLE IF NOT EXISTS progress_marks (
    id INTEGER PRIMARY KEY, at TEXT NOT NULL, upto INTEGER NOT NULL, about INTEGER NOT NULL DEFAULT 0,
    copies INTEGER, blurry INTEGER, face_groups INTEGER, base TEXT
);
"""
TABLE = "progress_marks"
ENOUGH = "progress_enough"  # meta: {step: how many were left when they said so}
STEPS = ("screenshots", "dupes", "blurry", "naming", "events", "review", "dates", "thumbs", "deleted")  # the checklist's (web/manage.js)
WAITING = ("copies", "blurry", "face_groups")
LIVE = "status NOT IN ('missing','archived')"
PEOPLE = 6    # faces to pick from on the page
PICTURES = 5  # photos of each


def ensure_schema(c) -> None:
    c.execute(SCHEMA)


def _has(c, table: str) -> bool:
    return c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


# --------------------------------------------------------------------------- what was done
def _cleared(c) -> dict:
    """Extra copies cleared, other photos cleared, and the room that made. A photo cleared out for another one says so
    in its reason ("delete (kept 12)"), sometimes when it was archived and not again when it was deleted from there."""
    out = {"copies": 0, "photos": 0, "freed": 0}
    if not _has(c, "file_changes"):
        return out
    kept = "SELECT photo_id FROM file_changes WHERE reason LIKE '%(kept %'"
    # (one that an old version set aside and somebody put back is there again)
    gone = ("FROM file_changes f WHERE f.reason LIKE 'delete%' AND f.id=(SELECT MAX(l.id) FROM file_changes l WHERE l.photo_id=f.photo_id AND l.reason LIKE 'delete%')"
            " AND NOT EXISTS (SELECT 1 FROM photos p WHERE p.id=f.photo_id AND p.path=f.from_path)")
    n, copies = c.execute(f"SELECT COUNT(*), SUM(f.photo_id IN ({kept})) {gone}").fetchone()
    away, away_copies = c.execute(f"SELECT COUNT(*), SUM(id IN ({kept})) FROM photos WHERE status='archived'").fetchone()
    out["copies"] = (copies or 0) + (away_copies or 0)
    out["photos"] = n + away - out["copies"]
    out["freed"] = c.execute(f"SELECT SUM(o.size) FROM origins o WHERE o.photo_id IN (SELECT f.photo_id {gone})").fetchone()[0] or 0
    return out


def _done(c) -> dict:
    def one(sql: str) -> int:
        return c.execute(sql).fetchone()[0] or 0
    out = _cleared(c)
    out["people"] = one("SELECT COUNT(*) FROM tags t WHERE t.grp='People' AND EXISTS (SELECT 1 FROM photo_tags pt JOIN photos p ON p.id=pt.photo_id"
                        f" WHERE pt.tag_id=t.id AND pt.status!='rejected' AND pt.source!='file' AND p.{LIVE})")  # (not the names that came with the photos)
    out["faces"] = out["faces_app"] = 0
    if _has(c, "faces"):
        r = c.execute("SELECT SUM(f.person_source='user'), SUM(f.person_source='auto') FROM faces f JOIN photos p ON p.id=f.photo_id"
                      f" WHERE f.status='ok' AND f.person IS NOT NULL AND p.{LIVE}").fetchone()
        out["faces"], out["faces_app"] = r[0] or 0, r[1] or 0
    out["dates"] = one(f"SELECT COUNT(*) FROM photos WHERE date_source='user' AND {LIVE}")
    out["events"] = one("SELECT COUNT(*) FROM events WHERE status='confirmed' AND photo_count > 0")
    out["stories"] = one("SELECT COUNT(*) FROM stories")
    return out


def _first(c):
    return c.execute(f"SELECT * FROM {TABLE} ORDER BY id LIMIT 1").fetchone() if _has(c, TABLE) else None


def counts(lib: Library) -> dict:
    """What was done on this drive; in a copy handed down, since it was handed down."""
    c = lib.conn()
    out, first = _done(c), _first(c)
    base = json.loads(first["base"]) if first and first["base"] else {}
    return {k: max(0, n - base.get(k, 0)) for k, n in out.items()}


def worked(lib: Library) -> bool:
    """Is there anything to show yet?"""
    return any(counts(lib).values())


# --------------------------------------------------------------------------- how it began
def _last_photo(c, before: str | None = None) -> int:
    return c.execute("SELECT MAX(id) FROM photos" + (" WHERE added_at <= ?" if before else ""), (before,) if before else ()).fetchone()[0] or 0


def begin(lib: Library, about: bool = False) -> None:
    """The first photos are in. `about`: a drive that was in use before this existed; what came in on its first day counts as the start."""
    c = lib.conn()
    ensure_schema(c)
    if _first(c) or not _last_photo(c):
        return
    at, upto, info = now(), _last_photo(c), lib.info or {}
    base = json.dumps(_done(c)) if info.get("cloned_from") else None
    if about and not base:
        first = c.execute("SELECT MIN(added_at) FROM photos").fetchone()[0]
        try:
            day = _dt.datetime.fromisoformat(first) + _dt.timedelta(days=1)
            at, upto = first, _last_photo(c, day.isoformat()) or upto
        except (TypeError, ValueError):
            pass
    c.execute(f"INSERT INTO {TABLE}(at, upto, about, base) VALUES (?,?,?,?)", (at, upto, int(about and not base), base))
    c.commit()


def arrived(lib: Library) -> None:
    """Photos were added. The first ones are the start; the ones after it get a row of their own, one for a day."""
    c = lib.conn()
    ensure_schema(c)
    if not _first(c):
        begin(lib)
        return
    last, upto = c.execute(f"SELECT * FROM {TABLE} ORDER BY id DESC LIMIT 1").fetchone(), _last_photo(c)
    if upto <= last["upto"]:
        return
    if last["id"] != _first(c)["id"] and last["at"][:10] == now()[:10]:
        c.execute(f"UPDATE {TABLE} SET upto=?, copies=NULL, blurry=NULL, face_groups=NULL WHERE id=?", (upto, last["id"]))
    else:
        c.execute(f"INSERT INTO {TABLE}(at, upto) VALUES (?,?)", (now(), upto))
    c.commit()


def note(lib: Library, **waiting: int | None) -> None:
    """A check of the photos that came in is done: this many are waiting. The first answer stays, what is cleared later doesn't change it.
    A start that was worked out afterwards has none: what is waiting today isn't what was waiting then."""
    c = lib.conn()
    ensure_schema(c)
    r = c.execute(f"SELECT id, about FROM {TABLE} ORDER BY id DESC LIMIT 1").fetchone()
    if not r or r["about"]:
        return
    for k, n in waiting.items():
        if k in WAITING and n is not None:
            c.execute(f"UPDATE {TABLE} SET {k}=? WHERE id=? AND {k} IS NULL", (int(n), r["id"]))
    c.commit()


def forget(out) -> None:
    """In a copy handed down (clone.py): it begins a record of its own when it is first opened."""
    out.execute(f"DROP TABLE IF EXISTS {TABLE}")
    out.execute("DELETE FROM meta WHERE key=?", (ENOUGH,))


# --------------------------------------------------------------------------- "That's enough"
def enough(lib: Library) -> dict:
    try:
        d = json.loads(lib.meta_get(ENOUGH) or "{}")
        return {k: int(n) for k, n in d.items() if k in STEPS}
    except (ValueError, TypeError, AttributeError):
        return {}


def set_enough(lib: Library, step: str, on: bool, left: int = 0) -> dict:
    if step not in STEPS:
        raise ValueError("Unknown step.")
    d = enough(lib)
    d.pop(step, None)
    if on:
        d[step] = max(0, int(left))
    lib.meta_set(ENOUGH, json.dumps(d))
    return d


# --------------------------------------------------------------------------- the page
def _people(c) -> list[dict]:
    """Who is in the most photos, each with a few pictures from all their years."""
    out = []
    for r in c.execute("SELECT t.id, t.name, COUNT(*) n FROM tags t JOIN photo_tags pt ON pt.tag_id=t.id JOIN photos p ON p.id=pt.photo_id"
                       f" WHERE t.grp='People' AND pt.status!='rejected' AND p.{LIVE} AND p.kind!='document'"
                       " GROUP BY t.id ORDER BY n DESC, t.name LIMIT ?", (PEOPLE,)).fetchall():
        pics = [dict(p) for p in c.execute(
            "SELECT p.id, p.thumb, p.filename, p.taken_at, p.kind, p.width, p.height, p.view_turns, p.priority, p.sharpness"
            f" FROM photo_tags pt JOIN photos p ON p.id=pt.photo_id WHERE pt.tag_id=? AND pt.status!='rejected' AND {growing.LIVE} AND p.kind='photo'"
            " ORDER BY p.taken_at, p.id", (r["id"],))]
        if not pics:
            continue
        company, faces = growing._company(c, r), growing._faces(c, r)

        def score(p, company=company, faces=faces):
            return growing._score(p, company, faces)
        some = growing._spread(pics, PICTURES, score)
        out.append({"name": r["name"], "photos": r["n"], "face": growing._out(max(some, key=score), faces),
                    "pictures": [growing._out(p, faces) for p in some]})
    return out


def _start(c) -> dict | None:
    """When it began, with how many photos, and how many came since. Counted anew each time (see the top)."""
    first = _first(c)
    if not first:
        return None
    gone = ("SELECT COUNT(DISTINCT f.photo_id) FROM file_changes f WHERE f.reason LIKE 'delete%' AND f.photo_id {} ? AND f.photo_id > 0"
            " AND NOT EXISTS (SELECT 1 FROM photos p WHERE p.id=f.photo_id)") if _has(c, "file_changes") and not first["base"] else None

    def photos(sign: str) -> int:
        n = c.execute(f"SELECT COUNT(*) FROM photos WHERE status!='missing' AND kind!='document' AND id {sign} ?", (first["upto"],)).fetchone()[0]
        return n + (c.execute(gone.format(sign), (first["upto"],)).fetchone()[0] if gone else 0)
    # names that came with the photos, or with the drive, were there at the start
    named = bool(first["base"]) or c.execute("SELECT 1 FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id WHERE t.grp='People' AND pt.source='file'"
                                             " AND pt.status!='rejected' LIMIT 1").fetchone() is not None
    return {"at": first["at"], "about": bool(first["about"]), "photos": photos("<="), "added": photos(">"), "nobody": not named}


def page(lib: Library) -> dict:
    c = lib.conn()
    return {"done": counts(lib), "start": _start(c), "people": _people(c)}
