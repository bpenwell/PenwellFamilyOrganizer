"""The map on People › Places (web/photomap.js): where every photo was taken, on a map of the world that is in the app itself
(atlas.py, tools/make_map.py). Nothing about it goes over the internet, and nothing new is written on the drive.

Where a photo is, the surest first:
  1. the location its phone or camera saved in the file (photos.lat, lon)
  2. its Places tag, looked up in the app's own list of places. A place only the family knows ("USA/Maine/Cabin") is where the
     photos tagged with it that do have a location were taken
  3. only the state or country is known: in the middle of it, always apart from the others when the map is close by ("wide")
Photos with none of these are counted ("no place yet") and open as a list.

A spot is what one picture on the map stands for: "11:328_760,329_760" are squares of the map cut in 2^11 by 2^11. The page
puts neighbouring squares together, and the same words are the filter `spot` in the Photos tab, so the number on the map is what
opens. "11e:" is without the photos that are only known by state or country, "11w:" only those, "none" the ones without a place.
"""
from __future__ import annotations

import json
import re
import threading
from typing import NamedTuple

import numpy as np

from . import atlas, jobs
from .catalog import Library

GPS, PLACE, WIDE, NOWHERE = range(4)
BITS = 20          # atlas.WORLD is 2^20
FINEST = 17        # squares of about 300 m: the page gets one line for each with photos in it
TOGETHER = 30      # km: photos of one place are this close to each other, or their locations say nothing about the place
MOST_SQUARES = 60  # one picture on the map stands for fewer than this (SQUARES in photomap.js); more is not from the page
SPOT = re.compile(r"(\d{1,2})([ew]?):(\d+_\d+(?:,\d+_\d+)*)")
LIVE = "p.status NOT IN ('missing','archived') AND p.kind!='document'"  # the same photos the Photos tab opens

generation = None  # set by server.py: changes with every change in the catalog. Without it the index is made anew each time

_lock = threading.Lock()
_kept: dict = {}  # db path -> (generation, Index); one library at a time


class Index(NamedTuple):
    ids: np.ndarray   # sorted
    x: np.ndarray
    y: np.ndarray
    how: np.ndarray   # GPS | PLACE | WIDE | NOWHERE
    best: np.ndarray  # which photo stands for a group: favorites first, then photos before videos
    tags: dict        # Places tag id -> (x, y, how, name) of the ones that are on the map


def index(lib: Library) -> Index:
    with _lock:
        gen = generation(lib) if generation else None
        kept = _kept.get(lib.db_path)
        if kept and gen is not None and kept[0] == gen:
            return kept[1]
        got = _build(lib)
        _kept.clear()
        _kept[lib.db_path] = (gen, got)
        return got


def _table(cursor, columns: int) -> np.ndarray:
    parts = []
    while rows := cursor.fetchmany(5000):
        parts.append(np.array([tuple(r) for r in rows], dtype=np.float64))
        jobs.breathe()
    return np.concatenate(parts) if parts else np.empty((0, columns))


