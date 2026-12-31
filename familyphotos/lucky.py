"""Random photos: a handful for the search page, and one after the other for the Slideshow (once "Surprise me"), with a few words about it.

Also "A day from the past" (one random day with its photos) for the search home page. Read-only: nothing here
changes the catalog. Only live photos with a preview are picked (never archived, missing, documents or videos),
and low-priority photos only when nothing else fits."""
from __future__ import annotations

import calendar
import datetime as _dt
import random
import re

from .blur import blurry_sql
from .catalog import Library
from .metadata import UNCERTAIN_SOURCES
from .search import full_date, not_leaving

LIVE = "p.status NOT IN ('missing','archived') AND p.kind='photo' AND p.thumb IS NOT NULL"
SURE_DATE = "COALESCE(p.date_source, '') NOT IN (" + ",".join(f"'{s}'" for s in sorted(UNCERTAIN_SOURCES)) + ")"
FAVORITE_ODDS = 0.3  # how often a pick tries the family's favorites first
MAX_SKIP = 60
FIELDS = "p.id, p.thumb, p.filename, p.taken_at, p.kind, p.width, p.height, p.date_source, p.event_id, p.view_turns, p.priority"


EVENT = "p.event_id IN (SELECT id FROM events WHERE COALESCE(name, '')!='')"


def _this_day(c, today: _dt.date, window: int) -> tuple[str, list]:
    """Photos taken on this day of the year, up to `window` days away, in earlier years. One small index range for each year."""
    lo = c.execute("SELECT MIN(taken_at) FROM photos WHERE taken_at >= '1800'").fetchone()[0]
    ranges, args = [], []
    for y in range(int(lo[:4]) if lo else today.year, today.year):
        day = _dt.date(y, today.month, 28 if (today.month, today.day) == (2, 29) and not calendar.isleap(y) else today.day)
        ranges.append("SELECT id FROM photos WHERE taken_at >= ? AND taken_at < ?")
        args += [(day - _dt.timedelta(days=window)).isoformat(), (day + _dt.timedelta(days=window + 1)).isoformat()]
    return f"{SURE_DATE} AND p.id IN ({' UNION ALL '.join(ranges) or 'SELECT NULL'})", args


def around_today(c, today: _dt.date) -> tuple[int, int]:
    """How many photos there are from this day in earlier years, and how many days around it that took (0, or 3 as on the home page)."""
    for window in (0, 3):
        w, args = _this_day(c, today, window)
        n = c.execute(f"SELECT COUNT(*) FROM photos p WHERE {LIVE} AND {w}", args).fetchone()[0]
        if n:
            return n, window
    return 0, 0


def _filters(c, params: dict, today: _dt.date) -> tuple[list[str], list]:
    """WHERE parts for the choices on the Slideshow: the theme, who is in it and which decade. `leaving`: photos being
    deleted, archived or hidden right now (`server._leaving`), which are never picked."""
    here, args = not_leaving(params.get("leaving"))
    where = [LIVE, here]
    theme = params.get("theme")
    if theme == "day":
        w, a = _this_day(c, today, around_today(c, today)[1])
        where.append(w)
        args += a
    elif theme == "event":
        only = str(params.get("event") or "")
        where.append("p.event_id=?" if only.isdigit() else EVENT)
        args += [int(only)] if only.isdigit() else []
    elif theme == "fav":
        where.append("COALESCE(p.priority, 0) > 0")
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
    return where, args


