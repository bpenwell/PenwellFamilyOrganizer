"""Duplicates: find copies, and delete the extra ones safely.

Two kinds of matches:
  * exact copies: same full SHA1 or the same quick fingerprint (size + first/last 64 KB)
  * look-alikes: resized or re-saved copies, and burst shots. Candidates come from the 64-bit "difference
    hash" (a few bits apart) and from photos a camera took within a couple of minutes of each other; each
    pair is then checked on a finer 16x16 picture (`look`), and the shapes must match. Every photo in a set
    must look like every other one, so a set can't snowball from one photo into unrelated scenes (2.3: the
    family found a beach at noon grouped with a beach at sunset, and phone screenshots with a canyon).
    Which one to keep is suggested by `bestshot` (sharpest, eyes open, looking at the camera).

Photos in the Archive were dealt with, so they are in no set and no count. They only help a photo that came in later: when it
looks like one of them, it is offered beside the photo that was kept then (`kept_before`), without listing the others again.

Deleting removes the file for good, after the family confirms it in the app (they asked for this: the
Deleted folder was never used). Its tags and stories are copied onto the photo being kept first, and
`lineage` keeps its original name, folder and fingerprint. Files deleted by older versions still wait in
_PhotoLibrary/Deleted and can be put back or emptied from Manage.

Nothing here picks what to delete on its own. `find_groups` only marks sets that are safe to tick (exact
copies, and smaller resized copies of a photo with no people in it); the family ticks them and confirms.
"""
from __future__ import annotations

import functools
import io
import json
import os
import re
import threading
from collections import defaultdict

from PIL import Image

from . import broken, diag, jobs, ownfolders, safety
from .catalog import Library, add_column, now
from .metadata import UNCERTAIN_SOURCES

TRASH = "Deleted"
NEAR_BITS = 4      # candidate look-alike if at most this many of 64 bits differ
LOOK_MATCH = 0.80  # 16x16 pictures this alike (correlation) make two photos look-alikes
LOOK_KEEP = 0.65   # ...and a photo joins a set only if it is at least this alike to every photo in it
BURST_SECONDS = 120  # photos a camera took this close together are compared even if their hashes differ
BURST_BITS = 24    # ...unless their shape hashes are hopelessly far apart
SHAPE_SLACK = 0.12 # width/height ratios may differ by this much (scans, slight crops), not more


# ------------------------------------------------------------------ content keys
def content_key(path: str) -> str | None:
    """Identity of the picture itself, not of the file around it.

    For a JPEG this hashes the compressed image data after the start-of-scan marker (its length plus the
    first and last 64 KB), so writing a new date into the EXIF block, renaming the file or moving it to
    another folder keeps the same key. Other files use size + first/last 64 KB of the whole file.
    """
    import hashlib

    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            start = 0
            if f.read(2) == b"\xff\xd8":  # JPEG: walk the header segments to the image data
                pos = 2
                while pos < size:
                    f.seek(pos)
                    m = f.read(4)
                    if len(m) < 4 or m[0] != 0xFF:
                        break
                    if m[1] == 0xDA:
                        start = pos
                        break
                    pos += 2 + int.from_bytes(m[2:4], "big")
            h = hashlib.sha1(str(size - start).encode())
            f.seek(start)
            h.update(f.read(65536))
            if size - start > 131072:
                f.seek(-65536, os.SEEK_END)
                h.update(f.read(65536))
    except OSError:
        return None
    return ("j" if start else "f") + h.hexdigest()[:24]


# ------------------------------------------------------------------ look hashes
def dhash(jpeg: bytes) -> str | None:
    try:
        with Image.open(io.BytesIO(jpeg)) as im:
            im.draft("RGB", (64, 64))
            rgb = im.convert("RGB")
            g = rgb.convert("L").resize((9, 8), Image.Resampling.LANCZOS)
            px = list(g.tobytes())
            avg = rgb.resize((1, 1), Image.Resampling.BOX).getpixel((0, 0))
    except Exception:
        return None
    mean = sum(px) / len(px)
    if (sum((x - mean) ** 2 for x in px) / len(px)) ** 0.5 < 4:
        return ""  # almost flat (black frame, plain sky): its hash would match anything
    bits = 0
    for row in range(8):
        for col in range(8):
            bits = (bits << 1) | (px[row * 9 + col] > px[row * 9 + col + 1])
    return f"{bits:016x}{avg[0]:02x}{avg[1]:02x}{avg[2]:02x}"  # shape (64 bits) + average colour


def look(jpeg: bytes) -> bytes | None:
    """The grid tile as 16x16 grey pixels (256 bytes), for the finer look-alike check. b"" for a picture
    that is almost one colour (it would match anything); None if it can't be read."""
    try:
        with Image.open(io.BytesIO(jpeg)) as im:
            im.draft("L", (64, 64))
            px = im.convert("L").resize((16, 16), Image.Resampling.BOX).tobytes()
    except Exception:
        return None
    mean = sum(px) / len(px)
    if (sum((x - mean) ** 2 for x in px) / len(px)) ** 0.5 < 6:
        return b""
    return px


def _shape_ok(a, b) -> bool:
    """Same orientation and nearly the same width/height ratio (a phone screenshot isn't a camera photo)."""
    wa, ha, wb, hb = a["width"] or 0, a["height"] or 0, b["width"] or 0, b["height"] or 0
    if not (wa and ha and wb and hb):
        return True
    ra, rb = wa / ha, wb / hb
    if (ra > 1.05) != (rb > 1.05) or (ra < 0.95) != (rb < 0.95):
        return False
    return abs(ra - rb) / max(ra, rb) <= SHAPE_SLACK


def _colour(h: str) -> tuple | None:
    return tuple(int(h[i:i + 2], 16) for i in (16, 18, 20)) if len(h) >= 22 else None


def looks_alike(a: str, b: str) -> bool:
    if bin(int(a[:16], 16) ^ int(b[:16], 16)).count("1") > NEAR_BITS:
        return False
    ca, cb = _colour(a), _colour(b)
    return ca is None or cb is None or sum(abs(x - y) for x, y in zip(ca, cb)) <= 60


def ensure_schema(c) -> None:
    cols = {r[1] for r in c.execute("PRAGMA table_info(photos)")}
    if "dhash" not in cols:
        add_column(c, "photos", "dhash TEXT")
    if "content_key" not in cols:
        add_column(c, "photos", "content_key TEXT")
    if "sharpness" not in cols:
        add_column(c, "photos", "sharpness REAL")
    if "look" not in cols:  # 16x16 grey picture for the finer look-alike check (2.3)
        add_column(c, "photos", "look BLOB")
    c.execute("CREATE TABLE IF NOT EXISTS dupe_keep_all (key TEXT PRIMARY KEY, at TEXT)")
    c.execute(
        "CREATE TABLE IF NOT EXISTS deleted_files (id INTEGER PRIMARY KEY, photo_id INTEGER, orig_path TEXT,"
        " trash_path TEXT, deleted_at TEXT, kept_id INTEGER, row_json TEXT, tags_json TEXT)"
    )
    c.commit()


class LookHasher:
    """Background: work out look hashes for photos scanned before this existed (reads grid tiles)."""

    def __init__(self, lib: Library, busy=lambda: False):
        self.lib = Library(lib.drive_root, lib.lib_dir)
        self.busy = busy
        self.stop = threading.Event()
        self.total = self.done = 0
        self.state = "starting"
        self.ctl = jobs.Job("looks", "Finding Look-Alike Photos", stop=self.stop, busy=busy)
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> "LookHasher":
        jobs.register(self.ctl)
        self.thread.start()
        return self

    def status(self) -> dict:
        return {"state": self.state, "total": self.total, "done": self.done}

    def _run(self) -> None:
        from .thumbcache import read_tile

        try:
            c = self.lib.conn()
            ensure_schema(c)
            rows = c.execute(
                "SELECT id, thumb, dhash FROM photos WHERE kind='photo' AND thumb IS NOT NULL"
                " AND (dhash IS NULL OR look IS NULL) AND status!='missing'"
            ).fetchall()
            keyless = c.execute(
                "SELECT id, path FROM photos WHERE kind='photo' AND content_key IS NULL AND status NOT IN ('missing','archived')"
            ).fetchall()
            self.total = len(rows) + len(keyless)
            self.state = "working" if rows else "done"
            pending = []

            def one(x):
                r, tile = x
                return ((dhash(tile) if tile else "") if r["dhash"] is None else r["dhash"],
                        (look(tile) if tile else None) or b"", r["id"])

            for got in jobs.spread(one, ((r, read_tile(self.lib, r["thumb"])) for r in rows), self.ctl):
                if not self.ctl.checkpoint():
                    break
                pending.append(got)
                self.done += 1
                if len(pending) >= 200:
                    c.executemany("UPDATE photos SET dhash=?, look=? WHERE id=?", pending)
                    c.commit()
                    pending = []
                if self.done % 50 == 0:
                    self.ctl.progress(self.done, self.total)
            c.executemany("UPDATE photos SET dhash=?, look=? WHERE id=?", pending)
            c.commit()
            pending = []
            for r in keyless:
                if not self.ctl.checkpoint():
                    break
                pending.append((content_key(self.lib.abs_path(r["path"])) or "", r["id"]))
                self.done += 1
                if len(pending) >= 200:
                    c.executemany("UPDATE photos SET content_key=? WHERE id=?", pending)
                    c.commit()
                    pending = []
                if self.done % 50 == 0:
                    self.ctl.progress(self.done, self.total)
            c.executemany("UPDATE photos SET content_key=? WHERE id=?", pending)
            c.commit()
            self.state = "stopped" if self.stop.is_set() else "done"
        except Exception:
            self.state = "failed"
        finally:
            self.ctl.finish(self.state if self.state in ("done", "stopped", "failed") else "done")
            self.lib.close()


