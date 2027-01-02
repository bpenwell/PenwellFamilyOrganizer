"""Error details and diagnostics the family can copy and send.

* Every catalog connection is watched (`watch`): when it starts saving, what it saves first and on which
  thread. A save held for more than a couple of seconds is noted with what that thread was doing, so a
  "database is locked" can name what held the catalog.
* `record` keeps the last errors with their full stack trace; the page shows a "Copy error details" button.
* `report` puts it all in one plain-text block: version, system, catalog, running jobs, lock holders, other
  copies of the app still running, recent errors and the end of the log. No photo or file contents.
"""
from __future__ import annotations

import collections
import errno
import itertools
import logging
import os
import platform
import socket
import sqlite3
import sys
import threading
import time
import traceback
import urllib.error
import weakref

SUPPORT_EMAIL = "ben@handdowndrive.com"  # the one place in the app; the same as supportEmail in infra/cdk.json
LONG_HOLD = 2.0  # seconds a save may hold the catalog before it's noted

_conns: dict[int, dict] = {}
_conns_lock = threading.Lock()
_errors: collections.deque = collections.deque(maxlen=25)
_long_holds: collections.deque = collections.deque(maxlen=25)
_ids = itertools.count(1)
_watchdog: list = []


# --------------------------------------------------------------------------- who is saving
class Conn(sqlite3.Connection):
    """A connection `watch` can note without keeping it open: a plain one can't be weakly referenced, so the note
    itself held the library's file open for good (Windows then won't let it be repaired, or the drive be ejected)."""


def watch(conn: sqlite3.Connection, what: str = "") -> sqlite3.Connection:
    """Note when this connection starts and finishes saving (cheap: a few attribute writes a statement)."""
    t = threading.current_thread()
    rec = {"thread": t.name, "tid": t.ident, "what": what, "since": None, "sql": None, "noted": None}
    key = id(conn)

    def trace(stmt: str) -> None:
        head = stmt[:8].upper()
        if head.startswith("BEGIN"):
            rec["since"] = time.monotonic()
            rec["sql"] = None
            rec["noted"] = None
        elif rec["since"] is None:
            return
        elif head.startswith(("COMMIT", "ROLLBACK", "END")):
            n = rec["noted"]
            if n is not None:
                n["held_s"] = round(time.monotonic() - rec["since"], 1)
                n["open"] = False
            rec["since"] = None
        elif rec["sql"] is None:
            rec["sql"] = " ".join(stmt.split())[:240]

    try:
        conn.set_trace_callback(trace)
    except Exception:
        return conn

    def gone(_ref, key=key):
        # Never take _conns_lock here: Python can clean up a connection at any moment, also on a thread that already
        # holds the lock, which then waited for itself and froze every catalog opening. pop alone is atomic.
        _conns.pop(key, None)

    try:
        rec["ref"] = weakref.ref(conn, gone)
    except TypeError:
        rec["ref"] = lambda: conn
    with _conns_lock:
        _conns[key] = rec
    _start_watchdog()
    return conn


def _where(tid: int | None) -> list[str]:
    """What a thread is doing right now, innermost app lines last."""
    f = sys._current_frames().get(tid) if tid else None
    if f is None:
        return []
    out = []
    for fs in traceback.extract_stack(f)[-14:]:
        name = fs.filename.replace("\\", "/")
        if "familyphotos/" in name:
            name = "familyphotos/" + name.split("familyphotos/")[-1]
        else:
            name = os.path.basename(name)
        out.append(f"{name}:{fs.lineno} in {fs.name}")
    return out


def _job_name(stack: list[str]) -> str:
    for line in reversed(stack):
        for mod, label in (("faces.py", "Finding family and friends"), ("scanner.py", "Looking for new photos"), ("dupes.py", "Duplicates and deleting"),
                           ("blur.py", "Looking for blurry photos"), ("posters.py", "Video thumbnails"), ("doclook.py", "Document thumbnails"), ("transcribe.py", "Speech to text"),
                           ("claude_tags.py", "AI tags"), ("thumbcache.py", "Photo thumbnails"),
                           ("server.py", "Your change in the app")):
            if f"familyphotos/{mod}" in line:
                return label
    return ""


