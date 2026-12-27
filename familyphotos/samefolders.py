"""Manage › Duplicate folders: two folders that hold the same photos, read next to each other from the first byte to the last.

Nothing here changes a file. `pairs` finds folders that look the same in the catalog (the same files under the same names inside them),
`Compare` reads both on the drive, documents and everything else in them included, and says what is the same, what differs and what is only in
one. Only photos and videos that turned out the same can then be archived or deleted, through the same question and job as any other
copy (`dupes.Deleter`, which reads both once more before one goes). Other files are never taken out: the page says which ones stay.
"""
from __future__ import annotations

import os
import threading
from collections import Counter, defaultdict

from . import diag, dupes, jobs, labels, livephotos
from .catalog import Library
from .safety import SYSTEM_DIRS, SYSTEM_FILES, breaks

LIVE = "status NOT IN ('missing','archived') AND kind IN ('photo','video')"
ALIKE = 0.8     # this much of the smaller folder is in the other one too, at the same place in it
MANY = 12       # the same file in more places than this says nothing about two folders
SHOWN = 100     # names listed per kind of difference


def _inside(p: str, folder: str) -> bool:
    return p.startswith(folder + "/")


def pairs(lib: Library) -> list[dict]:
    """The outermost pairs of folders that seem to hold the same photos, the biggest first. From the catalog: a guess until they're compared."""
    count: Counter = Counter()   # folder: photos in it and below
    size: Counter = Counter()
    same = defaultdict(list)
    for path, quick, n in lib.conn().execute(f"SELECT path, quick_hash, size FROM photos WHERE {LIVE}"):
        folder = path.rpartition("/")[0]
        while folder:
            count[folder] += 1
            size[folder] += n or 0
            folder = folder.rpartition("/")[0]
        if quick:
            same[(quick, n)].append(path)
    both: Counter = Counter()
    for paths in same.values():
        if not 1 < len(paths) <= MANY:
            continue
        paths.sort()
        for i, p in enumerate(paths):
            for q in paths[i + 1:]:
                a, b = p, q
                while True:  # X/2020/a.jpg and Y/2020/a.jpg: X/2020 and Y/2020 share it, and so do X and Y
                    a, _, x = a.rpartition("/")
                    b, _, y = b.rpartition("/")
                    if x.lower() != y.lower() or not a or not b or a == b or _inside(a, b) or _inside(b, a):
                        break
                    both[(a, b)] += 1
    good = {k for k, n in both.items() if n > 1 and n >= ALIKE * min(count[k[0]], count[k[1]])}
    def ups(a: str, b: str):
        """The pairs of folders around this one that share it: X/2020 and Y/2020 are in X and Y."""
        while a.rpartition("/")[2].lower() == b.rpartition("/")[2].lower():
            a, b = a.rpartition("/")[0], b.rpartition("/")[0]
            if not a or not b:
                return
            yield a, b

    # a pair around another that shares nothing more only adds folders that aren't twice
    good -= {up for k in good for up in ups(*k) if both[up] == both[k]}
    out = []
    for a, b in good:
        outer = any(up in good for up in ups(a, b))
        if not outer:
            out.append({"a": a, "b": b, "same": both[(a, b)], "a_count": count[a], "b_count": count[b], "bytes": min(size[a], size[b])})
    return sorted(out, key=lambda p: (-p["same"], p["a"].lower(), p["b"].lower()))


def check_pair(lib: Library, a: str, b: str) -> str | None:
    """Why these two can't be compared, or None."""
    private = labels.private_check(lib)
    if not a or not b or a.lower() == b.lower() or _inside(a.lower(), b.lower()) or _inside(b.lower(), a.lower()):
        return "Pick two different folders."
    if private(a) or private(b):
        return "Private folders are never opened here."
    if not os.path.isdir(lib.abs_path(a)) or not os.path.isdir(lib.abs_path(b)):
        return "One of these folders isn't on the drive any more. Use Manage › Settings and help › Refresh, then compare them again."
    return None


def _files(lib: Library, folder: str, check) -> tuple[dict[str, tuple[str, int]], int]:
    """{name inside the folder, in lower case: (path on the drive, size)}, and how many couldn't be listed. Private folders in it are walked past."""
    private = labels.private_check(lib)
    out: dict[str, tuple[str, int]] = {}
    unread = 0

    def failed(_e):
        nonlocal unread
        unread += 1

    for d, dirs, names in os.walk(lib.abs_path(folder), onerror=failed):
        check()
        rel = os.path.relpath(d, lib.drive_root).replace(os.sep, "/")
        dirs[:] = sorted(x for x in dirs if x.lower() not in SYSTEM_DIRS and not private(f"{rel}/{x}")
                         and os.path.normcase(os.path.join(d, x)) != os.path.normcase(lib.lib_dir))
        for name in names:
            if name.lower() in SYSTEM_FILES:
                continue
            path = f"{rel}/{name}"
            key = path[len(folder) + 1:]
            low = key.lower()
            try:
                n = os.path.getsize(os.path.join(d, name))
            except OSError:
                n = -1
            out[key if low in out else low] = (path, n)
    return out, unread