# ------------------------------------------------------------------ finding groups
NEARLY_SAME = 98  # look-alikes this alike (%) are listed with the same-picture sets
TIERS = {
    "exact": "Exact copies",                 # the same file, byte for byte
    "same": "Nearly identical",  # same image data, different metadata (date written, tags...),
                                             # and look-alikes NEARLY_SAME % alike or more (2.8)
    "similar": "Look-alikes",                # resized or re-saved copies, or burst shots
}
BACKUPISH = re.compile(r"(^|/)(copy|copies|backup|backups|old|temp|tmp|downloads?|duplicates?|_set aside)(/|$)", re.I)


def _name_score(filename: str) -> int:
    """How good a file name is: a real name ('Grandma at the lake') beats a camera number ('IMG_1234'),
    which beats a copy ('IMG_1234 copy', 'IMG_1234 (2)')."""
    stem = os.path.splitext(filename or "")[0]
    if re.search(r"copy|\(\d+\)$", stem, re.I):
        return 0
    if re.fullmatch(r"(img|dsc|dscn|dcim|pict|p|scan|image|photo|mvi|vid)?[ _-]?\d+([ _-]\d+)*", stem, re.I):
        return 1
    return 2


@functools.lru_cache(maxsize=4096)
def _folder_score(folder: str) -> int:
    """How telling the folder is that a copy is in: 2 when its own name says something ("Lake trip"), 1 when only a folder
    around it does ("Lake trip/New folder"), 0 when none does ("New folder", "DCIM", "2005/07", "Old")."""
    from . import foldernames  # only when needed: it brings in the whole phone import

    telling = [n for n in foldernames.names(folder) if not BACKUPISH.search(n)]
    if not telling:
        return 0
    return 2 if foldernames.clean(folder.rpartition("/")[2]) == telling[0] else 1


def _keeper_score(r, user_tags: int | None = None) -> tuple:
    """Which copy to keep: the most pixels first (the sharpest scan wins, whatever its file size), then
    the folder with the more telling name ("Lake trip" over "New folder"), the better file name, a real camera date, family
    tags, not in a backup/downloads folder, the most bytes, then the shortest path. The kept copy gets the others' tags, stories and best date anyway."""
    reliable = r["date_source"] not in UNCERTAIN_SOURCES and r["date_source"] is not None
    return (
        (r["width"] or 0) * (r["height"] or 0),
        _folder_score(r["folder"] or ""),
        _name_score(r["filename"]),
        reliable,
        (r["user_tags"] if user_tags is None else user_tags) or 0,
        not BACKUPISH.search(r["folder"] or ""),
        r["size"] or 0,
        -len(r["path"]),
    )


def group_key(ids) -> str:
    return ",".join(str(i) for i in sorted(int(x) for x in ids))


def _not_duplicates(c) -> dict[str, list[str]]:
    """The sets marked "Not duplicates", also as they are without the photos that were archived or deleted since: {key: the keys it was saved under}."""
    keys = {r[0] for r in c.execute("SELECT key FROM dupe_keep_all")}
    sets = [[int(i) for i in k.split(",")] for k in keys if re.fullmatch(r"\d+(,\d+)+", k)]
    here = {r[0] for r in c.execute("SELECT id FROM photos WHERE status NOT IN ('missing','archived') AND id IN (SELECT value FROM json_each(?))",
                                    (json.dumps(sorted({i for ids in sets for i in ids})),))}
    out = {k: [k] for k in keys}
    for ids in sets:
        was, left = group_key(ids), [i for i in ids if i in here]
        if 1 < len(left) < len(ids):
            out.setdefault(group_key(left), []).append(was)
    return out


def kept_before(c) -> tuple[dict[int, tuple[int, str]], set[int]]:
    """What the family chose in earlier sets: ({archived photo: (the photo kept in its place, when it was archived)}, every photo
    that was kept in place of another). When the kept one went later in favour of a third, that third one counts."""
    from . import archive, lineage

    archive.ensure_schema(c)
    lineage.ensure_schema(c)
    went: dict[int, tuple[int, str]] = {}  # photo -> (kept in its place, when)
    for r in c.execute("SELECT photo_id, reason, at FROM file_changes WHERE reason LIKE 'archive%' OR reason LIKE 'delete%' ORDER BY id"):
        m = re.search(r"\(kept (\d+)\)$", r["reason"])
        if m:
            went[r["photo_id"]] = (int(m[1]), r["at"] or "")
        elif r["reason"].startswith("archive"):
            went.pop(r["photo_id"], None)
    ids = json.dumps(sorted(set(went) | {k for k, _ in went.values()}))
    rows = {r["id"]: r for r in c.execute("SELECT id, status, added_at, archived_at FROM photos WHERE id IN (SELECT value FROM json_each(?))", (ids,))}
    here = {i for i, r in rows.items() if r["status"] not in ("missing", "archived")}
    aside, chosen = {}, set()
    for i in went:
        if i in here:
            continue  # put back since
        at, seen = i, set()
        while at in went and at not in here and at not in seen:
            seen.add(at)
            at, when = went[at]
        if at not in here or (rows[at]["added_at"] or "") > when:
            continue  # (the number of a deleted photo can be given to a new one)
        chosen.add(at)
        if i in rows and rows[i]["status"] == "archived":
            aside[i] = (at, rows[i]["archived_at"] or "")
    return aside, chosen


def _people_counts(c, ids: list[int]) -> dict[int, int]:
    """Faces found (and not ignored) or People tags, per photo."""
    out: dict[int, int] = {}
    if not ids:
        return out
    have_faces = c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='faces'").fetchone()
    for chunk in range(0, len(ids), 900):
        part = ids[chunk:chunk + 900]
        q = ",".join("?" * len(part))
        if have_faces:
            for r in c.execute(f"SELECT photo_id, COUNT(*) n FROM faces WHERE status='ok' AND photo_id IN ({q})"
                               " GROUP BY photo_id", part):
                out[r[0]] = r[1]
        for r in c.execute(f"SELECT pt.photo_id, COUNT(*) n FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id"
                           f" WHERE t.grp='People' AND pt.status!='rejected' AND pt.photo_id IN ({q}) GROUP BY pt.photo_id", part):
            out[r[0]] = max(out.get(r[0], 0), r[1])
    return out


SAME_PIXELS = 2.5  # mean difference (0-255) of the 32x32 grey pictures below which two files hold the same photo


def _small_grey(lib: Library, r, cache: dict):
    """The photo's grid tile as 32x32 grey pixels (cached for one find_groups run)."""
    if r["id"] in cache:
        return cache[r["id"]]
    px = None
    if r["thumb"]:
        from .thumbcache import read_tile

        try:
            tile = read_tile(lib, r["thumb"])
            if tile:
                with Image.open(io.BytesIO(tile)) as im:
                    px = im.convert("L").resize((32, 32), Image.Resampling.BOX).tobytes()
        except Exception:
            px = None
    cache[r["id"]] = px
    return px


# what same_picture found, by the two previews' names: working the sets out again reads nothing off the drive twice
_same_seen: dict = {}


def same_picture(lib: Library, a, b, cache: dict) -> bool:
    """True when two files show the very same photo even though their bytes differ (re-saved, a copy from
    another program, different EXIF): the same size in pixels, and pixel for pixel nearly identical."""
    wa, ha, wb, hb = a["width"] or 0, a["height"] or 0, b["width"] or 0, b["height"] or 0
    if not (wa and ha and wb and hb) or sorted((wa, ha)) != sorted((wb, hb)):
        return False  # a smaller (resized) copy stays a look-alike, marked "Resized copies"
    if not a["thumb"] or not b["thumb"]:
        return False
    key = (lib.db_path, a["thumb"], a["mtime"], b["thumb"], b["mtime"])
    if key in _same_seen:
        return _same_seen[key]
    pa, pb = _small_grey(lib, a, cache), _small_grey(lib, b, cache)
    if not pa or not pb or len(pa) != len(pb):
        return False  # a preview that can't be read now may be there next time
    same = sum(map(abs, map(int.__sub__, pa, pb))) / len(pa) <= SAME_PIXELS
    if len(_same_seen) > 200_000:
        _same_seen.clear()
    _same_seen[key] = same
    return same