def _random_row(c, where: list[str], args: list, skip: list[int], again: bool = True):
    """A random row: a random id in the range, then the next match from there (wrapping round). One index
    lookup on any size of library instead of ORDER BY RANDOM(), which reads every row. `again`: one from `skip` is better than none."""
    w = " AND ".join(where)
    # two questions, because each then stops at the first match it meets; asked together, every row is read
    lo, hi = (c.execute(f"SELECT {end}(p.id) FROM photos p WHERE {w}", args).fetchone()[0] for end in ("MIN", "MAX"))
    if lo is None:
        return None
    for avoid in (skip, []) if again else (skip,):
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
    """The words about a random photo: when, how long ago, who (with ages), where, which event, and how many
    more photos there are from that day."""
    today = today or _dt.date.today()
    c = lib.conn()
    p = dict(row)
    sure = p.get("date_source") not in UNCERTAIN_SOURCES and bool(p.get("taken_at"))
    tags = c.execute(
        "SELECT t.grp, t.name FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id"
        " WHERE pt.photo_id=? AND pt.status!='rejected' AND t.grp IN ('People','Places','Events')"
        " ORDER BY t.grp, t.name", (p["id"],)).fetchall()
    people = []
    for t in tags:
        if t["grp"] != "People":
            continue
        b = c.execute("SELECT birth_date FROM people WHERE name=? COLLATE NOCASE", (t["name"],)).fetchone()
        age = _age_on(b["birth_date"], p["taken_at"]) if sure and b and b["birth_date"] else None
        people.append({"name": t["name"], "age": age})
    place = next((t["name"].split("/")[-1] for t in tags if t["grp"] == "Places"), None)
    occasion = next((t["name"].split("/")[-1] for t in tags if t["grp"] == "Events"), None)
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


def pick(lib: Library, params: dict, today: _dt.date | None = None) -> dict:
    """One random photo for the Slideshow. params: theme ("day" on this day, "fav" favorites, "event" one event after the other),
    event (only this one), stay (the event on screen: another photo of it, while there is one not shown yet), who (a person's name),
    decade ("1990"), skip (ids shown lately, so the same photo doesn't come straight back)."""
    today = today or _dt.date.today()
    c = lib.conn()
    skip = [int(x) for x in str(params.get("skip") or "").split(",") if x.strip().isdigit()][-MAX_SKIP:]
    where, args = _filters(c, params, today)
    if params.get("theme") == "event" and str(params.get("stay") or "").isdigit():
        row = _random_row(c, where + ["COALESCE(p.priority, 0) >= 0", "p.event_id=?"], [*args, int(params["stay"])], skip, again=False)
        if row:
            return about(lib, row, today)
    tries = []
    if params.get("theme") != "fav" and random.random() < FAVORITE_ODDS:
        tries.append((where + ["COALESCE(p.priority, 0) > 0"], args))
    tries.append((where + ["COALESCE(p.priority, 0) >= 0"], args))
    tries.append((where, args))  # only low-priority photos match: still better than nothing
    for w, a in tries:
        row = _random_row(c, w, a, skip)
        if row:
            return about(lib, row, today)
    return {"photo": None}


# the photos on the search page: no screenshots and none out of focus, as long as there are others
GOOD = f"COALESCE(p.priority, 0) >= 0 AND COALESCE(p.shot, 0)=0 AND {blurry_sql()} IS NOT TRUE"
SOME = 14
AGAIN_AFTER = 7  # so many others come before a photo that was shown comes back


def some(lib: Library, params: dict, today: _dt.date | None = None) -> dict:
    """A handful of different random photos for the search page (web/carousel.js), each with its words. params: n, and skip (ids shown
    lately). Fewer than n: that is every photo there is to show."""
    today = today or _dt.date.today()
    c = lib.conn()
    asked = str(params.get("n") or "")
    n = max(1, min(30, int(asked))) if asked.isdigit() else SOME
    skip = [int(x) for x in str(params.get("skip") or "").split(",") if x.strip().isdigit()][-MAX_SKIP:]
    rows: dict = {}
    for where in ([LIVE, GOOD], [LIVE]):
        for avoid in (skip, skip[-AGAIN_AFTER:], []):
            while len(rows) < n:
                row = _random_row(c, where, [], [*avoid, *rows], again=False)
                if row is None:
                    break
                rows[row["id"]] = row
        if rows:
            break
    return {"items": [about(lib, r, today) for r in rows.values()]}


