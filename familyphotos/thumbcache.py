"""Fast grid tiles.

The grid shows hundreds of small images at once. Reading that many separate files from an
external hard drive is slow (each one costs a disk seek), so grid tiles are kept as 256 px JPEGs
packed into one SQLite file:

* ``_PhotoLibrary/tiles.sqlite`` on the drive: travels with the library, filled by scans and by
  a background backfill for older libraries.
* ``%LOCALAPPDATA%/FamilyPhotos/thumb-cache/<library id>.sqlite`` on this computer: a copy on the
  internal disk, so after the first pass the grid never touches the external drive.

The 512 px previews stay as separate files in ``thumbs/`` because the viewer and Claude's
tagging runs read them directly. Either tile store can be deleted at any time; it is rebuilt.

Two more layers keep browsing quick without a big memory bill:

* ``MemCache``: a small in-memory LRU of recently shown tiles and previews, capped by *bytes*
  (``FAMILYPHOTOS_MEM_CACHE_MB``, default 64 MB, 0 turns it off).
* ``%LOCALAPPDATA%/FamilyPhotos/thumb-cache/<library id>-previews.sqlite``: a copy of each 512 px
  preview the viewer opened, capped at ``PREVIEW_CACHE_BYTES`` (oldest dropped first), so stepping
  back through photos never touches the external drive again.

Cache keys carry the photo file's mtime as well as the preview path, so a rewritten file (crop,
rescan, date fix) never shows an old picture: its old entries just stop being asked for.
"""
from __future__ import annotations

import io
import os
import shutil
import sqlite3
import threading
import time
from collections import OrderedDict

from PIL import Image

from . import jobs, paths
from .catalog import Library, mapped_reads

TILE_SIZE = 256
MIN_FREE_BYTES = 5 * 1024**3  # leave the computer at least 5 GB free
DEFAULT_MEM_CACHE_MB = 64
PREVIEW_CACHE_BYTES = 1024**3  # 512 px previews kept on this computer


class MemCache:
    """Thread-safe LRU of small JPEGs, capped by total bytes (not item count)."""

    def __init__(self, max_bytes: int):
        self.max_bytes = max(0, int(max_bytes))
        self.bytes = 0
        self._d: OrderedDict = OrderedDict()
        self._lock = threading.Lock()
        self.hits = self.misses = 0

    def get(self, key):
        if not self.max_bytes:
            return None
        with self._lock:
            data = self._d.get(key)
            if data is None:
                self.misses += 1
                return None
            self._d.move_to_end(key)
            self.hits += 1
            return data

    def put(self, key, data: bytes) -> None:
        n = len(data)
        if not self.max_bytes or n > self.max_bytes // 4:  # one huge item mustn't flush everything
            return
        with self._lock:
            old = self._d.pop(key, None)
            if old is not None:
                self.bytes -= len(old)
            self._d[key] = data
            self.bytes += n
            while self.bytes > self.max_bytes and self._d:
                _, gone = self._d.popitem(last=False)
                self.bytes -= len(gone)

    def forget(self, pred) -> None:
        """Drop every entry whose key matches ``pred(key)``."""
        with self._lock:
            for k in [k for k in self._d if pred(k)]:
                self.bytes -= len(self._d.pop(k))

    def clear(self) -> None:
        with self._lock:
            self._d.clear()
            self.bytes = 0

    def __len__(self) -> int:
        return len(self._d)


def _mem_cap_from_env() -> int:
    try:
        mb = float(os.environ.get("FAMILYPHOTOS_MEM_CACHE_MB", DEFAULT_MEM_CACHE_MB))
    except ValueError:
        mb = DEFAULT_MEM_CACHE_MB
    return int(max(0.0, mb) * 1024 * 1024)


MEM = MemCache(_mem_cap_from_env())


def _empty_mem_cache() -> None:
    MEM.clear()


jobs.on_memory_tight(_empty_mem_cache)  # recently viewed pictures are the first thing to give back


