"""Similar photos for the viewer's side panel: the photos that look most like the one on screen.

It reuses the look fingerprint the duplicate finder already keeps for every photo (`photos.dhash`: a 64-bit
shape hash of the grid tile plus its average colour), so nothing new is read from the drive. The fingerprints
are held in one small numpy array per library (about 20 bytes a photo: 2 MB for 100,000 photos) and rebuilt
only when the catalog changes. Ranking one photo against all of them takes a few milliseconds.

Closeness = differing shape bits (0-64) + colour difference / 24, minus a little for the same event, so a
burst or the same scene from a moment later ranks first. Photos further than MAX_DISTANCE aren't shown.

Archived photos are included on purpose (marked `archived`): Similar photos is one of the two places the
family can still come across them, with the Archive tab.
"""
from __future__ import annotations

import threading

import numpy as np

from . import jobs
from .catalog import Library

MAX_DISTANCE = 22.0
_lock = threading.Lock()
_index: dict = {}  # db path -> (generation, ids, shape hashes, colours, events)
_building = threading.Lock()


def _build(lib: Library):
    c = lib.conn()
    rows = c.execute(
        "SELECT id, dhash, event_id FROM photos WHERE kind='photo' AND status!='missing'"
        " AND dhash IS NOT NULL AND length(dhash) >= 22").fetchall()
    n = len(rows)
    ids = np.empty(n, dtype=np.int64)
    shape = np.empty(n, dtype=np.uint64)
    colour = np.empty((n, 3), dtype=np.int16)
    events = np.empty(n, dtype=np.int64)
    for i, r in enumerate(rows):
        h = r["dhash"]
        ids[i] = r["id"]
        shape[i] = np.uint64(int(h[:16], 16))
        colour[i] = (int(h[16:18], 16), int(h[18:20], 16), int(h[20:22], 16))
        events[i] = r["event_id"] or -1
        if i % 500 == 0:
            jobs.breathe()
    return ids, shape, colour, events


def index(lib: Library, generation) -> tuple:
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


def similar(lib: Library, pid: int, n: int = 10, generation=None) -> list[dict]:
    ids, shape, colour, events = index(lib, generation)
    where = np.nonzero(ids == pid)[0]
    if not len(where) or not len(ids):
        return []
    me = where[0]
    v = int(shape[me])
    if not 6 <= bin(v).count("1") <= 58:  # an almost flat picture looks like everything
        return []
    dist = _popcount(shape ^ shape[me]).astype(np.float32)
    dist += np.abs(colour - colour[me]).sum(axis=1).astype(np.float32) / 24.0
    if events[me] >= 0:
        dist -= np.where(events == events[me], 2.0, 0.0).astype(np.float32)
    dist[me] = np.inf
    k = min(n + 20, len(ids) - 1)  # room to drop exact copies of this file, which the viewer lists already
    if k <= 0:
        return []
    best = np.argpartition(dist, k - 1)[:k]
    best = best[np.argsort(dist[best])]
    picked = [(int(ids[i]), float(dist[i])) for i in best if dist[i] <= MAX_DISTANCE]
    if not picked:
        return []
    c = lib.conn()
    mine = c.execute("SELECT quick_hash, content_key FROM photos WHERE id=?", (pid,)).fetchone()
    q = ",".join("?" * len(picked))
    rows = {r["id"]: r for r in c.execute(
        f"SELECT id, path, filename, kind, thumb, taken_at, date_source, width, height, quick_hash, content_key, status"
        f" FROM photos WHERE id IN ({q})", [i for i, _ in picked])}
    out = []
    for i, d in picked:
        r = rows.get(i)
        if r is None or (mine and ((mine["quick_hash"] and r["quick_hash"] == mine["quick_hash"])
                                   or (mine["content_key"] and r["content_key"] == mine["content_key"]))):
            continue
        if len(out) >= n:
            break
        x = {k: r[k] for k in ("id", "path", "filename", "kind", "thumb", "taken_at", "date_source", "width", "height")}
        x["archived"] = r["status"] == "archived"
        x["closeness"] = max(0, min(100, round(100 - max(d, 0) * 100 / 64)))
        out.append(x)
    return out