def holders(exclude_current: bool = True) -> list[dict]:
    """Connections in this app that are saving right now, longest first."""
    me = threading.get_ident()
    now = time.monotonic()
    out = []
    with _conns_lock:
        recs = list(_conns.values())
    for rec in recs:
        since = rec["since"]   # read once: the save can finish on its own thread at any moment
        if since is None or (exclude_current and rec["tid"] == me):
            continue
        stack = _where(rec["tid"])
        out.append({"thread": rec["thread"], "what": rec["what"] or _job_name(stack), "for_s": round(now - since, 1),
                    "first_statement": rec["sql"], "doing_now": stack})
    return sorted(out, key=lambda h: -h["for_s"])


def _watch_loop() -> None:
    while True:
        time.sleep(0.5)
        now = time.monotonic()
        with _conns_lock:
            recs = list(_conns.values())
        for rec in recs:
            since = rec["since"]
            if since is None or rec["noted"] is not None or now - since < LONG_HOLD:
                continue
            stack = _where(rec["tid"])
            n = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "thread": rec["thread"], "what": rec["what"] or _job_name(stack),
                 "held_s": round(now - since, 1), "open": True, "first_statement": rec["sql"], "doing_then": stack}
            rec["noted"] = n
            _long_holds.append(n)
            try:
                import logging

                logging.getLogger("familyphotos").warning(
                    "catalog held for %.1fs by %s (%s): %s | %s", n["held_s"], n["what"] or "?", n["thread"],
                    n["first_statement"], " <- ".join(reversed(stack[-4:])))
            except Exception:
                pass


def _start_watchdog() -> None:
    if not _watchdog:
        with _conns_lock:
            if not _watchdog:
                t = threading.Thread(target=_watch_loop, name="catalog-watch", daemon=True)
                _watchdog.append(t)
                t.start()


# --------------------------------------------------------------------------- other copies of the app
_EXE_NAMES = ("handdowndrive.exe", "kinshelf.exe", "family photos.exe", "familyphotos.exe")


def _list_processes() -> list[tuple[int, int, str]]:
    """(pid, parent pid, exe name) of every process (Windows only)."""
    if sys.platform != "win32":
        return []
    import ctypes
    from ctypes import wintypes as wt

    class PE(ctypes.Structure):
        _fields_ = [("dwSize", wt.DWORD), ("cntUsage", wt.DWORD), ("th32ProcessID", wt.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wt.DWORD), ("cntThreads", wt.DWORD),
                    ("th32ParentProcessID", wt.DWORD), ("pcPriClassBase", ctypes.c_long), ("dwFlags", wt.DWORD),
                    ("szExeFile", ctypes.c_wchar * 260)]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateToolhelp32Snapshot.restype = wt.HANDLE
    k32.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
    k32.Process32FirstW.argtypes = [wt.HANDLE, ctypes.POINTER(PE)]
    k32.Process32NextW.argtypes = [wt.HANDLE, ctypes.POINTER(PE)]
    k32.CloseHandle.argtypes = [wt.HANDLE]
    snap = k32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if not snap or snap == wt.HANDLE(-1).value:
        return []
    out = []
    try:
        e = PE()
        e.dwSize = ctypes.sizeof(PE)
        ok = k32.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            out.append((int(e.th32ProcessID), int(e.th32ParentProcessID), e.szExeFile))
            ok = k32.Process32NextW(snap, ctypes.byref(e))
    finally:
        k32.CloseHandle(snap)
    return out


