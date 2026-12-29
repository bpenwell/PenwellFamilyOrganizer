"""Thumbnails other programs made: small pictures that came along with the family's photos, for Manage › Thumbnails.

A picture is only listed for a reason the page can show (`WHY`), judged by where the app first saw it (`lineage.origins`: sorting
changes folders) and where it is now:

  apple    the small copies an Apple photo library keeps beside its photos
  folder   in a folder called Thumbnails, Thumbs...
  name     named as one: IMG_1_thumb.jpg, tn_IMG_1.jpg, IMG_1-150x150.jpg
  cover    an album cover Windows Media Player saved (AlbumArt_{...}_Large.jpg)
  output   numbered pictures a program or script left in its "...output" folder (stills and strips cut from videos)
  tiny     very small, with no camera, place or date of its own

Two groups. `sure` is offered all at once. `check` is only ever picked by hand: the tiny ones, big pictures from an output folder, and
any thumbnail whose full-size photo isn't in the library, because then it may be all that is left of that photo.

It only makes a list. What the family did with a picture (`HELD`: named a person or a pet in it, a story, a heart, a tag, a date) keeps it
out of "all at once". Stills and strips from videos can show a date printed in the picture. Until that is
settled (`_waiting`: the date was read and somebody said yes or no, or there is none), "all at once" leaves it alone unless a box is ticked too.
`dates` finds thumbnails that know when their photo was taken while the photo itself doesn't.
"""
from __future__ import annotations

import json
import re
import threading

from . import jobs, lineage, safety, screenshots, tones
from .catalog import Library
from .metadata import UNCERTAIN_SOURCES

SMALL = 640      # longest side: nothing bigger is a thumbnail by its folder or name
STRIP = 400      # ... by an output folder: somebody's own small exports are bigger than this
TINY = 200
BIGGER = 1.5     # the full-size photo is at least this much bigger, both ways
FAR_BITS = 5     # of the 64 in the shape fingerprint
ALIKE = 0.93     # correlation of the 16x16 pictures

WHY = {
    "apple": "Small copy from an Apple photo library",
    "folder": "From a folder of thumbnails",
    "name": "Named as a thumbnail",
    "cover": "Album cover from a music player",
    "output": "Made by a program or script",
    "tiny": "Very small picture",
}
_APPLE = {"thumbnails", "thumbs", "data", "data.noindex", "previews", "derivatives", "proxies"}
_FOLDERS = {"thumbnails", "thumbnail", "thumbs", "thumb", ".thumbnails", ".thumbs", "_thumbs", "_thumbnails"}
_OUTPUT = re.compile(r"(?:^|[-_ ])output$", re.I)
_NUMBERED = re.compile(r"\d[\d_-]*$")
_NAME = re.compile(r"^(?:thumb|thumbnail|tn)[-_ ]|[-_ .](?:thumb|thumbnail|tn)$|^thumbnail$|\w-\d{2,3}x\d{2,3}$", re.I)
_COVER = re.compile(r"^albumart(?:small$|_\{)", re.I)
LIVE = "p.status NOT IN ('missing','archived') AND p.kind='photo'"


def judge(path: str, width: int, height: int, camera: bool, known: bool) -> tuple[str, bool] | None:
    """(why, is it sure) for one place a picture is or was; None when it isn't a thumbnail. `known`: it has a place or a date of its own."""
    folder, _, name = path.rpartition("/")
    stem = name.rsplit(".", 1)[0]
    parts = [p.lower() for p in folder.split("/")]
    side = max(width, height)
    if _COVER.match(stem) and not camera:
        return "cover", True
    if side <= SMALL:
        if safety.in_photo_library(folder):
            at = next(i for i in range(len(parts)) if safety.in_photo_library(parts[i]))
            if _APPLE & set(parts[at + 1:]):
                return "apple", True
        if _FOLDERS & set(parts):
            return "folder", True
        if _NAME.search(stem) and not camera:
            return "name", True
    if not camera and _NUMBERED.match(stem) and any(_OUTPUT.search(p) for p in parts):
        return "output", side <= STRIP
    if side <= TINY and not camera and not known:
        return "tiny", False
    return None