def configure_memory(max_bytes: int) -> MemCache:
    """Replace the shared memory cache (tests, or a settings change)."""
    global MEM
    MEM = MemCache(max_bytes)
    return MEM


def _still(lib: Library, items: list[tuple[str, bytes]]) -> list[tuple[str, bytes]]:
    """The ones whose photo is still in the library. A picture read a moment ago may be of a photo that was hidden or taken out of the
    library since, and must not come back: whoever takes it out saves that first and clears the store after, both looked at under
    the store's lock."""
    rels = list({k.partition("|")[0] for k, _ in items})
    c, there = lib.conn(), set()
    for n in range(0, len(rels), 500):
        part = rels[n:n + 500]
        there |= {r[0] for r in c.execute(f"SELECT thumb FROM photos WHERE status!='missing' AND thumb IN ({','.join('?' * len(part))})", part)}
    return [x for x in items if x[0].partition("|")[0] in there]


class TileStore:
    def __init__(self, path: str):
        self.path = path
        self._local = threading.local()
        self.lock = threading.Lock()  # one writer at a time

    def conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "c", None)
        if c is None:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            c = sqlite3.connect(self.path, timeout=30)
            try:
                c.execute("PRAGMA journal_mode = WAL")
            except sqlite3.DatabaseError:
                pass
            c.execute("PRAGMA synchronous = NORMAL")
            c.execute(f"PRAGMA mmap_size = {mapped_reads(self.path)}")
            c.execute("CREATE TABLE IF NOT EXISTS tiles (key TEXT PRIMARY KEY, data BLOB NOT NULL)")
            self._local.c = c
        return c

    def close_thread(self) -> None:
        c = getattr(self._local, "c", None)
        if c is not None:
            c.close()
            self._local.c = None

    def get(self, key: str) -> bytes | None:
        try:
            r = self.conn().execute("SELECT data FROM tiles WHERE key=?", (key,)).fetchone()
        except sqlite3.Error:
            return None
        return r[0] if r else None

    def has(self, key: str) -> bool:
        try:
            return self.conn().execute("SELECT 1 FROM tiles WHERE key=?", (key,)).fetchone() is not None
        except sqlite3.Error:
            return False

    def put_many(self, items: list[tuple[str, bytes]], lib: Library | None = None) -> None:
        """With `lib`: only pictures of photos that are still in it (see `_still`)."""
        if not items:
            return
        with self.lock:
            try:
                items = _still(lib, items) if lib else items
                c = self.conn()
                c.executemany("INSERT OR REPLACE INTO tiles(key, data) VALUES (?, ?)", items)
                c.commit()
            except sqlite3.Error:
                pass

    def put(self, key: str, data: bytes, lib: Library | None = None) -> None:
        self.put_many([(key, data)], lib)

    def keys(self) -> set[str]:
        try:
            return {r[0] for r in self.conn().execute("SELECT key FROM tiles")}
        except sqlite3.Error:
            return set()


