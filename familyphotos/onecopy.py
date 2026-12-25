"""One copy of the app at a time, and one for each library.

Two copies on one library both work on its files: each looks for photos, sorts what was imported and finishes what the other
is in the middle of. It happened easily: the app takes a few seconds to start, so people double-click it again.

`claim(what)` says "this is mine" for as long as this process lives; the system lets go by itself when it ends, however it
ends. Nothing is written on the family's drive. The app claims itself (`app_name`, one for each person's app data) before
anything else and brings the copy that was first forward (`first_copy`). A library is claimed when it's opened
(`library_name`), which also stops a second person signed in to the same Windows computer."""
from __future__ import annotations

import hashlib
import os
import sys
import tempfile
import threading
import time

from . import paths

_mine: dict[str, list] = {}  # name -> [how to let go, how many times this process asked for it]
_lock = threading.Lock()


def _name(kind: str, path: str) -> str:
    return f"HandDownDrive-{kind}-" + hashlib.sha1(os.path.normcase(os.path.realpath(path)).encode("utf-8", "replace")).hexdigest()[:20]


def app_name() -> str:
    return _name("app", paths.app_data_dir())


def library_name(lib_dir: str) -> str:
    return _name("library", lib_dir)


def _take(name: str):
    """What holds the name, or None when another process has it."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes as wt

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.restype = wt.HANDLE
        k32.CreateMutexW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.LPCWSTR]
        k32.CloseHandle.argtypes = [wt.HANDLE]
        ctypes.set_last_error(0)
        h = k32.CreateMutexW(None, False, "Global\\" + name)  # Global: every person signed in to this computer
        err = ctypes.get_last_error()
        if h and err == 183:  # ERROR_ALREADY_EXISTS
            k32.CloseHandle(h)
            return None
        if not h:
            return None if err == 5 else True  # ERROR_ACCESS_DENIED: somebody else's. Anything else: not worth refusing to open for
        return lambda: k32.CloseHandle(h)
    import fcntl

    try:
        fd = os.open(os.path.join(tempfile.gettempdir(), name), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    except OSError:
        return True
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    except OSError:
        os.close(fd)
        return True
    return lambda: os.close(fd)


def claim(name: str, wait: float = 0) -> bool:
    """Is it ours? Asked again for up to `wait` seconds while another copy has it."""
    end = time.monotonic() + wait
    while True:
        with _lock:
            if name in _mine:
                _mine[name][1] += 1
                return True
            got = _take(name)
            if got is not None:
                _mine[name] = [got, 1]
                return True
        if time.monotonic() >= end:
            return False
        time.sleep(0.25)


def let_go(name: str | None) -> None:
    """One `claim` is over; after the last one another copy may have it."""
    with _lock:
        if name not in _mine:
            return
        _mine[name][1] -= 1
        if _mine[name][1] > 0:
            return
        got = _mine.pop(name)[0]
        if callable(got):
            got()


def let_go_of_everything() -> None:
    """An update starts the new version while this one is still closing."""
    with _lock:
        for got, _n in _mine.values():
            if callable(got):
                got()
        _mine.clear()


# ------------------------------------------------------------------ where the first copy answers
def _port_file() -> str:
    return os.path.join(paths.app_data_dir(), "open-at.json")


def answers_at(port: int) -> None:
    try:
        paths.write_json(_port_file(), {"port": port})
    except OSError:
        pass


def first_copy(bring_forward, wait: float = 60) -> bool:
    """Another copy was here first: bring its window forward, waiting while it still starts. True: this one has nothing left
    to do. False: the other one ended, or never answered, and this copy goes on."""
    end = time.monotonic() + wait
    while time.monotonic() < end:
        port = (paths.read_json(_port_file(), None) or {}).get("port")
        if isinstance(port, int) and bring_forward(port):
            return True
        if claim(app_name()):
            return False
        time.sleep(0.5)
    return False