class _Looks:
    """What the look-alike check needs of every photo, in flat arrays: about 300 bytes a photo. (As one Python object per
    photo and value, 140,000 photos took over 600 MB.)"""

    def __init__(self, n: int = 0):
        import numpy as np

        self.ids = np.zeros(n, np.int64)
        self.shape = np.zeros(n, np.uint64)     # the 64-bit shape hash
        self.colour = np.full((n, 3), -1, np.int16)  # average colour, -1 when not known
        self.wide = np.zeros((n, 2), np.int64)  # width, height
        self.time = np.full(n, np.nan)          # when a camera took it
        self.look = np.zeros((n, 256), np.uint8)
        self.has = np.zeros(n, bool)            # has a finer picture
        self.at: dict[int, int] = {}            # photo id -> place in the arrays

    def fill(self, rows) -> "_Looks":
        import numpy as np

        k = 0
        for r in rows:
            h = r["dhash"]
            if not h or r["kind"] != "photo" or k >= len(self.ids):
                continue
            v = int(h[:16], 16)
            if not 6 <= v.bit_count() <= 58:  # flat pictures (all black, all sky) match everything
                continue
            self.ids[k], self.shape[k] = r["id"], v
            c = _colour(h)
            if c is not None:
                self.colour[k] = c
            self.wide[k] = (r["width"] or 0, r["height"] or 0)
            t = _camera_time(r)
            if t is not None:
                self.time[k] = t
            b = r["look"]
            if b and len(b) == 256 and min(b) != max(b):
                self.look[k] = np.frombuffer(b, np.uint8)
                self.has[k] = True
            self.at[r["id"]] = k
            k += 1
            if k % 500 == 0:
                jobs.breathe()
        for name in ("ids", "shape", "colour", "wide", "time", "look", "has"):
            setattr(self, name, getattr(self, name)[:k])
        return self

    def _unit(self, k):
        import numpy as np

        v = self.look[k].astype(np.float32)
        v -= v.mean(axis=-1, keepdims=True)
        return v / np.maximum(np.linalg.norm(v, axis=-1, keepdims=True), 1e-9)

    def alike(self, a: int, b: int) -> float | None:
        """Correlation of two photos' 16x16 pictures, or None if one of them hasn't got one yet."""
        x, y = self.at.get(a), self.at.get(b)
        if x is None or y is None or not (self.has[x] and self.has[y]):
            return None
        return float(self._unit(x) @ self._unit(y))

    def shapes_ok(self, x, y):
        """`_shape_ok` for many pairs at once."""
        import numpy as np

        w, h = self.wide[:, 0].astype(float), self.wide[:, 1].astype(float)
        with np.errstate(divide="ignore", invalid="ignore"):
            ra, rb = w[x] / h[x], w[y] / h[y]
            unknown = (w[x] == 0) | (h[x] == 0) | (w[y] == 0) | (h[y] == 0)
            turned = ((ra > 1.05) != (rb > 1.05)) | ((ra < 0.95) != (rb < 0.95))
            return unknown | (~turned & (np.abs(ra - rb) / np.maximum(ra, rb) <= SHAPE_SLACK))

    def far(self, x, y):
        """How many of the 64 bits differ, for many pairs at once."""
        import numpy as np

        d = self.shape[x] ^ self.shape[y]
        if hasattr(np, "bitwise_count"):
            return np.bitwise_count(d).astype(np.int16)
        return np.unpackbits(d.view(np.uint8).reshape(-1, 8), axis=1).sum(axis=1).astype(np.int16)


def _camera_time(r) -> float | None:
    from datetime import datetime

    if r["date_source"] not in ("exif", "xmp") or not r["taken_at"]:
        return None
    try:
        return datetime.fromisoformat(r["taken_at"][:19]).timestamp()
    except (ValueError, OSError, OverflowError):
        return None


PAIRS_AT_ONCE = 8192  # pairs compared on their finer pictures in one go (about 16 MB)
BURST_AHEAD = 400     # a photo is compared with at most this many taken after it within BURST_SECONDS


def _candidates(s: _Looks, step=lambda part: None):
    """Places (x, y) in the arrays of photos that may look alike, in batches: never more in memory than one batch."""
    import numpy as np

    n = len(s.ids)
    # 1: shape hashes a few bits apart, any time, any folder. Two such hashes share at least one 16-bit quarter
    #    (nearly always), so only photos with a quarter in common are compared.
    for band in range(4):
        key = ((s.shape >> np.uint64(band * 16)) & np.uint64(0xFFFF)).astype(np.int64)
        order = np.argsort(key, kind="stable")
        starts = np.flatnonzero(np.r_[True, np.diff(key[order]) != 0]) if n else np.zeros(0, np.int64)
        sizes = np.diff(np.r_[starts, n])
        sizes[sizes > 200] = 0
        left = np.repeat(sizes, np.diff(np.r_[starts, n])) - (np.arange(n) - np.repeat(starts, np.diff(np.r_[starts, n])))
        most = int(sizes.max()) if n else 0
        for ahead in range(1, 200):
            at = np.flatnonzero(left > ahead)
            if not len(at):
                break
            if ahead % 10 == 1:
                step((band + ahead / most) / 5)
            x, y = order[at], order[at + ahead]
            near = s.far(x, y) <= NEAR_BITS
            x, y = x[near], y[near]
            plain = (s.colour[x, 0] < 0) | (s.colour[y, 0] < 0)
            ok = plain | (np.abs(s.colour[x] - s.colour[y]).sum(axis=1) <= 60)
            yield x[ok], y[ok]
    # 2: bursts, photos a camera took within a couple of minutes (camera dates only: a date a person or Claude
    #    guessed is shared by a whole event)
    timed = np.flatnonzero(~np.isnan(s.time) & s.has)
    timed = timed[np.lexsort((s.ids[timed], s.time[timed]))]
    step(0.8)
    for ahead in range(1, min(BURST_AHEAD, len(timed))):
        close = s.time[timed[ahead:]] - s.time[timed[:-ahead]] <= BURST_SECONDS
        if not close.any():
            break
        x, y = timed[:-ahead][close], timed[ahead:][close]
        ok = s.far(x, y) <= BURST_BITS
        yield x[ok], y[ok]


def _look_alike_sets(lib: Library, by_id: dict, reps: list[int], looks: "_Looks | None" = None, load=None,
                     step=lambda part: None, keeper=lambda ids: ids[0], aside=(), like_aside: dict | None = None) -> list[tuple]:
    """("same" | "similar", similarity %, ids, is a burst) for the look-alikes among `reps`.

    `looks` holds the fingerprints of `reps` (made from `by_id` when it isn't given); `load(ids)` puts the whole rows
    of the few photos that have a look-alike in `by_id`; `step(0-1)` hears how far it is. Photos in `aside` (archived) are in no
    set: which photos look like them goes into `like_aside`, {photo: {archived photo: how alike}}."""
    import numpy as np

    s = looks if looks is not None else _Looks(len(reps)).fill(by_id[i] for i in reps)
    alike = s.alike
    neighbours: dict = defaultdict(dict)  # id -> {id: how alike, 0-1}
    for x, y in _candidates(s, lambda part: step(0.6 * part)):
        for k in range(0, len(x), PAIRS_AT_ONCE):
            jobs.breathe()
            a, b = x[k:k + PAIRS_AT_ONCE], y[k:k + PAIRS_AT_ONCE]
            ok = s.shapes_ok(a, b)
            a, b = a[ok], b[ok]
            both = s.has[a] & s.has[b]
            r = np.where(both, np.einsum("ij,ij->i", s._unit(a), s._unit(b)), 0.0)
            # no finer picture yet (an old catalog still being filled in): the hash alone, strictly
            r = np.where(both, r, 1 - s.far(a, b) / 64)
            ok = ~both | (r >= LOOK_MATCH)
            for i, j, v in zip(s.ids[a[ok]].tolist(), s.ids[b[ok]].tolist(), r[ok].tolist()):
                if i in aside or j in aside:
                    if like_aside is not None and not (i in aside and j in aside):
                        photo, old = (j, i) if i in aside else (i, j)
                        like_aside.setdefault(photo, {})[old] = v
                    continue
                neighbours[i][j] = neighbours[j][i] = v
    if load:
        load(neighbours)

    out = []
    placed: set[int] = set()
    grey: dict = {}
    for nth, seed in enumerate(sorted(neighbours, key=lambda i: (-len(neighbours[i]), i))):
        if nth % 50 == 0:  # this part opens small pictures on the drive
            step(0.6 + 0.4 * nth / len(neighbours))
        if seed in placed:
            continue
        jobs.breathe()
        grey.clear()  # only the set at hand is compared pixel by pixel
        members = [seed]
        # most alike first; each new one must be a look-alike of one member and close enough to all of them
        pool = sorted((o for o in neighbours[seed] if o not in placed), key=lambda o: -neighbours[seed][o])
        grew = True
        while grew:
            grew = False
            for o in pool:
                if o in members:
                    continue
                ok = True
                for m in members:
                    r = neighbours[o].get(m)
                    if r is None:
                        r = alike(o, m)
                        if r is None or r < LOOK_KEEP or not _shape_ok(by_id[o], by_id[m]):
                            ok = False
                            break
                if ok:
                    members.append(o)
                    pool += [n for n in neighbours[o] if n not in placed and n not in pool]
                    grew = True
        placed.update(members)
        if len(members) < 2:
            continue
        # the same photo in a file with different bytes (another folder, re-saved): that's not a look-alike
        same = [seed] + [o for o in members[1:]
                         if neighbours[seed].get(o, 0) >= 0.96 and same_picture(lib, by_id[seed], by_id[o], grey)]
        # the one kept of those stands for them among the look-alikes. It used to be `seed` whichever was kept, so a
        # photo could be an extra in both sets: counted twice, and the page's numbers added up to too many
        rest = [keeper(same)] + [o for o in members if o not in same]
        if len(same) > 1:
            out.append(("same", 99, same, False))
        if len(rest) > 1:
            worst = 1.0
            for x in range(len(rest)):
                for y in range(x + 1, len(rest)):
                    r = neighbours[rest[x]].get(rest[y])
                    if r is None:
                        r = alike(rest[x], rest[y])
                    worst = min(worst, 1.0 if r is None else r)
            times = [_camera_time(by_id[i]) for i in rest]
            burst = all(t is not None for t in times) and max(times) - min(times) <= BURST_SECONDS
            out.append(("similar", max(1, min(98, round(worst * 100))), rest, burst))
    return out


def find_groups(lib: Library, include_similar: bool = True, progress=lambda done, total: None) -> dict:
    """Duplicate sets in three tiers. `progress(photos, of)` hears how far it is, and may raise to stop it. A photo is an extra in at most one tier: exact copies are folded
    together first, then files with the same picture data, then look-alikes among what's left."""
    c = lib.conn()
    ensure_schema(c)
    total = c.execute("SELECT COUNT(*) FROM photos WHERE status NOT IN ('missing','archived') AND kind IN ('photo','video')").fetchone()[0]
    step = lambda part: progress(round(part * total), total)  # noqa: E731
    step(0.02)
    by_id: dict = {}  # whole rows, only of photos that have a copy or a look-alike (never of the whole library)

    def load(ids) -> None:
        new = [i for i in ids if i not in by_id]
        for k in range(0, len(new), 900):
            part = new[k:k + 900]
            by_id.update((r["id"], r) for r in c.execute(
                "SELECT p.id, p.path, p.folder, p.filename, p.kind, p.size, p.width, p.height, p.taken_at, p.date_source,"
                " p.thumb, p.mtime, p.quick_hash, p.sha1, p.content_key, p.sharpness, p.added_at"
                f" FROM photos p WHERE p.id IN ({','.join('?' * len(part))}) AND p.status NOT IN ('missing','archived')"
                f" AND p.kind IN ('photo','video') AND {broken.FINE}", part))

    # family tags per photo, in one pass (a sub-query per photo was a big part of the time on a big library)
    user_tags = dict(c.execute(
        "SELECT photo_id, COUNT(*) FROM photo_tags WHERE source='user' AND status!='rejected' GROUP BY photo_id"))

    aside, chosen = kept_before(c)
    places = ownfolders.Places(lib)

    def score(i):  # one in a folder of the family's comes before one in an Apple photo library, a saved page or a disc; of
        # pictures of the same size, the one the family kept before
        pixels, *rest = _keeper_score(by_id[i], user_tags.get(i, 0))
        # a copy in a folder with the label Family goes on to the family; the one in the house folder doesn't
        return (not safety.in_set(by_id[i]["folder"] or ""), pixels, i in chosen, not places.rows or places.goes(i, by_id[i]["folder"] or "", None, ["Family"]), *rest)

    def clusters(ids, keyfuncs):
        parent = {i: i for i in ids}

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        for kf in keyfuncs:
            buckets = defaultdict(list)
            for i in ids:
                k = kf(by_id[i])
                if k:
                    buckets[k].append(i)
            for members in buckets.values():
                if len(members) < 2:
                    continue
                for other in members[1:]:
                    ra, rb = find(members[0]), find(other)
                    if ra != rb:
                        parent[rb] = ra
        out = defaultdict(list)
        for i in ids:
            out[find(i)].append(i)
        return list(out.values())

    def keeper(ids):
        if len(ids) == 1:  # most photos have no copies: nothing to weigh up
            return ids[0]
        return max(ids, key=score)

    groups = []

    # Only photos that share a key with another one can be copies. SQLite finds those in one pass, so the
    # sets below are worked out among the few photos that have copies instead of the whole library.
    # (empty and damaged files are all alike, but they aren't copies of anything: broken.py lists them)
    live = f"status NOT IN ('missing','archived') AND kind IN ('photo','video') AND {broken.FINE}"
    shared: set[int] = set()
    for q in (
        f"SELECT id FROM photos WHERE {live} AND sha1 IN (SELECT sha1 FROM photos WHERE {live} AND sha1 IS NOT NULL"
        " GROUP BY sha1 HAVING COUNT(*)>1)",
        f"SELECT p.id FROM photos p JOIN (SELECT size, quick_hash FROM photos WHERE {live} AND quick_hash IS NOT NULL"
        " AND quick_hash!='' GROUP BY size, quick_hash HAVING COUNT(*)>1) d ON d.size IS p.size AND d.quick_hash=p.quick_hash"
        f" WHERE p.status NOT IN ('missing','archived') AND p.kind IN ('photo','video') AND {broken.FINE}",
        f"SELECT id FROM photos WHERE {live} AND content_key IN (SELECT content_key FROM photos WHERE {live}"
        " AND content_key LIKE 'j%' GROUP BY content_key HAVING COUNT(*)>1)",
    ):
        shared.update(r[0] for r in c.execute(q))
    load(shared)
    shared &= by_id.keys()

    # 1. exact copies: same full SHA1, or same size + first/last 64 KB
    exact = clusters(sorted(shared), [lambda r: r["sha1"], lambda r: r["quick_hash"] and f"{r['size']}:{r['quick_hash']}"])
    reps = []
    for ids in exact:
        k = keeper(ids)
        reps.append(k)
        if len(ids) > 1:
            groups.append(("exact", 100, k, ids))

    # 2. same picture data in different files (e.g. a date was written into one of them)
    for ids in clusters(reps, [lambda r: r["content_key"] if r["content_key"] and r["content_key"].startswith("j") else None]):
        if len(ids) > 1:
            groups.append(("same", 99, keeper(ids), ids))
    same_extra = {i for t, _, k, ids in groups if t == "same" for i in ids if i != k}
    reps = [i for i in reps if i not in same_extra]

    # 3. look-alikes among what's left: candidates from the shape hash and from bursts, checked on the
    #    finer 16x16 picture, and every photo in a set must look like every other one
    bursts: set[str] = set()
    kept_all = _not_duplicates(c)
    step(0.1)
    if include_similar:
        extra = shared.difference(reps)  # copies already in a set of their own
        hashed = "FROM photos WHERE status!='missing' AND kind='photo' AND dhash IS NOT NULL AND dhash!=''"
        room = c.execute(f"SELECT COUNT(*) {hashed}").fetchone()[0]
        looks = _Looks(room).fill(r for r in c.execute(
            f"SELECT id, kind, dhash, look, width, height, taken_at, date_source, status {hashed} ORDER BY id")
            if r["id"] not in extra and (r["status"] != "archived" or r["id"] in aside))
        step(0.4)
        like_aside: dict = {}
        for g in _look_alike_sets(lib, by_id, reps, looks, load, lambda part: step(0.4 + 0.4 * part), keeper, aside, like_aside):
            tier, sim, ids, burst = g
            if burst:
                bursts.add(group_key(ids))
            groups.append((tier, sim, keeper(ids), ids))
        load(like_aside)
        load({kept for kept, _ in aside.values()} if like_aside else ())
        groups += _beside_the_kept_one(groups, kept_all, by_id, looks, aside, like_aside)

    from . import bestshot
    from .blur import blur_pct, is_blurry

    in_sets = sorted({i for _, _, _, ids in groups for i in ids})
    people, sure = _people_counts(c, in_sets), bestshot.people_levels(c, in_sets)
    face_scores = bestshot.photo_scores(c, [i for t, _, _, ids in groups if t == "similar" for i in ids])
    from . import discs, reorganize, videos

    videos.ensure_schema(c)
    length = dict(c.execute("SELECT photo_id, duration_ms FROM video_info WHERE photo_id IN (SELECT value FROM json_each(?))",
                            (json.dumps([i for i in in_sets if by_id[i]["kind"] == "video"]),)))
    filed = {r[0] for r in c.execute("SELECT DISTINCT folder FROM photos WHERE kind='document' AND status!='missing'")}
    never = reorganize.never_moves(lib)
    out, stuck = [], []
    hidden: dict[str, list[str]] = {t: [] for t in TIERS}  # "Not duplicates", so the page can bring them back
    discs_here = discs.Pairs(lib)
    for nth, (tier, sim, keep, ids) in enumerate(groups):
        if nth % 500 == 0:
            step(0.8 + 0.2 * nth / len(groups))
        why: dict = {}
        if tier == "similar":  # the best shot, not just the most pixels (2.3)
            keep, why = bestshot.choose([by_id[i] for i in ids], face_scores, lambda r: score(r["id"]))
        before = [i for i in ids if i in chosen]
        if before:
            pixels = lambda i: (by_id[i]["width"] or 0) * (by_id[i]["height"] or 0)  # noqa: E731
            pick = max(before, key=score)
            if tier == "similar" and keep not in chosen and pixels(pick) >= pixels(keep):
                keep = pick  # what the family chose stays the suggestion, unless a bigger picture came in
            for i in before:
                why.setdefault(i, []).insert(0, "You kept this one before")
        shown = "same" if tier == "similar" and sim >= NEARLY_SAME else tier
        if group_key(ids) in kept_all:
            hidden[shown].append(group_key(ids))
            continue
        jobs.breathe()
        members = [by_id[i] for i in sorted(ids, key=score, reverse=True)]
        first = keep
        keep, disc_pairs, disc_why, in_disc = discs_here.sort_out(members, keep)
        members.sort(key=lambda m: m["id"] != keep)
        dates = {(m["taken_at"] or "")[:10] for m in members}
        items = []
        for m in members:
            it = {k: m[k] for k in ("id", "path", "folder", "filename", "kind", "size", "width", "height",
                                    "taken_at", "date_source", "thumb")}
            it["user_tags"] = user_tags.get(m["id"], 0)
            # `people`: how many, when the app is sure there is somebody. `maybe`: it isn't ("not yet": nobody looked)
            level = sure.get(m["id"], bestshot.NO)
            it["people"] = max(1, people.get(m["id"], 0)) if level == bestshot.YES else 0
            it["uncounted"] = level == bestshot.YES and not people.get(m["id"])  # seen, but no face to count: from behind
            it["maybe"] = {bestshot.MAYBE: "maybe", bestshot.NOT_YET: "not yet"}.get(level, "")
            it["blurry"] = m["kind"] == "photo" and is_blurry(m["sharpness"])
            it["blur_pct"] = blur_pct(m["sharpness"])
            it["why"] = why.get(m["id"], [])
            # "never": in a folder that is left alone. "documents": beside documents, so somebody may have put it there
            it["held"] = "never" if (safety.in_set(m["folder"] or "") and not safety.in_photo_library(m["folder"] or "")) or never(m["path"]) else "documents" if m["folder"] in filed else ""
            # one file of a DVD, a phone's backup or a program never goes on its own; `disc`: which DVD, so the page can offer the whole one
            it["part_of"] = safety.breaks(m["folder"] or "") or ""
            it["disc_kind"] = discs.kind(m["folder"] or "")
            if m["id"] in in_disc and not it["part_of"]:  # a DVD without its VIDEO_TS folder
                it["part_of"], it["disc_kind"], it["held"] = "a DVD", "DVD", "never"
            it["duration_ms"] = length.get(m["id"])
            items.append(it)
        if all(i["part_of"] for i in items) and not disc_pairs and not disc_why:
            # different DVDs with a clip in common, or files of a phone's backup or a program: nobody can or should clean that up
            stuck.append({"name": items[0]["filename"], "part_of": items[0]["part_of"], "folders": [i["folder"] for i in items], "ids": [i["id"] for i in items]})
            continue
        kp = items[0]
        px = lambda x: (x["width"] or 0) * (x["height"] or 0)  # noqa: E731
        ratio = lambda x: round((x["width"] or 0) / (x["height"] or 1), 2)  # noqa: E731
        has_people = any(x["people"] for x in items)
        maybe = "" if has_people else next((w for w in ("maybe", "not yet") if any(x["maybe"] == w for x in items)), "")
        # Safe to tick: nothing is lost (exact copies, the same picture data) or, for look-alikes, every
        # other file is a smaller resized copy of the kept one (same shape, fewer pixels) with nobody in it.
        # look-alikes 98% alike or more (`shown`) are in the middle tab with the "same picture" sets (the family asked
        # for this in 2.8); they keep their own kind, best-shot keeper and are never ticked as safe for that
        resized = tier == "similar" and px(kp) > 0 and all(
            0 < px(x) < px(kp) and abs(ratio(x) - ratio(kp)) <= 0.02 for x in items[1:])
        # what is wrong with a look-alike, beside the one that is suggested: on the page those start as Remove, all others as Keep
        closed = bestshot.eyes_closed(ids, face_scores) if tier == "similar" else set()
        for x in items:
            x["worse"] = "" if tier != "similar" or x is kp else "Smaller copy" if resized else \
                "Eyes closed" if x["id"] in closed and kp["id"] not in closed else "Blurry" if x["blurry"] and not kp["blurry"] else ""
        # a copy beside documents, or in a folder that is left alone, was put there by somebody: never ticked by the app
        # (a copy in an Apple photo library was put there by that program, so it counts as any other)
        placed = any(x["held"] for x in items[1:])
        out.append({
            "kind": tier, "tier": shown, "similarity": sim, "keep": keep, "dates_differ": len(dates) > 1,
            "key": group_key(ids), "people": has_people, "maybe": maybe, "all_blurry": all(x["blurry"] for x in items),
            "burst": group_key(ids) in bursts,
            "resized": resized, "disc_pairs": disc_pairs, "stays": disc_why,
            "safe": not has_people and (not maybe or tier == "exact" and maybe == "not yet") and not placed and keep == first and (tier in ("exact", "same") or resized),
            "items": items,
        })
    order = {"exact": 0, "same": 1, "similar": 2}
    out.sort(key=lambda g: (order[g["tier"]], -g["similarity"], -len(g["items"]), g["items"][0]["path"]))
    return _counted(out, hidden, stuck)


