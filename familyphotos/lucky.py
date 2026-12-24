"""Surprise me (first called "I'm feeling lucky"): one photo from anywhere in the library, picked at random, with a few words about it.

Also "A day from the past" (one random day with its photos) for the search home page. Read-only: nothing here
changes the catalog. Only live photos with a preview are picked (never archived, missing, documents or videos),
and low-priority photos only when nothing else fits."""
from __future__ import annotations

import datetime as _dt
import random
import re

from .catalog import Library
from .metadata import UNCERTAIN_SOURCES
from .search import full_date

LIVE = "p.status NOT IN ('missing','archived') AND p.kind='photo' AND p.thumb IS NOT NULL"
SURE_DATE = "COALESCE(p.date_source, '') NOT IN (" + ",".join(f"'{s}'" for s in sorted(UNCERTAIN_SOURCES)) + ")"
FAVORITE_ODDS = 0.3  # how often a pick tries the family's favorites first
MAX_SKIP = 60
FIELDS = "p.id, p.thumb, p.filename, p.taken_at, p.kind, p.width, p.height, p.date_source, p.event_id, p.view_turns, p.priority"


def _filters(params: dict) -> tuple[list[str], list]:
    """WHERE parts for the choices on the Surprise me page: who is in it, which decade, favorites only."""
    where, args = [LIVE], []
    who = (params.get("who") or "").strip()
    if who:
        where.append("p.id IN (SELECT pt.photo_id FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id"
                     " WHERE t.grp='People' AND t.name=? COLLATE NOCASE AND pt.status!='rejected')")
        args.append(who)
    decade = str(params.get("decade") or "").strip()
    if re.fullmatch(r"\d{3}0", decade):
        d = int(decade)
        where.append(f"p.taken_at >= ? AND p.taken_at < ? AND {SURE_DATE}")
        args += [f"{d:04d}", f"{d + 10:04d}"]
    if params.get("fav"):
        where.append("COALESCE(p.priority, 0) > 0")
    return where, args


def _random_row(c, where: list[str], args: list, skip: list[int]):
    """A random row: a random id in the range, then the next match from there (wrapping round). One index
    lookup on any size of library instead of ORDER BY RANDOM(), which reads every row."""
    w = " AND ".join(where)
    lo, hi = c.execute(f"SELECT MIN(p.id), MAX(p.id) FROM photos p WHERE {w}", args).fetchone()
    if lo is None:
        return None
    for avoid in (skip, []):
        extra = f" AND p.id NOT IN ({','.join('?' * len(avoid))})" if avoid else ""
        start = random.randint(lo, hi)
        for cmp, order in ((">=", "ASC"), ("<", "DESC")):
            r = c.execute(f"SELECT {FIELDS} FROM photos p WHERE {w}{extra} AND p.id {cmp} ? ORDER BY p.id {order} LIMIT 1",
                          [*args, *avoid, start]).fetchone()
            if r:
                return r
    return None


def _age_on(birth: str, when: str) -> int | None:
    b = [int(x) for x in re.findall(r"\d+", birth or "")[:3]] + [1, 1]
    w = [int(x) for x in re.findall(r"\d+", when or "")[:3]]
    if len(w) < 3 or len(b) < 3:
        return None
    age = w[0] - b[0] - (1 if (w[1], w[2]) < (b[1], b[2]) else 0)
    return age if 0 <= age < 130 else None


def _months_on(birth: str, when: str) -> int:
    """Whole months old, for a baby under a year (both dates in full)."""
    by, bm, bd = (int(x) for x in birth.split("-"))
    y, m, d = (int(x) for x in when[:10].split("-"))
    return (y - by) * 12 + m - bm - (1 if d < bd else 0)


