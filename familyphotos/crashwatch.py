"""Did this computer crash while the app was at work? Then the app does less at once for a few days, and "Report problem" says what
Windows wrote down about it.

An app can't stop a computer by itself: Windows does that when a driver or a part of the computer fails. Hours of hard work for the
processor, the memory and a USB drive can be what brings such a fault out, though, and nobody can tell afterwards without the code
Windows kept. So a small note in the app data folder says what the app is working on (`running.json`, gone after a normal end). If it is
still there at the next start and Windows says that it stopped unexpectedly since, that is remembered (`crash.json`). The app being
ended by itself, or a computer that was shut down, isn't a crash.
"""
from __future__ import annotations

import faulthandler
import os
import subprocess
import sys
import threading
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

from . import jobs, paths

EVERY = 20.0                # seconds between looks at what is being worked on
CAREFUL_FOR = 3 * 86400     # seconds the app takes it easier
LOOK_BACK = 30 * 86400      # how far back "Report problem" looks
_stop = threading.Event()
_NS = "{http://schemas.microsoft.com/win/2004/08/events/event}"
# "Windows restarted without shutting down first" (with the code of a blue screen, or 0), and what the drives' own drivers noted
_CRASHES = "*[System[Provider[@Name='Microsoft-Windows-Kernel-Power'] and EventID=41 and TimeCreated[timediff(@SystemTime) <= {ms}]]]"
_DRIVES = "*[System[Provider[@Name='disk'] and (EventID=7 or EventID=11 or EventID=51 or EventID=153 or EventID=157) and TimeCreated[timediff(@SystemTime) <= {ms}]]]"


def _file(name: str) -> str:
    return os.path.join(paths.app_data_dir(), name)


def _events(query: str, secs: float, most: int) -> str:
    """Windows' own log, newest first, as XML. "" when it can't be asked."""
    if sys.platform != "win32":
        return ""
    try:
        exe = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "wevtutil.exe")
        p = subprocess.run([exe, "qe", "System", "/q:" + query.format(ms=int(secs * 1000)), "/rd:true", f"/c:{most}", "/f:xml"],
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=15, creationflags=0x08000000)
        return p.stdout.decode("utf-8", "replace")
    except Exception:  # noqa: BLE001 - the app works without knowing
        return ""


def _read(xml: str) -> list[dict]:
    """[{"at": seconds, "id": event number, "code": blue screen code or None}]"""
    out = []
    try:
        root = ET.fromstring(f"<all>{xml}</all>") if xml.strip() else ()
    except ET.ParseError:
        return out
    for ev in root:
        try:
            when = ev.find(f"{_NS}System/{_NS}TimeCreated").get("SystemTime")
            at = datetime.fromisoformat(when[:19]).replace(tzinfo=timezone.utc).timestamp()
            code = next((int(d.text or 0) for d in ev.iter(f"{_NS}Data") if d.get("Name") == "BugcheckCode"), None)
            out.append({"at": at, "id": int(ev.find(f"{_NS}System/{_NS}EventID").text), "code": code})
        except (AttributeError, TypeError, ValueError):
            continue
    return out


def crashes(secs: float = LOOK_BACK) -> list[dict]:
    return _read(_events(_CRASHES, secs, 5))


def report_lines() -> list[str]:
    """For Report problem."""
    if sys.platform != "win32":
        return ["not checked on this system"]
    found, day = crashes(), lambda t: time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))  # noqa: E731
    out = [f"{day(c['at'])} Windows restarted without shutting down first, "
           + (f"stop code 0x{c['code']:X}" if c["code"] else "no stop code (power lost, held button or a freeze)") for c in found]
    last = paths.read_json(_file("crash.json"), None)
    if last:
        out.append(f"The app was at work before {day(last['at'])}: {', '.join(last.get('doing') or [])}")
    troubles = _read(_events(_DRIVES, LOOK_BACK, 200))
    if troubles:
        kinds = sorted({t["id"] for t in troubles})
        out.append(f"{len(troubles)} drive warnings in 30 days, the last {day(troubles[0]['at'])} (kinds {', '.join(map(str, kinds))})")
    return out or ["none in 30 days"]


def _doing() -> list[str]:
    return sorted(j["key"] for j in jobs.all_status() if j["state"] == "working")


def look_back() -> dict | None:
    """At the start: was the app at work when this computer crashed?"""
    was = paths.read_json(_file("running.json"), None)
    if isinstance(was, dict) and was.get("doing"):
        t = float(was.get("at") or 0)
        since = [c for c in crashes(max(60.0, time.time() - t)) if c["at"] >= t - 5]
        if since:
            paths.write_json(_file("crash.json"), {"at": since[0]["at"], "code": since[0]["code"], "doing": was["doing"], "careful": True})
    last = paths.read_json(_file("crash.json"), None)
    if isinstance(last, dict) and last.get("careful") and time.time() - float(last.get("at") or 0) < CAREFUL_FOR:
        jobs.careful = True
        return last
    return None


def at_ease() -> None:
    """Somebody chose how hard the app may work."""
    jobs.careful = False
    last = paths.read_json(_file("crash.json"), None)
    if isinstance(last, dict):
        try:
            paths.write_json(_file("crash.json"), {**last, "careful": False})
        except OSError:
            pass


def _watch() -> None:
    import logging

    try:
        last = look_back()
        if last:
            logging.getLogger("familyphotos").warning("this computer crashed while the app was at work (%s): doing less at once", last)
        noted: list[str] | None = None
        while not _stop.is_set():
            doing = _doing()
            if doing != noted:
                paths.write_json(_file("running.json"), {"at": time.time(), "doing": doing})
                noted = doing
            _stop.wait(EVERY)
    except Exception as e:  # noqa: BLE001
        logging.getLogger("familyphotos").info("no watch for crashes: %s", e)


_faults = None  # stays open: Python writes into it in the moment the app is ended


def note_faults() -> None:
    """A fault in one of the parts the app is made of (OpenCV, PDFium...) ends it at once, with nothing in the log. Python can still write
    down where each thread was (`fault.txt`); the next start keeps that for Report problem (`ended.json`)."""
    global _faults
    import logging

    path = _file("fault.txt")
    try:
        if os.path.isfile(path) and os.path.isfile(_file("running.json")):  # no normal end
            with open(path, encoding="utf-8", errors="replace") as f:
                trace = f.read(20000).strip()
            if trace:
                doing = (paths.read_json(_file("running.json"), None) or {}).get("doing") or []
                paths.write_json(_file("ended.json"), {"at": os.path.getmtime(path), "doing": doing, "trace": trace})
                logging.getLogger("familyphotos").warning("the app was ended by a fault last time (%s):\n%s", ", ".join(doing), trace)
        new = open(path, "w", encoding="utf-8")
        faulthandler.enable(new)
        _faults, old = new, _faults
        if old:
            old.close()
    except Exception as e:  # noqa: BLE001 - the app works without it
        logging.getLogger("familyphotos").info("faults won't be written down: %s", e)


def fault_lines() -> list[str]:
    """For Report problem."""
    last = paths.read_json(_file("ended.json"), None)
    if not isinstance(last, dict):
        return ["no"]
    return [f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(last['at']))}, at work: {', '.join(last['doing']) or 'nothing'}", *last["trace"].splitlines()[:80]]


def start() -> None:
    note_faults()
    _stop.clear()
    threading.Thread(target=_watch, name="crashwatch", daemon=True).start()


def end() -> None:
    """The app closes the normal way."""
    _stop.set()
    try:
        os.remove(_file("running.json"))
    except OSError:
        pass