def ensure_schema(c) -> None:
    from . import dupes

    dupes.ensure_schema(c)
    lineage.ensure_schema(c)
    c.execute("CREATE TABLE IF NOT EXISTS thumb_kept (photo_id INTEGER PRIMARY KEY REFERENCES photos(id) ON DELETE CASCADE)")
    c.commit()


def found(lib: Library) -> dict[int, tuple[str, bool]]:
    """Every picture there is a reason for: id -> (why, sure). Only the catalog is read."""
    c = lib.conn()
    ensure_schema(c)
    out, shots = {}, screenshots.shots(lib)
    for n, r in enumerate(c.execute(
            "SELECT p.id, p.path, o.orig_path, p.width, p.height, p.lat, p.date_source, p.taken_at,"
            " COALESCE(p.camera_make, p.camera_model, '') AS camera"
            f" FROM photos p LEFT JOIN origins o ON o.photo_id=p.id WHERE {LIVE} AND p.width > 0 AND p.height > 0"
            f" AND (MAX(p.width, p.height) <= {SMALL} OR p.path LIKE '%output/%' OR o.orig_path LIKE '%output/%' OR p.filename LIKE 'albumart%')")):
        if n % 500 == 0:
            jobs.breathe()
        if r["id"] in shots:  # it has a page of its own
            continue
        known = r["lat"] is not None or _sure_date(r)
        for path in (r["orig_path"], r["path"]):
            got = path and judge(path, r["width"], r["height"], bool(r["camera"]), known)
            if got and (r["id"] not in out or got[1] and not out[r["id"]][1]):
                out[r["id"]] = got
    return out


def _sure_date(r) -> bool:
    return bool(r["taken_at"] and r["date_source"] and r["date_source"] not in UNCERTAIN_SOURCES)


def full_size(lib: Library, ids, among=None) -> dict[int, int]:
    """The full-size photo of each of these: the bigger one that looks the same, by the fingerprints in the catalog. `among`: look
    only at these photos."""
    ids = set(ids)
    if not ids or among is not None and not among:
        return {}
    import numpy as np

    from .dupes import _Looks

    c = lib.conn()
    which, some = f"{LIVE} AND p.dhash IS NOT NULL", ()
    if among is not None:
        which, some = which + " AND p.id IN (SELECT value FROM json_each(?))", (json.dumps(sorted(ids | among)),)
    n = c.execute(f"SELECT COUNT(*) FROM photos p WHERE {which}", some).fetchone()[0]
    s = _Looks(n).fill(c.execute("SELECT p.id, p.kind, p.dhash, p.look, p.width, p.height, p.taken_at, p.date_source FROM photos p"
                                 f" WHERE {which}", some))
    out = {}
    least, most = s.wide.min(axis=1), s.wide.max(axis=1)
    for pid in ids:
        jobs.breathe()
        k = s.at.get(pid)
        if k is None or not s.has[k]:
            continue
        near = np.nonzero((least >= BIGGER * least[k]) & (most >= BIGGER * most[k]) & s.has
                          & (s.far(np.full(1, k), np.arange(len(s.ids))) <= FAR_BITS))[0]
        near = near[s.shapes_ok(np.full(len(near), k), near)] if len(near) else near
        if len(near):
            r = s._unit(near) @ s._unit(k)
            best = int(r.argmax())
            if r[best] >= ALIKE:
                out[pid] = int(s.ids[near[best]])
    return out


_full_known: dict = {}  # db_path -> (photo ids, a number for how each looked, the full-size photo or None of each thumbnail compared)
_full_lock = threading.Lock()
MANY_NEW = 20_000  # so many new photos: comparing with all of them again is as good


