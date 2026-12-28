"""Manage › Progress: what was done on this drive so far, led by the people who can be found now (web/progress.js).

What was done is counted from what the catalog keeps anyway (deletes in `file_changes`, named faces, fixed dates...), so
the weeks before this page existed count too. Photos that were hidden take their rows along into the vault, so they are
in none of these numbers. For the same reason a total of the library is never saved here: a total that is one more than
the photos there would tell that one is hidden. `upto` is the last photo's id instead, and the counting happens anew.

`progress_marks` keeps how it all began, on the drive: one row when the first photos are in and one for every import
after it, with what was waiting then (`copies`, `blurry`, `face_groups`, filled in as each check finishes). It can't be worked out later.
`base` is what was done before the first row: only in a copy handed down (clone.py), which begins a record of its own.
`about` marks a beginning that was worked out afterwards, on a drive from before this existed; `until` is when it was over.

`story` is the line on top of the page: the photos at the start + added - cleared = the ones in the library now. All of it is counted from the
same rows, so it always adds up. A photo that is missing is in none of it (one in a folder that was left out looks the same: never tell how many).
What came later is told by `added_at`, not by the id: older versions gave the id of a deleted photo to the next one that came in.

"That's enough" (`set_enough`): the family decides when a step is finished, and photos that come later don't undo it.
Read-only apart from its own table and meta key."""
from __future__ import annotations

import datetime as _dt
import json
import os

from . import growing
from .catalog import Library, now
from .metadata import DOC_EXTS

SCHEMA = """
CREATE TABLE IF NOT EXISTS progress_marks (
    id INTEGER PRIMARY KEY, at TEXT NOT NULL, upto INTEGER NOT NULL, about INTEGER NOT NULL DEFAULT 0,
    copies INTEGER, blurry INTEGER, face_groups INTEGER, base TEXT, until TEXT
);
"""
TABLE = "progress_marks"
ENOUGH = "progress_enough"  # meta: {step: how many were left when they said so}
STEPS = ("screenshots", "dupes", "blurry", "naming", "events", "review", "dates", "thumbs", "deleted")  # the checklist's (web/manage.js)
CLEARED = ("copies", "photos", "freed")
WAITING = ("copies", "blurry", "face_groups")
LIVE = "status NOT IN ('missing','archived')"
PEOPLE = 6    # faces to pick from on the page
PICTURES = 8  # photos of each
PAUSE = _dt.timedelta(hours=24)  # a drive from before this page existed: its first photos are the ones until nothing came in for this long


def ensure_schema(c) -> None:
    c.execute(SCHEMA)
    if "until" not in {r[1] for r in c.execute(f"PRAGMA table_info({TABLE})")}:
        c.execute(f"ALTER TABLE {TABLE} ADD COLUMN until TEXT")


def _has(c, table: str) -> bool:
    return c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


# --------------------------------------------------------------------------- what was done
def _cut(first) -> tuple[str, int]:
    """When the start was over, and the last photo there was then."""
    return first["until"] or first["at"], first["upto"]


def _look_back(c, at: str) -> tuple[str, int]:
    """The same for a drive from before this existed. Worked out once and kept (`until`): photos cleared later must not move the start.
    A first look at a big drive can take days: it ends when nothing came in for a day, or when the first phone was imported."""
    end = at
    for (hour,) in c.execute("SELECT DISTINCT substr(added_at,1,13) FROM photos WHERE added_at >= ? ORDER BY 1", (at[:13],)):
        try:
            if _dt.datetime.fromisoformat(hour) - _dt.datetime.fromisoformat(end[:13]) > PAUSE:
                break
        except ValueError:
            continue
        end = f"{hour}:59:59"
    if _has(c, "phone_imports"):
        phone = c.execute("SELECT MIN(at) FROM phone_imports WHERE outcome='added' AND at > ?", (at,)).fetchone()[0]
        end = min(end, phone or end)
    later = c.execute("SELECT MIN(id) FROM photos WHERE added_at > ?", (end,)).fetchone()[0]
    if later is None:  # nothing came in since: the ones that were deleted were there too
        later = 1 + max(_last_photo(c), c.execute("SELECT MAX(photo_id) FROM file_changes").fetchone()[0] or 0 if _has(c, "file_changes") else 0)
    return end, max(_last_photo(c, end), later - 1)


