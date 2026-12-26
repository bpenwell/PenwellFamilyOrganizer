"""Import › AirDrop, on a Mac only: photos an iPhone sent to this Mac with AirDrop, brought onto the photo drive.

No app can put itself in the iPhone's AirDrop list: Apple has nothing for that, and Windows and Linux computers don't have the radio link AirDrop
uses at all. A Mac is in that list by itself and puts what it's sent into Downloads. So this looks there, only while somebody asks, and shows what
came in; nothing is copied before they press Import, and the files in Downloads are only ever read.

What counts as sent with AirDrop: macOS marks every file it saves with who brought it (`com.apple.quarantine`: flags;time;program;id) and the program
behind AirDrop is `sharingd`. Those from the last day are shown. A file another program brought (a browser) is left alone. One without any mark counts
only when it came in after the page was opened. With "All Photos Data" on, an edited photo arrives as a folder of its own, so folders are looked into, one deep.
"""
from __future__ import annotations

import os
import time
from datetime import datetime

from . import platforms, sharefile
from .phones import CantImport, FolderSource, Item, wanted

ID = "airdrop"
MARK = "com.apple.quarantine"
PROGRAM = "sharingd"
RECENT = 24 * 3600
SETTLE = 2.0  # seconds a file has to be left alone before it counts as all here
NOT_ALLOWED = ("This Mac doesn't let Hand-Down Drive look in the Downloads folder. Open System Settings › Privacy & Security › "
               "Files & Folders, turn on Downloads for Hand-Down Drive, then try again.")


def offered() -> bool:
    return platforms.system() == platforms.MAC


def read_mark(text: str) -> tuple[str, float | None]:
    """(the program that brought the file, when) from its mark. ("", None) without one."""
    parts = text.split(";")
    if len(parts) < 3:
        return "", None
    try:
        return parts[2], float(int(parts[1], 16))
    except ValueError:
        return parts[2], None


class AirDropSource(FolderSource):
    """The photos in this Mac's Downloads folder that came with AirDrop. `since`: when the page was opened."""

    def __init__(self, since: float | None = None, root: str | None = None):
        self.root = root or sharefile.downloads()
        self.since = time.time() if since is None else since
        self.name, self.id, self.device_key = "AirDrop", ID, ID
        self.arriving = 0  # still being written at the last look

    def _came(self, path: str, st: os.stat_result) -> bool:
        program, at = read_mark(platforms.file_mark(path, MARK))
        if program:
            return program == PROGRAM and (at or st.st_ctime) > time.time() - RECENT
        return st.st_ctime >= self.since

    def _look(self, folder: str):
        try:
            with os.scandir(folder) as it:
                return sorted(it, key=lambda e: e.name)
        except PermissionError:
            raise CantImport(NOT_ALLOWED) from None
        except FileNotFoundError:
            return []

    def list_items(self, on_found=None) -> list[Item]:
        out, arriving, now = [], 0, time.time()

        def add(e: os.DirEntry, folder: str, sure: bool) -> None:
            nonlocal arriving
            if not wanted(e.name):
                return
            try:
                if not e.is_file(follow_symlinks=False):
                    return
                st = e.stat()
                if not (sure or self._came(e.path, st)):
                    return
            except OSError:
                return  # moved or deleted while we look
            if abs(now - max(st.st_ctime, st.st_mtime)) < SETTLE:  # the drive's clock can be a moment ahead of ours
                arriving += 1
                return
            out.append(Item(f"{folder}/{e.name}|{st.st_size}", e.name, st.st_size,
                            datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"), folder, e.path))
            if on_found and len(out) % 50 == 0:
                on_found(len(out))

        for e in self._look(self.root):
            if e.name.startswith("."):
                continue
            try:
                if not e.is_dir(follow_symlinks=False):
                    add(e, "", False)
                    continue
                program, _ = read_mark(platforms.file_mark(e.path, MARK))
                sure = program == PROGRAM and self._came(e.path, e.stat())
                if program and not sure:
                    continue  # something a browser unpacked, or an old one
                inside = self._look(e.path)
            except OSError:
                continue
            for f in inside:
                add(f, e.name, sure)
        self.arriving = arriving
        return out

    def fetch(self, items, staging, job):
        for it, path, error in super().fetch(items, staging, job):
            if error and not os.path.exists(it.ref):  # the usual words are about a card
                error = "The file isn't in this Mac's Downloads folder any more."
            yield it, path, error

    def gone(self) -> bool:
        return not os.path.isdir(self.root)

    def waiting(self) -> dict:
        """For the page, every few seconds: what is there now. `sign` changes when that does."""
        items = self.list_items()
        media = [i for i in items if i.kind in ("photo", "video")]
        return {"count": len(media), "arriving": self.arriving, "sign": f"{len(items)}-{sum(i.size for i in items)}"}

    def public(self) -> dict:
        return {**super().public(), "airdrop": True, "computer": platforms.mac_name()}
