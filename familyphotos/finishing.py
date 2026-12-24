"""What happens to a file from a phone once all of it has arrived: written out, read back whole, put in its folder.

LocalSend has only a couple of files on their way at once (the phone decides that; nothing here can change it) and
sends the next one after the answer to the last. On a slow drive the checking takes longer than the sending, so the
Wi-Fi stood still meanwhile. `Finisher` does that work beside the receiving: the phone gets its answer when a file has
arrived and can go on. How many are checked at once isn't fixed: `Lanes` measures what this drive does best.

Nothing waits in memory (the files are in the staging folder), and no more than `MOST_FILES` / `MOST_BYTES` wait at
all: past that the phone waits, as it always did. What the phone is told at the end is up to localsend.py.
"""
from __future__ import annotations

import os
import threading
import time
from collections import deque

FILE_COST = 1_000_000  # opening, moving and noting a file takes about as long as this many bytes


class Lanes:
    """How many at once? Tries one more or one fewer, keeps it when that is faster, goes back when it isn't, and
    leaves it alone for longer after every try that didn't help."""

    WINDOW = 1.5      # seconds of work that make one measurement
    BETTER = 1.08     # more at once has to be worth it
    SAME = 0.97       # fewer at once is kept when it is as fast: easier on the drive

    def __init__(self, least: int = 1, most: int = 4, start: int = 2):
        self.least, self.most = least, max(least, most)
        self.n = min(self.most, max(least, start))
        self._up, self._base, self._trial = True, 0.0, False
        self._rest, self._nap = 0, 1
        self._from: float | None = None
        self._work = self._count = 0

    def _start(self, t: float) -> None:
        self._from, self._work, self._count = t, 0, 0

    def idle(self) -> None:
        """Nothing was waiting: this stretch says nothing about the drive."""
        self._from = None

    def done(self, size: int, t: float) -> None:
        if self._from is None:
            self._start(t)
            return
        self._work += size + FILE_COST
        self._count += 1
        if t - self._from < self.WINDOW or self._count < 2 * self.n:
            return
        self._decide(self._work / (t - self._from))
        self._start(t)

    def _decide(self, rate: float) -> None:
        if self._trial:
            self._trial = False
            if rate > self._base * (self.BETTER if self._up else self.SAME):
                self._nap = 1  # it helped: on in the same direction
            else:
                self.n += -1 if self._up else 1
                self._up = not self._up
                self._rest, self._nap = self._nap, min(16, self._nap * 2)
                return
        elif self._rest:
            self._rest -= 1
            return
        if not self.least <= self.n + (1 if self._up else -1) <= self.most:
            self._up = not self._up
        n = self.n + (1 if self._up else -1)
        if self.least <= n <= self.most:
            self._base, self._trial, self.n = rate, True, n


class Finisher:
    MOST_FILES = 24
    MOST_BYTES = 256_000_000

    def __init__(self, lanes: Lanes | None = None):
        self.lanes = lanes or Lanes(most=min(4, max(2, os.cpu_count() or 2)))
        self.cond = threading.Condition()
        self.queue: deque = deque()
        self.running = 0
        self.bytes = 0        # waiting and under way
        self.threads = 0
        self.closed = False

    def put(self, size: int, work) -> bool:
        """Have `work()` done soon. Waits while too much is waiting already; False when it was closed."""
        with self.cond:
            while not self.closed and (self.queue or self.running) and (
                    len(self.queue) + self.running >= self.MOST_FILES or self.bytes + size > self.MOST_BYTES):
                self.cond.wait(1.0)
            if self.closed:
                return False
            self.queue.append((size, work))
            self.bytes += size
            if self.threads < min(self.lanes.most, len(self.queue) + self.running):
                self.threads += 1
                threading.Thread(target=self._run, name="phone-finish", daemon=True).start()
            self.cond.notify_all()
            return True

    def _run(self) -> None:
        while True:
            with self.cond:
                while not self.queue or self.running >= self.lanes.n:
                    if self.closed and not self.queue:
                        self.threads -= 1
                        return
                    self.cond.wait()
                size, work = self.queue.popleft()
                self.running += 1
            try:
                work()
            finally:
                with self.cond:
                    self.running -= 1
                    self.bytes -= size
                    if self.queue:
                        self.lanes.done(size, time.monotonic())
                    else:
                        self.lanes.idle()
                    self.cond.notify_all()

    def wait(self, secs: float) -> bool:
        """Until nothing is left to do, or `secs` have passed."""
        end = time.monotonic() + secs
        with self.cond:
            while self.queue or self.running:
                left = end - time.monotonic()
                if left <= 0:
                    return False
                self.cond.wait(left)
        return True

    def close(self) -> None:
        """Take nothing new. What is waiting is still handed out (it finds out by itself that the import is over)."""
        with self.cond:
            self.closed = True
            self.cond.notify_all()
