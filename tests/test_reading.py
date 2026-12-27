"""How many photos are read from the drive at once (reading.py)."""
import threading
import time
from types import SimpleNamespace

import pytest

from familyphotos import drives, reading


class OneArm:
    """A made-up disk: reading in more than one place at once is slow (or, without an arm, isn't).

    It has a clock of its own, so a busy computer that holds a thread up doesn't look like a slow disk."""

    def __init__(self, arm=True):
        self.arm, self.now, self.most, self.lock, self.clock = arm, 0, 0, threading.Lock(), 0.0

    def open(self, path, *a, **kw):
        disk = self

        class F:
            left = 2

            def __enter__(self):
                with disk.lock:
                    disk.now += 1
                    disk.most = max(disk.most, disk.now)
                return self

            def __exit__(self, *exc):
                with disk.lock:
                    disk.now -= 1

            def read(self, n):
                self.left -= 1
                time.sleep(0.001)  # long enough for the others to be at it too
                with disk.lock:
                    disk.clock += 0.004 * (disk.now if disk.arm else 1 / disk.now)
                return b"x" * 1000 if self.left >= 0 else b""
        return F()


@pytest.mark.parametrize("spins,start", [(True, 1), (None, 1), (False, 8)])
def test_the_kind_of_drive_says_where_to_start(monkeypatch, spins, start):
    monkeypatch.setattr(drives, "spins", lambda root: spins)
    assert reading.lanes("F:\\", 16).n == start
    assert reading.lanes("F:\\", 4).n == min(4, start)


@pytest.mark.parametrize("arm", [True, False])
def test_it_finds_out_what_the_drive_likes(monkeypatch, arm):
    disk = OneArm(arm)
    monkeypatch.setattr(reading, "open", disk.open, raising=False)
    monkeypatch.setattr(reading, "time", SimpleNamespace(monotonic=lambda: disk.clock))
    monkeypatch.setattr(reading.Lanes, "WINDOW", 0.1)
    monkeypatch.setattr(drives, "spins", lambda root: None)
    r, seen, end = reading.Reading("x", 8), [], time.monotonic() + 30
    four = threading.Event()

    def work():
        while time.monotonic() < end and (disk.clock < 6 if arm else not four.is_set()):
            r("a.jpg", 1000)
            seen.append(r.lanes.n)
            if seen[-1] >= 4:
                four.set()

    ts = [threading.Thread(target=work) for _ in range(12)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    late = seen[len(seen) // 2:]
    assert disk.most <= 8
    assert (sum(late) / len(late) < 2) if arm else four.is_set()


def test_videos_and_stopped_scans_dont_wait(monkeypatch):
    opened = []
    monkeypatch.setattr(reading, "open", lambda *a, **kw: opened.append(a), raising=False)
    r = reading.Reading("x", 2)
    r("a.mp4", 1000)
    r("a.jpg", reading.WHOLE + 1)
    r.busy = 5  # nobody gets a turn
    stop = threading.Event()
    stop.set()
    r("a.jpg", 1000, stop)
    assert not opened and not r.line


def test_a_file_that_wont_open_gives_its_turn_back(tmp_path):
    r = reading.Reading(str(tmp_path), 1)
    r(str(tmp_path / "gone.jpg"), 1000)
    assert r.busy == 0 and not r.line
