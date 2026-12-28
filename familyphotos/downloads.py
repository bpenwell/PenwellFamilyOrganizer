"""Where the tools the app downloads once are kept: on the drive with the photos (`_PhotoLibrary/Tools`), so every computer
the drive is plugged into has them, Windows, Mac or Linux (the family asked for this).

  * On this computer instead when the drive can't take them: it can only be read, it's almost full, or the library itself is on the computer.
  * What is on this computer already is used from here, and a task that uses it puts a copy on the drive (`carry`).
  * A drive can come from somebody else or be damaged: nothing on it is used before its fingerprint is right (`sound`).
  * Programs aren't started from the drive: a Mac or Linux may not allow it. The drive keeps the download, and it's unpacked on the computer.
  * They stay out of a copy that is handed down (`clone.LIB_SKIP`): whoever has it downloads what they use.
"""
from __future__ import annotations

import hashlib
import logging
import os
import shutil
import threading

from . import jobs, paths, platforms

log = logging.getLogger("familyphotos")

DIR = "Tools"
SPARE = 2 << 30  # this much stays free on the drive, for photos
PART = ".part"

_lib_dir: str | None = None
_sound: dict[str, tuple] = {}   # path: the size and time it had when its fingerprint was right
_carrying = threading.Lock()


def use(lib_dir: str) -> None:
    """The library that is open now."""
    global _lib_dir
    _lib_dir = lib_dir


def on_drive() -> str | None:
    """The folder on the open drive. It may not be there yet."""
    d = _lib_dir
    if not d or not os.path.isdir(d) or os.path.normcase(paths.app_data_dir()) in os.path.normcase(d):
        return None
    return os.path.join(d, DIR)


def is_on_drive(path: str) -> bool:
    d = on_drive()
    return bool(d) and os.path.normcase(path).startswith(os.path.normcase(d) + os.sep)


def room(size: int) -> bool:
    """Would the drive take a download of `size` bytes? Only looks."""
    try:
        return bool(on_drive()) and shutil.disk_usage(_lib_dir).free >= size + SPARE
    except OSError:
        return False


def _takes(folder: str, size: int) -> bool:
    try:
        if not room(size):
            return False
        os.makedirs(folder, exist_ok=True)
        probe = os.path.join(folder, "try" + PART)
        with open(probe, "wb"):
            pass
        os.remove(probe)
        return True
    except OSError:
        return False


def home(here: str, size: int) -> str:
    """The folder to save a download of `size` bytes in. `here` is the one on this computer, for when the drive can't take it."""
    d = on_drive()
    if d and _takes(d, size):
        return d
    os.makedirs(here, exist_ok=True)
    return here


def fingerprint(path: str, digest: str) -> bool:
    """Is this the file with that SHA-1 or SHA-256?"""
    h = hashlib.sha1() if len(digest) == 40 else hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
            jobs.breathe()
    return h.hexdigest() == digest


def sound(path: str, digest: str) -> bool:
    """Can this file be used? One on the drive is read whole the first time; one that isn't what it should be is taken away, and downloaded again."""
    if not is_on_drive(path):
        return True
    try:
        st = os.stat(path)
        if _sound.get(path) == (st.st_size, st.st_mtime_ns):
            return True
        if fingerprint(path, digest):
            _sound[path] = (st.st_size, st.st_mtime_ns)
            return True
        log.warning("%s on the drive isn't what was downloaded; it's taken away", os.path.basename(path))
        os.remove(path)
    except OSError as e:
        log.warning("%s on the drive can't be read: %s", os.path.basename(path), e)
    return False


def keep(part: str, dest: str) -> None:
    """A finished, checked download gets its name. All of it is on the drive first, or a cut could leave the name on half a file."""
    with open(part, "rb+") as f:
        platforms.to_drive(f.fileno())
    os.replace(part, dest)


def carry(files: list[tuple[str, str]]) -> threading.Thread | None:
    """Copies what only this computer has onto the drive, in the background: [(path on this computer, its fingerprint)]."""
    d = on_drive()
    todo = [(p, digest) for p, digest in files if d and p and not is_on_drive(p) and not os.path.isfile(os.path.join(d, os.path.basename(p)))]
    if not todo:
        return None
    t = threading.Thread(target=_carry, args=(d, todo), daemon=True)
    t.start()
    return t


def _carry(d: str, todo: list[tuple[str, str]]) -> None:
    for path, digest in todo:
        if on_drive() == d:
            keep_copy(path, os.path.basename(path), digest)


def keep_copy(path: str, name: str, digest: str) -> None:
    """A copy of a file on this computer for the drive. Nothing is lost when that doesn't work."""
    d = on_drive()
    if not d:
        return
    dest = os.path.join(d, name)
    part = dest + PART
    with _carrying:
        try:
            if os.path.isfile(dest) or not _takes(d, os.path.getsize(path)):
                return
            with open(path, "rb") as a, open(part, "wb") as b:
                while chunk := a.read(1 << 20):
                    if on_drive() != d:
                        raise OSError("another drive was opened")
                    b.write(chunk)
                    jobs.breathe()
            if fingerprint(part, digest):
                keep(part, dest)
        except OSError as e:  # the drive went, or is full: it's still on this computer
            log.info("%s wasn't put on the drive: %s", name, e)
        finally:
            drop(part)


def drop(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass
