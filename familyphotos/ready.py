"""What makes Manage and Progress open quickly on a big library, kept as light as it can be.

On a hard disk nearly all of the wait is the disk jumping around in the catalog. So when a drive opens, the catalog is read once from
front to back (`read_ahead`: seconds, where the same pages one by one take minutes). The computer keeps what it read as long as it has
memory to spare, so nothing is kept by the app. Then the numbers for Progress are counted (`sums`), and again after something changed.

Light on purpose (the family asked for this): one thread that gives way to everything else, that waits while photos are moved or somebody is looking
at one, and that rests `SHARE` times as long as the last count took. It only looks when something was saved, so a drive nobody uses can go to sleep.
Nothing of it is written down: a saved total would tell that a photo was hidden (progress.py)."""
from __future__ import annotations

import os
import sqlite3
import threading
import time

from . import diag, jobs, progress
from .catalog import Library

BY_ITSELF = True         # (most tests turn it off)
PIECE = 1 << 20
MEMORY_SHARE = 4         # the catalog is read ahead only up to this part of the memory that is free
QUIET = 5.0              # seconds until the first count: the page that opens with the drive comes first
REST, SHARE = 30.0, 50   # at most a fiftieth of the time, and never twice in half a minute
_open: dict[str, tuple] = {}  # path -> (which file, its descriptor); see `_descriptor`
_lock = threading.Lock()


def _descriptor(path: str) -> int:
    """Outside Windows the file stays open: closing it would let go of every lock SQLite holds on it in this process."""
    with _lock:
        st = os.stat(path)
        which, have = (st.st_dev, st.st_ino), _open.get(path)
        if have is None or have[0] != which:
            if have:
                os.close(have[1])
            have = _open[path] = (which, os.open(path, os.O_RDONLY))
        return have[1]


def _room() -> int:
    memory = jobs._read_system_memory()
    return memory[1] // MEMORY_SHARE if memory else 0


def read_ahead(path: str, stop: threading.Event | None = None) -> int:
    """Read the catalog once, in order, so that the computer has it in memory. How many bytes that were."""
    done, most = 0, min(os.path.getsize(path), _room())
    f = open(path, "rb", buffering=0) if not hasattr(os, "pread") else None  # Windows
    try:
        fd = None if f else _descriptor(path)
        while done < most and not (stop and stop.is_set()):
            got = len(f.read(PIECE) if f else os.pread(fd, PIECE, done))
            if not got:
                break
            done += got
            jobs.breathe()  # a photo that is being opened comes first
    finally:
        if f:
            f.close()
    return done


class Ready:
    """`sums`: what to have ready, asked one after the other with a library of its own. `busy`: not now."""

    def __init__(self, lib: Library, sums, busy=lambda: False):
        self.lib = Library(lib.drive_root, lib.lib_dir)
        self.sums, self.busy = sums, busy
        self.stop = threading.Event()
        self.took = 0.0
        self.thread = threading.Thread(target=self._run, name="ready", daemon=True)

    def start(self) -> "Ready":
        if BY_ITSELF:
            self.thread.start()
        return self

    def once(self) -> None:
        began = time.monotonic()
        try:
            for work in self.sums:
                if self.stop.is_set() or self.busy():
                    return
                work(self.lib)
                jobs.breathe()
        finally:
            self.lib.close()  # nothing of the drive is held while it rests
            self.took = time.monotonic() - began

    def _run(self) -> None:
        jobs.behind()
        try:
            read_ahead(self.lib.db_path, self.stop)
            self.stop.wait(QUIET)
            while not self.stop.is_set():
                if not self.busy():
                    self._prepare()
                    self.once()
                self.stop.wait(max(REST, SHARE * self.took))
        except (OSError, sqlite3.Error):
            pass  # the drive is gone, or the catalog is damaged: the pages say so
        except Exception as e:  # noqa: BLE001 - the pages still count for themselves
            diag.record("Counting ahead for Progress", e)
        finally:
            self.lib.close()

    def _prepare(self) -> None:
        try:
            progress.make_indexes(self.lib.conn())
        except sqlite3.OperationalError:
            pass  # somebody is saving, or the drive can't be written to: the numbers are the same without them