def _beside_the_kept_one(groups: list[tuple], kept_all, by_id: dict, looks: _Looks, aside: dict, like_aside: dict) -> list[tuple]:
    """Sets for photos that came in after a look-alike of theirs was archived: each beside the photo that was kept then, when
    the two weren't found to look alike by themselves. A photo that is still in another set waits until that one is done."""
    busy = {i for _, _, keep, ids in groups if group_key(ids) not in kept_all for i in ids}
    busy -= {keep for tier, _, keep, _ in groups if tier == "exact"} - {i for tier, _, _, ids in groups if tier != "exact" for i in ids}
    kept_ones = {kept for kept, _ in aside.values()}
    fine: dict = defaultdict(set)  # photo -> the ones it was marked "Not duplicates" with
    for key in kept_all:
        ids = {int(i) for i in key.split(",") if i.isdigit()}
        for i in ids & kept_ones:
            fine[i] |= ids
    beside: dict = defaultdict(dict)  # kept photo -> {new photo: how alike}
    for new, olds in like_aside.items():
        if new in busy or new not in by_id:
            continue
        for old in sorted(olds, key=lambda o: -olds[o]):
            kept, when = aside[old]
            if kept == new or kept in busy or kept not in by_id or new in fine[kept] or (by_id[new]["added_at"] or "") < when:
                continue
            r = looks.alike(kept, new)
            # as alike as any two photos in a set, or all but the same picture as the one that was archived for it
            if _shape_ok(by_id[kept], by_id[new]) and (olds[old] >= NEARLY_SAME / 100 or (r is not None and r >= LOOK_KEEP)):
                beside[kept][new] = olds[old] if r is None else r
                break
    return [("similar", max(1, min(NEARLY_SAME - 1, round(min(news.values()) * 100))), kept, [kept, *sorted(news)])
            for kept, news in beside.items()]


def _counted(groups: list[dict], hidden: dict[str, list[str]], stuck: list[dict]) -> dict:
    tiers = {t: {"label": label, "sets": 0, "extra_files": 0, "bytes": 0} for t, label in TIERS.items()}
    for g in groups:
        t = tiers[g["tier"]]
        extra = [i for i in g["items"] if i["id"] != g["keep"]]
        t["sets"] += 1
        t["extra_files"] += len(extra)
        t["bytes"] += sum(i["size"] or 0 for i in extra)
    return {
        "groups": groups, "tiers": tiers, "kept_all": sum(map(len, hidden.values())), "kept_keys": hidden, "stuck": stuck,
        "exact": tiers["exact"]["sets"], "similar": tiers["same"]["sets"] + tiers["similar"]["sets"],
        "extra_files": sum(t["extra_files"] for t in tiers.values()),
    }


def as_it_is_now(lib: Library, found: dict) -> dict:
    """The sets of `found` with what was deleted, archived, put back or marked "Not duplicates" since. That takes a moment,
    where comparing every photo again takes minutes."""
    ids = json.dumps([i["id"] for g in found["groups"] for i in g["items"]])
    c = lib.conn()
    there = {r[0] for r in c.execute(
        "SELECT id FROM photos WHERE status NOT IN ('missing','archived') AND id IN (SELECT value FROM json_each(?))", (ids,))}
    return _narrowed(found, there, _not_duplicates(c))


def last_noted(lib: Library) -> int:
    """The number of the last change written down, to ask `came_back` with later."""
    from . import lineage

    c = lib.conn()
    lineage.ensure_schema(c)
    return c.execute("SELECT COALESCE(MAX(id), 0) FROM file_changes").fetchone()[0]


def came_back(lib: Library, noted: int) -> bool:
    """Was a photo put back that was in the Archive already at that change?"""
    return lib.conn().execute(
        "SELECT 1 FROM file_changes r WHERE r.id>? AND r.reason='restore from archive' AND NOT EXISTS (SELECT 1 FROM file_changes a"
        " WHERE a.photo_id=r.photo_id AND a.id>? AND a.id<r.id AND a.reason LIKE 'archive%') LIMIT 1", (noted, noted)).fetchone() is not None


def without(found: dict, going: set[int]) -> dict:
    """The sets without photos that are on their way out."""
    if not going:
        return found
    return _narrowed(found, {i["id"] for g in found["groups"] for i in g["items"]} - going, set())


def _narrowed(found: dict, there: set[int], not_dupes) -> dict:
    out, hidden = [], {t: list(keys) for t, keys in found["kept_keys"].items()}
    for g in found["groups"]:
        items = [i for i in g["items"] if i["id"] in there]
        live = [i["id"] for i in items]
        if len(live) < 2:
            continue
        key = group_key(live)
        if key in not_dupes:
            hidden[g["tier"]].append(key)
            continue
        out.append({**g, "items": items, "key": key, "keep": g["keep"] if g["keep"] in live else live[0]})
    return _counted(out, hidden, found["stuck"])


def keep_all(lib: Library, keys: list[str], on: bool = True) -> dict:
    """'Not duplicates': these sets stop showing up (until a new look-alike joins one of them)."""
    c = lib.conn()
    ensure_schema(c)
    if on:
        c.executemany("INSERT OR REPLACE INTO dupe_keep_all (key, at) VALUES (?, ?)", [(str(k), now()) for k in keys])
    else:
        saved = _not_duplicates(c)
        c.executemany("DELETE FROM dupe_keep_all WHERE key=?", [(s,) for k in keys for s in saved.get(str(k), [str(k)])])
    c.commit()
    Deleter.changed += 1
    return {"ok": True}


