"""Growing up: one person's photos and videos, a row for every age, with a then-and-now pair on top.

Read-only. It needs a name on the photos and a birth date (just the year is enough, then the ages are "about").
Only pictures with a sure date count; the ones left out are counted, so the page can say so."""
from __future__ import annotations

import datetime as _dt

from .catalog import Library
from .faces import ensure_schema as _face_schema
from .lucky import SURE_DATE, _age_on, _months_on
from .search import full_date

LIVE = "p.status NOT IN ('missing','archived') AND p.thumb IS NOT NULL AND p.kind IN ('photo','video')"
PER_ROW = 8        # pictures shown in a row until "Show all" ...
ALL_IF = 12        # ... unless there are only this many: then all of them, from the start
ALL_LIMIT = 1000   # ... and after it
PAIRS = 6          # then-and-now pairs to step through
FEW_BABY = 12      # fewer than this in the first year: one row instead of one for every three months
CHILD = 18
HOME_LIMIT = 8


def _band(age: int, months: int | None) -> tuple[int, str, str]:
    """(order, key, words) of the row a picture belongs in: single years up to 17, then wider."""
    if age == 0 and months is not None:
        q = months // 3
        return q - 4, f"m{q}", ("Newborn", "3 to 5 months", "6 to 8 months", "9 to 11 months")[q]
    if age == 0:
        return 0, "0", "First year"
    if age < CHILD:
        return age, str(age), "1 year old" if age == 1 else f"{age} years old"
    if age < 20:
        return CHILD, "18", "18 and 19"
    if age >= 100:
        return 100, "100s", "100 and over"
    decade = age // 10 * 10
    return decade, f"{decade}s", f"In their {decade}s"


def _person(c, name: str):
    """The person's tag as it's written in the catalog, whatever the capitals asked for."""
    return c.execute("SELECT t.id, t.name, pe.birth_date, pe.aliases FROM tags t LEFT JOIN people pe ON pe.name=t.name COLLATE NOCASE"
                     " WHERE t.grp='People' AND t.name=? COLLATE NOCASE", (name.strip(),)).fetchone()


def _pictures(c, person) -> tuple[list[dict], int]:
    """The person's pictures with a sure date and their age in each, oldest first, and how many were taken
    before they were born (a wrong date, or a wrong name)."""
    birth = person["birth_date"]
    full = full_date(birth)
    out, before = [], 0
    for r in c.execute(
            "SELECT p.id, p.thumb, p.filename, p.taken_at, p.kind, p.width, p.height, p.view_turns, p.priority, p.sharpness"
            " FROM photo_tags pt JOIN photos p ON p.id=pt.photo_id"
            f" WHERE pt.tag_id=? AND pt.status!='rejected' AND {LIVE} AND {SURE_DATE} AND p.taken_at IS NOT NULL"
            " ORDER BY p.taken_at, p.id", (person["id"],)):
        age = _age_on(birth, r["taken_at"])
        if age is None:
            before += 1
            continue
        out.append({**dict(r), "age": age, "months": _months_on(birth, r["taken_at"]) if full and age == 0 else None})
    return out, before


def _rows(pics: list[dict]) -> list[dict]:
    split = sum(p["age"] == 0 for p in pics) >= FEW_BABY
    rows: dict[str, dict] = {}
    for p in pics:
        order, key, label = _band(p["age"], p["months"] if split else None)
        rows.setdefault(key, {"key": key, "label": label, "order": order, "all": []})["all"].append(p)
    return sorted(rows.values(), key=lambda r: r["order"])


def _company(c, person) -> dict[int, int]:
    """How many people are named in each of the person's pictures."""
    return {r[0]: r[1] for r in c.execute(
        "SELECT pt.photo_id, COUNT(*) FROM photo_tags mine JOIN photo_tags pt ON pt.photo_id=mine.photo_id JOIN tags t ON t.id=pt.tag_id"
        " WHERE mine.tag_id=? AND mine.status!='rejected' AND t.grp='People' AND pt.status!='rejected' GROUP BY pt.photo_id", (person["id"],))}


def _faces(c, person) -> dict[int, dict]:
    """Where the person's face is in each picture, where faces were found (fractions of the picture)."""
    _face_schema(c)
    return {r["photo_id"]: {k: r[k] for k in "xywh"} for r in c.execute(
        "SELECT photo_id, x, y, w, h FROM faces WHERE person=? AND status='ok' AND person_source IN ('user','auto') ORDER BY w*h",
        (person["name"],))}


def _score(p: dict, company: dict, faces: dict) -> float:
    """Which picture of a few to show: favorites, then the person alone, their face big enough to see, sharp."""
    face = faces.get(p["id"])
    s = 4.0 if (p["priority"] or 0) > 0 else -6.0 if (p["priority"] or 0) < 0 else 0.0
    s += {1: 1.5, 2: 0.7}.get(company.get(p["id"], 1), 0.0)
    if face:
        s += min(1.5, face["h"] * 5)
    if p["sharpness"] is not None and p["sharpness"] >= 0:
        s += min(1.0, p["sharpness"] / 200)
    return s


