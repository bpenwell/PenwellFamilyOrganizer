"""Where the time of an import from a phone goes, so the slowest part has a name (docs/performance.md).

Everything overlaps (two files arrive while others are checked), so adding up how long each step took says nothing.
Instead every moment of the clock is given to what the import was waiting for at that moment:

* a file is arriving, or a connection of the phone stands idle while there is more to send: the phone or the Wi-Fi;
* a connection is `held` because too much waits to be checked, or only the end of the checking is left (`tail`): the
  computer's side, split over what was being done there (`readback`, `settle`...).

So the shares add up to the time that really passed. Each thread says which step it is at (`begin`, `step`, `end`); outside
an import from an app those do nothing. The last few imports are kept in the app's own folder, on this computer:
counts and seconds only, never a name, a folder or an address.

The Immich app is answered only once its photo is checked, so there each connection waits for its own file (`Clock(own=True)`):
every moment is shared out over the connections, by what each of them was waiting for.
"""
from __future__ import annotations

import os
import threading
import time

from . import paths

LANE = ("open", "first", "wait", "take", "write", "held", "tail")          # a connection of the phone
DESK = ("writeout", "readback", "placewait", "place", "settle", "catalog")  # a file that arrived
COMING = ("open", "first", "wait", "take", "write")
KEEP = 10
WINDOW = 0.5   # seconds that make one reading of the speed
SILENCE = 2.0  # nothing at all came in for this long: a pause

# what the family reads: (label, the shares in it, who it is up to)
ROWS = (
    ("Waiting for the phone to hand over the next one", ("gap", "open", "first"), "phone"),
    ("Coming in over the Wi-Fi", ("wait", "take"), "wifi"),
    ("Writing them to the drive", ("write", "writeout"), "drive"),
    ("Reading each one back to check it", ("readback",), "drive"),
    ("Putting them in their folder", ("place", "settle", "placewait", "other"), "drive"),
    ("Noting them in the library", ("catalog",), "drive"),
)
AFTER = (("reading", "Reading dates and making previews"), ("sorting", "Sorting them into your folders"), ("checking", "Looking for duplicates"))
WHY = {"phone": "waiting for the phone to hand over the next photo", "wifi": "photos coming in over the Wi-Fi",
       "drive": "saving and checking them on your photo drive"}

_me = threading.local()
_file = threading.Lock()


