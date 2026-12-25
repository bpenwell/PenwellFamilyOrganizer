"""Previews of photos an import just saved, made while the rest is still on its way.

Reading a photo for the library (its date, preview, tile, sharpness, look) is by far the most work after an import, and it
used to begin when the last photo was in. Here it begins as soon as a photo is checked and in its folder, while the
system still has it in memory. The answer waits here, and the scan that adds the photos to the library takes it
(`take`) instead of reading the photo again. Nothing goes into the catalog from here: Live Photos, moves and dates are up to
the scan, as always, and a photo that changed since is simply read again.

Only photos: a video may be a Live Photo's clip, which only the scan can tell.
"""
from __future__ import annotations

import collections
import os
import sys
import threading

from . import diag, jobs, metadata
from .catalog import Library

MOST_READY = 5000  # answers kept (about 11 KB each)


class Ahead:
    def __init__(self, lib: Library):
        self.lib = Library(lib.drive_root, lib.lib_dir)
        self.cond = threading.Condition()
        self.todo: collections.OrderedDict[str, None] = collections.OrderedDict()
        self.doing: set[str] = set()
        self.ready: dict[str, tuple[int, float, dict]] = {}
        self.stop = threading.Event()
        self.most = max(1, min(8, jobs.CPUS - 1))  # a core stays free for what is still arriving
        self.threads = 0
        self.ctl = jobs.Job("ahead", "Previews", stop=self.stop, threads=self.most)  # for its limits only: the import shows the progress

    def add(self, rel: str) -> None:
        with self.cond:
            if self.stop.is_set() or len(self.ready) + len(self.todo) >= MOST_READY:
                return
            self.todo[rel] = None
            if self.threads < self.most:
                self.threads += 1
                threading.Thread(target=self._run, name="ahead", daemon=True).start()

    def _run(self) -> None:
        _behind()
        try:
            while True:
                go = self.ctl.checkpoint()
                with self.cond:
                    if not go or not self.todo:
                        self.threads -= 1
                        return
                    rel = self.todo.popitem(last=False)[0]
                    self.doing.add(rel)
                got = None
                try:
                    got = self._read(rel)
                except Exception as e:  # noqa: BLE001 - the scan reads it, and says so if it can't
                    diag.record("Preview of an imported photo", e)
                finally:
                    with self.cond:
                        self.doing.discard(rel)
                        if got and not self.stop.is_set():
                            self.ready[rel] = got
                        self.cond.notify_all()
        finally:
            self.lib.close()

    def _read(self, rel: str) -> tuple[int, float, dict] | None:
        from . import scanner

        path = self.lib.abs_path(rel)
        try:
            before = os.stat(path)
            if before.st_size < scanner.MIN_PHOTO_BYTES:
                return None
            info = scanner.read_file(self.lib, rel, path, before.st_size)
            after = os.stat(path)
        except OSError:
            return None
        same = (before.st_size, before.st_mtime) == (after.st_size, after.st_mtime)
        return (after.st_size, after.st_mtime, info) if same else None

    def take(self, rel: str, size: int, mtime: float) -> dict | None:
        """What was read of this very file. One that is being read is waited for; one that wasn't begun is the scan's."""
        with self.cond:
            self.todo.pop(rel, None)
            while rel in self.doing and not self.stop.is_set():
                self.cond.wait(1.0)
            got = self.ready.pop(rel, None)
        return got[2] if got and got[:2] == (size, mtime) else None

    def close(self) -> None:
        with self.cond:
            self.stop.set()
            self.todo.clear()
            self.ready.clear()
            self.cond.notify_all()


_lock = threading.Lock()
_open: dict[str, Ahead] = {}


def add(lib: Library, rel: str) -> None:
    if metadata.kind_for(rel) != "photo":
        return
    with _lock:
        a = _open.get(lib.lib_dir)
        if a is None:
            a = _open[lib.lib_dir] = Ahead(lib)
    a.add(rel)


def take(lib: Library, rel: str, size: int, mtime: float) -> dict | None:
    a = _open.get(lib.lib_dir)
    return a.take(rel, size, mtime) if a else None


def close(lib_dir: str | None = None) -> None:
    """The drive is closed (or the app): stop reading from it."""
    with _lock:
        gone = [_open.pop(k) for k in list(_open) if lib_dir is None or k == lib_dir]
    for a in gone:
        a.close()


def _behind() -> None:
    """This thread gives way to the ones that receive photos and answer the pages."""
    if sys.platform == "win32":
        try:
            import ctypes

            k32 = ctypes.WinDLL("kernel32")
            k32.GetCurrentThread.restype = ctypes.c_void_p
            k32.SetThreadPriority.argtypes = [ctypes.c_void_p, ctypes.c_int]
            k32.SetThreadPriority(k32.GetCurrentThread(), -1)  # THREAD_PRIORITY_BELOW_NORMAL
        except Exception:  # noqa: BLE001 - then it takes its turn like the others
            pass