def _full_again(lib: Library, ids) -> dict[int, int]:
    """`full_size`, without comparing again what was compared before. That takes seconds to minutes on a big drive, and while
    pictures are being deleted the catalog changes with every one of them: only thumbnails that are new, or whose full-size photo went or
    changed, are looked for again, and ones without a full-size photo only among the photos that came in since."""
    import numpy as np

    ids = set(ids)
    with _full_lock:
        # as one long text: read row by row, every row waits for its turn beside a delete that is at work (eight times as long)
        text = lib.conn().execute("SELECT group_concat(p.id || ' ' || p.dhash || ' ' || (p.look IS NULL) || ' ' || COALESCE(p.width, 0) || ' '"
                                  f" || COALESCE(p.height, 0), char(10)) FROM photos p WHERE {LIVE} AND p.dhash IS NOT NULL").fetchone()[0]
        now = np.array([(int(x.split(" ", 1)[0]), hash(x)) for x in (text or "").split("\n") if x], np.int64).reshape(-1, 2)
        now = now[np.argsort(now[:, 0])]
        del text
        was, known = _full_known.get(lib.db_path) or (now[:0], {})
        at = np.searchsorted(was[:, 0], now[:, 0])
        same = np.zeros(len(now), bool)
        inside = at < len(was)
        same[inside] = (was[at[inside]] == now[inside]).all(axis=1)
        new, still = set(now[~same, 0].tolist()), now[same, 0]

        def there(i, among=still) -> bool:
            k = np.searchsorted(among, i)
            return bool(k < len(among) and among[k] == i)

        out = {i: known[i] for i in ids if i in known and there(i) and (known[i] is None or there(known[i]))}
        alone = {i for i, full in out.items() if full is None}
        if len(new) > MANY_NEW:
            for i in alone:
                del out[i]
        elif new:
            out.update(full_size(lib, alone, new))
        ask = {i for i in ids - out.keys() if there(i, now[:, 0])}  # not one that was deleted a moment ago
        out.update({**dict.fromkeys(ask), **full_size(lib, ask)})
        for old in [k for k in _full_known if k != lib.db_path]:
            _full_known.pop(old, None)
        _full_known[lib.db_path] = (now, out)
        return {i: full for i, full in out.items() if full is not None}


def _has(c, table: str) -> bool:
    return bool(c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone())


def _waiting(c, ids) -> set[int]:
    """Stills whose printed date, if they have one, isn't settled yet (printed.py reads them)."""
    from . import printed

    printed.ensure_schema(c)
    return {r["id"] for r in c.execute(
        "SELECT p.id, p.taken_at, p.date_source, d.photo_id AS looked, d.date, d.answer FROM photos p LEFT JOIN printed_dates d ON d.photo_id=p.id"
        " WHERE p.id IN (SELECT value FROM json_each(?))", (json.dumps(sorted(ids)),))
        if not _sure_date(r) and (not r["looked"] or r["date"] and r["answer"] != "no")}


def held(lib: Library, ids, stills=(), by_hand: bool = False) -> dict[int, str]:
    """What somebody did with a picture, for the ones that "all at once" leaves alone. `stills`: a yes to the date printed on one of
    these makes it a date set by hand, and that is no reason to keep it. `by_hand`: only what somebody did with this very picture, so
    no name the app or the AI found by itself and no name or place of a whole event."""
    c = lib.conn()
    q = json.dumps(sorted(ids))
    some = "(SELECT value FROM json_each(?))"
    asks = [
        ("You added a tag", f"SELECT photo_id FROM photo_tags WHERE source='user' AND status!='rejected' AND photo_id IN {some}"),
        ("You set its date", f"SELECT id FROM photos WHERE date_source='user' AND id IN {some}"),
        ("A favorite", f"SELECT id FROM photos WHERE priority > 0 AND id IN {some}"),
        ("Has a story", f"SELECT p.id FROM photos p JOIN stories s ON s.target='photo' AND s.target_key=p.path WHERE p.id IN {some}"),
        ("Used for a pet", "SELECT pt.photo_id FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id"
                           f" WHERE t.grp='Pets' AND pt.status='ok' AND pt.photo_id IN {some}"),
        ("Used for a person", "SELECT pt.photo_id FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id"
                              f" WHERE t.grp='People' AND pt.status='ok' AND pt.photo_id IN {some}"),
    ]
    if _has(c, "pets"):
        asks.append(("Used for a pet", f"SELECT photo_id FROM pets WHERE name IS NOT NULL AND source!='suggested' AND photo_id IN {some}"))
    if _has(c, "faces"):
        asks.append(("Used for a person", f"SELECT photo_id FROM faces WHERE person IS NOT NULL AND person_source!='suggested' AND photo_id IN {some}"))
    if by_hand:
        asks = [
            ("You added a tag", "SELECT pt.photo_id FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id JOIN photos p ON p.id=pt.photo_id"
                                " LEFT JOIN events e ON e.id=p.event_id WHERE pt.source='user' AND pt.status!='rejected'"
                                " AND NOT (t.grp='Events' AND t.name=COALESCE(e.name,'') COLLATE NOCASE)"
                                f" AND NOT (t.grp='Places' AND t.name=COALESCE(e.place,'') COLLATE NOCASE) AND pt.photo_id IN {some}"),
            *asks[1:4]]
        if _has(c, "pets"):
            asks.append(("Used for a pet", f"SELECT photo_id FROM pets WHERE name IS NOT NULL AND source='user' AND status='ok' AND photo_id IN {some}"))
        if _has(c, "faces"):
            asks.append(("Used for a person", f"SELECT photo_id FROM faces WHERE person IS NOT NULL AND person_source='user' AND status='ok' AND photo_id IN {some}"))
    out, stills = {}, set(stills)
    for why, sql in asks:  # the last one that fits is shown: people come before everything else
        out.update((r[0], why) for r in c.execute(sql, (q,)) if why != "You set its date" or r[0] not in stills)
    return out


