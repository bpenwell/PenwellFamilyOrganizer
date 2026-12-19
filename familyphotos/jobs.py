"""Background work: pause, resume, stop, a processor limit and time-left estimates for every long job.

Every long-running job (scan, previews, look hashes, sharpness, faces, speech to text) owns a `Job`:

  * `job.checkpoint()` is called between small pieces of work. It holds the thread while the job is paused
    (or while `busy()` says something more important is running), sleeps just long enough to keep the job
    under the processor limit, and returns False once the job should stop.
  * `job.progress(done, total)` feeds the time-left estimate, which only counts time the job was running,
    so a pause doesn't make the estimate jump.
  * Programs a job starts (whisper, ffmpeg) go through `run(cmd, job)`. On Windows they are put in a
    Windows job object with a hard CPU cap (the same thing Opera GX's limiter does), at below-normal
    priority, and are suspended in place on pause. Elsewhere a stop/continue duty cycle does the capping.

The limit is "at most N% of this computer's processor for background work", set in Library › Background work.
It is a setting of this computer (settings.json), not of the drive, because it is about this computer's fans.
"""
from __future__ import annotations

import collections
import os
import subprocess
import sys
import threading
import time

from . import paths

DEFAULT_LIMIT = 50
CPUS = max(1, os.cpu_count() or 1)

_lock = threading.RLock()
_jobs: dict[str, "Job"] = {}
_limit: int | None = None
_listeners: list = []  # called with the new limit (live programs re-cap themselves)


# ------------------------------------------------------------------ the limit
def cpu_limit() -> int:
    global _limit
    if _limit is None:
        try:
            _limit = int(paths.settings().get("cpu_limit", DEFAULT_LIMIT))
        except (TypeError, ValueError):
            _limit = DEFAULT_LIMIT
    return max(10, min(100, _limit))


def set_cpu_limit(pct: int) -> int:
    global _limit
    pct = max(10, min(100, int(pct)))
    _limit = pct
    s = paths.settings()
    s["cpu_limit"] = pct
    try:
        paths.save_settings(s)
    except OSError:
        pass
    for fn in list(_listeners):
        try:
            fn(pct)
        except Exception:
            pass
    return pct


def share_for(threads: int) -> float:
    """The fraction of its time each of `threads` busy threads may run to keep under the limit."""
    return min(1.0, cpu_limit() / 100 * CPUS / max(1, threads))


def threads_for_program() -> int:
    """How many threads to give a program like whisper: enough to use the allowed share, at least one."""
    return max(1, min(CPUS, round(CPUS * cpu_limit() / 100)))


# ------------------------------------------------------------------ one job
class Stopped(Exception):
    """Raised inside a job's work when the family pressed Stop."""