CHANGED = "This set has changed since you looked, so it was left alone."
KEEPER_SET_ASIDE = "The photo to keep is in the Archive or gone, so this copy was left alone."


def still_so(found: dict, tier: str, sets: list[tuple[list[int], int | None]]) -> tuple[list[tuple[list[int], int]], list[int]]:
    """Archive or delete a whole tab of Duplicates: (what may go, photos that stay because their set isn't the same any more).
    `sets` is what somebody saw and confirmed. Each one has to be in one set of this tab in the list as it is now (`found`),
    together with the photo that stays. Nothing is added to what was confirmed."""
    groups = [{i["id"] for i in g["items"]} for g in found["groups"] if g["tier"] == tier]
    of: dict[int, list[int]] = defaultdict(list)  # photo -> the sets it is in
    for n, live in enumerate(groups):
        for i in live:
            of[i].append(n)
    plan, left = [], []
    for ids, keep in sets:
        if keep and keep not in ids and any(groups[n].issuperset(ids) for n in of.get(keep, ())):
            plan.append((ids, keep))
        else:
            left += ids
    # a photo kept in one set can be an extra in another: the set it is kept in goes first, while it is still there
    kept_in: dict[int, list[int]] = defaultdict(list)
    for n, (_, keep) in enumerate(plan):
        kept_in[keep].append(n)
    out, seen = [], set()
    for first in range(len(plan)):
        todo = [(first, False)]
        while todo:
            n, ready = todo.pop()
            if ready:
                out.append(plan[n])
            elif n not in seen:
                seen.add(n)
                todo.append((n, True))
                todo += [(m, False) for i in plan[n][0] for m in kept_in.get(i, ())]
    return out, left


# ------------------------------------------------------------------ deleting and restoring
class CantDelete(Exception):
    pass


def _check_writable(lib: Library) -> None:
    if (lib.info or {}).get("stored_on") == "computer":
        raise CantDelete("This drive was set up so nothing on it is ever changed. "
                         "Files on it can't be deleted from the app.")


def _merge_into(c, src_id: int, keep_id: int) -> None:
    """Give the kept copy everything the family or Claude said about the deleted one."""
    for t in c.execute("SELECT * FROM photo_tags WHERE photo_id=?", (src_id,)).fetchall():
        have = c.execute("SELECT source FROM photo_tags WHERE photo_id=? AND tag_id=?", (keep_id, t["tag_id"])).fetchone()
        if have is None:
            c.execute(
                "INSERT INTO photo_tags (photo_id, tag_id, source, confidence, status, note, updated_at)"
                " VALUES (?,?,?,?,?,?,?)",
                (keep_id, t["tag_id"], t["source"], t["confidence"], t["status"], t["note"], t["updated_at"]),
            )
        elif t["source"] == "user" and have["source"] != "user":
            c.execute("UPDATE photo_tags SET source='user', confidence=?, status=?, updated_at=? WHERE photo_id=? AND tag_id=?",
                      (t["confidence"], t["status"], now(), keep_id, t["tag_id"]))
    src = c.execute("SELECT path, taken_at, date_source FROM photos WHERE id=?", (src_id,)).fetchone()
    keep = c.execute("SELECT path, date_source FROM photos WHERE id=?", (keep_id,)).fetchone()
    if src["date_source"] == "user" or (
        keep["date_source"] in UNCERTAIN_SOURCES and src["date_source"] not in UNCERTAIN_SOURCES and src["taken_at"]
    ):
        if keep["date_source"] != "user":
            c.execute("UPDATE photos SET taken_at=?, date_source=? WHERE id=?", (src["taken_at"], src["date_source"], keep_id))
    c.execute("INSERT OR IGNORE INTO photo_dates(photo_id, day) SELECT ?, day FROM photo_dates WHERE photo_id=?", (keep_id, src_id))
    c.execute("UPDATE stories SET target_key=? WHERE target='photo' AND target_key=?", (keep["path"], src["path"]))


def set_problem(folder: str, done: str = "deleted") -> str | None:
    """Why a file in this folder stays, whatever other copies there are: something else needs it to work."""
    from . import discs

    what = safety.breaks(folder)
    if discs.kind(folder):
        return (f"{what[0].upper()}{what[1:]} stops working when one of its files is taken out, so it stays. Duplicates offers"
                f" to take out the whole {discs.kind(folder)} when all of it is on this drive twice.")
    return what and f"{what[0].upper()}{what[1:]} stops working when one of its files is taken out, so those stay. Copies in other folders can still be {done}."


def last_copies(lib: Library, sets: list[tuple[list[int], int | None]], leaving: set[int] = frozenset()) -> dict:
    """What a delete for good would cost: `last` is how many pictures would have no copy left on the drive, `apple` how many of the
    files sit in an Apple photo library. A set with a photo to keep isn't counted: that one is compared before anything goes.
    `leaving`: photos a delete that is still at work will take, so they are no copy to count on."""
    c = lib.conn()
    going = {int(i) for ids, keep in sets for i in ids if i != keep}
    alone = {int(i) for ids, keep in sets for i in ids if i != keep and (not keep or keep in going or keep in leaving)}
    rows = c.execute("SELECT id, folder, status, size, quick_hash, content_key FROM photos WHERE status!='missing'"
                     " AND id IN (SELECT value FROM json_each(?))", (json.dumps(sorted(going)),)).fetchall()
    apple = sum(r["status"] != "archived" and safety.in_photo_library(r["folder"] or "") for r in rows)
    jpeg = lambda r: r["content_key"] if (r["content_key"] or "").startswith("j") else None  # noqa: E731
    exact = lambda r: (r["quick_hash"], r["size"]) if r["quick_hash"] else None  # noqa: E731
    ask = [r for r in rows if r["id"] in alone]
    have = set()
    if ask:
        for col, vals in (("quick_hash", {r["quick_hash"] for r in ask if r["quick_hash"]}), ("content_key", {jpeg(r) for r in ask} - {None})):
            for r in c.execute(f"SELECT id, path, size, quick_hash, content_key FROM photos WHERE status!='missing' AND {col} IN"
                               " (SELECT value FROM json_each(?))", (json.dumps(sorted(vals)),)):
                if r["id"] not in going and r["id"] not in leaving and os.path.isfile(lib.abs_path(r["path"])):  # it may be gone since the last scan
                    have |= {exact(r), jpeg(r)}
    have.discard(None)
    last = {jpeg(r) or exact(r) or r["id"] for r in ask if not {exact(r), jpeg(r)} & have}
    return {"last": len(last), "apple": apple}


def _same_file(a: str, b: str) -> bool:
    """Do two paths lead to one file on the drive (another spelling, a link)?"""
    if os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b)):
        return True
    try:
        sa, sb = os.stat(a), os.stat(b)
    except OSError:
        return False
    # some drives give every file the number 0, which says nothing
    return bool(sa.st_ino) and (sa.st_dev, sa.st_ino) == (sb.st_dev, sb.st_ino)


def _picture_at(path: str) -> int:
    """Where a JPEG's picture starts, after the notes in front of it (0: not a JPEG, or not found)."""
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        if f.read(2) != b"\xff\xd8":
            return 0
        pos = 2
        while pos < size:
            f.seek(pos)
            m = f.read(4)
            if len(m) < 4 or m[0] != 0xFF:
                return 0
            if m[1] == 0xDA:
                return pos
            pos += 2 + int.from_bytes(m[2:4], "big")
    return 0


def _same_picture(a: str, b: str) -> bool:
    """Compare every byte: of the whole files, or else of the pictures in two JPEGs (a date or a tag may differ)."""
    def same(at_a: int, at_b: int) -> bool:
        if os.path.getsize(a) - at_a != os.path.getsize(b) - at_b:
            return False
        with open(a, "rb") as fa, open(b, "rb") as fb:
            fa.seek(at_a)
            fb.seek(at_b)
            while True:
                x, y = fa.read(1 << 20), fb.read(1 << 20)
                if x != y:
                    return False
                if not x:
                    return True

    if same(0, 0):
        return True
    pa, pb = _picture_at(a), _picture_at(b)
    return bool(pa and pb) and same(pa, pb)


def delete_problem(lib: Library, keep_id: int, r, c) -> str | None:
    """Why this copy can't go for good although another is kept. Sets are found by the start and end of each file, which is
    quick; before a copy is deleted all of it is compared, since the kept one may be damaged in the middle."""
    k = c.execute("SELECT * FROM photos WHERE id=?", (keep_id,)).fetchone()
    a, b = lib.abs_path(r["path"]), lib.abs_path(k["path"])
    if not os.path.isfile(a):
        return None
    alike = bool(r["quick_hash"]) and (r["quick_hash"], r["size"]) == (k["quick_hash"], k["size"])
    if alike or ((r["content_key"] or "").startswith("j") and r["content_key"] == k["content_key"]):
        try:
            if not _same_picture(a, b):
                return "This copy isn't quite the same as the photo to keep: one of the two may be damaged. Both were left alone."
        except OSError:
            return "The two copies couldn't be compared, so both were left alone."
    from . import livephotos

    clips = [p for p in livephotos.companions(lib, r["path"], c) if os.path.splitext(p)[1].lower() in livephotos.CLIP_EXTS]
    if clips and not livephotos.clip_of(lib, k["path"], c):
        return "This copy has the Live Photo's moving part and the one to keep doesn't, so it was left alone."
    return None


def keeper_problem(lib: Library, keep_id: int, src_rel: str, c=None) -> str | None:
    """Why the photo to keep can't be counted on, so its copy at `src_rel` has to stay; None when it's fine.

    The catalog only knows what the last scan saw. Someone may have tidied up in File Explorer since, and then
    the "extra" copy is the last one. Dates, crops and turns made in the app update the size it goes by; a
    photo that got a new size elsewhere still counts while its picture is the same."""
    k = (c or lib.conn()).execute("SELECT path, size, content_key FROM photos WHERE id=?", (keep_id,)).fetchone()
    gone = "The photo to keep isn't on the drive any more, so this copy was left alone. Use Manage › Settings and help › Refresh, then come back."
    if not k:
        return gone
    keep = lib.abs_path(k["path"])
    try:
        if not os.path.isfile(keep):
            return gone
        size = os.path.getsize(keep)
        with open(keep, "rb") as f:
            readable = bool(f.read(1))
    except OSError:
        return "The photo to keep can't be read, so this copy was left alone."
    # (a sharpened copy made a moment ago has no size in the catalog until the next scan)
    if not readable or (k["size"] is not None and size != k["size"] and not (k["content_key"] and content_key(keep) == k["content_key"])):
        return "The photo to keep has changed since the app last looked, so this copy was left alone. Use Manage › Settings and help › Refresh, then come back."
    if _same_file(lib.abs_path(src_rel), keep):
        return "This is the same file as the photo to keep, so it was left alone."
    return None


def scope_problem(is_outside, r, keep_id: int | None, c) -> str | None:
    """Why a photo can't be deleted or archived when it, or the one kept in its place, isn't in one of the library's folders."""
    from . import labels

    if r["status"] != "archived" and is_outside(r["path"]):
        return labels.OUTSIDE
    k = c.execute("SELECT path, status FROM photos WHERE id=?", (keep_id,)).fetchone() if keep_id else None
    return labels.KEEPER_OUTSIDE if k and k["status"] != "archived" and is_outside(k["path"]) else None


def delete_files(lib: Library, ids: list[int], keep_id: int | None = None, job: "jobs.Job | None" = None, is_outside=None) -> dict:
    """Delete these files for good (the family confirmed it in the app). With keep_id, their tags,
    stories and best date go to that photo first, and nothing goes unless that photo is really there.
    Photos outside the folders in the library stay (`is_outside`: from labels.outside, for a job that asks many times).
    Returns how many went and any that couldn't."""
    _check_writable(lib)
    c = lib.conn()
    ensure_schema(c)
    from . import discs, labels, lineage

    is_outside = is_outside or labels.outside(lib)
    moved, errors, freed = [], [], 0
    for pid in ids:
        if pid == keep_id:
            continue
        if job is not None and not job.checkpoint():
            break
        r = c.execute("SELECT * FROM photos WHERE id=?", (pid,)).fetchone()
        if not r:
            if job is not None:
                job.progress(job.done + 1)
            continue
        why = (keeper_problem(lib, keep_id, r["path"], c) or delete_problem(lib, keep_id, r, c)) if keep_id else None  # each time: it may go missing half way
        why = scope_problem(is_outside, r, keep_id, c) or (r["status"] != "archived" and set_problem(r["folder"] or "")) or why
        if why:
            errors.append({"path": r["path"], "error": why})
            if job is not None:
                job.progress(job.done + 1)
            continue
        src = lib.abs_path(r["path"])
        from . import livephotos

        comps = livephotos.companions(lib, r["path"], c)  # a Live Photo's clip and edit files go too
        lineage.record(lib, pid, "delete" + (f" (kept {keep_id})" if keep_id else ""), "", commit=False)
        try:
            if os.path.exists(src):
                size = os.path.getsize(src)
                os.remove(src)
                freed += size
            freed += livephotos.remove(lib, comps)
            livephotos.forget_cache(lib, pid)
        except OSError as e:
            c.rollback()
            errors.append({"path": r["path"], "error": diag.plain(e)})
            if job is not None:
                job.progress(job.done + 1)
            continue
        if r["thumb"]:
            try:
                os.remove(os.path.join(lib.lib_dir, *r["thumb"].split("/")))
            except OSError:
                pass
        if keep_id:
            _merge_into(c, pid, keep_id)
        c.execute("DELETE FROM photos WHERE id=?", (pid,))
        if r["event_id"]:
            c.execute("UPDATE events SET photo_count=(SELECT COUNT(*) FROM photos WHERE event_id=? AND status NOT IN ('missing','archived')) WHERE id=?",
                      (r["event_id"], r["event_id"]))
        c.commit()
        if r["status"] == "archived":
            freed += discs.sweep(lib, r)
        Deleter.gone += 1
        moved.append(r["path"])
        if job is not None:
            job.progress(job.done + 1, detail=r["filename"])
    return {"moved": len(moved), "deleted": len(moved), "freed": freed, "errors": errors}


ACTIONS = {"delete": ("Deleting Photos", "Deleted"), "archive": ("Archiving Photos", "Archived"),
           "restore": ("Putting Photos Back", "Put back")}


class _Batch:
    """One thing the family confirmed: what goes, and how it went."""

    def __init__(self, number: int, plan, action: str, check, tier: str | None, disc: bool = False):
        self.disc = disc  # a whole DVD that is here twice (discs.take_out)
        self.number, self.action, self.check, self.tier = number, action, check, tier
        self.plan = [([int(i) for i in ids if int(i) != keep], keep) for ids, keep in plan]
        self.files = sum(len(ids) for ids, _ in self.plan)
        self.state = "waiting"
        self.result = {"deleted": 0, "archived": 0, "restored": 0, "freed": 0, "bytes": 0, "errors": [], "sets": 0}
        self.done = 0

    def status(self) -> dict:
        errors = list(self.result["errors"])  # the page asks every second: a few examples and the number of each reason
        why: dict[str, int] = {}
        for e in errors:
            why[e["error"]] = why.get(e["error"], 0) + 1
        return {**self.result, "id": self.number, "action": self.action, "tier": self.tier, "state": self.state, "files": self.files,
                "done": round(self.done), "errors": errors[:20], "failed": len(errors),
                "reasons": sorted(([n, w] for w, n in why.items()), reverse=True)[:6]}