def other_copies() -> list[dict]:
    """Other copies of Hand-Down Drive (or Kinshelf, Family Photos) running on this computer, e.g. one left over from an update.
    A copy is its own process plus the small launcher process the exe starts first."""
    try:
        procs = _list_processes()
    except Exception:
        return []
    me, parent = os.getpid(), os.getppid()
    ours = {me, parent}
    app = {pid: (ppid, name) for pid, ppid, name in procs if name.lower() in _EXE_NAMES}
    others = {pid: v for pid, v in app.items() if pid not in ours and v[0] != me}
    copies = []
    for pid, (ppid, name) in others.items():
        if ppid in others:
            continue  # the app half of a copy: listed with its launcher
        kids = [k for k, v in others.items() if v[0] == pid]
        copies.append({"name": name, "pids": [pid] + kids})
    return copies


_copies_seen: tuple[float, list] | None = None


def look_for_copies_again() -> None:
    """One was just closed: don't go on naming it for 10 seconds."""
    global _copies_seen
    _copies_seen = None


def other_copies_lately() -> list[dict]:
    """The same, looked up at most every 10 seconds: the Activity window asks all the time, and listing every program is slow on a busy computer."""
    global _copies_seen
    seen, t = _copies_seen, time.monotonic()
    if seen is None or t - seen[0] > 10:
        seen = _copies_seen = (t, other_copies())
    return seen[1]


def close_other_copies() -> int:
    """End the other copies (the family asked for it on screen). Returns how many processes were ended."""
    if sys.platform != "win32":
        return 0
    import ctypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    n = 0
    for c in other_copies():
        for pid in reversed(c["pids"]):
            h = k32.OpenProcess(0x0001, False, pid)  # PROCESS_TERMINATE
            if h:
                if k32.TerminateProcess(h, 0):
                    n += 1
                k32.CloseHandle(h)
    return n


# --------------------------------------------------------------------------- lock errors in plain words
def is_lock_error(e: BaseException) -> bool:
    return isinstance(e, sqlite3.OperationalError) and ("locked" in str(e) or "busy" in str(e))


def n_of(n: int, one: str, many: str | None = None) -> str:
    """"1 file", "2,300 files": a count with the right word, for messages the family reads."""
    return f"{n:,} {one if n == 1 else many or one + 's'}"


def plain(e: BaseException, fallback: str = "Something unexpected went wrong. Try again in a moment.") -> str:
    """An error as a sentence for the family. The app's own messages are already plain; anything from Python,
    Windows or a library is translated. The full error belongs in `record`, for Copy error details."""
    text = str(e).strip()
    if type(e).__module__.startswith("familyphotos"):
        return text or fallback
    # raise RuntimeError("A whole sentence.") in our own code is meant to be read; "dictionary changed size" isn't
    if (type(e) in (RuntimeError, ValueError, PermissionError, FileNotFoundError) and getattr(e, "errno", None) is None
            and text[:1].isupper() and text.endswith((".", "!", "?"))):
        return text
    logging.getLogger("familyphotos").info("shown in plain words: %s: %s", type(e).__name__, text)
    if is_lock_error(e):
        return "Your library was busy saving something else. " + explain_lock()
    if isinstance(e, sqlite3.Error):  # saving to the library file on the drive
        low = text.lower()
        if "disk is full" in low:
            return "There isn't enough free space on the drive."
        if "readonly" in low or "read-only" in low:
            return "The drive is locked against changes, so this wasn't saved."
        if "malformed" in low or "not a database" in low:
            return ("The file with your names and tags looks damaged. Your photos are fine. "
                    "To fix it, go to Manage › Settings and help › Switch drive and open this drive again.")
        if "disk i/o" in low or "unable to open" in low:
            return "The drive had trouble saving. Check that it's plugged in, then try again."
    if isinstance(e, urllib.error.HTTPError):
        return "The website didn't answer the way it should. Try again later."
    if isinstance(e, (urllib.error.URLError, ConnectionError, TimeoutError, socket.gaierror)):
        return "Couldn't connect. Check the internet connection and try again."
    if isinstance(e, MemoryError):
        return "The computer ran out of memory. Close some other programs and try again."
    if isinstance(e, OSError):
        code, win = e.errno, getattr(e, "winerror", None)
        if code == errno.ENOSPC or win in (39, 112):
            return "There isn't enough free space on the drive."
        if win in (32, 33):
            return "The file is open in another program. Close it there and try again."
        if code == errno.EIO or win in (23, 483, 1117):
            return "The drive couldn't read this file. That part of the drive may be damaged."
        if isinstance(e, FileNotFoundError):
            return "The file or folder isn't there any more. Is the drive still plugged in?"
        if isinstance(e, PermissionError) or code == errno.EROFS:
            return "This computer wouldn't allow it. The file may be open in another program, or the drive may be locked."
        return "The drive had trouble with this file. Check that it's plugged in, then try again."
    return fallback


def explain_lock(h: list[dict] | None = None) -> str:
    """What was holding the catalog, in a sentence the family can act on. `h` is what `holders` said at the time."""
    if h is None:
        h = holders()   # before other_copies: listing the programs can take seconds, and the save may be over by then
    copies = other_copies()
    if copies:
        n = len(copies)
        return (f"{'Another copy' if n == 1 else f'{n} other copies'} of Hand-Down Drive {'is' if n == 1 else 'are'} still running "
                "on this computer. "
                f"Close {'it' if n == 1 else 'them'} from Manage › Settings and help › Activity, or restart the computer.")
    if h:
        top = h[0]
        what = top["what"] or "A background task"
        return f"{what} was still saving. Try again in a moment."
    return "Another program, such as OneDrive, Dropbox or an antivirus, may be using your library. Try again in a moment."


# --------------------------------------------------------------------------- recent errors
def record(where: str, exc: BaseException | None = None, message: str = "") -> str:
    """Keep this error with its stack trace and what held the catalog. Returns its id for the page."""
    eid = f"E{next(_ids)}"
    tb = "".join(traceback.format_exception(exc)) if exc is not None else ""
    entry = {"id": eid, "at": time.strftime("%Y-%m-%d %H:%M:%S"), "where": where,
             "message": message or (f"{type(exc).__name__}: {exc}" if exc is not None else ""), "traceback": tb}
    if exc is not None and is_lock_error(exc):
        held = holders()
        entry["lock"] = {"explained": explain_lock(held), "holders": held, "other_copies": other_copies()}
    _errors.append(entry)
    try:
        logging.getLogger("familyphotos").error("%s %s: %s\n%s", eid, where, entry["message"], tb)
    except Exception:
        pass
    return eid


def errors() -> list[dict]:
    return list(_errors)


# --------------------------------------------------------------------------- the copyable report
def _log_tail(lines: int = 150) -> list[str]:
    try:
        from . import paths

        path = os.path.join(paths.app_data_dir(), "family-photos.log")
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 120_000))
            return f.read().decode("utf-8", "replace").splitlines()[-lines:]
    except OSError:
        return []


def _catalog_info(lib) -> dict:
    out = {"catalog": lib.db_path, "stored_on": (lib.info or {}).get("stored_on")}
    try:
        c = sqlite3.connect(lib.db_path, timeout=2)
        out["journal_mode"] = c.execute("PRAGMA journal_mode").fetchone()[0]
        out["photos"] = c.execute("SELECT COUNT(*) FROM photos").fetchone()[0]
        c.close()
    except sqlite3.Error as e:
        out["catalog_error"] = str(e)
    for suffix in ("", "-wal", "-shm"):
        try:
            out[f"size{suffix or '_db'}"] = os.path.getsize(lib.db_path + suffix)
        except OSError:
            pass
    return out


def _licence_lines() -> list[str]:
    """What this computer may do and which key it has: the key's id, never the key or whose it is."""
    try:
        from . import licensing

        st = licensing.status()
        k = st["key"] or {}
        return [f"level: {st['level']}", f"key id: {k.get('id') or ('unreadable' if st['has_key'] else 'none')}"
                + (" (no longer works)" if k.get("revoked") else "")]
    except Exception as e:  # noqa: BLE001  the report is still worth sending
        return [f"not known ({type(e).__name__})"]


def report(lib=None, drive: dict | None = None, error_id: str | None = None) -> str:
    """Everything useful for finding a problem, as text to paste into a message."""
    from . import __version__, jobs

    lines = [f"Hand-Down Drive {__version__} diagnostics, {time.strftime('%Y-%m-%d %H:%M:%S %Z')}",
             f"System: {platform.platform()}, Python {platform.python_version()}, SQLite {sqlite3.sqlite_version}, "
             f"{'exe' if getattr(sys, 'frozen', False) else 'source'}, process {os.getpid()}"]

    def section(title, body):
        lines.append("")
        lines.append(f"== {title}")
        if isinstance(body, str):
            lines.append(body)
        else:
            lines.extend(body)

    errs = errors()
    if error_id:
        picked = [e for e in errs if e["id"] == error_id]
        errs = picked + [e for e in errs if e["id"] != error_id]
    if errs:
        body = []
        for e in reversed(errs[-8:]) if not error_id else errs[:8]:
            body.append(f"[{e['id']} {e['at']}] {e['where']}: {e['message']}")
            if e.get("lock"):
                body.append(f"  Catalog busy: {e['lock']['explained']}")
                for hd in e["lock"]["holders"]:
                    body.append(f"  held by {hd['what'] or hd['thread']} for {hd['for_s']} s, first: {hd['first_statement']}")
                    body.extend(f"    {s}" for s in hd["doing_now"][-6:])
            if e["traceback"]:
                body.extend("  " + ln for ln in e["traceback"].rstrip().splitlines())
        section("Errors (newest first)" if not error_id else f"Error {error_id} first, then others", body)
    section("Product key", _licence_lines())
    if lib is not None:
        info = _catalog_info(lib)
        section("Library", [f"{k}: {v}" for k, v in info.items()])
    if drive:
        section("Drive", [f"{k}: {drive.get(k)}" for k in ("root", "label", "fs", "kind", "free", "total") if k in drive])
    try:
        m = jobs.memory_status()
        section("Limits", f"processor {jobs.cpu_limit()}% (whole app capped: {jobs.whole_app_limited()}), "
                          f"memory limit {jobs.mem_limit()}%, computer memory {m.get('computer_pct')}%, "
                          f"app memory {round((m.get('app_bytes') or 0) / 1e6)} MB")
    except Exception:
        pass
    from . import crashwatch

    section("This computer crashed", crashwatch.report_lines())
    section("The app was ended by a fault", crashwatch.fault_lines())
    js = []
    for j in jobs.all_status():
        js.append(f"{j.get('title') or j.get('key')}: {j.get('state')} {j.get('done', '')}/{j.get('total', '')} {j.get('note') or ''}".rstrip())
    section("Background jobs", js or ["none"])
    from . import immichlive, importclock

    section("Phones with Immich", immichlive.report_lines() or ["none"])
    section("Last imports from a phone (seconds)", importclock.report_lines() or ["none"])
    h = holders(exclude_current=True)
    section("Saving to the catalog right now", [f"{x['what'] or x['thread']} for {x['for_s']} s: {x['first_statement']}"
                                                 for x in h] or ["nothing"])
    lh = list(_long_holds)
    section("Long saves (over 2 s)", [f"{x['at']} {x['what'] or x['thread']} held it {x['held_s']} s"
                                      f"{' (still going)' if x['open'] else ''}: {x['first_statement']} | "
                                      + " <- ".join(reversed(x["doing_then"][-4:])) for x in lh] or ["none"])
    cp = other_copies()
    section("Other copies of the app running", [f"{c['name']} (process {', '.join(map(str, c['pids']))})" for c in cp]
            or ["none" if sys.platform == "win32" else "not checked on this system"])
    section("Recent log", _log_tail())
    return "\n".join(lines)