class Job:
    def __init__(self, key: str, label: str, stop: threading.Event | None = None, threads: int = 1,
                 unit: str = "items", busy=lambda: False, can_pause: bool = True):
        self.key, self.label, self.unit = key, label, unit
        self.stop = stop or threading.Event()
        self.threads = threads
        self.busy = busy
        self.can_pause = can_pause
        self._go = threading.Event()
        self._go.set()
        self.done = 0.0
        self.total = 0.0
        self.detail = ""
        self.state = "working"
        self.started = time.time()
        self.finished_at: float | None = None
        self._active = 0.0             # seconds spent running (not paused, not waiting on busy)
        self._mark = time.monotonic()  # start of the current running stretch
        self._held = False
        self._samples: collections.deque = collections.deque(maxlen=60)
        self._tl = threading.local()  # each worker thread paces itself
        self.waiting_for = ""

    # -- control
    @property
    def paused(self) -> bool:
        return not self._go.is_set()

    def pause(self) -> None:
        if self.can_pause:
            self._go.clear()

    def resume(self) -> None:
        self._go.set()

    def cancel(self) -> None:
        """The family pressed Stop."""
        self.halt()

    def halt(self) -> None:
        """The app is closing or switching drives (a job that remembers its state keeps it)."""
        self.stop.set()
        self._go.set()

    @property
    def stopping(self) -> bool:
        return self.stop.is_set()

    def _hold(self) -> None:
        if not self._held:
            self._active += time.monotonic() - self._mark
            self._held = True

    def _release(self) -> None:
        if self._held:
            self._mark = time.monotonic()
            self._held = False

    def active_seconds(self) -> float:
        return self._active + (0 if self._held else time.monotonic() - self._mark)

    def wait_while_paused(self) -> bool:
        """Block while paused or while something more important runs. False if the job should stop."""
        while not self.stop.is_set() and (not self._go.is_set() or self.busy()):
            self._hold()
            self.waiting_for = "" if not self._go.is_set() else "another task"
            self._go.wait(1.0) if not self._go.is_set() else self.stop.wait(2.0)
        self.waiting_for = ""
        self._release()
        return not self.stop.is_set()

    def checkpoint(self) -> bool:
        """Between two pieces of work: honour pause, the processor limit and stop."""
        now = time.monotonic()
        worked = now - getattr(self._tl, "last", now)
        share = share_for(self.threads)
        if share < 1.0 and worked > 0:
            nap = min(2.0, worked * (1 / share - 1))
            if nap > 0.0005:
                self.stop.wait(nap)
        ok = self.wait_while_paused()
        self._tl.last = time.monotonic()
        return ok

    def check(self) -> None:
        """Like checkpoint(), but raises Stopped."""
        if not self.checkpoint():
            raise Stopped()

    # -- progress
    def progress(self, done: float, total: float | None = None, detail: str | None = None) -> None:
        self.done = done
        if total is not None:
            self.total = total
        if detail is not None:
            self.detail = detail
        t = self.active_seconds()
        if not self._samples or t - self._samples[-1][0] >= 1.0 or done < self._samples[-1][1]:
            if self._samples and done < self._samples[-1][1]:
                self._samples.clear()
            self._samples.append((t, done))

    def rate(self) -> float | None:
        """Units per running second, over the last minute or so of samples."""
        s = list(self._samples)
        if len(s) < 2:
            return None
        t0, d0 = s[0]
        t1, d1 = s[-1]
        if t1 - t0 < 3 or d1 <= d0:
            return None
        return (d1 - d0) / (t1 - t0)

    def eta(self) -> float | None:
        if not self.total or self.done >= self.total:
            return None
        r = self.rate()
        if not r:
            return None
        return (self.total - self.done) / r

    def finish(self, state: str = "done", detail: str | None = None) -> None:
        self._hold()
        self.state = state
        self.finished_at = time.time()
        if state == "done" and self.total:
            self.done = self.total
        if detail is not None:
            self.detail = detail
        self._go.set()

    def status(self) -> dict:
        eta = self.eta()
        state = self.state
        if state == "working":
            state = "stopping" if self.stop.is_set() else "paused" if self.paused else \
                "waiting" if self.waiting_for else "working"
        return {"key": self.key, "label": self.label, "state": state, "done": round(self.done, 1),
                "total": round(self.total, 1), "unit": self.unit, "detail": self.detail,
                "eta_seconds": None if eta is None else round(eta), "can_pause": self.can_pause,
                "elapsed": round(self.active_seconds())}


# ------------------------------------------------------------------ the list of jobs
def register(job: Job) -> Job:
    with _lock:
        old = _jobs.get(job.key)
        if old is not None and old is not job and old.state == "working":
            old.cancel()
        _jobs[job.key] = job
    return job


def get(key: str) -> Job | None:
    with _lock:
        return _jobs.get(key)


def forget(key: str) -> None:
    with _lock:
        _jobs.pop(key, None)


def all_status() -> list[dict]:
    """Jobs that are running, paused or finished in the last minute (finished ones with nothing to do are left out)."""
    with _lock:
        jobs = list(_jobs.values())
    out = []
    for j in jobs:
        st = j.status()
        if j.finished_at is not None and (j.total == 0 or time.time() - j.finished_at > 60):
            continue
        out.append(st)
    return out


def action(key: str, what: str) -> dict:
    j = get(key)
    if j is None:
        raise KeyError(key)
    if what == "pause":
        j.pause()
    elif what == "resume":
        j.resume()
    elif what == "stop":
        j.cancel()
    else:
        raise ValueError(what)
    return j.status()


def pause_all() -> None:
    with _lock:
        for j in _jobs.values():
            j.pause()


def resume_all() -> None:
    with _lock:
        for j in _jobs.values():
            j.resume()