def kept(lib: Library) -> set[int]:
    c = lib.conn()
    ensure_schema(c)
    return {r[0] for r in c.execute(f"SELECT k.photo_id FROM thumb_kept k JOIN photos p ON p.id=k.photo_id WHERE {LIVE}")}


def keep(lib: Library, ids: list[int], on: bool = True) -> dict:
    c = lib.conn()
    ensure_schema(c)
    if on:
        c.executemany("INSERT OR IGNORE INTO thumb_kept (photo_id) SELECT id FROM photos WHERE id=?", [(i,) for i in ids])
    else:
        c.executemany("DELETE FROM thumb_kept WHERE photo_id=?", [(i,) for i in ids])
    c.commit()
    return {"updated": len(ids)}


def counted(lib: Library) -> set[int]:
    """For Manage: the ones there is a clear reason for. (Quick: nothing is compared.)"""
    k = kept(lib)
    return {i for i, (why, _) in found(lib).items() if why != "tiny" and i not in k}


def look(lib: Library) -> dict:
    """Everything the page needs of the whole library: the groups, what holds a picture back, and dates worth saving."""
    c = lib.conn()
    all_ = found(lib)
    k = kept(lib)
    # strips and stills from videos have no full-size photo to look for
    full = _full_again(lib, [i for i, (why, _) in all_.items() if why not in ("output", "cover")])
    group = {i: "sure" if sure and (i in full or why in ("output", "cover")) else "check" for i, (why, sure) in all_.items()}
    rows = {r["id"]: r for r in c.execute("SELECT id, taken_at, date_source FROM photos WHERE id IN (SELECT value FROM json_each(?))",
                                          (json.dumps(sorted({*full, *full.values()})),))}
    best: dict[int, int] = {}  # one thumbnail for each photo: the first that knows its date
    for t in sorted(full):
        p = full[t]
        if t not in rows or p not in rows:
            continue  # deleted just now
        if t in k or p in all_ or p in best or not _sure_date(rows[t]) or _sure_date(rows[p]):
            continue
        if (rows[p]["taken_at"] or "")[:10] != rows[t]["taken_at"][:10]:
            best[p] = t
    stills = [i for i, (why, _) in all_.items() if why == "output"]
    return {"printed": _waiting(c, stills), "why": {i: w for i, (w, _) in all_.items()}, "group": group, "full": full, "kept": k, "held": held(lib, all_, stills),
            "dates": {t: p for p, t in best.items()}}


