"""Similar photos for the viewer's side panel: the photos that have the most to do with the one on screen.

Every photo gets a score from 0 to 1, made of what the catalog knows already (nothing is read from the drive):

* date    how close in time they were taken, from moments apart down to the same year. A date that may be wrong
          (`UNSURE`) says little;
* look    the fingerprint the duplicate finder keeps (`photos.dhash`: a 64-bit shape hash of the grid tile plus its
          average colour);
* place   how far apart they were taken, or the same Places tag;
* people  the same people and pets;
* tags    the same events, activities, things and keywords;
* event   the same event in the library.

`WEIGHTS` says how much each counts. Only what is known about the photo on screen counts, so one without a place or names is
ranked by the rest. Somebody or something on few photos says more than what is on half the library (`_rarity`).

Archived photos are included (marked `archived`), because Similar photos and the Archive page are the two places where the
family can still come across them, but always after the others: they only fill the places that are left (the family asked for this).

The index is flat numpy arrays (under 60 bytes a photo and 8 a tag), made again only when the catalog changes.
"""
from __future__ import annotations

import threading
from typing import NamedTuple

import numpy as np

from . import jobs
from .catalog import Library

WEIGHTS = {"look": 0.25, "date": 0.25, "place": 0.15, "people": 0.15, "tags": 0.12, "event": 0.08}
MIN_SCORE = 0.2    # less than this in common isn't shown
UNSURE = ("folder", "suspect", "file")
UNSURE_GAP = 30 * 86400.0  # a date that may be wrong never says more than "about the same month"
LOOK = ([0, 4, 10, 16, 22, 28], [1.0, 1.0, 0.7, 0.3, 0.1, 0.0])  # differing shape bits + colour difference / 24; two unrelated photos are about 35 apart
GAP = ([60, 3600, 6 * 3600, 86400, 7 * 86400, 31 * 86400, 366 * 86400, 5 * 366 * 86400],
       [1.0, 0.9, 0.8, 0.7, 0.4, 0.2, 0.05, 0.0])   # seconds apart
FAR = ([0.1, 1, 10, 50, 200], [1.0, 0.8, 0.4, 0.15, 0.0])  # km apart
SAME_LOOK = 3.0    # differing shape bits + colour difference / 24: up to here somebody takes the two for one photo
ALIKE = 0.5        # from here on the look alone says they belong together
WHO = ("People", "Pets")
_NO_DATE = np.iinfo(np.int64).min

_lock = threading.Lock()
_index: dict = {}  # db path -> (generation, Index)
_building = threading.Lock()


class Index(NamedTuple):
    ids: np.ndarray       # sorted
    has_look: np.ndarray
    shape: np.ndarray
    colour: np.ndarray
    events: np.ndarray    # -1: none
    taken: np.ndarray     # seconds, _NO_DATE: none
    sure: np.ndarray
    lat: np.ndarray       # nan: none
    lon: np.ndarray
    archived: np.ndarray
    tag_ids: np.ndarray   # sorted; the photos of tag_ids[k] are tag_rows[tag_start[k]:tag_start[k + 1]]
    tag_start: np.ndarray
    tag_rows: np.ndarray
    who_sum: np.ndarray   # for each photo, the rarity of its people and pets added up
    what_sum: np.ndarray  # and of its other tags, places left out


def _rarity(photos: int, with_tag) -> np.ndarray:
    return np.log1p(photos / np.maximum(with_tag, 1))