def _build(lib: Library) -> Index:
    c = lib.conn()
    t = _table(c.execute(f"SELECT p.id, p.lat, p.lon, COALESCE(p.priority, 0) * 2 + (p.kind='photo') FROM photos p WHERE {LIVE} ORDER BY p.id"), 4)
    ids, lat, lon = t[:, 0].astype(np.int64), t[:, 1], t[:, 2]
    n = len(ids)
    x, y = np.zeros(n, np.int32), np.zeros(n, np.int32)
    how = np.full(n, NOWHERE, np.uint8)
    with np.errstate(invalid="ignore"):
        on = np.flatnonzero((np.abs(lat) <= 90) & (np.abs(lon) <= 180) & ((lat != 0) | (lon != 0)))
    s = np.sin(np.radians(np.clip(lat[on], -85.05, 85.05)))
    edge = atlas.WORLD - 1
    x[on] = np.clip((lon[on] + 180) / 360 * atlas.WORLD, 0, edge)
    y[on] = np.clip((0.5 - np.log((1 + s) / (1 - s)) / (4 * np.pi)) * atlas.WORLD, 0, edge)
    how[on] = GPS

    names = {r["id"]: r["name"] for r in c.execute("SELECT id, name FROM tags WHERE grp='Places'")}
    pairs = _table(c.execute("SELECT pt.tag_id, pt.photo_id, pt.source='user' FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id"
                             " WHERE t.grp='Places' AND pt.status!='rejected'"), 3).astype(np.int64)
    at = np.searchsorted(ids, pairs[:, 1])
    here = at < n
    here[here] = ids[at[here]] == pairs[here, 1]
    pairs, at = pairs[here], at[here]
    order = np.argsort(pairs[:, 0], kind="stable")
    pairs, at = pairs[order], at[order]
    tag_ids, first = np.unique(pairs[:, 0], return_index=True)
    ends = np.append(first[1:], len(pairs))
    tags, lines = {}, []
    for tag, a, b in zip(tag_ids.tolist(), first.tolist(), ends.tolist()):
        rows = at[a:b]
        spot = _where(names.get(tag, ""), rows, x, y, how)
        if spot:
            tags[tag] = spot
            deep = names[tag].count("/")
            # lower is better: the place itself, said by somebody in the family, the most exact name
            lines.append((rows, np.full(b - a, tag), spot[2] * 1000 - pairs[a:b, 2] * 100 - min(deep, 99)))
    if lines:
        rows, tag, score = (np.concatenate(part) for part in zip(*lines))
        rest = how[rows] != GPS
        rows, tag, score = rows[rest], tag[rest], score[rest]
        order = np.lexsort((tag, score, rows))
        rows, tag = rows[order], tag[order]
        rows, first = np.unique(rows, return_index=True)
        chosen = tag[first]
        for t_ in np.unique(chosen).tolist():
            mine = rows[chosen == t_]
            x[mine], y[mine], how[mine] = tags[t_][:3]
    return Index(ids, x, y, how, t[:, 3], tags)


def _where(name: str, rows, x, y, how) -> tuple | None:
    """A Places tag on the map: from the list of places, or from where the photos tagged with it were taken."""
    spot = atlas.resolve(name)
    last = name.rstrip("/").split("/")[-1].strip()
    if spot and atlas.fold(spot.name) == atlas.fold(last):
        return spot.x, spot.y, PLACE if spot.how == atlas.EXACT else WIDE, spot.name
    mine = rows[how[rows] == GPS]
    if len(mine) >= 2:
        mx, my = float(np.median(x[mine])), float(np.median(y[mine]))
        if np.mean(atlas.km(mx, my, x[mine], y[mine]) < TOGETHER) >= .8:
            return int(mx), int(my), PLACE, last
    return (spot.x, spot.y, PLACE if spot.how == atlas.EXACT else WIDE, spot.name) if spot else None


# ---------------------------------------------------------------- the page

