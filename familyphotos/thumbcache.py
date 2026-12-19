"""A copy of the drive's thumbnails on this computer's own (usually much faster) disk.

External hard drives are slow at reading thousands of small files, which is exactly what a
photo grid does. The drive stays the source of truth: the cache is filled on first view and by a
low-priority background copy, and can be deleted any time.
"""
from __future__ import annotations

import os
import shutil
import threading

from . import paths
from .catalog import Library

MIN_FREE_BYTES = 5 * 1024**3  # leave the computer at least 5 GB free


def cache_dir(lib: Library) -> str | None:
    lib_id = lib.info.get("id")
    if not lib_id:
        return None
    if os.path.normcase(paths.app_data_dir()) in os.path.normcase(lib.lib_dir):
        return None  # the catalog already lives on this computer
    return os.path.join(paths.app_data_dir(), "thumb-cache", lib_id)


def _room(path: str) -> bool:
    try:
        return shutil.disk_usage(os.path.dirname(path) or ".").free > MIN_FREE_BYTES
    except OSError:
        return False


def read_thumb(lib: Library, rel: str) -> bytes | None:
    parts = rel.split("/")
    cdir = cache_dir(lib)
    if cdir:
        cp = os.path.join(cdir, *parts)
        try:
            with open(cp, "rb") as f:
                return f.read()
        except OSError:
            pass
    try:
        with open(os.path.join(lib.lib_dir, *parts), "rb") as f:
            data = f.read()
    except OSError:
        return None
    if cdir:
        _store(os.path.join(cdir, *parts), data)
    return data


def _store(cp: str, data: bytes) -> None:
    try:
        os.makedirs(os.path.dirname(cp), exist_ok=True)
        if not _room(cp):
            return
        tmp = cp + ".tmp"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, cp)
    except OSError:
        pass


class Warmer:
    """Copies every thumbnail into the cache in the background, newest photos first."""

    def __init__(self, lib: Library):
        self.lib = Library(lib.drive_root, lib.lib_dir)
        self.stop = threading.Event()
        self.copied = 0
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> "Warmer":
        self.thread.start()
        return self

    def _run(self) -> None:
        cdir = cache_dir(self.lib)
        if not cdir:
            return
        try:
            rows = [r[0] for r in self.lib.conn().execute(
                "SELECT thumb FROM photos WHERE thumb IS NOT NULL AND status!='missing' ORDER BY taken_at DESC"
            )]
        finally:
            self.lib.close()
        for i, rel in enumerate(rows):
            if self.stop.is_set():
                return
            cp = os.path.join(cdir, *rel.split("/"))
            if os.path.exists(cp):
                continue
            if i % 500 == 0 and not _room(cp):
                return
            try:
                with open(os.path.join(self.lib.lib_dir, *rel.split("/")), "rb") as f:
                    _store(cp, f.read())
                self.copied += 1
            except OSError:
                continue
            if self.stop.wait(0.002):  # stay out of the way of the grid and any scan
                return