def options(lib: Library, today: _dt.date | None = None) -> dict:
    """What the Slideshow can narrow to: photos from this day, favorites, events with a name, people with a few photos,
    decades with sure dates."""
    c = lib.conn()
    people = [dict(r) for r in c.execute(
        f"SELECT t.name, COUNT(DISTINCT pt.photo_id) AS n FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id"
        f" JOIN photos p ON p.id=pt.photo_id WHERE t.grp='People' AND pt.status!='rejected' AND {LIVE}"
        f" GROUP BY t.id HAVING n >= 2 ORDER BY n DESC, t.name LIMIT 40")]
    decades = [r[0] for r in c.execute(
        f"SELECT DISTINCT substr(p.taken_at, 1, 3) || '0' FROM photos p WHERE {LIVE} AND {SURE_DATE}"
        f" AND p.taken_at >= '1800' AND p.taken_at < '2100' ORDER BY 1") if r[0]]
    favorites = c.execute(f"SELECT COUNT(*) FROM photos p WHERE {LIVE} AND COALESCE(p.priority, 0) > 0").fetchone()[0]
    events = c.execute(f"SELECT COUNT(DISTINCT p.event_id) FROM photos p WHERE {LIVE} AND {EVENT}").fetchone()[0]
    this_day, window = around_today(c, today or _dt.date.today())
    return {"people": people, "decades": decades, "favorites": favorites, "events": events, "this_day": this_day, "window": window}


def day(lib: Library, params: dict, today: _dt.date | None = None) -> dict:
    """A day from the past: a random day (with a sure date) that has a few photos, and up to 12 of them."""
    today = today or _dt.date.today()
    c = lib.conn()
    here, leaving = not_leaving(params.get("leaving"))
    asked = str(params.get("date") or "")
    if asked:  # one given day, all of it (the Slideshow's "The whole day")
        if not re.fullmatch(r"\d{4}-\d\d-\d\d", asked):
            raise ValueError("date must look like YYYY-MM-DD")
        nxt = (_dt.date.fromisoformat(asked) + _dt.timedelta(days=1)).isoformat()
        rows = c.execute(f"SELECT {FIELDS} FROM photos p WHERE {LIVE} AND {here} AND p.taken_at >= ? AND p.taken_at < ?"
                         " ORDER BY p.taken_at, p.id LIMIT 500", (*leaving, asked, nxt)).fetchall()
        items = [{k: r[k] for k in r.keys() if k != "event_id"} for r in rows]
        return {"date": asked, "ago": _years_ago(asked, today), "count": len(items), "items": items, "event": None}
    skip_days = {d for d in str(params.get("skip") or "").split(",") if re.fullmatch(r"\d{4}-\d\d-\d\d", d)}
    best = None
    for _ in range(8):
        row = _random_row(c, [LIVE, here, SURE_DATE, "p.taken_at >= '1800'"], leaving, [])
        if not row or not row["taken_at"] or not re.match(r"\d{4}-\d\d-\d\d", row["taken_at"]):
            continue
        d = row["taken_at"][:10]
        if d in skip_days or d == today.isoformat():
            continue
        nxt = (_dt.date.fromisoformat(d) + _dt.timedelta(days=1)).isoformat()
        n = c.execute(f"SELECT COUNT(*) FROM photos p WHERE {LIVE} AND {here} AND p.taken_at >= ? AND p.taken_at < ?", (*leaving, d, nxt)).fetchone()[0]
        if best is None or n > best[1]:
            best = (d, n, nxt)
        if n >= 4:
            break
    if not best:
        return {"date": None, "items": []}
    d, n, nxt = best
    rows = c.execute(f"SELECT {FIELDS}, p.quick_hash FROM photos p WHERE {LIVE} AND {here} AND p.taken_at >= ? AND p.taken_at < ?"
                     " ORDER BY COALESCE(p.priority, 0) DESC, p.taken_at, p.id", (*leaving, d, nxt)).fetchall()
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
