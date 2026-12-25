"""How many photos are read from the drive at once while the app looks through it.

A photo's date, preview and look need the whole file, and on a drive with a spinning disk that reading is what takes the hours.
Such a disk has one arm: with a photo for every core on its way it mostly moves back and forth between them. So the files are
read whole one after the other here, in the order they are on the drive, and stay in the computer's memory for the work
that follows (`scanner.read_file`), which goes on as many cores as the limit allows. `finishing.Lanes` measures while it runs
and takes more or fewer at once, so a wrong guess about the drive doesn't matter for long. Nothing here ever holds the reading back.
"""
from __future__ import annotations

import collections
import os
import threading
import time

from . import drives, metadata
from .finishing import Lanes

WHOLE = 64_000_000  # a bigger file isn't read ahead whole: usually only a part of it is wanted
PIECE = 1 << 20


def lanes(root: str, most: int) -> Lanes:
    """Where to start: many at once on a disk without moving parts, one at a time on one that spins or doesn't say."""
    return Lanes(most=most, start=8 if drives.spins(root) is False else 1)


class Reading:
    def __init__(self, root: str, most: int):
        self.lanes = lanes(root, max(1, most))
        self.cond = threading.Condition()
        self.line: collections.deque = collections.deque()  # first come, first served: that's the order on the drive
        self.busy = 0

    def __call__(self, path: str, size: int, stop=None) -> OSError | None:
        """Wait for a turn, then read the file; the error, if the drive gave one. A video isn't read here: only bits of it are wanted later."""
        if size > WHOLE or metadata.kind_for(path) != "photo":
            return None
        me = object()
        with self.cond:
            self.line.append(me)
            while self.line[0] is not me or self.busy >= self.lanes.n:
                self.cond.wait(0.5)
                if stop is not None and stop.is_set():
                    self.line.remove(me)
                    self.cond.notify_all()
                    return None
            self.line.popleft()
            self.busy += 1
            self.cond.notify_all()
        got = 0
        try:
            with open(path, "rb", buffering=0) as f:
                while n := len(f.read(PIECE)):
                    got += n
        except OSError as e:
            return e
        finally:
            with self.cond:
                self.busy -= 1
                if self.line:
                    self.lanes.done(got, time.monotonic())
                else:
                    self.lanes.idle()  # the drive waits for the computer: this says nothing about the drive
                self.cond.notify_all()
        return None