def _build(lib: Library) -> Index:
    c = lib.conn()
    n = c.execute("SELECT COUNT(*) FROM photos WHERE kind='photo' AND status!='missing'").fetchone()[0] + 1000  # some may arrive meanwhile
    ids, events, taken = (np.empty(n, dtype=np.int64) for _ in range(3))
    shape, colour = np.zeros(n, dtype=np.uint64), np.zeros((n, 3), dtype=np.int16)
    has_look, sure, archived = (np.zeros(n, dtype=bool) for _ in range(3))
    lat, lon = np.empty(n, dtype=np.float32), np.empty(n, dtype=np.float32)
    i = 0
    for pid, look, event, when, source, la, lo, status in c.execute(
            "SELECT id, dhash, event_id, CASE WHEN length(taken_at)>=10 THEN CAST(strftime('%s', substr(taken_at,1,19)) AS INTEGER) END,"
            " date_source, lat, lon, status FROM photos WHERE kind='photo' AND status!='missing' ORDER BY id LIMIT ?", (n,)):
        ids[i] = pid
        if look and len(look) >= 22:
            v = int(look[:16], 16)
            shape[i] = v
            colour[i] = (int(look[16:18], 16), int(look[18:20], 16), int(look[20:22], 16))
            has_look[i] = 6 <= v.bit_count() <= 58  # an almost flat picture looks like everything
        events[i] = event or -1
        taken[i] = _NO_DATE if when is None else when
        sure[i] = when is not None and source not in UNSURE
        lat[i], lon[i] = (la, lo) if la is not None and lo is not None else (np.nan, np.nan)
        archived[i] = status == "archived"
        i += 1
        if i % 500 == 0:
            jobs.breathe()
    n, ids = i, ids[:i]

    groups = dict(c.execute("SELECT id, grp FROM tags"))
    parts, cur = [], c.execute("SELECT tag_id, photo_id FROM photo_tags WHERE status='ok'")
    while rows := cur.fetchmany(2000):
        parts.append(np.array([tuple(r) for r in rows], dtype=np.int64))
        jobs.breathe()
    pairs = np.concatenate(parts) if parts else np.empty((0, 2), dtype=np.int64)
    del parts
    at = np.searchsorted(ids, pairs[:, 1])
    here = np.zeros(len(pairs), dtype=bool)
    inside = at < n
    here[inside] = ids[at[inside]] == pairs[inside, 1]
    tag, rows = pairs[here, 0], at[here].astype(np.int32)
    order = np.argsort(tag, kind="stable")
    tag, rows = tag[order], rows[order]
    tag_ids, first = np.unique(tag, return_index=True)
    start = np.append(first, len(tag)).astype(np.int64)
    rare = _rarity(n, np.diff(start))
    who = np.array([groups.get(int(t)) in WHO for t in tag_ids], dtype=bool)
    what = np.array([groups.get(int(t)) not in (*WHO, "Places") for t in tag_ids], dtype=bool)

    def total(wanted) -> np.ndarray:
        each = np.repeat(np.where(wanted, rare, 0.0), np.diff(start))
        return np.bincount(rows, weights=each, minlength=n).astype(np.float32)

    return Index(ids, has_look[:n], shape[:n], colour[:n], events[:n], taken[:n], sure[:n], lat[:n], lon[:n], archived[:n],
                 tag_ids, start, rows, total(who), total(what))


def index(lib: Library, generation) -> Index:
    """Made by one request at a time. (Every photo opened meanwhile used to start its own, each slowing down the others:
    on a very big drive nothing else got through for half a minute.)"""
    def kept():
        with _lock:
            got = _index.get(lib.db_path)
        return got[1] if got and got[0] == generation else None

    got = kept()
    if got is None:
        with _building:
            got = kept()
            if got is None:
                got = _build(lib)
                with _lock:
                    _index.clear()  # one library at a time
                    _index[lib.db_path] = (generation, got)
    return got


def _popcount(x: np.ndarray) -> np.ndarray:
    return np.unpackbits(x.view(np.uint8).reshape(-1, 8), axis=1).sum(axis=1)


def _tagged(ix: Index, tag_id: int) -> np.ndarray:
    k = int(np.searchsorted(ix.tag_ids, tag_id))
    if k >= len(ix.tag_ids) or ix.tag_ids[k] != tag_id:
        return ix.tag_rows[:0]
    return ix.tag_rows[ix.tag_start[k]:ix.tag_start[k + 1]]


def _in_common(ix: Index, mine: list[int], sums: np.ndarray, me: int) -> np.ndarray:
    """0 to 1: how much of what is on either photo is on both. The 1.5 keeps one everyday tag from counting as everything."""
    shared = np.zeros(len(ix.ids), dtype=np.float32)
    for t in mine:
        rows = _tagged(ix, t)
        shared[rows] += np.float32(_rarity(len(ix.ids), len(rows)))
    return shared / np.maximum(sums + sums[me] - shared + 1.5, 1.5)