class Clock:
    """One batch: from the first file the phone sends until the last one is checked."""

    def __init__(self, files: int = 0, own: bool = False):
        self.own = own
        self.lock = threading.Lock()
        self.id = os.urandom(6).hex()
        self.at = time.time()
        self.unbegun = files  # files the phone hasn't started on
        self.n = dict.fromkeys(LANE + DESK, 0)
        self.share: dict[str, float] = {}
        self.lanes = 0        # most files on their way at once
        self.bytes = 0
        self.pauses = 0
        self.speeds: list[float] = []
        self._last: float | None = None
        self._got: float | None = None
        self._from, self._part = 0.0, 0

    def _add(self, key: str, secs: float) -> None:
        self.share[key] = self.share.get(key, 0.0) + secs

    def _tick(self) -> None:
        t, last, n = time.perf_counter(), self._last, self.n
        self._last = t
        if last is None:
            return
        dt = t - last
        if self.own:
            busy = sum(n.values())
            gone = max(0, min(self.lanes - busy, self.unbegun))
            for k in n:
                if n[k]:
                    self._add(k, dt * n[k] / (busy + gone))
            if gone:
                self._add("gap", dt * gone / (busy + gone))
            return
        coming = sum(n[k] for k in COMING)
        gone = max(0, min(self.lanes - coming - n["held"] - n["tail"], self.unbegun))
        if n["held"] or not (coming or gone):
            at = [k for k in DESK if n[k] and k != "placewait"]  # waiting for a turn: up to whoever has the turn
            if at:
                every = sum(n[k] for k in at)
                for k in at:
                    self._add(k, dt * n[k] / every)
            elif n["held"] or n["tail"]:
                self._add("other", dt)
            return  # (nothing at all going on isn't part of the import: the phone can send the failed ones again later)
        for k in COMING:
            if n[k]:
                self._add(k, dt * n[k] / (coming + gone))
        if gone:
            self._add("gap", dt * gone / (coming + gone))

    def shift(self, old: str | None, new: str | None) -> None:
        with self.lock:
            self._tick()
            if old:
                self.n[old] -= 1
            if new:
                self.n[new] += 1
                if new == "open":
                    self.lanes = max(self.lanes, sum(self.n.values() if self.own else (self.n[k] for k in LANE)))

    def got(self, size: int) -> None:
        with self.lock:
            t = time.perf_counter()
            if self._got is None:
                self._from = t
            elif t - self._got > SILENCE and not self.n["held"]:
                self.pauses += 1
            self._got = t
            self.bytes += size
            self._part += size
            if t - self._from >= WINDOW:
                self.speeds.append(self._part / (t - self._from))
                self._from, self._part = t, 0

    def result(self, files: int = 0) -> dict:
        with self.lock:
            if self.own and not any(self.n.values()):
                self._last = None  # how long it took to notice that nothing more comes isn't part of the import
            self._tick()
            fast = sorted(self.speeds)
            return {"id": self.id, "at": round(self.at), "files": files, "bytes": self.bytes, "at_once": self.lanes,
                    "secs": round(sum(self.share.values()), 1), "share": {k: round(v, 1) for k, v in self.share.items() if v >= 0.05},
                    "best": round(fast[len(fast) * 9 // 10]) if fast else 0, "pauses": self.pauses}


# -- what the threads of an import say
def begin(clock: Clock | None, name: str) -> None:
    _me.clock, _me.at = clock, None
    step(name)


def step(name: str | None) -> None:
    c = getattr(_me, "clock", None)
    if c is not None and _me.at != name:
        c.shift(_me.at, name)
        _me.at = name


def got(size: int) -> None:
    c = getattr(_me, "clock", None)
    if c is not None:
        c.got(size)


def end() -> None:
    step(None)
    _me.clock = None


def current() -> Clock | None:
    return getattr(_me, "clock", None)


# -- kept on this computer
def _path() -> str:
    return os.path.join(paths.app_data_dir(), "import-times.json")


def last() -> list[dict]:
    """The last imports, oldest first."""
    got = paths.read_json(_path(), [])
    return [r for r in got if isinstance(r, dict) and r.get("id")] if isinstance(got, list) else []


def find(rid: str | None) -> dict | None:
    return next((r for r in last() if r["id"] == rid), None) if rid else None


def keep(rec: dict) -> None:
    """Note an import, or more about one that is there. Never in the way of the import itself."""
    with _file:
        try:
            all_ = last()
            old = next((r for r in all_ if r["id"] == rec["id"]), None)
            if old is None:
                all_.append(rec)
            else:
                old.update(rec)
            paths.write_json(_path(), all_[-KEEP:])
        except (OSError, TypeError, ValueError):
            pass


def later(rid: str | None, **secs: float) -> None:
    """How long something took once the photos were saved (`AFTER`)."""
    r = find(rid)
    if r:
        keep({"id": rid, "after": {**r.get("after", {}), **{k: round(v, 1) for k, v in secs.items()}}})


# -- in words
def _long(secs: float) -> str:
    s = round(secs)
    if s < 60:
        return f"{max(1, s)} second{'' if s <= 1 else 's'}"
    m = round(s / 60)
    return f"{m} minute{'' if m == 1 else 's'}" if m < 60 else f"{m // 60} h {m % 60:02d} min"


def words(rec: dict | None) -> dict | None:
    """For the finish screen: one sentence, and the rows behind it."""
    if not rec or not rec.get("secs"):
        return None
    share, total = rec["share"], rec["secs"]
    rows, who = [], {}
    for label, keys, whose in ROWS:
        secs = sum(share.get(k, 0.0) for k in keys)
        who[whose] = who.get(whose, 0.0) + secs
        if secs >= 0.5:
            rows.append({"label": label, "secs": round(secs), "part": round(100 * secs / total)})
    most = max(who, key=who.get)
    line = f"Saved in {_long(total)}. " + (f"Most of that was {WHY[most]}." if who[most] > total / 2 else
                                           f"The biggest part was {WHY[most]}." if who[most] >= total * 0.4 else "No single thing held it up.")
    after = rec.get("after", {})
    behind = [{"label": label, "secs": round(after[k])} for k, label in AFTER if after.get(k, 0) >= 0.5]
    mb = rec["bytes"] / 1e6
    return {"line": line, "most": most, "rows": rows, "after": behind,
            "speed": f"{mb / total:.0f} MB a second on average, {max(rec['best'] / 1e6, mb / total):.0f} at its best" if mb >= 20 else ""}


def report_lines() -> list[str]:
    """For Report problem."""
    out = []
    for r in reversed(last()):
        parts = ", ".join(f"{k} {v:g}" for k, v in sorted(r.get("share", {}).items(), key=lambda x: -x[1]) if v >= 0.1)
        after = ", ".join(f"{k} {v:g}" for k, v in r.get("after", {}).items())
        out.append(f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(r['at']))}: {r['files']} files, {r['bytes'] / 1e6:.0f} MB, {r['secs']:g} s,"
                   f" {r['at_once']} at once, best {r['best'] / 1e6:.0f} MB/s, {r['pauses']} pauses | {parts}" + (f" | after: {after}" if after else ""))
    return out