def children(c, items: list[dict], most: int = 3) -> list[dict]:
    """How old the children tagged in these photos were, oldest first: only people with a full birth date who were
    under 18. A baby under a year gets months too. The first photo each child is in sets the age."""
    ids = [it["id"] for it in items]
    if not ids:
        return []
    when = {it["id"]: it["taken_at"] for it in items}
    first: dict[str, tuple[str, str]] = {}  # name -> (when, birth date)
    for r in c.execute(
            "SELECT pt.photo_id, t.name, pe.birth_date FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id"
            " JOIN people pe ON pe.name=t.name COLLATE NOCASE"
            f" WHERE t.grp='People' AND pt.status!='rejected' AND pt.photo_id IN ({','.join('?' * len(ids))})", ids):
        at = when[r["photo_id"]]
        if full_date(r["birth_date"]) and (r["name"] not in first or at < first[r["name"]][0]):
            first[r["name"]] = (at, r["birth_date"])
    out = []
    for name, (at, birth) in sorted(first.items(), key=lambda x: (x[1][1], x[0].lower())):
        age = _age_on(birth, at)  # None: before they were born
        if age is not None and age < 18:
            out.append({"name": name, "age": age, "months": _months_on(birth, at) if age == 0 else None})
    return out[:most]


def _years_ago(taken_at: str | None, today: _dt.date) -> int | None:
    if not taken_at or not re.match(r"\d{4}-\d\d-\d\d", taken_at):
        return None
    y, m, d = (int(x) for x in taken_at[:10].split("-"))
    return today.year - y - (1 if (today.month, today.day) < (m, d) else 0)


def about(lib: Library, row, today: _dt.date | None = None) -> dict:
    """The words under a surprise photo: when, how long ago, who (with ages), where, which event, and how many
    more photos there are from that day."""
    today = today or _dt.date.today()
    c = lib.conn()
    p = dict(row)
    sure = p.get("date_source") not in UNCERTAIN_SOURCES and bool(p.get("taken_at"))
    tags = c.execute(
        "SELECT t.grp, t.name FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id"
        " WHERE pt.photo_id=? AND pt.status!='rejected' AND t.grp IN ('People','Places','Events','Occasions')"
        " ORDER BY t.grp, t.name", (p["id"],)).fetchall()
    people = []
    for t in tags:
        if t["grp"] != "People":
            continue
        b = c.execute("SELECT birth_date FROM people WHERE name=? COLLATE NOCASE", (t["name"],)).fetchone()
        age = _age_on(b["birth_date"], p["taken_at"]) if sure and b and b["birth_date"] else None
        people.append({"name": t["name"], "age": age})
    place = next((t["name"].split("/")[-1] for t in tags if t["grp"] == "Places"), None)
    occasion = next((t["name"].split("/")[-1] for t in tags if t["grp"] in ("Occasions", "Events")), None)
    event = None
    if p.get("event_id"):
        ev = c.execute("SELECT id, name, place FROM events WHERE id=?", (p["event_id"],)).fetchone()
        if ev:
            event = {"id": ev["id"], "name": ev["name"]}
            place = place or ev["place"]
    same_day = 0
    if sure:
        day = p["taken_at"][:10]
        nxt = (_dt.date.fromisoformat(day) + _dt.timedelta(days=1)).isoformat()
        same_day = c.execute(f"SELECT COUNT(*) FROM photos p WHERE {LIVE} AND p.taken_at >= ? AND p.taken_at < ?",
                             (day, nxt)).fetchone()[0]
    p.pop("event_id", None)
    return {
        "photo": p, "sure": sure, "ago": _years_ago(p.get("taken_at"), today) if sure else None,
        "year": int(p["taken_at"][:4]) if p.get("taken_at") and p["taken_at"][:4].isdigit() else None,
        "people": people, "place": place, "occasion": occasion, "event": event, "same_day": same_day,
    }


def pick(lib: Library, params: dict) -> dict:
    """One random photo for the Surprise me page. params: who (a person's name), decade ("1990"), fav (favorites only),
    skip (ids shown lately, so the same photo doesn't come straight back)."""
    c = lib.conn()
    skip = [int(x) for x in str(params.get("skip") or "").split(",") if x.strip().isdigit()][-MAX_SKIP:]
    where, args = _filters(params)
    tries = []
    if not params.get("fav") and random.random() < FAVORITE_ODDS:
        tries.append((where + ["COALESCE(p.priority, 0) > 0"], args))
    tries.append((where + ["COALESCE(p.priority, 0) >= 0"], args))
    tries.append((where, args))  # only low-priority photos match: still better than nothing
    for w, a in tries:
        row = _random_row(c, w, a, skip)
        if row:
            return about(lib, row)
    return {"photo": None}