def overview(lib: Library, params: dict | None = None) -> dict:
    """Everything on the map: [x, y, photos, the photo to show, its thumb, 1 when only the state or country is known]."""
    ix = index(lib)
    leaving = (params or {}).get("leaving")
    stay = ~np.isin(ix.ids, list(leaving)) if leaving else np.ones(len(ix.ids), bool)
    on = np.flatnonzero(stay & (ix.how != NOWHERE))
    down = BITS - FINEST
    wide = (ix.how[on] == WIDE).astype(np.int64)
    key = ((ix.x[on].astype(np.int64) >> down) << (FINEST + 1)) | ((ix.y[on].astype(np.int64) >> down) << 1) | wide
    order = np.lexsort((ix.ids[on], ix.best[on], key))  # the last of each group is the one to show
    on, key = on[order], key[order]
    _, first, count = np.unique(key, return_index=True, return_counts=True)
    ends = first + count - 1
    # the middle of its photos is in the same square, so the page's squares are the same as `members`
    mx = (np.add.reduceat(ix.x[on].astype(np.int64), first) // count).tolist() if len(on) else []
    my = (np.add.reduceat(ix.y[on].astype(np.int64), first) // count).tolist() if len(on) else []
    show = ix.ids[on[ends]].tolist() if len(on) else []
    thumbs = {}
    c = lib.conn()
    for i in range(0, len(show), 5000):
        thumbs.update((r[0], r[1]) for r in c.execute("SELECT id, thumb FROM photos WHERE id IN (SELECT value FROM json_each(?))",
                                                      (json.dumps(show[i:i + 5000]),)))
    w = (key[ends] & 1).tolist() if len(on) else []
    return {"points": [[a, b, n, i, _short(thumbs.get(i)), k] for a, b, n, i, k in zip(mx, my, count.tolist(), show, w)],
            "on_map": len(on), "nowhere": int(np.count_nonzero(stay & (ix.how == NOWHERE))), "wide": int(sum(n for n, k in zip(count.tolist(), w) if k))}


def _short(thumb: str | None) -> str:
    return (thumb or "").replace("\\", "/").rsplit("/", 1)[-1][:8]  # all the page needs for the picture's address


def _members(ix: Index, spot: str) -> np.ndarray:
    """Which rows of the index a spot stands for."""
    if spot == "none":
        return ix.how == NOWHERE
    m = SPOT.fullmatch(spot or "")
    if not m or int(m[1]) > FINEST:
        return np.zeros(len(ix.ids), bool)
    level = int(m[1])
    squares = [tuple(map(int, s.split("_"))) for s in m[3].split(",")[:MOST_SQUARES]]
    want = [(a << BITS) | b for a, b in squares if a < 1 << level and b < 1 << level]
    down = BITS - level
    key = ((ix.x.astype(np.int64) >> down) << BITS) | (ix.y.astype(np.int64) >> down)
    kind = {"": ix.how != NOWHERE, "w": ix.how == WIDE, "e": ix.how < WIDE}[m[2]]
    return kind & np.isin(key, want)


def members(lib: Library, spot: str) -> list[int]:
    ix = index(lib)
    return ix.ids[_members(ix, spot)].tolist()


def about(lib: Library, spot: str) -> dict:
    """What the box beside a spot says: roughly where it is, the years, and the places in it with how many photos each."""
    ix = index(lib)
    mine = _members(ix, spot)
    ids = ix.ids[mine]
    out = {"total": len(ids), "name": "", "years": [], "places": []}
    if not len(ids) or spot == "none":
        return out
    listed = json.dumps(ids.tolist())
    c = lib.conn()
    out["years"] = [y for y in c.execute(
        "SELECT MIN(substr(taken_at,1,4)), MAX(substr(taken_at,1,4)) FROM photos WHERE taken_at IS NOT NULL AND id IN (SELECT value FROM json_each(?))",
        (listed,)).fetchone() if y]
    rows = c.execute("SELECT t.id, t.name, COUNT(*) n FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id WHERE t.grp='Places' AND pt.status!='rejected'"
                     " AND pt.photo_id IN (SELECT value FROM json_each(?)) GROUP BY t.id ORDER BY n DESC, t.name LIMIT 12", (listed,)).fetchall()
    out["places"] = [{"id": r["id"], "name": r["name"].split("/")[-1], "path": r["name"], "n": r["n"]} for r in rows]
    x, y, how = ix.x[mine], ix.y[mine], ix.how[mine]
    if (how == WIDE).all():
        whole = {ix.tags[r["id"]][3] for r in rows if r["id"] in ix.tags and ix.tags[r["id"]][2] == WIDE}
        if len(whole) == 1:
            out["name"] = f"Somewhere in {whole.pop()}"
            return out
    sure = how < WIDE if (how < WIDE).any() else how == WIDE
    mx, my = float(np.median(x[sure])), float(np.median(y[sure]))
    far = float(np.percentile(atlas.km(mx, my, x[sure], y[sure]), 90))
    # a photo that is really there, not a point between two towns
    k = int(np.argmin(atlas.km(mx, my, x[sure], y[sure])))
    name = atlas.near(int(x[sure][k]), int(y[sure][k])) if far < 400 else ""
    out["name"] = (f"Near {name}" if far < 40 else f"Around {name}") if name else ""
    return out


def place_spot(lib: Library, name: str, location: str, tag_ids: list[int]) -> list[int] | None:
    """Where one of the family's named places is, to show it on the map."""
    ix = index(lib)
    sure = [ix.tags[t] for t in tag_ids if t in ix.tags and ix.tags[t][2] == PLACE]
    if sure:
        return list(sure[0][:2])
    found = atlas.resolve("/".join(p for p in (location.strip("/"), name) if p))
    return [found.x, found.y] if found and found.how == atlas.EXACT else None