def _place_near(mine: str, other: str) -> float:
    """Two Places tags, such as USA/Maine/Bar Harbor: the same place, or the same part of the country."""
    a, b = mine.casefold().split("/"), other.casefold().split("/")
    same = 0
    for x, y in zip(a, b):
        if x != y:
            break
        same += 1
    if a == b:
        return 1.0
    return 0.6 * same / max(len(a), len(b)) if same >= 2 else 0.0  # the same country says nothing


def _km(ix: Index, me: int) -> np.ndarray:
    la, lo = np.radians(ix.lat), np.radians(ix.lon)
    h = np.sin((la - la[me]) / 2) ** 2 + np.cos(la) * np.cos(la[me]) * np.sin((lo - lo[me]) / 2) ** 2
    return 12742.0 * np.arcsin(np.sqrt(np.clip(h, 0, 1)))


def _apart(ix: Index, me: int) -> np.ndarray:
    return _popcount(ix.shape ^ ix.shape[me]) + np.abs(ix.colour - ix.colour[me]).sum(axis=1) / 24.0


def same_look(lib: Library, pid: int, generation=None, leaving=frozenset()) -> dict | None:
    """The photo in the library that looks the same as this one, by the look alone: not archived, nor on its way out (`leaving`)."""
    ix = index(lib, generation)
    me = int(np.searchsorted(ix.ids, pid))
    if me >= len(ix.ids) or ix.ids[me] != pid or not ix.has_look[me]:
        return None
    apart = np.where(ix.has_look & ~ix.archived, _apart(ix, me), np.inf)
    apart[me] = np.inf
    near = np.nonzero(apart <= SAME_LOOK)[0]
    for i in near[np.argsort(apart[near], kind="stable")]:
        r = None if int(ix.ids[i]) in leaving else lib.conn().execute(
            "SELECT id, thumb FROM photos WHERE id=? AND status NOT IN ('missing','archived')", (int(ix.ids[i]),)).fetchone()
        if r:  # the index can be a few minutes old
            return dict(r)
    return None


def _parts(c, ix: Index, me: int) -> dict[str, np.ndarray]:
    """What is known about this photo, and how close every other one comes in it (0 to 1)."""
    out = {}
    if ix.has_look[me]:
        apart = _apart(ix, me)
        out["look"] = np.where(ix.has_look, np.interp(apart, *LOOK), 0.0)
    if ix.taken[me] != _NO_DATE:
        known = ix.taken != _NO_DATE
        gap = np.abs(np.where(known, ix.taken, ix.taken[me]) - ix.taken[me]).astype(np.float64)
        gap = np.where(ix.sure & ix.sure[me], gap, np.maximum(gap, UNSURE_GAP))
        out["date"] = np.where(known, np.interp(np.log(np.maximum(gap, 1)), np.log(GAP[0]), GAP[1]), 0.0)
    if ix.events[me] >= 0:
        out["event"] = (ix.events == ix.events[me]).astype(np.float32)
    tags = c.execute("SELECT t.id, t.grp, t.name FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id WHERE pt.photo_id=? AND pt.status='ok'",
                     (int(ix.ids[me]),)).fetchall()
    who = [r["id"] for r in tags if r["grp"] in WHO]
    what = [r["id"] for r in tags if r["grp"] not in (*WHO, "Places")]
    if who:
        out["people"] = _in_common(ix, who, ix.who_sum, me)
    if what:
        out["tags"] = _in_common(ix, what, ix.what_sum, me)
    places = [r["name"] for r in tags if r["grp"] == "Places"]
    gps = not np.isnan(ix.lat[me])
    if places or gps:
        near = np.zeros(len(ix.ids), dtype=np.float32)
        if places:
            for tid, name in c.execute("SELECT id, name FROM tags WHERE grp='Places'").fetchall():
                s = max(_place_near(p, name) for p in places)
                if s > 0:
                    rows = _tagged(ix, tid)
                    near[rows] = np.maximum(near[rows], s)
        if gps:
            by_map = np.interp(np.log(np.maximum(np.nan_to_num(_km(ix, me), nan=1e5), 0.01)), np.log(FAR[0]), FAR[1])
            near = np.where(np.isnan(ix.lat), near, by_map)  # where both were on the map, that is surer than a tag
        out["place"] = near
    return out


