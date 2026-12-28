"""The folders of a drive for the pages that pick some (Refresh, Import › Drive photos), read ahead.

Opening a folder in the list used to wait for the drive. Now a thread goes through every folder while the list is open: the
ones on screen first, then everything inside those, then the rest, so what's inside is known before somebody clicks. A
folder's count is everything in it, however deep: each folder that is read adds what it found to the ones above it (`Tree._read`).
Every folder is read once per opening of the list (`Tree.open`); what was found the time before is shown until then.
Only names and counts are kept, in memory, and nothing on the drive is changed. When no page asks any more the thread stops.
"""
from __future__ import annotations

import bisect
import collections
import os
import threading
import time

from . import diag, jobs, metadata, safety, scanner

IDLE = 8.0        # seconds after a page last asked that the reading goes on (the page asks every 3)
WAIT = 0.4        # how long an answer waits for the folders on screen
MOST = 3000       # folders in one answer, so a folder with very many in it doesn't hold up the page
KEEP = 2          # drives remembered


def look(path: str, step=None) -> tuple[list[str], int, int]:
    """What is right in a folder: the names of its folders, how many photos and videos, how many documents."""
    names, media, docs = [], 0, 0
    with os.scandir(path) as it:
        for n, e in enumerate(it, 1):
            if step and n % 500 == 0:
                step()
            if safety.is_folder(e):
                if e.name.lower() not in scanner.SKIP_DIRS and not e.name.startswith((".", "$")):
                    names.append(e.name)
                continue
            kind = metadata.kind_for(e.name)
            if kind and not e.name.startswith("._"):
                if kind in ("photo", "video"):
                    media += 1
                else:
                    docs += 1
    names.sort(key=lambda n: (n.lower(), n))
    return names, media, docs


class Gone(OSError):
    """The drive isn't there any more."""


class Node:
    __slots__ = ("name", "up", "kids", "media", "docs", "closed", "round", "total", "left")

    def __init__(self, name: str, up: "Node | None"):
        self.name, self.up = name, up
        self.kids: list[Node] | None = None  # None: never read
        self.media = self.docs = self.round = 0
        self.closed = False
        self.total = 0  # photos and videos in it and in every folder inside, as far as they're read
        self.left = 1   # folders not read yet since the list was opened: this one and all inside

    def path(self) -> str:
        """Its path on the drive."""
        parts, n = [], self
        while n.up is not None:
            parts.append(n.name)
            n = n.up
        return "/".join(reversed(parts))

    def above(self):
        n = self.up
        while n is not None:
            yield n
            n = n.up

    def kid(self, name: str) -> "Node | None":
        kids = self.kids or []
        i = bisect.bisect_left(kids, (name.lower(), name), key=lambda k: (k.name.lower(), k.name))
        return kids[i] if i < len(kids) and kids[i].name == name else None


