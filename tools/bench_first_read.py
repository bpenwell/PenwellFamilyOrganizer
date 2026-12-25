"""Time the first look through a drive: made-up photos on a made-up disk, read the old way and one after the other.

    python tools/bench_first_read.py [--files 150] [--disk usb-hdd] [--workers 16] [--ways all,auto]

`all` lets every worker read at once (before reading.py), `auto` starts at one and measures, as for a drive that doesn't say what it is,
a number is that many at once and no measuring. The disk is this computer's own, slowed down: one thing at a time, `seek` ms
whenever it goes on somewhere else than where it was, then so many MB/s, in pieces of 256 KB as Windows reads ahead. What was read once stays
in memory. The numbers compare ways to read. They aren't those of a real disk, which sorts waiting requests and does better with many.
"""
from __future__ import annotations

import argparse
import builtins
import io
import os
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

DISKS = {"usb-hdd": (12, 110), "usb-ssd": (0.1, 400)}  # ms to get somewhere else, MB/s
CHUNK = 262144


class Disk:
    def __init__(self, seek: float, speed: float):
        self.seek, self.speed = seek / 1000, speed * 1e6
        self.arm = threading.Lock()
        self.at, self.known, self.owed = None, set(), 0.0

    def read(self, path: str, chunk: int) -> None:
        with self.arm:
            if (path, chunk) in self.known:
                return
            self.owed += (0 if self.at == (path, chunk) else self.seek) + CHUNK / self.speed
            t = time.perf_counter()
            if self.owed > 0.002:
                time.sleep(self.owed)
                self.owed -= time.perf_counter() - t
            self.at = (path, chunk + 1)
            self.known.add((path, chunk))


class Slow(io.RawIOBase):
    def __init__(self, disk: Disk, path: str, real):
        self.disk, self.path, self.f = disk, path, real

    def readable(self):
        return True

    def seekable(self):
        return True

    def seek(self, *a):
        return self.f.seek(*a)

    def tell(self):
        return self.f.tell()

    def readinto(self, b):
        at = self.f.tell()
        n = self.f.readinto(b)
        for c in range(at // CHUNK, (at + max(n, 1) - 1) // CHUNK + 1):
            self.disk.read(self.path, c)
        return n

    def close(self):
        self.f.close()
        super().close()


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--files", type=int, default=150)
    p.add_argument("--disk", choices=DISKS, default="usb-hdd")
    p.add_argument("--workers", type=int, default=16)
    p.add_argument("--ways", default="all,auto,1,2,4")
    a = p.parse_args()
    from PIL import Image

    from familyphotos import reading, scanner
    from familyphotos.catalog import Library
    from familyphotos.finishing import Lanes

    buf = io.BytesIO()
    grain = Image.effect_noise((1000, 750), 40).resize((4000, 3000)).convert("RGB")
    grain.save(buf, "JPEG", quality=93)
    pic, real_open, real_reading = buf.getvalue(), builtins.open, reading.Reading
    print(f"{a.files} photos of {len(pic) / 1e6:.1f} MB, {a.disk}, {a.workers} workers, {os.cpu_count()} cores")
    for way in a.ways.split(","):
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "drive")
            os.makedirs(os.path.join(root, "P"))
            for i in range(a.files):
                with real_open(os.path.join(root, "P", f"IMG_{i:04}.jpg"), "wb") as f:
                    f.write(pic + i.to_bytes(4, "big"))
            lib = Library.create(root, os.path.join(tmp, "lib"), "Bench", "B", "computer")
            disk, made = Disk(*DISKS[a.disk]), []

            def slow_open(path, mode="r", buffering=-1, *more, **kw):
                f = real_open(path, mode, buffering, *more, **kw)
                if mode != "rb" or not str(path).startswith(root):
                    return f
                raw = Slow(disk, str(path), real_open(path, "rb", 0))
                f.close()
                return raw if buffering == 0 else io.BufferedReader(raw, 65536)

            def ways(root_, most):
                r = real_reading(root_, most)
                if way.isdigit():
                    r.lanes = Lanes(int(way), int(way), int(way))
                made.append(r)
                return r if way != "all" else lambda *x: None

            reading.Reading, builtins.open = ways, slow_open
            try:
                job = scanner.ScanJob(Library(root, lib.lib_dir))
                job.workers = a.workers
                t = time.perf_counter()
                job.start()
                job._thread.join()
                took = time.perf_counter() - t
            finally:
                reading.Reading, builtins.open = real_reading, real_open
            assert job.state == "done" and job.new == a.files, job.message
            lib.close()
            print(f"  {way:>4}: {took:5.1f} s, {a.files / took:5.1f} photos a second" + (f", {made[0].lanes.n} at once at the end" if way == "auto" else ""), flush=True)


if __name__ == "__main__":
    main()