class PreviewStore(TileStore):
    """512 px previews on this computer's disk, capped by total bytes; oldest written go first."""

    def __init__(self, path: str, max_bytes: int = PREVIEW_CACHE_BYTES):
        super().__init__(path)
        self.max_bytes = max_bytes
        self._total: int | None = None

    def conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "c", None)
        if c is None:
            c = super().conn()
            c.execute("CREATE TABLE IF NOT EXISTS previews (key TEXT PRIMARY KEY, data BLOB NOT NULL,"
                      " size INTEGER NOT NULL, at REAL NOT NULL)")
            c.execute("CREATE INDEX IF NOT EXISTS previews_at ON previews(at)")
        return c

    def get(self, key: str) -> bytes | None:
        try:
            r = self.conn().execute("SELECT data FROM previews WHERE key=?", (key,)).fetchone()
        except sqlite3.Error:
            return None
        return r[0] if r else None

    def total(self) -> int:
        if self._total is None:
            try:
                self._total = int(self.conn().execute("SELECT COALESCE(SUM(size), 0) FROM previews").fetchone()[0])
            except sqlite3.Error:
                self._total = 0
        return self._total

    def put(self, key: str, data: bytes, lib: Library | None = None) -> None:
        if len(data) > self.max_bytes:
            return
        with self.lock:
            try:
                if lib and not _still(lib, [(key, data)]):
                    return
                c = self.conn()
                total = self.total()
                old = c.execute("SELECT size FROM previews WHERE key=?", (key,)).fetchone()
                if old:
                    total -= old[0]
                c.execute("INSERT OR REPLACE INTO previews(key, data, size, at) VALUES (?, ?, ?, ?)",
                          (key, data, len(data), time.time()))
                total += len(data)
                if total > self.max_bytes:  # trim to 90% so this doesn't run on every write
                    goal = int(self.max_bytes * 0.9)
                    gone = []
                    for k, n in c.execute("SELECT key, size FROM previews ORDER BY at"):
                        if total <= goal:
                            break
                        if k == key:
                            continue
                        gone.append((k,))
                        total -= n
                    c.executemany("DELETE FROM previews WHERE key=?", gone)
                c.commit()
                self._total = total
            except sqlite3.Error:
                self._total = None

    def put_many(self, items: list[tuple[str, bytes]], lib: Library | None = None) -> None:
        for k, d in items:
            self.put(k, d, lib)

    def has(self, key: str) -> bool:
        return self.get(key) is not None

    def keys(self) -> set[str]:
        try:
            return {r[0] for r in self.conn().execute("SELECT key FROM previews")}
        except sqlite3.Error:
            return set()


def make_tile(jpeg_bytes: bytes, size: int = TILE_SIZE) -> bytes | None:
    """Square-ish 256 px tile from a 512 px preview."""
    try:
        with Image.open(io.BytesIO(jpeg_bytes)) as im:
            im.draft("RGB", (size, size))
            im = im.convert("RGB")
            im.thumbnail((size, size), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=78, optimize=True)
            return buf.getvalue()
    except Exception:
        return None


_stores: dict[str, TileStore] = {}
_stores_lock = threading.Lock()


def _store(path: str, cls=TileStore) -> TileStore:
    with _stores_lock:
        if path not in _stores:
            _stores[path] = cls(path)
        return _stores[path]


def drive_store(lib: Library) -> TileStore:
    return _store(os.path.join(lib.lib_dir, "tiles.sqlite"))


def local_store(lib: Library) -> TileStore | None:
    lib_id = lib.info.get("id")
    if not lib_id:
        return None
    if os.path.normcase(paths.app_data_dir()) in os.path.normcase(lib.lib_dir):
        return None  # the catalog already lives on this computer
    path = os.path.join(paths.app_data_dir(), "thumb-cache", f"{lib_id}.sqlite")
    if not os.path.exists(path) and not _room(paths.app_data_dir()):
        return None
    return _store(path)


def preview_store(lib: Library) -> PreviewStore | None:
    """This computer's copy of the 512 px previews (None when the library already lives here)."""
    lib_id = lib.info.get("id")
    if not lib_id:
        return None
    if os.path.normcase(paths.app_data_dir()) in os.path.normcase(lib.lib_dir):
        return None
    path = os.path.join(paths.app_data_dir(), "thumb-cache", f"{lib_id}-previews.sqlite")
    if not os.path.exists(path) and not _room(paths.app_data_dir()):
        return None
    return _store(path, PreviewStore)


def _room(folder: str) -> bool:
    try:
        return shutil.disk_usage(folder).free > MIN_FREE_BYTES
    except OSError:
        return False


def read_preview(lib: Library, rel: str) -> bytes | None:
    """The 512 px preview file."""
    try:
        with open(os.path.join(lib.lib_dir, *rel.split("/")), "rb") as f:
            return f.read()
    except OSError:
        return None


def read_tile(lib: Library, rel: str) -> bytes | None:
    """Grid tile: this computer's cache, then the drive's pack, then made from the preview."""
    local = local_store(lib)
    if local:
        data = local.get(rel)
        if data:
            return data
    pack = drive_store(lib)
    data = pack.get(rel)
    if not data:
        big = read_preview(lib, rel)
        if big is None:
            return None
        data = make_tile(big) or big
        pack.put(rel, data, lib)
    if local:
        local.put(rel, data, lib)
    return data