class Compare:
    """Background: reads both folders whole. `result` is only there once every file was read."""

    def __init__(self, lib: Library, a: str, b: str):
        self.lib = Library(lib.drive_root, lib.lib_dir)
        self.a, self.b = a, b
        self.stop = threading.Event()
        self.ctl = jobs.Job("samefolders", "Comparing two folders", stop=self.stop, unit="bytes")
        self.result: dict | None = None
        self.error_id = None
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> "Compare":
        jobs.register(self.ctl)
        self.thread.start()
        return self

    def running(self) -> bool:
        return self.ctl.state == "working"

    def status(self) -> dict:
        return {**self.ctl.status(), "a": self.a, "b": self.b, "result": self.result, "error_id": self.error_id}

    def _run(self) -> None:
        try:
            self.result = self._compare()
            self.ctl.finish("done", "Compared")
        except jobs.Stopped:
            self.ctl.finish("stopped", "Stopped")
        except Exception as e:  # noqa: BLE001
            self.error_id = diag.record("Comparing two folders", e)
            self.ctl.finish("failed", diag.plain(e))
        finally:
            self.lib.close()

    def _alike(self, p: str, q: str) -> bool:
        with open(self.lib.abs_path(p), "rb") as f, open(self.lib.abs_path(q), "rb") as g:
            while True:
                self.ctl.check()
                x, y = f.read(1 << 20), g.read(1 << 20)
                if x != y:
                    return False
                if not x:
                    return True
                self.read += len(x)
                self.ctl.progress(self.read)

    def _compare(self) -> dict:
        left, un_a = _files(self.lib, self.a, self.ctl.check)
        right, un_b = _files(self.lib, self.b, self.ctl.check)
        shared = sorted(left.keys() & right.keys())
        self.read = 0
        self.ctl.progress(0, sum(left[k][1] for k in shared if left[k][1] == right[k][1]))
        c = self.lib.conn()
        ids = {r[0]: r[1] for r in c.execute(f"SELECT path, id FROM photos WHERE {LIVE}")}
        same, differ, unread = set(), [], []
        for k in shared:
            (p, n), (q, m) = left[k], right[k]
            self.ctl.check()
            try:
                if n < 0 or m < 0 or dupes._same_file(self.lib.abs_path(p), self.lib.abs_path(q)):
                    unread.append(k)
                elif n == m and self._alike(p, q):
                    same.add(k)
                else:
                    differ.append(k)
            except OSError:
                unread.append(k)
        # a photo goes together with its moving part and its edits, so those have to be the same too
        photos, in_disc = [], 0
        for k in sorted(same):
            p, q = left[k][0], right[k][0]
            if p in ids and q in ids and (breaks(p.rpartition("/")[0]) or breaks(q.rpartition("/")[0])):
                in_disc += 1  # one file of a DVD never goes on its own (Duplicates takes out a whole one)
            elif p in ids and q in ids:
                whole = all(x[len(f) + 1:].lower() in same for f, y in ((self.a, p), (self.b, q)) for x in livephotos.companions(self.lib, y, c, shared=True, cached=True))
                if whole:
                    photos.append(k)
        only_a, only_b = sorted(left.keys() - right.keys()), sorted(right.keys() - left.keys())
        go = set(photos)

        def names(keys: list, side: dict) -> list[str]:
            return [side[k][0][len(self.a if side is left else self.b) + 1:] for k in keys[:SHOWN]]

        return {
            "sets": [[ids[left[k][0]], ids[right[k][0]]] for k in photos], "bytes": sum(left[k][1] for k in photos),
            "in_disc": in_disc,
            "a_files": len(left), "b_files": len(right), "same": len(same),
            "differ": len(differ), "differ_names": names(differ, left),
            "unread": len(unread) + un_a + un_b, "unread_names": names(unread, left),
            "only_a": len(only_a), "only_a_names": names(only_a, left), "only_b": len(only_b), "only_b_names": names(only_b, right),
            "a_stay": len(left) - len(self._gone(go, self.a, left, c)), "b_stay": len(right) - len(self._gone(go, self.b, right, c)),
        }

    def _gone(self, go: set, folder: str, side: dict, c) -> set:
        """The files that would leave this folder: the photos, and what goes along with them."""
        out = set(go)
        for k in go:
            out |= {x[len(folder) + 1:].lower() for x in livephotos.companions(self.lib, side[k][0], c, shared=True, cached=True)}
        return out & side.keys()
