"""Background work (the Activity panel): pause, resume, stop, limits, live usage and time left for every long job.

Every long-running job (scan, previews, look hashes, sharpness, faces, speech to text) owns a `Job`:

  * `job.checkpoint()` is called between small pieces of work. It holds the thread while the job is paused
    (or while `busy()` says something more important is running), sleeps just long enough to keep the job
    under the processor limit, and returns False once the job should stop.
  * `job.progress(done, total)` feeds the time-left estimate, which only counts time the job was running,
    so a pause doesn't make the estimate jump.
  * Programs a job starts (whisper, ffmpeg) go through `run(cmd, job)`. On Windows they are put in a
    Windows job object with a hard CPU cap (the same thing Opera GX's limiter does), at below-normal
    priority, and are suspended in place on pause. Elsewhere a stop/continue duty cycle does the capping.

  * Work that reads files ahead of the slow step goes through `prefetch(fn, items, job)`, which keeps at most
    a few results waiting. (`ThreadPoolExecutor.map` starts every item at once, so a fast reader in front
    of a slow step piles up every decoded picture in memory.)
  * `checkpoint()` also watches this computer's memory. Above `MEM_HIGH` percent in use, the job frees
    what it can, reads nothing ahead and goes slower, and says so ("Memory is 93% full, going slower").

The limit is "at most N% of this computer's processor for background work", set in Manage › Activity.
It is a setting of this computer (settings.json), not of the drive, because it is about this computer's fans.
"""
from __future__ import annotations

import collections
import gc
import os
import subprocess
import sys
import threading
import time

from . import paths, platforms

DEFAULT_LIMIT = 100  # no limit unless the family picks one: half the processor made every import and scan wait
CPUS = max(1, os.cpu_count() or 1)

_lock = threading.RLock()
_jobs: dict[str, "Job"] = {}
_limit: int | None = None
_listeners: list = []  # called with the new limit (live programs re-cap themselves)
_speed_listeners: list = []  # called with (key, unit, how many more were done, running seconds): longtasks.py works out times with it


# ------------------------------------------------------------------ the limit
def cpu_limit() -> int:
    global _limit
    pct = _limit
    if pct is None:
        with _lock:  # read from the settings once, never over a limit that is being picked right now
            if _limit is None:
                try:
                    _limit = int(paths.settings().get("cpu_limit", DEFAULT_LIMIT))
                except (TypeError, ValueError):
                    _limit = DEFAULT_LIMIT
            pct = _limit
    return max(10, min(100, pct))


def set_cpu_limit(pct: int) -> int:
    global _limit
    pct = max(10, min(100, int(pct)))
    if careful:  # somebody chose how hard the app may work: that counts from now on
        from . import crashwatch

        crashwatch.at_ease()
    with _lock:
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


# ------------------------------------------------------------------ the family comes first
_user_actions = 0
_user_lock = threading.Lock()


class user_action:
    """Around a change the family asked for (delete, tag, rename): background jobs wait at their next
    checkpoint until it's saved, so it never queues behind them for the catalog."""

    def __enter__(self):
        global _user_actions
        with _user_lock:
            _user_actions += 1
        return self

    def __exit__(self, *exc):
        global _user_actions
        with _user_lock:
            _user_actions -= 1
        return False


def user_waiting() -> bool:
    return _user_actions > 0


# Opening a photo comes before all background work: while one is on its way to the screen, and for a moment after
# (the next one usually follows), jobs rest at their next checkpoint and long sums at their next `breathe`.
LOOK_QUIET = 0.3   # seconds after the last picture before background work goes on
LOOK_LONGEST = 2.0 # ...but it rests at most this long at a time, so it still gets there while somebody browses for hours
# what somebody started by hand and is waiting for doesn't stop for pictures (nobody waits for deleting, archiving or hiding)
HANDS_ON = {"phone_import", "phone_wifi", "reorganize", "clone"}
_looking = 0
_looked_at = -1e9


class viewing:
    """Around sending something the family is looking at (a photo, its preview or its details). `over()` ends it early,
    for a video that plays for an hour."""

    def __enter__(self):
        global _looking
        self.on = True
        with _user_lock:
            _looking += 1
        return self

    def over(self) -> None:
        global _looking, _looked_at
        with _user_lock:
            if self.on:
                self.on = False
                _looking -= 1
                _looked_at = time.monotonic()

    def __exit__(self, *exc):
        self.over()
        return False


def family_looking() -> bool:
    return _looking > 0 or time.monotonic() - _looked_at < LOOK_QUIET


# Python runs one thread at a time: a real nap now and then makes sure that a request that just came in gets its turn.
NAP_EVERY = 0.01
_napped = threading.local()


def _nap() -> None:
    if time.monotonic() - getattr(_napped, "at", 0.0) >= NAP_EVERY:
        time.sleep(0.001)
        _napped.at = time.monotonic()


def breathe() -> None:
    """Called often inside long sums that hold the processor (finding duplicates): lets a photo that is being opened by."""
    _nap()
    deadline = time.monotonic() + LOOK_LONGEST
    while family_looking() and time.monotonic() < deadline:
        time.sleep(0.02)


# ------------------------------------------------------------------ memory
MEM_HIGH = 88           # percent of this computer's memory in use: background work slows down above this
DEFAULT_MEM_LIMIT = 100 # the most the whole app (with whisper/ffmpeg) aims to use, in % of this computer's memory (100: no limit)
MEM_FULL = 95           # percent: above this the computer itself is in trouble, so background work rests until some is free...
MEM_FULL_WAIT = 20.0    # ...this long at a time
MEM_WAIT = 1.5          # seconds to wait for memory to free up when it is tight...
MEM_WAIT_EVERY = 10.0   # ...once in this many seconds, not between every two pieces of work (thousands of faces at 1.5 s each)
_mem_limit: int | None = None
_mem_cache: dict = {}
_mem_listeners: list = []  # called with no arguments when memory is tight (caches empty themselves)
_programs: set = set()     # programs started by run(), counted in the app's memory


def _win_memstatus():
    import ctypes

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

    st = MEMORYSTATUSEX()
    st.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)) or not st.ullTotalPhys:
        return None
    return st.ullTotalPhys, st.ullAvailPhys


def _read_system_memory() -> tuple[int, int] | None:
    """(total bytes, available bytes) of this computer's memory, or None if unknown."""
    if sys.platform == "win32":
        return _win_memstatus()
    if sys.platform == "darwin":
        try:
            return platforms.mac_memory()
        except Exception:  # noqa: BLE001 - then the app's own share is all that's known
            return None
    try:
        info = {}
        with open("/proc/meminfo") as f:
            for line in f:
                k, v = line.split(":", 1)
                info[k] = int(v.split()[0]) * 1024
        return info["MemTotal"], info.get("MemAvailable", info.get("MemFree", 0))
    except Exception:
        return None


def _rss(pid: int | None = None) -> int:
    """Memory in use (working set) by one process, in bytes; 0 if unknown."""
    try:
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes

            class PMC(ctypes.Structure):
                _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
                    (n, ctypes.c_size_t) for n in ("PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage",
                                                   "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage",
                                                   "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage")]

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            psapi = ctypes.WinDLL("psapi")
            k32.OpenProcess.restype = wintypes.HANDLE
            k32.GetCurrentProcess.restype = wintypes.HANDLE
            # Without these, the app's own handle (-1) doesn't fit ctypes' default 32-bit argument: the call failed, the
            # app counted as using 0 GB, and its memory limit never did anything on Windows.
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(PMC), wintypes.DWORD]
            h = k32.GetCurrentProcess() if pid is None else k32.OpenProcess(0x1000 | 0x0010, False, pid)
            if not h:
                return 0
            pmc = PMC()
            pmc.cb = ctypes.sizeof(PMC)
            ok = psapi.GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb)
            if pid is not None:
                k32.CloseHandle(h)
            return int(pmc.WorkingSetSize) if ok else 0
        if sys.platform == "darwin":
            return platforms.mac_memory_of(pid)
        with open(f"/proc/{pid or 'self'}/status") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) * 1024
    except Exception:
        pass
    return 0


def mem_limit() -> int:
    """The app's memory limit, as a percent of this computer's memory (100 = no limit)."""
    global _mem_limit
    if _mem_limit is None:
        try:
            _mem_limit = int(paths.settings().get("mem_limit", DEFAULT_MEM_LIMIT))
        except Exception:
            _mem_limit = DEFAULT_MEM_LIMIT
    return max(10, min(100, _mem_limit))


def set_mem_limit(pct: int) -> int:
    global _mem_limit
    pct = max(10, min(100, int(pct)))
    _mem_limit = pct
    _measure_again()
    try:
        s = paths.settings()
        s["mem_limit"] = pct
        paths.save_settings(s)
    except OSError:
        pass
    return pct


def memory_status() -> dict:
    """How full this computer's memory is and how much the app uses, checked at most once a second."""
    global _mem_cache
    t = time.monotonic()
    got = _mem_cache  # a reading that was handed out is never changed: another thread may be in the middle of it
    if got and t - got.get("_t", 0) < 1.0:
        return got
    out: dict = {"_t": t, "total": 0, "computer_pct": None, "app_bytes": 0, "app_pct": None,
                 "limit": mem_limit(), "tight": False, "note": ""}
    try:
        sysm = _read_system_memory()
        app = _rss() + sum(_rss(p.pid) for p in list(_programs) if p.poll() is None)
        out["app_bytes"] = app
        if sysm:
            total, avail = sysm
            out["total"] = total
            out["computer_pct"] = round(100.0 * (total - avail) / total, 1)
            out["app_pct"] = round(100.0 * app / total, 1)
            if out["limit"] < 100 and out["app_pct"] >= out["limit"]:
                out["tight"] = True
                out["note"] = (f"Hand-Down Drive is using {app / 1024**3:.1f} GB, its memory limit, "
                               "so tasks are going slower.")
            elif out["computer_pct"] >= MEM_HIGH:
                out["tight"] = True
                out["note"] = (f"This computer's memory is {round(out['computer_pct'])}% full, "
                               "so tasks are going slower.")
    except Exception:
        pass
    if _mem_cache is got:  # not when another limit was picked meanwhile: this reading went by the old one
        _mem_cache = out
    return out


def _measure_again() -> None:
    """The next look at the memory takes a new reading."""
    global _mem_cache
    _mem_cache = {}


def memory_percent() -> float | None:
    """How full this computer's memory is (0-100). None if unknown."""
    return memory_status()["computer_pct"]


def memory_tight() -> bool:
    return bool(memory_status()["tight"])


def on_memory_tight(fn) -> None:
    """Register something to call (for example, emptying a cache) when memory is tight."""
    _mem_listeners.append(fn)


def free_memory() -> None:
    for fn in list(_mem_listeners):
        try:
            fn()
        except Exception:
            pass
    gc.collect()


# ------------------------------------------------------------------ live processor use
_cpu_cache: dict = {}


def _proc_cpu_seconds(pid: int) -> float:
    """Processor time (user + kernel) used so far by another running process, in seconds; 0 if unknown."""
    try:
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.OpenProcess.restype = wintypes.HANDLE
            h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return 0.0
            t = [wintypes.FILETIME() for _ in range(4)]
            ok = k32.GetProcessTimes(h, *(ctypes.byref(x) for x in t))
            k32.CloseHandle(h)
            if not ok:
                return 0.0
            return sum((x.dwHighDateTime << 32 | x.dwLowDateTime) for x in t[2:]) / 1e7
        if sys.platform == "darwin":
            return platforms.mac_cpu_seconds(pid)
        with open(f"/proc/{pid}/stat") as f:
            fields = f.read().rsplit(")", 1)[1].split()
        return (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")
    except Exception:
        return 0.0


def app_cpu_seconds() -> float:
    """Processor time used so far by the app and the programs it is running (whisper, ffmpeg).

    Not the total of the whole-app job object: the browser that shows the pages is started from here, so it can be in
    that job, and then its work counts too. This is the number next to the app's name in Task Manager."""
    return time.process_time() + sum(_proc_cpu_seconds(p.pid) for p in list(_programs) if p.poll() is None)


def cpu_status() -> dict:
    """How much of this computer's processor the app used since the last look (0-100), at most once a second.

    The first look has nothing to compare with, so it gives None. A program that finished between two looks
    takes its time with it; that look counts as 0 rather than going below zero.
    """
    global _cpu_cache
    now, last = time.monotonic(), _cpu_cache
    if last and now - last["_t"] < 1.0:
        return last
    used = app_cpu_seconds()
    pct = None
    if last:
        pct = round(max(0.0, min(100.0, 100.0 * (used - last["_used"]) / (now - last["_t"]) / CPUS)), 1)
    _cpu_cache = {"_t": now, "_used": used, "app_pct": pct, "limit": cpu_limit()}  # a new one: a reading that was handed out never changes
    return _cpu_cache


USAGE_POINTS = 60     # readings kept for the Activity panel's little charts
USAGE_EVERY = 2.0     # seconds between readings
_usage: collections.deque = collections.deque(maxlen=USAGE_POINTS)
_usage_seen = [0.0]   # when the panel last asked; readings stop a minute after it closes
_usage_thread: list = []


def _sample_usage() -> None:
    try:
        while time.monotonic() - _usage_seen[0] < 60:
            c, m = cpu_status(), memory_status()
            _usage.append((time.monotonic(), c.get("app_pct"), m.get("app_pct")))
            time.sleep(USAGE_EVERY)
    finally:  # also after a reading that went wrong: the next look at the panel starts a new reader
        with _lock:
            _usage_thread.clear()


def usage_history() -> dict:
    """The last two minutes of the app's processor and memory use (percent of this computer), oldest first.

    Readings are taken every two seconds while someone looks at the Activity panel (and a minute after),
    so the charts are full when it opens again and nothing runs when nobody is looking. `ago` is how many seconds old
    each reading is: after such a stop the readings aren't evenly spaced, and the chart has a time axis.
    """
    _usage_seen[0] = time.monotonic()
    with _lock:
        if not _usage_thread:
            t = threading.Thread(target=_sample_usage, name="usage", daemon=True)
            _usage_thread.append(t)
            t.start()
    pts, now = list(_usage), time.monotonic()
    return {"every": USAGE_EVERY, "ago": [round(max(0.0, now - p[0]), 1) for p in pts],
            "cpu": [p[1] for p in pts], "memory": [p[2] for p in pts]}


def slowdown_reason(cpu: dict | None = None, mem: dict | None = None) -> str:
    """One plain sentence on why background work is going slower right now, or "" if it isn't."""
    mem = mem if mem is not None else memory_status()
    if mem.get("note"):
        return mem["note"]
    cpu = cpu if cpu is not None else cpu_status()
    if cpu.get("app_pct") is not None and cpu["limit"] < 100 and cpu["app_pct"] >= cpu["limit"] * 0.9 \
            and any(j.state == "working" for j in list(_jobs.values())):
        return f"Hand-Down Drive is at its processor limit ({cpu['limit']}%), so tasks are going slower."
    if careful and any(j.state == "working" for j in list(_jobs.values())):
        return ("This computer crashed while Hand-Down Drive was working, so the app does fewer things at once for a few days. "
                "To go at full speed again, choose Fast below.")
    return ""


MAX_WORKERS = 8


def workers() -> int:
    """How many pieces of one task may be worked on side by side: what the processor limit leaves room for, with at
    least one core kept free for the page. Follows the limit at once (Fast uses all cores but one)."""
    return max(1, min(MAX_WORKERS, CPUS - 1, int(CPUS * cpu_limit() / 100)))


def spread(fn, items, job: "Job | None" = None):
    """`fn` over `items`, in order, on as many cores as the limit allows right now (`workers`). `items` is read on the
    calling thread, one after the other: put the reading of files there (a hard disk is fastest that way) and only
    the sums in `fn`. Only a couple more items than `workers()` are in memory."""
    gate, running = threading.Condition(), [0]  # the limit can change while the work is going on

    def one(item):
        with gate:
            while running[0] >= workers():
                gate.wait(0.5)
            running[0] += 1
        try:
            _nap()
            return fn(item)
        finally:
            with gate:
                running[0] -= 1
                gate.notify()

    return prefetch(one, items, job, workers=max(1, min(MAX_WORKERS, CPUS - 1)), ahead=lambda: workers() + 2)


def prefetch(fn, items, job: "Job | None" = None, workers: int = 2, ahead=None):
    """Like ``pool.map(fn, items)`` (same order), but with at most ``ahead`` results waiting to be used
    (a number, or a function that is asked each time).

    While memory is tight, nothing is read ahead: each item is started only when the one before is used.
    """
    from concurrent.futures import ThreadPoolExecutor

    most = ahead if callable(ahead) else lambda n=max(1, ahead if ahead is not None else workers + 1): n
    it = iter(items)
    queue: collections.deque = collections.deque()
    with ThreadPoolExecutor(max_workers=max(1, workers), initializer=behind) as pool:
        def fill(limit: int) -> None:
            while len(queue) < limit:
                try:
                    item = next(it)
                except StopIteration:
                    return
                queue.append(pool.submit(fn, item))

        try:
            fill(1 if memory_tight() else most())
            while True:
                if not queue:
                    fill(1)
                if not queue:
                    return
                result = queue.popleft().result()
                if job is not None and job.stopping:
                    yield result
                    return
                # `most()` counts the result being used too; while memory is tight nothing is read ahead
                fill(0 if memory_tight() else most() - 1)
                yield result
                del result
        finally:
            for f in queue:
                f.cancel()


def behind() -> None:
    """This thread gives way to the ones that receive photos and answer the pages, and to the other programs on this computer."""
    if sys.platform == "win32":
        try:
            import ctypes

            k32 = ctypes.WinDLL("kernel32")
            k32.GetCurrentThread.restype = ctypes.c_void_p
            k32.SetThreadPriority.argtypes = [ctypes.c_void_p, ctypes.c_int]
            k32.SetThreadPriority(k32.GetCurrentThread(), -1)  # THREAD_PRIORITY_BELOW_NORMAL
        except Exception:  # noqa: BLE001 - then it takes its turn like the others
            pass


# ------------------------------------------------------------------ never more than this computer can take
PER_PHOTO = 400_000_000      # memory one big photo may need while it is opened (48 megapixels, copied once)
PER_VIDEO = 4_000_000_000    # one ffmpeg for so much of the computer's memory
CAREFUL_LANES = 2
careful = False              # this computer crashed while the app was at work (crashwatch.py): do less at once


def lanes(most: int) -> int:
    """How many photos may be opened side by side: `most`, unless that needs more than about half of this computer's memory."""
    if careful:
        most = min(most, CAREFUL_LANES)
    total = (_read_system_memory() or (0, 0))[0]
    return max(1, min(most, max(2, int(total * 0.45 / PER_PHOTO))) if total else most)


def _video_lanes() -> int:
    total = (_read_system_memory() or (0, 0))[0]
    return 1 if careful else max(1, min(4, CPUS // 4, round(total / PER_VIDEO) if total else 2))


_videos = threading.Condition()
_videos_now = [0]


def run_small(cmd: list[str], timeout: float) -> None:
    """A short run of ffmpeg for one picture. Each needs hundreds of MB for a 4K video, and more with every processor thread, so
    only a few run at once however many files are read side by side. Its memory counts as the app's. Raises when it takes too long."""
    with _videos:
        while _videos_now[0] >= _video_lanes():
            _videos.wait(1.0)
        _videos_now[0] += 1
    try:
        flags = 0x08000000 | 0x00004000 if sys.platform == "win32" else 0  # CREATE_NO_WINDOW | BELOW_NORMAL_PRIORITY_CLASS
        p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags)
        _programs.add(p)
        try:
            p.wait(timeout)
        finally:
            _programs.discard(p)
            if p.poll() is None:
                p.kill()
                p.wait(10)
    finally:
        with _videos:
            _videos_now[0] -= 1
            _videos.notify()


def threads_for_program() -> int:
    """How many threads to give a program like whisper: enough to use the allowed share, at least one."""
    return max(1, min(CPUS, round(CPUS * cpu_limit() / 100)))


class awake:
    """Around hours of copying: the computer doesn't go to sleep by itself (the screen may still turn off).
    Windows remembers it per thread, so it's used in the job's own thread. On a Mac and on Linux a small program of the system's own
    keeps it awake for as long as this app lives."""
    _keeper = None

    @staticmethod
    def _tell(flags: int) -> None:
        if sys.platform == "win32":
            try:
                import ctypes

                ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint(flags))
            except Exception:  # noqa: BLE001 - a copy without it is better than none
                pass

    def __enter__(self):
        self._tell(0x80000001)  # ES_CONTINUOUS | ES_SYSTEM_REQUIRED
        cmd = {"darwin": ["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())],
               "linux": ["systemd-inhibit", "--what=sleep:idle", "--who=Hand-Down Drive", "--why=Copying photos", "--mode=block",
                         "tail", "--pid", str(os.getpid()), "-f", "/dev/null"]}.get(sys.platform)
        if cmd and getattr(sys, "frozen", False):
            try:
                self._keeper = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError:  # not on this computer
                pass
        return self

    def __exit__(self, *exc):
        self._tell(0x80000000)
        if self._keeper:
            self._keeper.terminate()
            self._keeper.wait()
        return False


def on_speed(fn) -> None:
    _speed_listeners.append(fn)


def tell_speed(key: str, unit: str, done: float, seconds: float) -> None:
    for fn in list(_speed_listeners):
        try:
            fn(key, unit, done, seconds)
        except Exception:  # noqa: BLE001 - only the time shown for the next one rests on it
            pass


TELL_EVERY = 60.0  # running seconds: the app can be closed in the middle of a task that takes hours


# ------------------------------------------------------------------ one job
class Stopped(Exception):
    """Raised inside a job's work when the family pressed Stop."""


class Job:
    def __init__(self, key: str, label: str, stop: threading.Event | None = None, threads: int = 1,
                 unit: str = "items", busy=lambda: False, can_pause: bool = True, light: bool = False):
        self.light = light  # only moves bytes: hardly any processor or memory, so the limits on those don't slow it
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
        self.note = ""                 # where it is, in words, for the bottom bar (shown even without a total)
        self.state = "working"
        self.started = time.time()
        self.finished_at: float | None = None
        self._active = 0.0             # seconds spent running (not paused, not waiting on busy)
        self._mark = time.monotonic()  # start of the current running stretch
        self._held = False
        self._samples: collections.deque = collections.deque(maxlen=60)
        self._told: tuple | None = None  # (unit, running seconds, done) when its speed was last told
        self._eased = -1e9             # when it last waited for memory
        self._tl = threading.local()  # each worker thread paces itself
        self.waiting_for = ""          # the task this one waits for, by its label
        self.memory_note = ""          # shown while memory is tight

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
        while not self.stop.is_set():
            paused = not self._go.is_set()
            why = "" if paused else self.busy()  # a job's label, or only True
            if not paused and not why:
                break
            self._hold()
            self.waiting_for = "" if paused else why if isinstance(why, str) else "another task"
            self._go.wait(1.0) if paused else self.stop.wait(0.5)
        self.waiting_for = ""
        self._release()
        return not self.stop.is_set()

    def checkpoint(self) -> bool:
        """Between two pieces of work: honour pause, the processor limit and stop."""
        now = time.monotonic()
        worked = now - getattr(self._tl, "last", now)
        # where Windows holds the whole app to the limit already, resting on top of that kept it well under it
        share = 1.0 if self.light or whole_app_limited() else share_for(self.threads)
        if share < 1.0 and worked > 0:
            nap = min(2.0, worked * (1 / share - 1))
            if nap > 0.0005:
                self.stop.wait(nap)
        ok = self.wait_while_paused()
        if ok:
            _nap()
            if not self.light:
                self.ease_memory()
            deadline = time.monotonic() + 5  # never stall a job for long, even if a request hangs
            while user_waiting() and not self.stop.is_set() and time.monotonic() < deadline:
                self.stop.wait(0.05)
            deadline = time.monotonic() + LOOK_LONGEST
            while self.key not in HANDS_ON and family_looking() and not self.stop.is_set() and time.monotonic() < deadline:
                self.stop.wait(0.02)
        self._tl.last = time.monotonic()
        return ok

    def ease_memory(self) -> None:
        """When this computer's memory is nearly full: free caches and rest for a moment, now and then. Emptying the
        caches stops the whole app for as long as it takes, so doing it between every two pieces of work made photos hang."""
        st = memory_status()
        if not st["tight"]:
            self.memory_note = ""
            return
        self.memory_note = st["note"]
        if time.monotonic() - self._eased < MEM_WAIT_EVERY:
            return
        free_memory()
        _measure_again()  # after freeing
        # this wait is part of how long the work takes: it counts for the time left
        deadline = time.monotonic() + (MEM_FULL_WAIT if (memory_percent() or 0) >= MEM_FULL else MEM_WAIT)
        while time.monotonic() < deadline and not self.stop.is_set():
            self.stop.wait(0.25)
            if not memory_tight():
                break
        self._eased = time.monotonic()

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
        told = self._told
        if told is None or told[0] != self.unit or done < told[2]:
            self._told = (self.unit, t, done)
        elif t - told[1] >= TELL_EVERY:
            self._tell(t)

    def _tell(self, t: float) -> None:
        told, self._told = self._told, (self.unit, t, self.done)
        if told and told[0] == self.unit:
            tell_speed(self.key, self.unit, self.done - told[2], t - told[1])

    def rate(self) -> float | None:
        """Units per running second, over the last minute or so of samples."""
        s = list(self._samples)
        if len(s) < 2:
            return None
        t0, d0 = s[0]
        t1, d1 = s[-1]
        t1 = max(t1, self.active_seconds())  # nothing finished since: the time left goes up instead of standing still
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
        self._tell(self._active)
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
                "total": round(self.total, 1), "unit": self.unit, "detail": self.detail, "note": self.note,
                "memory_note": self.memory_note, "waiting_for": self.waiting_for if state == "waiting" else "",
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


def paused_count() -> int:
    with _lock:
        return sum(1 for j in _jobs.values() if j.state == "working" and j.paused and not j.stopping)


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

    def __init__(self, priority: bool = True):
        import ctypes
        from ctypes import wintypes

        self.k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.k32.CreateJobObjectW.restype = wintypes.HANDLE
        self.handle = self.k32.CreateJobObjectW(None, None)
        if not self.handle:
            raise OSError("CreateJobObject failed")
        self.ctypes = ctypes
        if priority:
            self._kill_on_close_and_priority()

    def _kill_on_close_and_priority(self) -> None:
        self._rules(0x2000 | 0x20)  # KILL_ON_JOB_CLOSE | PRIORITY_CLASS

    def most_memory(self, size: int) -> None:
        """No program in here gets more memory than this: past it the program itself runs into an error."""
        self._rules(0x100, size)  # PROCESS_MEMORY

    def _rules(self, flags: int, memory: int = 0) -> None:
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
        info.Basic.LimitFlags = flags
        info.ProcessMemoryLimit = memory
        if flags & 0x20:
            info.Basic.PriorityClass = 0x4000  # BELOW_NORMAL_PRIORITY_CLASS
        if not self.k32.SetInformationJobObject(self.handle, 9, ct.byref(info), ct.sizeof(info)):
            raise OSError("SetInformationJobObject failed")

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


_app_job: "_WinJob | None" = None
MOST_OF_MEMORY = 0.75  # of this computer's memory, for each program of the app


def limit_whole_app() -> bool:
    """Opera GX style: put the whole app (and every program it starts) under the processor limit.

    On Windows the app's own process joins a job object with a hard CPU cap, so even the parts of the app
    that don't pace themselves can't take more than the limit. The cap follows the slider at once. Elsewhere
    the background jobs pace themselves (checkpoint) and programs get a stop/continue duty cycle.
    """
    global _app_job
    if sys.platform != "win32" or _app_job is not None:
        return _app_job is not None
    try:
        from ctypes import wintypes

        j = _WinJob(priority=False)
        j.k32.GetCurrentProcess.restype = wintypes.HANDLE
        j.k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        if not j.k32.AssignProcessToJobObject(j.handle, j.k32.GetCurrentProcess()):
            j.close()
            return False
        j.cap(cpu_limit())
        _listeners.append(j.cap)
        _app_job = j
        total = (_read_system_memory() or (0, 0))[0]
        if total:  # not a limit to work with (that is `mem_limit`): should something go wrong, the app fails, not the computer
            j.most_memory(max(2 * 1024 ** 3, int(total * MOST_OF_MEMORY)))
        return True
    except Exception:
        return False


def whole_app_limited() -> bool:
    return _app_job is not None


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
    _programs.add(proc)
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
        _programs.discard(proc)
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