def _spread(pics: list[dict], n: int, score) -> list[dict]:
    """The best of each stretch of time, so one birthday party doesn't fill the row."""
    if len(pics) <= n:
        return pics
    cuts = [len(pics) * i // n for i in range(n + 1)]
    return [max(pics[a:b], key=score) for a, b in zip(cuts, cuts[1:])]


def _out(p: dict, faces: dict) -> dict:
    d = {k: v for k, v in p.items() if k not in ("sharpness",)}
    d["face"] = faces.get(p["id"])
    return d


def growing(lib: Library, name: str, today: _dt.date | None = None) -> dict | None:
    """The whole page for one person, or None when nobody has that name."""
    today = today or _dt.date.today()
    c = lib.conn()
    person = _person(c, name)
    if not person:
        return None
    birth = person["birth_date"]
    tagged = c.execute("SELECT COUNT(*) FROM photo_tags pt JOIN photos p ON p.id=pt.photo_id"
                       f" WHERE pt.tag_id=? AND pt.status!='rejected' AND {LIVE}", (person["id"],)).fetchone()[0]
    out = {"name": person["name"], "birth_date": birth, "about": bool(birth) and not full_date(birth), "tagged": tagged,
           "shown": 0, "before": 0, "unsure": 0, "rows": [], "pairs": [], "now": True}
    if not birth:
        return out
    pics, out["before"] = _pictures(c, person)
    out["shown"], out["unsure"] = len(pics), tagged - len(pics) - out["before"]
    if not pics:
        return out
    company, faces = _company(c, person), _faces(c, person)

    def score(p):
        return _score(p, company, faces)
    rows = _rows(pics)
    for r in rows:
        every = r["all"]
        out["rows"].append({"key": r["key"], "label": r["label"], "count": len(every), "from": every[0]["taken_at"][:10],
                            "to": every[-1]["taken_at"][:10], "items": [_out(p, faces) for p in (every if len(every) <= ALL_IF else _spread(every, PER_ROW, score))]})
    # then and now: photos of the youngest and the oldest age there are, best first
    photos = [[p for p in r["all"] if p["kind"] == "photo"] for r in rows]
    photos = [r for r in photos if r]
    if len(photos) > 1:
        first, last = (sorted(_spread(r, PAIRS, score), key=score, reverse=True) for r in (photos[0], photos[-1]))
        n = max(len(first), len(last))
        out["pairs"] = [[_out(first[i % len(first)], faces), _out(last[i % len(last)], faces)] for i in range(n)]
        out["now"] = (today - _dt.date.fromisoformat(photos[-1][-1]["taken_at"][:10])).days < 730
    return out


def one_age(lib: Library, name: str, key: str) -> list[dict]:
    """Every picture in one row ("Show all")."""
    c = lib.conn()
    person = _person(c, name)
    if not person or not person["birth_date"]:
        return []
    faces = _faces(c, person)
    row = next((r for r in _rows(_pictures(c, person)[0]) if r["key"] == key), None)
    return [_out(p, faces) for p in row["all"][:ALL_LIMIT]] if row else []


def children(lib: Library, today: _dt.date | None = None) -> list[dict]:
    """Who the home page offers: people with a birth date who can be seen at two ages or more, at least one of them
    as a child. Today's children first, oldest first, then the grown-ups, youngest first."""
    today = today or _dt.date.today()
    c = lib.conn()
    out = []
    for r in c.execute("SELECT name FROM people WHERE COALESCE(birth_date, '') != ''").fetchall():
        person = _person(c, r["name"])
        if not person:
            continue
        pics = _pictures(c, person)[0]
        photos = [p for p in pics if p["kind"] == "photo"]
        if not photos or photos[0]["age"] >= CHILD or len({p["age"] for p in pics}) < 2:
            continue
        faces, company = _faces(c, person), _company(c, person)
        young = [p for p in photos if p["age"] < CHILD]
        # the picture on the button: the last year they were a child in
        best = max((p for p in young if p["age"] == young[-1]["age"]), key=lambda p: _score(p, company, faces))
        age = _age_on(person["birth_date"], today.isoformat())
        out.append({"name": person["name"], "birth_date": person["birth_date"], "child": age is not None and age < CHILD,
                    "from_age": pics[0]["age"], "to_age": pics[-1]["age"], "photo": _out(best, faces)})
    kids = sorted((x for x in out if x["child"]), key=lambda x: (x["birth_date"], x["name"]))
    grown = sorted((x for x in out if not x["child"]), key=lambda x: (x["birth_date"], x["name"]), reverse=True)
    return (kids + grown)[:HOME_LIMIT]