class Deleter:
    """Background: delete, archive or put back what the family picked, set by set, with a progress bar and
    time left. `plan` is a list of (ids, id to keep or None). One of these runs at a time (job key "delete"); what is confirmed
    while it works is added to it (`add`), so nobody waits for the one before.
    `after`: a hide that is at work (vault.VaultJob); this one starts when that is done.
    `check(lib, plan)` looks at the plan once more before its first photo goes, for a whole tab (`tier`) of Duplicates: it answers like `still_so`."""

    gone = 0  # how many photos were taken out of a catalog for good, by any of these or by hiding (server._dupes counts on it)
    changed = 0  # goes up with every photo that was deleted, archived, hidden or put back
    _numbers = 0

    def __init__(self, lib: Library, plan: list[tuple[list[int], int | None]], action: str = "delete", check=None, tier: str | None = None, disc: bool = False,
                 after=None):
        self._may(lib, action)
        self.lib = Library(lib.drive_root, lib.lib_dir)
        self.stop = threading.Event()
        self.ctl = jobs.Job("delete", ACTIONS[action][0], stop=self.stop, unit="files",
                            busy=lambda: after.ctl.label if after is not None and after.running() else "")
        self.batches: list[_Batch] = []
        self._lock = threading.Lock()
        self._over = False
        self.error_id = None
        self.add(plan, action, check, tier, disc)
        self.thread = threading.Thread(target=self._run, daemon=True)

    @staticmethod
    def _may(lib: Library, action: str) -> None:
        if action not in ACTIONS:
            raise ValueError("Unknown action.")
        if action == "delete":
            _check_writable(lib)
        else:
            from . import archive

            try:
                archive.archive_rel(lib)
            except archive.CantArchive as e:
                raise CantDelete(str(e)) from None

    def start(self) -> "Deleter":
        jobs.register(self.ctl)
        self.thread.start()
        return self

    def add(self, plan, action: str = "delete", check=None, tier: str | None = None, disc: bool = False) -> int | None:
        """More to do, after what is waiting already. Its number, or None when this one is finishing or was stopped."""
        self._may(self.lib, action)
        with self._lock:
            if self._over or self.stop.is_set():
                return None
            Deleter._numbers += 1
            b = _Batch(Deleter._numbers, plan, action, check, tier, disc)
            self.batches.append(b)
            self.ctl.total += b.files
            return b.number

    @property
    def running(self) -> bool:
        return self.ctl.state in ("working", "paused", "waiting", "stopping")

    def going(self, actions=("delete", "archive")) -> set[int]:
        """Photos on their way out that may still be in the library."""
        with self._lock:
            return {i for b in self.batches if b.state in ("waiting", "working") and b.action in actions for ids, _ in b.plan for i in ids}

    @property
    def result(self) -> dict:
        out = {"action": self.batches[-1].action, "deleted": 0, "archived": 0, "restored": 0, "freed": 0, "bytes": 0, "errors": [], "sets": 0}
        for b in list(self.batches):
            for k, v in b.result.items():
                out[k] = out[k] + v
        if self.error_id:
            out["error_id"] = self.error_id
        return out

    def status(self) -> dict:
        r = self.result
        return {**self.ctl.status(), **r, "errors": r["errors"][:20], "failed": len(r["errors"]), "batches": [b.status() for b in self.batches[-50:]]}

    def _next(self) -> _Batch | None:
        with self._lock:
            b = next((b for b in self.batches if b.state == "waiting"), None)
            if b is None:
                self._over = True
            else:
                b.state = "working"
            return b

    def _look_again(self, b: _Batch) -> None:
        self.ctl.note = "Checking the list once more"
        try:
            plan, left = b.check(self.lib, b.plan)
        finally:
            self.ctl.note = ""
        self._stay(b, left, CHANGED)
        with self._lock:
            b.plan = plan

    def _stay(self, b: _Batch, ids: list[int], why: str) -> None:
        c = self.lib.conn()
        for pid in ids:
            r = c.execute("SELECT path FROM photos WHERE id=?", (pid,)).fetchone()
            b.result["errors"].append({"path": r["path"] if r else "", "error": why})
        self.ctl.progress(self.ctl.done + len(ids))

    def _keeper_stays(self, keep: int) -> bool:
        """One photo of every set stays in the library: a kept photo that was set aside meanwhile doesn't count."""
        k = self.lib.conn().execute("SELECT status FROM photos WHERE id=?", (keep,)).fetchone()
        return bool(k) and k["status"] not in ("missing", "archived")

    def _work(self, b: _Batch, is_outside) -> None:
        from . import archive, discs

        self.ctl.label = ACTIONS[b.action][0]
        before = self.ctl.done
        if b.check:
            self._look_again(b)
        for ids, keep in b.plan:
            if self.stop.is_set():
                return
            if b.check and not self._keeper_stays(keep):
                self._stay(b, ids, KEEPER_SET_ASIDE)
                continue
            if b.disc:
                r = discs.take_out(self.lib, ids, keep, b.action, job=self.ctl, is_outside=is_outside)
                for k in ("deleted", "archived", "freed", "bytes"):
                    b.result[k] += r[k]
            elif b.action == "delete":
                r = delete_files(self.lib, ids, keep, job=self.ctl, is_outside=is_outside)
                b.result["deleted"] += r["deleted"]
                b.result["freed"] += r["freed"]
            elif b.action == "archive":
                r = archive.archive_files(self.lib, ids, keep, job=self.ctl, is_outside=is_outside)
                b.result["archived"] += r["archived"]
                b.result["bytes"] += r["bytes"]
            else:
                r = archive.restore_files(self.lib, ids, job=self.ctl)
                b.result["restored"] += r["restored"]
            Deleter.changed += 1
            b.result["errors"] += r["errors"]
            b.result["sets"] += 1
            b.done = self.ctl.done - before
        b.plan = []

    def _run(self) -> None:
        from . import faces, labels

        state = "done"
        try:
            self.ctl.checkpoint()
            is_outside = labels.outside(self.lib)
            while not self.stop.is_set() and (b := self._next()):
                try:
                    self._work(b, is_outside)
                    b.state = "stopped" if self.stop.is_set() else "done"
                except Exception as e:  # noqa: BLE001 - the next ones may still work
                    self.error_id = diag.record("Deleting photos", e)
                    b.result["errors"].append({"path": "", "error": diag.plain(e)})
                    b.state = state = "failed"
                try:
                    faces.photos_left(self.lib)
                except Exception as e:  # noqa: BLE001 - only tidies the face sorter; what was confirmed is done
                    diag.record("Tidying the face groups", e)
        except Exception as e:  # noqa: BLE001
            self.error_id = diag.record("Deleting photos", e)
            state = "failed"
        finally:
            with self._lock:
                self._over = True
                for b in self.batches:
                    if b.state in ("waiting", "working"):
                        b.state = "stopped" if state == "done" else "failed"
            if self.stop.is_set():
                state = "stopped"
            r = self.result
            said = [f"{ACTIONS[a][1]} {diag.n_of(r[k], 'file')}" for a, k in (("delete", "deleted"), ("archive", "archived"), ("restore", "restored"))
                    if any(b.action == a for b in self.batches)]
            self.ctl.finish(state, ". ".join(said))
            self.lib.close()


def list_deleted(lib: Library) -> list[dict]:
    c = lib.conn()
    ensure_schema(c)
    out = []
    for r in c.execute("SELECT id, photo_id, orig_path, trash_path, deleted_at, kept_id, row_json FROM deleted_files ORDER BY id DESC"):
        row = json.loads(r["row_json"])
        out.append({"id": r["id"], "path": r["orig_path"], "deleted_at": r["deleted_at"], "size": row.get("size"),
                    "thumb": row.get("thumb"), "kind": row.get("kind"),
                    "present": os.path.exists(os.path.join(lib.lib_dir, *r["trash_path"].split("/")))})
    return out


def _row_back(c, row: dict, tags_json: str | None, **changes) -> int:
    """Put a catalog row saved in deleted_files back (with `changes` applied), with its tags. Returns its id."""
    cols = {x[1] for x in c.execute("PRAGMA table_info(photos)")}
    row = {k: v for k, v in {**row, **changes}.items() if k in cols}
    if c.execute("SELECT 1 FROM photos WHERE id=?", (row["id"],)).fetchone() or c.execute(
        "SELECT 1 FROM photos WHERE path=?", (row["path"],)
    ).fetchone():
        c.execute("DELETE FROM photos WHERE path=?", (row["path"],))
        row["id"] = c.execute(f"SELECT {lineage.NEW_ID}").fetchone()[0]
    c.execute(f"INSERT INTO photos ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))
    pid = c.execute("SELECT id FROM photos WHERE path=?", (row["path"],)).fetchone()[0]
    for t in json.loads(tags_json or "[]"):
        c.execute(
            "INSERT OR IGNORE INTO photo_tags (photo_id, tag_id, source, confidence, status, note, updated_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (pid, t["tag_id"], t["source"], t["confidence"], t["status"], t.get("note"), t.get("updated_at")),
        )
    return pid


def restore(lib: Library, del_ids: list[int]) -> dict:
    _check_writable(lib)
    c = lib.conn()
    ensure_schema(c)
    done, errors = 0, []
    for did in del_ids:
        r = c.execute("SELECT * FROM deleted_files WHERE id=?", (did,)).fetchone()
        if not r:
            continue
        src = os.path.join(lib.lib_dir, *r["trash_path"].split("/"))
        dst = lib.abs_path(r["orig_path"])
        if os.path.exists(dst):
            errors.append({"path": r["orig_path"], "error": "A file with that name is back in its place already."})
            continue
        try:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            safety.move_new(src, dst)
        except OSError as e:
            errors.append({"path": r["orig_path"], "error": diag.plain(e)})
            continue
        _row_back(c, json.loads(r["row_json"]), r["tags_json"])
        c.execute("DELETE FROM deleted_files WHERE id=?", (did,))
        c.commit()
        done += 1
    return {"restored": done, "errors": errors}


def empty(lib: Library, del_ids: list[int] | None = None) -> dict:
    """Remove files in Deleted for good. This can't be undone."""
    _check_writable(lib)
    c = lib.conn()
    ensure_schema(c)
    q = "SELECT id, trash_path, row_json FROM deleted_files"
    rows = c.execute(q).fetchall() if del_ids is None else [
        x for x in c.execute(q).fetchall() if x["id"] in set(del_ids)]
    gone, freed = 0, 0
    for r in rows:
        p = os.path.join(lib.lib_dir, *r["trash_path"].split("/"))
        try:
            if os.path.exists(p):
                freed += os.path.getsize(p)
                os.remove(p)
        except OSError:
            continue
        thumb = json.loads(r["row_json"]).get("thumb")
        if thumb:
            try:
                os.remove(os.path.join(lib.lib_dir, *thumb.split("/")))
            except OSError:
                pass
        c.execute("DELETE FROM deleted_files WHERE id=?", (r["id"],))
        gone += 1
    c.commit()
    return {"removed": gone, "freed": freed}


def deleted_preview(lib: Library, del_id: int, large: bool = False) -> bytes | None:
    """A JPEG preview of a file in the old _PhotoLibrary/Deleted folder, so the family can see what's there.
    Uses the preview kept from the catalog when there is one, else makes one from the file (in memory only:
    nothing is written)."""
    import io

    from PIL import Image, ImageOps

    from . import metadata, thumbcache

    c = lib.conn()
    ensure_schema(c)
    r = c.execute("SELECT trash_path, row_json FROM deleted_files WHERE id=?", (del_id,)).fetchone()
    if not r:
        return None
    row = json.loads(r["row_json"] or "{}")
    if row.get("thumb") and not large:
        try:
            data = thumbcache.read_tile(lib, row["thumb"])
            if data:
                return data
        except Exception:
            pass
    src = os.path.join(lib.lib_dir, *r["trash_path"].split("/"))
    if not os.path.isfile(src) or os.path.splitext(src)[1].lower() not in metadata.PHOTO_EXTS:
        return None
    if large:
        return metadata.render_jpeg(src, 1800)
    try:
        with Image.open(src) as img:
            try:
                img.draft("RGB", (400, 400))
            except Exception:
                pass
            img = ImageOps.exif_transpose(img).convert("RGB")
            img.thumbnail((360, 360))
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=80)
            return buf.getvalue()
    except Exception:
        return None