def listing(lib: Library, seen: dict, params: dict) -> dict:
    """One page of the list. `seen`: from `look`. ?group=sure|check|plain (every other photo that is almost one color), ?kept=1, ?all=1 answers every id "all at once" would take, and with
    &printed=1 also the ones that may show a date nobody has read yet.
    ?show= only these colors (`tones.SHOWS`), ?sort=small|plain, and ?ids=1 answers every id of that list for "Select all": without what
    somebody used, and without the ones that may show a date."""
    one = lambda k, d="": (params.get(k) or [d])[0]  # noqa: E731
    leaving = params.get("leaving") or set()
    here = {i: g for i, g in seen["group"].items() if i not in leaving}
    todo = {i: g for i, g in here.items() if i not in seen["kept"]}
    # a plain blue strip has no date on it: nothing to wait for
    tone = tones.known(lib, here)
    printed = {i for i in seen["printed"] if not tones.flat(tone.get(i))}
    free = [i for i, g in todo.items() if g == "sure" and i not in seen["held"]]
    every = free if one("printed") == "1" else [i for i in free if i not in printed]
    dates = [{"thumb": t, "photo": p} for t, p in seen["dates"].items() if t in todo and p not in leaving]
    if one("all") == "1":
        return {"ids": every, "dates": dates}
    group = one("group") if one("group") in ("check", "plain") else "sure"
    plain = tones.plain(lib) - seen["group"].keys() - screenshots.shots(lib) - leaving
    full_kept = plain & kept(lib) if plain else set()
    if group == "plain":
        ids = sorted(full_kept if one("kept") == "1" else plain - full_kept)
        used = held(lib, ids)
        tone = tones.known(lib, ids)
    else:
        ids = [i for i in here if i in seen["kept"]] if one("kept") == "1" else [i for i, g in todo.items() if g == group]
        used = seen["held"]
    colors, show = dict.fromkeys(tones.SHOWS, 0), one("show")
    for i in ids:
        for s in tones.shows(tone.get(i)):
            colors[s] += 1
    if show in tones.SHOWS:
        ids = [i for i in ids if show in tones.shows(tone.get(i))]
    if one("ids") == "1":
        pick = [i for i in ids if i not in used and i not in printed]
        return {"ids": pick, "left": len(ids) - len(pick)}
    c = lib.conn()
    ensure_schema(c)
    limit, offset = max(1, min(int(one("limit", "60")), 1000)), max(0, int(one("offset", "0")))
    items, total, order = [], len(ids), "first_folder, p.filename, p.id"
    if one("sort") == "small":
        order = f"p.width * p.height, p.size, {order}"
    elif one("sort") == "plain":
        def spread(i):
            t = tone.get(i)
            return (not t or t[0] is None, (t[0] or 0) if t else 0, i)
        ids = sorted(ids, key=spread)[offset:offset + limit]
        at = {i: n for n, i in enumerate(ids)}
    rows = c.execute(
            "SELECT p.id, p.path, p.folder, p.filename, p.kind, p.taken_at, p.date_source, p.width, p.height, p.size, p.thumb, p.status,"
            " COALESCE(o.orig_folder, p.folder) AS first_folder FROM photos p LEFT JOIN origins o ON o.photo_id=p.id"
            f" WHERE p.id IN (SELECT value FROM json_each(?)) ORDER BY {order} LIMIT ? OFFSET ?",
            (json.dumps(ids), limit, 0 if one("sort") == "plain" else offset)).fetchall()
    if one("sort") == "plain":
        rows.sort(key=lambda r: at[r["id"]])
    for r in rows:
        full = seen["full"].get(r["id"])
        items.append({**dict(r), "why": WHY[seen["why"][r["id"]]] if group != "plain" else "Almost one color", "held": used.get(r["id"]), "printed": r["id"] in printed, "full_id": full if full not in leaving else None,
                      "alone": group != "plain" and full is None and seen["why"][r["id"]] not in ("output", "cover")})
    big = {r["id"]: dict(r) for r in c.execute(
        f"SELECT p.id, p.path, p.folder, p.filename, p.kind, p.taken_at, p.date_source, p.width, p.height, p.size, p.thumb, p.status FROM photos p"
        f" WHERE {LIVE} AND p.id IN (SELECT value FROM json_each(?))", (json.dumps([x["full_id"] for x in items if x["full_id"]]),))}
    for x in items:
        x["full"] = big.get(x["full_id"])  # to look at it beside the small one
    return {"total": total, "colors": colors, "offset": offset, "items": items, "sure": sum(g == "sure" for g in todo.values()),
            "check": sum(g == "check" for g in todo.values()), "plain": len(plain) - len(full_kept), "kept": len(full_kept if group == "plain" else seen["kept"] & here.keys()), "all": len(every), "printed": sum(i in printed for i in free), "dates": dates}