def _why(ix: Index, me: int, k: int, parts: dict, names: list) -> list[str]:
    """What the two have in common, in a few words for the page."""
    got = {what: float(v[k]) for what, v in parts.items()}
    out = []
    same_day = False
    if "date" in got and ix.taken[k] != _NO_DATE and ix.sure[k] and ix.sure[me]:
        gap = abs(int(ix.taken[k]) - int(ix.taken[me]))
        same_day = int(ix.taken[k]) // 86400 == int(ix.taken[me]) // 86400
        if gap <= 120:
            out.append("Moments apart")
        elif same_day:
            out.append("Same day")
        elif gap <= 7 * 86400:
            out.append("Same week")
    if got.get("event") and not same_day and not out:
        out.append("Same event")
    if got.get("place", 0) >= 0.4:
        out.append("Same place" if got["place"] >= 0.8 else "Nearby")
    people = [r["name"] for r in names if r["grp"] in WHO]
    out += people[:2]
    if len(people) > 2:
        out[-1] += f" and {len(people) - 2} more"
    out += [r["name"].rsplit("/", 1)[-1] for r in names if r["grp"] not in (*WHO, "Places")][:2]
    if got.get("look", 0) >= ALIKE:
        out.append("Looks alike")
    return out


def _best(score: np.ndarray, among: np.ndarray, k: int) -> list[int]:
    rows = np.nonzero(among & (score >= MIN_SCORE))[0]
    if len(rows) > k:
        rows = rows[np.argpartition(-score[rows], k - 1)[:k]]
    return [int(i) for i in rows[np.argsort(-score[rows], kind="stable")]]


def similar(lib: Library, pid: int, n: int = 10, generation=None) -> list[dict]:
    ix = index(lib, generation)
    me = int(np.searchsorted(ix.ids, pid))
    if me >= len(ix.ids) or ix.ids[me] != pid:
        return []
    c = lib.conn()
    parts = _parts(c, ix, me)
    if not parts:
        return []
    score = sum(WEIGHTS[what] * v for what, v in parts.items()) / sum(WEIGHTS[what] for what in parts)
    others = np.ones(len(ix.ids), dtype=bool)
    others[me] = False
    k = n * 3 + 20  # room to drop exact copies
    best = _best(score, others & ~ix.archived, k) + _best(score, others & ix.archived, k)
    if not best:
        return []
    mine = c.execute("SELECT quick_hash, content_key FROM photos WHERE id=?", (pid,)).fetchone()
    rows = {r["id"]: r for r in c.execute(
        "SELECT id, path, filename, kind, thumb, taken_at, date_source, width, height, quick_hash, content_key, status"
        f" FROM photos WHERE status!='missing' AND id IN ({','.join('?' * len(best))})", [int(ix.ids[i]) for i in best])}
    # the index can be a few minutes old while a task saves: what was archived since goes to the back too
    best = sorted((i for i in best if int(ix.ids[i]) in rows), key=lambda i: rows[int(ix.ids[i])]["status"] == "archived")
    seen = {(what, mine[what]) for what in ("quick_hash", "content_key") if mine and mine[what]}  # its own copies are on the page already
    out = []
    for i in best:
        r = rows[int(ix.ids[i])]
        keys = {(what, r[what]) for what in ("quick_hash", "content_key") if r[what]}
        if keys & seen:
            continue
        seen |= keys  # and the same picture is shown once
        x = {key: r[key] for key in ("id", "path", "filename", "kind", "thumb", "taken_at", "date_source", "width", "height")}
        names = c.execute(
            "SELECT t.grp, t.name FROM photo_tags a JOIN photo_tags b ON b.tag_id=a.tag_id AND b.photo_id=? AND b.status='ok'"
            " JOIN tags t ON t.id=a.tag_id WHERE a.photo_id=? AND a.status='ok' ORDER BY t.name", (pid, r["id"])).fetchall()
        x["archived"] = r["status"] == "archived"
        x["closeness"] = max(1, min(100, round(float(score[i]) * 100)))
        x["why"] = _why(ix, me, i, parts, names)
        # ticked to begin with in "Which of these belong together?"
        x["together"] = bool({"Moments apart", "Same day", "Same event", "Looks alike"} & set(x["why"]))
        out.append(x)
        if len(out) >= n:
            break
    return out