def _version(rel: str, version) -> str:
    return f"{rel}|{version}" if version is not None else rel


def cached_tile(lib: Library, rel: str, version=None) -> bytes | None:
    """Grid tile through the memory cache. ``version`` (the photo file's mtime) keeps a rewritten
    photo from showing its old picture."""
    key = (lib.lib_dir, "t", _version(rel, version))
    data = MEM.get(key)
    if data is None:
        data = read_tile(lib, rel)
        if data is not None:
            MEM.put(key, data)
    return data


def cached_preview(lib: Library, rel: str, version=None) -> bytes | None:
    """512 px preview: memory, then this computer's preview cache, then the drive."""
    vkey = _version(rel, version)
    key = (lib.lib_dir, "l", vkey)
    data = MEM.get(key)
    if data is not None:
        return data
    local = preview_store(lib)
    if local is not None:
        data = local.get(vkey)
    if data is None:
        data = read_preview(lib, rel)
        if data is None:
            return None
        if local is not None and _room(os.path.dirname(local.path)):
            local.put(vkey, data, lib)
    MEM.put(key, data)
    return data


def forget(lib: Library, rel: str | None = None) -> None:
    """Drop memory-cached tiles/previews of one preview path (or the whole library)."""
    def match(k) -> bool:
        return k[0] == lib.lib_dir and (rel is None or k[2] == rel or k[2].startswith(rel + "|"))

    MEM.forget(match)


class Warmer:
    """Background: make missing tiles on the drive and copy all tiles to this computer, newest first."""

    def __init__(self, lib: Library, busy=lambda: False):
        self.lib = Library(lib.drive_root, lib.lib_dir)
        self.stop = threading.Event()
        self.done = 0
        self.ctl = jobs.Job("tiles", "Making photo thumbnails", stop=self.stop, busy=busy)
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> "Warmer":
        jobs.register(self.ctl)
        self.thread.start()
        return self

    def _run(self) -> None:
        try:
            self._work()
        finally:
            self.lib.close()
            self.ctl.finish("stopped" if self.stop.is_set() else "done")

    def _work(self) -> None:
        try:
            rows = [r[0] for r in self.lib.conn().execute(
                "SELECT thumb FROM photos WHERE thumb IS NOT NULL AND status NOT IN ('missing','archived') ORDER BY taken_at DESC"
            )]
        except sqlite3.Error:
            return
        finally:
            self.lib.close()
        pack = drive_store(self.lib)
        local = local_store(self.lib)
        have_pack = pack.keys()
        have_local = local.keys() if local else set()
        pending_pack: list[tuple[str, bytes]] = []
        pending_local: list[tuple[str, bytes]] = []
        for i, rel in enumerate(rows):
            if self.stop.is_set():
                break
            if rel in have_local or (local is None and rel in have_pack):
                continue
            data = pack.get(rel) if rel in have_pack else None
            if data is None:
                big = read_preview(self.lib, rel)
                if big is None:
                    continue
                data = make_tile(big) or big
                pending_pack.append((rel, data))
            if local is not None:
                pending_local.append((rel, data))
            self.done += 1
            if len(pending_pack) >= 100 or len(pending_local) >= 300:
                pack.put_many(pending_pack, self.lib)
                if local is not None:
                    local.put_many(pending_local, self.lib)
                pending_pack, pending_local = [], []
                if local is not None and i % 3000 == 0 and not _room(os.path.dirname(local.path)):
                    break
            if i % 50 == 0:
                self.ctl.progress(i, len(rows))
            if not self.ctl.checkpoint():
                break
        pack.put_many(pending_pack, self.lib)
        if local is not None:
            local.put_many(pending_local, self.lib)


def close_thread() -> None:
    """Close this thread's handles on every tile store (called at the end of each web request)."""
    with _stores_lock:
        stores = list(_stores.values())
    for s in stores:
        s.close_thread()