def options(lib: Library) -> dict:
    """What the Surprise me page can narrow to: people with a few photos, decades with sure dates, favorites."""
    c = lib.conn()
    people = [dict(r) for r in c.execute(
        f"SELECT t.name, COUNT(DISTINCT pt.photo_id) AS n FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id"
        f" JOIN photos p ON p.id=pt.photo_id WHERE t.grp='People' AND pt.status!='rejected' AND {LIVE}"
        f" GROUP BY t.id HAVING n >= 2 ORDER BY n DESC, t.name LIMIT 40")]
    decades = [r[0] for r in c.execute(
        f"SELECT DISTINCT substr(p.taken_at, 1, 3) || '0' FROM photos p WHERE {LIVE} AND {SURE_DATE}"
        f" AND p.taken_at >= '1800' AND p.taken_at < '2100' ORDER BY 1") if r[0]]
    favorites = c.execute(f"SELECT COUNT(*) FROM photos p WHERE {LIVE} AND COALESCE(p.priority, 0) > 0").fetchone()[0]
    return {"people": people, "decades": decades, "favorites": favorites}


def day(lib: Library, params: dict, today: _dt.date | None = None) -> dict:
    """A day from the past: a random day (with a sure date) that has a few photos, and up to 12 of them."""
    today = today or _dt.date.today()
    c = lib.conn()
    asked = str(params.get("date") or "")
    if asked:  # one given day, all of it (the Surprise me page's "The whole day")
        if not re.fullmatch(r"\d{4}-\d\d-\d\d", asked):
            raise ValueError("date must look like YYYY-MM-DD")
        nxt = (_dt.date.fromisoformat(asked) + _dt.timedelta(days=1)).isoformat()
        rows = c.execute(f"SELECT {FIELDS} FROM photos p WHERE {LIVE} AND p.taken_at >= ? AND p.taken_at < ?"
                         " ORDER BY p.taken_at, p.id LIMIT 500", (asked, nxt)).fetchall()
        items = [{k: r[k] for k in r.keys() if k != "event_id"} for r in rows]
        return {"date": asked, "ago": _years_ago(asked, today), "count": len(items), "items": items, "event": None}
    skip_days = {d for d in str(params.get("skip") or "").split(",") if re.fullmatch(r"\d{4}-\d\d-\d\d", d)}
    best = None
    for _ in range(8):
        row = _random_row(c, [LIVE, SURE_DATE, "p.taken_at >= '1800'"], [], [])
        if not row or not row["taken_at"] or not re.match(r"\d{4}-\d\d-\d\d", row["taken_at"]):
            continue
        d = row["taken_at"][:10]
        if d in skip_days or d == today.isoformat():
            continue
        nxt = (_dt.date.fromisoformat(d) + _dt.timedelta(days=1)).isoformat()
        n = c.execute(f"SELECT COUNT(*) FROM photos p WHERE {LIVE} AND p.taken_at >= ? AND p.taken_at < ?", (d, nxt)).fetchone()[0]
        if best is None or n > best[1]:
            best = (d, n, nxt)
        if n >= 4:
            break
    if not best:
        return {"date": None, "items": []}
    d, n, nxt = best
    rows = c.execute(f"SELECT {FIELDS}, p.quick_hash FROM photos p WHERE {LIVE} AND p.taken_at >= ? AND p.taken_at < ?"
                     " ORDER BY COALESCE(p.priority, 0) DESC, p.taken_at, p.id", (d, nxt)).fetchall()
    once: dict = {}  # a photo kept in several folders shows once, not side by side with its copies
    for r in rows:
        once.setdefault(r["quick_hash"] or r["id"], r)
    n = len(once)
    items = sorted((dict(r) for r in list(once.values())[:12]), key=lambda r: r["taken_at"] or "")
    for it in items:
        it.pop("quick_hash", None)
        it.pop("event_id", None)
    ev = c.execute("SELECT e.name FROM photos p JOIN events e ON e.id=p.event_id WHERE p.id=? AND e.name IS NOT NULL",
                   (rows[0]["id"],)).fetchone() if rows else None
    return {"date": d, "ago": _years_ago(d, today), "count": n, "items": items, "event": ev["name"] if ev else None}