class Tree:
    def __init__(self, drive: dict):
        self.drive, self.root = drive, Node("", None)
        self.round = 0
        self.cond = threading.Condition()
        self.queue: collections.deque[Node] = collections.deque()  # level by level
        self.first: collections.deque[Node] = collections.deque()  # on screen now
        self.near: list[Node] = []  # everything inside the ones on screen, for their counts (the last one goes first)
        self.shown: tuple = ()
        self.asked = 0.0
        self.reader: threading.Thread | None = None

    def open(self) -> Node:
        """The list was opened: every folder is read again, from the top."""
        with self.cond:
            self.round += 1
            self.first.clear()
            self.near, self.shown = [], ()
            self.queue = collections.deque([self.root])
            every = [self.root]
            for n in every:  # grows while it's gone through: a folder always comes before the ones inside
                n.left = 1
                every.extend(n.kids or [])
            for n in reversed(every):
                if n.up is not None:
                    n.up.left += n.left
        self._read(self.root)
        self._go_on()
        return self.root

    def reach(self, path: str) -> Node | None:
        """The folder with this path, reading the ones above it where they aren't known. None: it isn't there."""
        node = self.root
        for name in path.split("/") if path else []:
            found = node.kid(name)
            if found is None and node.round != self.round:
                self._read(node)
                found = node.kid(name)
            if found is None:
                return None
            node = found
        return node

    def folder(self, path: str) -> Node | None:
        """A folder that was opened before it was read ahead: read it now."""
        node = self.reach(path)
        if node is not None and node.round != self.round:
            self._read(node)
        self._go_on()
        return node

    def again(self, path: str) -> Node | None:
        """Read one folder once more: somebody made a folder in it, or moved photos."""
        node = self.reach(path)
        if node is not None:
            self._read(node)
        self._go_on()
        return node

    def ahead(self, paths: list[str], counts: list[str] = (), wait: float = WAIT) -> dict:
        """The folders on screen, which go before all the others: `paths` as far as they're read, each with the ones inside;
        `counts` only for how many photos were found in them by now."""
        if not os.path.isdir(self.drive["root"]):
            raise Gone("The drive isn't connected.")
        nodes = [(p, self.reach(p)) for p in paths]
        known = [(p, self.reach(p)) for p in counts]
        shown = tuple(sorted([*paths, *counts]))
        with self.cond:
            if shown != self.shown:  # the folders opened last are the deepest ones: their counts come first
                self.shown = shown
                self.near = sorted((n for _, n in nodes + known if n is not None and n.left), key=lambda n: sum(1 for _ in n.above()))
            self.first = collections.deque(n for _, n in nodes if n is not None and n.round != self.round)
        self._go_on()
        out, gone, size = [], [], 0
        with self.cond:
            self.cond.wait_for(lambda: all(n is None or n.round == self.round for _, n in nodes), wait)
            for p, n in nodes:
                if n is None:
                    gone.append(p)
                elif n.round == self.round and (not out or size + len(n.kids) <= MOST):
                    size += len(n.kids)
                    out.append({**card(n, p), "inside": listing(n, p)})
            for p, n in known:
                if n is None:
                    gone.append(p)
                else:
                    out.append(card(n, p))
            return {"folders": out, "gone": gone, "done": self.root.left == 0}

    def _go_on(self) -> None:
        with self.cond:
            self.asked = time.monotonic()
            if self.reader is None and self.root.left:
                self.reader = threading.Thread(target=self._run, name="folders", daemon=True)
                self.reader.start()

    def _next(self) -> tuple[Node, str] | None:
        """The next folder to read (called with the lock), and which list it came from."""
        while self.first:
            n = self.first.popleft()
            if n.round != self.round and self._here(n):
                return n, "first"
        while self.near:
            n = self.near.pop()
            if n.left and self._here(n):
                if n.round != self.round:
                    return n, "near"
                self.near.extend(reversed(n.kids))
        while self.queue:
            n = self.queue.popleft()
            if n.left and self._here(n):
                if n.round != self.round:
                    return n, "queue"
                self.queue.extend(n.kids)
        return None

    def _here(self, n: Node) -> bool:
        """False for a folder that was gone when the one above it was read again."""
        top = n
        for top in n.above():
            pass
        return top is self.root

    def _run(self) -> None:
        # not in the list of tasks: it's over when the page closes. The processor limit counts, and opening a photo comes first
        job = jobs.Job("folders", "Reading the folders")
        try:
            while True:
                with self.cond:
                    todo = None if time.monotonic() - self.asked > IDLE else self._next()
                    if todo is None:
                        self.reader = None
                        self.cond.notify_all()
                        return
                node, source = todo
                now = self._read(node, jobs.breathe)
                with self.cond:
                    if now == self.round and source == "near":
                        self.near.extend(reversed(node.kids))
                    elif now == self.round and source == "queue":
                        self.queue.extend(node.kids)
                job.checkpoint()
        except Exception as e:  # noqa: BLE001 - folders are still read when they're opened
            if not isinstance(e, Gone):
                diag.record("Reading the folders ahead", e)
            with self.cond:
                self.reader = None
                self.queue.clear()
                self.first.clear()
                self.near, self.shown = [], ()
                self.cond.notify_all()

    def _read(self, node: Node, step=None) -> int:
        """Read one folder; which opening of the list that was for."""
        now, closed = self.round, False
        rel = node.path()
        try:
            names, media, docs = look(os.path.join(self.drive["root"], *rel.split("/")) if rel else self.drive["root"], step)
        except OSError as e:
            if node is self.root:
                raise
            if not os.path.isdir(self.drive["root"]):
                raise Gone("The drive isn't connected.") from e
            names, media, docs, closed = [], 0, 0, True
        with self.cond:
            had = {k.name: k for k in node.kids or []}
            node.kids = [had.pop(n, None) or Node(n, node) for n in names]
            for k in had.values():  # gone since the last time
                k.up = None
            node.media, node.docs, node.closed, node.round = media, docs, closed, now
            total = media + sum(k.total for k in node.kids)
            left = (now != self.round) + sum(k.left for k in node.kids)
            more, fewer = total - node.total, left - node.left
            node.total, node.left = total, left
            for n in node.above():
                n.total += more
                n.left += fewer
            self.cond.notify_all()
        return now


def card(n: Node, path: str) -> dict:
    f = {"name": n.name, "path": path, "media": n.total, "docs": n.docs, "more": bool(n.kids)}
    if n.closed:
        f["closed"] = True
    if n.left:
        f["counting"] = True  # there are folders in it that weren't read yet: the count still grows
    if n.kids is None:
        f["reading"] = True  # not read yet: the page asks for it when it's on screen
    return f


def listing(n: Node, path: str) -> list[dict]:
    return [card(k, f"{path}/{k.name}" if path else k.name) for k in n.kids or []]


_trees: collections.OrderedDict[str, Tree] = collections.OrderedDict()
_lock = threading.Lock()


def of(volume_id: str) -> Tree | None:
    with _lock:
        return _trees.get(volume_id)


def tree(drive: dict) -> Tree:
    """This drive's folders: the ones from the last time, unless another drive has its place now."""
    with _lock:
        t = _trees.get(drive["volume_id"])
        if t is None or t.drive["root"] != drive["root"]:
            t = _trees[drive["volume_id"]] = Tree(drive)
        t.drive = drive
        _trees.move_to_end(drive["volume_id"])
        while len(_trees) > KEEP:
            _trees.popitem(last=False)
        return t