# ------------------------------------------------------------------ programs the jobs start
class _WinJob:
    """A Windows job object with a hard CPU cap that can be changed while the program runs."""

    def __init__(self):
        import ctypes
        from ctypes import wintypes

        self.k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.k32.CreateJobObjectW.restype = wintypes.HANDLE
        self.handle = self.k32.CreateJobObjectW(None, None)
        if not self.handle:
            raise OSError("CreateJobObject failed")
        self.ctypes = ctypes
        self._kill_on_close_and_priority()

    def _kill_on_close_and_priority(self) -> None:
        ct = self.ctypes

        class IO(ct.Structure):
            _fields_ = [(n, ct.c_ulonglong) for n in ("r", "w", "o", "rb", "wb", "ob")]

        class BASIC(ct.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ct.c_longlong), ("PerJobUserTimeLimit", ct.c_longlong),
                        ("LimitFlags", ct.c_uint32), ("MinimumWorkingSetSize", ct.c_size_t),
                        ("MaximumWorkingSetSize", ct.c_size_t), ("ActiveProcessLimit", ct.c_uint32),
                        ("Affinity", ct.c_size_t), ("PriorityClass", ct.c_uint32), ("SchedulingClass", ct.c_uint32)]

        class EXT(ct.Structure):
            _fields_ = [("Basic", BASIC), ("Io", IO), ("ProcessMemoryLimit", ct.c_size_t),
                        ("JobMemoryLimit", ct.c_size_t), ("PeakProcessMemoryUsed", ct.c_size_t),
                        ("PeakJobMemoryUsed", ct.c_size_t)]

        info = EXT()
        info.Basic.LimitFlags = 0x2000 | 0x20  # KILL_ON_JOB_CLOSE | PRIORITY_CLASS
        info.Basic.PriorityClass = 0x4000     # BELOW_NORMAL_PRIORITY_CLASS
        self.k32.SetInformationJobObject(self.handle, 9, ct.byref(info), ct.sizeof(info))

    def cap(self, pct: int) -> None:
        ct = self.ctypes

        class RATE(ct.Structure):
            _fields_ = [("ControlFlags", ct.c_uint32), ("CpuRate", ct.c_uint32)]

        if pct >= 100:
            info = RATE(0, 0)  # no cap
        else:
            info = RATE(0x1 | 0x4, max(1, int(pct * 100)))  # ENABLE | HARD_CAP, in 1/100ths of a percent
        self.k32.SetInformationJobObject(self.handle, 15, ct.byref(info), ct.sizeof(info))

    def add(self, proc: subprocess.Popen) -> None:
        self.k32.AssignProcessToJobObject(self.handle, int(proc._handle))  # type: ignore[attr-defined]

    def close(self) -> None:
        self.k32.CloseHandle(self.handle)


def _suspend(proc: subprocess.Popen, on: bool) -> None:
    if proc.poll() is not None:
        return
    if sys.platform == "win32":
        import ctypes

        ntdll = ctypes.WinDLL("ntdll")
        (ntdll.NtSuspendProcess if on else ntdll.NtResumeProcess)(int(proc._handle))  # type: ignore[attr-defined]
    else:
        import signal

        try:
            os.kill(proc.pid, signal.SIGSTOP if on else signal.SIGCONT)
        except OSError:
            pass


def run(cmd: list[str], job: Job | None, threads: int = 1, on_line=None, cwd: str | None = None) -> int:
    """Run a program under the job's control. Returns its exit code; raises Stopped if stopped.

    `threads` is how many processor threads the program uses (for the non-Windows duty cycle).
    `on_line` gets each line the program writes to its error output (whisper reports progress there).
    """
    kw: dict = {}
    if sys.platform == "win32":
        kw["creationflags"] = 0x08000000 | 0x00004000  # CREATE_NO_WINDOW | BELOW_NORMAL_PRIORITY_CLASS
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                            cwd=cwd, **kw)
    winjob = None
    listener = None
    if sys.platform == "win32":
        try:
            winjob = _WinJob()
            winjob.add(proc)
            winjob.cap(cpu_limit())
            listener = winjob.cap
            _listeners.append(listener)
        except Exception:
            winjob = None

    def pump():
        for raw in iter(proc.stderr.readline, b""):
            if on_line:
                try:
                    on_line(raw.decode("utf-8", "replace").rstrip())
                except Exception:
                    pass

    reader = threading.Thread(target=pump, daemon=True)
    reader.start()
    suspended = False
    try:
        period = 0.25
        while proc.poll() is None:
            if job is not None and job.stop.is_set():
                if suspended:
                    _suspend(proc, False)
                proc.kill()
                proc.wait()
                raise Stopped()
            want_pause = job is not None and job.paused
            if want_pause != suspended:
                _suspend(proc, want_pause)
                suspended = want_pause
                (job._hold if want_pause else job._release)()
            if suspended:
                time.sleep(0.2)
                continue
            share = share_for(threads) if winjob is None else 1.0
            if share < 1.0:  # duty cycle where there is no job object
                time.sleep(period * share)
                _suspend(proc, True)
                time.sleep(period * (1 - share))
                _suspend(proc, False)
            else:
                time.sleep(0.2)
        reader.join(timeout=2)
        return proc.returncode
    finally:
        if listener in _listeners:
            _listeners.remove(listener)
        if proc.poll() is None:
            proc.kill()
        if winjob:
            winjob.close()


def fmt_eta(seconds: float | None) -> str:
    if seconds is None:
        return ""
    s = int(seconds)
    if s < 60:
        return "less than a minute left"
    m = round(s / 60)
    if m < 60:
        return f"about {m} min left"
    h, m = divmod(m, 60)
    return f"about {h} h {m} min left" if m else f"about {h} h left"