def _cleared(c, first=None) -> dict:
    """What was cleared out, deleted for good or moved to the Archive, and the room that made. A photo cleared out for another one says so
    in its reason ("delete (kept 12)"), sometimes when it was archived and not again when it was deleted from there.
    `early`: how many of the deleted ones were there at the start. In a copy handed down, only what was done since."""
    out = {"copies": 0, "photos": 0, "freed": 0, "deleted": 0, "archived": 0, "early": 0}
    if not _has(c, "file_changes"):
        return out
    cut, upto = _cut(first) if first else ("", 0)
    since = cut if first and first["base"] else ""
    kept = "SELECT photo_id FROM file_changes WHERE reason LIKE '%(kept %'"
    # (one that an old version set aside and somebody put back is there again; one that came in later under the same id isn't it)
    for pid, path, copy, size in c.execute(
            f"SELECT f.photo_id, MAX(f.from_path), f.photo_id IN ({kept}), MAX(o.size) FROM file_changes f LEFT JOIN origins o ON o.photo_id=f.photo_id"
            " WHERE f.reason LIKE 'delete%' AND f.photo_id > 0 AND f.at > ?"
            " AND NOT EXISTS (SELECT 1 FROM photos p WHERE p.id=f.photo_id AND (p.added_at IS NULL OR p.added_at <= f.at)) GROUP BY f.photo_id", (since,)):
        if os.path.splitext(path or "")[1].lower() in DOC_EXTS:
            continue
        out["deleted"] += 1
        out["copies"] += copy
        out["freed"] += size or 0
        out["early"] += pid <= upto
    away, copies = c.execute(f"SELECT COUNT(*), SUM(id IN ({kept})) FROM photos WHERE status='archived' AND kind!='document'"
                             + (" AND archived_at > ?" if since else ""), (since,) if since else ()).fetchone()
    out["archived"] = away
    out["copies"] += copies or 0
    out["photos"] = out["deleted"] + away - out["copies"]
    return out


def _done(c, first=None) -> dict:
    def one(sql: str) -> int:
        return c.execute(sql).fetchone()[0] or 0
    gone = _cleared(c, first)
    out = {k: gone[k] for k in CLEARED}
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
    first = _first(c)
    out = _done(c, first)
    base = json.loads(first["base"]) if first and first["base"] else {}
    return {k: n if k in CLEARED else max(0, n - base.get(k, 0)) for k, n in out.items()}


def worked(lib: Library) -> bool:
    """Is there anything to show yet?"""
    return any(counts(lib).values())


# --------------------------------------------------------------------------- how it began
def _last_photo(c, before: str | None = None) -> int:
    return c.execute("SELECT MAX(id) FROM photos" + (" WHERE added_at <= ?" if before else ""), (before,) if before else ()).fetchone()[0] or 0


def begin(lib: Library, about: bool = False) -> None:
    """The first photos are in. `about`: a drive that was in use before this existed; `_look_back` works out which photos count as the start."""
    c = lib.conn()
    ensure_schema(c)
    first = _first(c)
    if first and first["about"] and not first["until"]:  # made by a version that took the first 24 hours
        until, upto = _look_back(c, first["at"])
        c.execute(f"UPDATE {TABLE} SET until=?, upto=? WHERE id=?", (until, upto, first["id"]))
        c.commit()
    if first or not _last_photo(c):
        return
    at, upto, until, info = now(), _last_photo(c), None, lib.info or {}
    base = json.dumps(_done(c)) if info.get("cloned_from") else None
    if about and not base:
        early = c.execute("SELECT MIN(added_at) FROM photos").fetchone()[0]
        if early:
            at = early
            until, upto = _look_back(c, at)
    c.execute(f"INSERT INTO {TABLE}(at, upto, about, base, until) VALUES (?,?,?,?,?)", (at, upto, int(about and not base), base, until))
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


def story(lib: Library) -> dict:
    """At the start + added - cleared = in the library now. Counted anew each time (see the top)."""
    c = lib.conn()
    now_, videos = c.execute(f"SELECT COUNT(*), SUM(kind='video') FROM photos WHERE {LIVE} AND kind!='document'").fetchone()
    out = {"now": now_, "videos": videos or 0}
    first = _first(c)
    if not first:  # the drive is still being read for the first time
        return out
    cut, upto = _cut(first)
    gone = _cleared(c, first)
    before = " AND NOT (status='archived' AND COALESCE(archived_at,'') <= ?)" if first["base"] else ""  # (put there before the copy was made)
    there, added = c.execute("SELECT COUNT(*), SUM(CASE WHEN added_at IS NULL THEN id > ? ELSE added_at > ? END) FROM photos"
                             f" WHERE status!='missing' AND kind!='document'{before}", (upto, cut) + ((cut,) if before else ())).fetchone()
    added = added or 0
    return {**out, "at": first["at"], "about": bool(first["about"]), "handed": bool(first["base"]),
            "photos": there - added + gone["early"], "added": added + gone["deleted"] - gone["early"],
            "deleted": gone["deleted"], "archived": gone["archived"]}


def years(lib: Library) -> list[list[int]]:
    """How many photos are from each year, as the Photos tab shows them when a year is picked."""
    return [[int(y), n] for y, n in lib.conn().execute(
        f"SELECT substr(taken_at,1,4) y, COUNT(*) FROM photos WHERE {LIVE} AND kind='photo' AND taken_at IS NOT NULL GROUP BY y ORDER BY y")
        if y.isdigit() and 1800 < int(y) <= _dt.date.today().year]


def page(lib: Library) -> dict:
    return {"done": counts(lib), "story": story(lib), "years": years(lib), "named": lib.conn().execute(
        "SELECT 1 FROM tags t JOIN photo_tags pt ON pt.tag_id=t.id WHERE t.grp='People' AND pt.status!='rejected' LIMIT 1").fetchone() is not None}


def people(lib: Library) -> dict:
    """Asked for by itself: with many names it takes a few seconds, and the numbers don't wait for it."""
    return {"people": _people(lib.conn())}
