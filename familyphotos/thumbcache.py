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
"""
from __future__ import annotations

import io
import os
import shutil
import sqlite3
import threading

from PIL import Image

from . import jobs, paths
from .catalog import Library

TILE_SIZE = 256
MIN_FREE_BYTES = 5 * 1024**3  # leave the computer at least 5 GB free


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
            c.execute("PRAGMA mmap_size = 268435456")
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

    def put_many(self, items: list[tuple[str, bytes]]) -> None:
        if not items:
            return
        with self.lock:
            try:
                c = self.conn()
                c.executemany("INSERT OR REPLACE INTO tiles(key, data) VALUES (?, ?)", items)
                c.commit()
            except sqlite3.Error:
                pass

    def put(self, key: str, data: bytes) -> None:
        self.put_many([(key, data)])

    def keys(self) -> set[str]:
        try:
            return {r[0] for r in self.conn().execute("SELECT key FROM tiles")}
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


def _store(path: str) -> TileStore:
    with _stores_lock:
        if path not in _stores:
            _stores[path] = TileStore(path)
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
        pack.put(rel, data)
    if local:
        local.put(rel, data)
    return data


class Warmer:
    """Background: make missing tiles on the drive and copy all tiles to this computer, newest first."""

    def __init__(self, lib: Library):
        self.lib = Library(lib.drive_root, lib.lib_dir)
        self.stop = threading.Event()
        self.done = 0
        self.ctl = jobs.Job("tiles", "Grid previews", stop=self.stop)
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> "Warmer":
        jobs.register(self.ctl)
        self.thread.start()
        return self

    def _run(self) -> None:
        try:
            self._work()
        finally:
            self.ctl.finish("stopped" if self.stop.is_set() else "done")

    def _work(self) -> None:
        try:
            rows = [r[0] for r in self.lib.conn().execute(
                "SELECT thumb FROM photos WHERE thumb IS NOT NULL AND status!='missing' ORDER BY taken_at DESC"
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
                pack.put_many(pending_pack)
                if local is not None:
                    local.put_many(pending_local)
                pending_pack, pending_local = [], []
                if local is not None and i % 3000 == 0 and not _room(os.path.dirname(local.path)):
                    break
            if i % 50 == 0:
                self.ctl.progress(i, len(rows))
            if not self.ctl.checkpoint():
                break
        pack.put_many(pending_pack)
        if local is not None:
            local.put_many(pending_local)


def close_thread() -> None:
    """Close this thread's handles on every tile store (called at the end of each web request)."""
    with _stores_lock:
        stores = list(_stores.values())
    for s in stores:
        s.close_thread()
