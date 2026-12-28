"""What differs between Windows, Mac and Linux, in one place: the name of this system, the app's own file, the disk behind a folder.

The app itself is the same everywhere. A release carries one file for each system (`ASSETS`):
  * Windows: `HandDownDrive.exe`, one file that runs from anywhere
  * Mac: `HandDownDrive-mac-apple.dmg` and `HandDownDrive-mac-intel.dmg`, each holding `Hand-Down Drive.app`
  * Linux: `HandDownDrive-linux.AppImage`, one file that runs from anywhere (64-bit Intel and AMD)
"""
from __future__ import annotations

import ctypes
import functools
import http.server
import os
import platform
import plistlib
import subprocess
import socketserver
import sys

MAC, LINUX, WINDOWS = "mac", "linux", "windows"
NAMES = {WINDOWS: "Windows", MAC: "Mac", LINUX: "Linux"}


def system() -> str:
    return WINDOWS if sys.platform == "win32" else MAC if sys.platform == "darwin" else LINUX


def name() -> str:
    return NAMES[system()]


# ------------------------------------------------------------------ the app's own file
WINDOWS_FILE, LINUX_FILE = "HandDownDrive.exe", "HandDownDrive.AppImage"
MAC_APP = "Hand-Down Drive.app"


def app_file() -> str:
    """What the app is called on a drive or on this computer."""
    return {WINDOWS: WINDOWS_FILE, LINUX: LINUX_FILE, MAC: MAC_APP}[system()]


def asset_ending() -> str:
    """How the name of this computer's download in a release ends (lower case)."""
    if system() == MAC:
        return "-mac-apple.dmg" if platform.machine() == "arm64" else "-mac-intel.dmg"
    return ".appimage" if system() == LINUX else ".exe"


def running_app() -> str | None:
    """The app that is running, as people see it: the .exe, the .AppImage or the .app. None when run from source."""
    if not getattr(sys, "frozen", False):
        return None
    if system() == LINUX:
        return os.environ.get("APPIMAGE") or sys.executable
    if system() == MAC:
        at = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(sys.executable))))
        return at if at.endswith(".app") else sys.executable
    return sys.executable


def tidy_environment() -> None:
    """Programs the app starts (the browser, the file window) must not get the libraries that are inside the app: on Linux they
    then don't start. The app itself has read this already."""
    if system() != LINUX or not getattr(sys, "frozen", False):
        return
    for key in ("LD_LIBRARY_PATH", "LD_PRELOAD"):
        was = os.environ.pop(key + "_ORIG", None)
        if was:
            os.environ[key] = was
        else:
            os.environ.pop(key, None)


# ------------------------------------------------------------------ the disk behind a folder
def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except OSError:
        return ""


def _unescape(s: str) -> str:
    for code, ch in (("\\040", " "), ("\\011", "\t"), ("\\012", "\n"), ("\\134", "\\")):
        s = s.replace(code, ch)
    return s


def mounts(text: str | None = None) -> dict[str, tuple[str, str]]:
    """Linux: {folder a disk is at: (its device, its file system)}."""
    out = {}
    for line in (text if text is not None else _read("/proc/self/mountinfo")).splitlines():
        left, _, right = line.partition(" - ")
        a, b = left.split(), right.split()
        if len(a) >= 5 and len(b) >= 2:
            out[_unescape(a[4])] = (_unescape(b[1]), b[0])
    return out


def windows_id(uuid: str, fs: str) -> str:
    """The number Windows shows for the same drive, so a drive is known again whichever computer it was in before."""
    plain = uuid.replace("-", "").upper()
    if "fat" in fs and len(plain) == 8:
        return plain
    if "ntfs" in fs and len(plain) == 16:
        return plain[-8:]
    return ""


def not_for_a_mac(fs: str | None) -> bool:
    """A drive in Windows' own format: a Mac shows its files and can't change them, so a library on it doesn't open there."""
    return "ntfs" in (fs or "").lower() or (fs or "").lower() == "fuseblk"


def only_on(fs: str | None) -> str:
    """Which computers can open a library on a drive in this format: "" for all of them, "not-mac", "mac" or "linux"."""
    fs = (fs or "").lower()
    if not_for_a_mac(fs):
        return "not-mac"
    return "mac" if fs in ("apfs", "hfs") else "linux" if fs.startswith(("ext", "btrfs", "xfs", "f2fs")) else ""


def _linux_disk(root: str) -> dict:
    dev, fs = mounts().get(os.path.abspath(root), ("", ""))
    out = {"fs": fs}
    if not dev.startswith("/dev/"):
        return out
    real = os.path.realpath(dev)
    try:
        for uid in os.listdir("/dev/disk/by-uuid"):
            if os.path.realpath(os.path.join("/dev/disk/by-uuid", uid)) == real:
                out["id"] = windows_id(uid, "ntfs" if fs == "fuseblk" else fs) or uid.upper()
                break
        rdev = os.stat(real).st_rdev
    except OSError:
        return out
    at = os.path.realpath(f"/sys/dev/block/{os.major(rdev)}:{os.minor(rdev)}")
    if os.path.exists(os.path.join(at, "partition")):
        at = os.path.dirname(at)  # the disk the partition is on
    out["disk"] = os.path.basename(at)
    out["removable"] = "/usb" in at or _read(os.path.join(at, "removable")) == "1"
    # many USB sticks and cases say "it spins" when nobody knows
    out["spins"] = {"0": False, "1": None if out["removable"] else True}.get(_read(os.path.join(at, "queue", "rotational")))
    return out


def _mac_disk(root: str) -> dict:
    try:
        got = plistlib.loads(subprocess.run(["/usr/sbin/diskutil", "info", "-plist", root], capture_output=True, timeout=20, check=True).stdout)
    except (OSError, subprocess.SubprocessError, plistlib.InvalidFileException, ValueError):
        return {}
    stores = got.get("APFSPhysicalStores") or []
    part = str((stores[0] or {}).get("APFSPhysicalStore") or "") if stores else ""  # an APFS "disk" is a part of a real one
    whole = part.rpartition("s")[0] if part.count("s") > 1 else str(got.get("ParentWholeDisk") or "")
    return {"id": str(got.get("VolumeUUID") or got.get("DiskUUID") or "").upper(), "fs": str(got.get("FilesystemType") or ""),
            "disk": whole, "removable": not got.get("Internal", True), "spins": False if got.get("SolidState") else None,
            "image": got.get("BusProtocol") == "Disk Image", "writable": got.get("WritableVolume", True)}


@functools.lru_cache(maxsize=64)
def _disk(root: str, dev: int, _inode: int) -> tuple:
    return tuple((_mac_disk if system() == MAC else _linux_disk)(root).items())


def disk(root: str) -> dict:
    """What this Mac or Linux computer says about the disk at `root` (a folder where one is mounted): `id`, `fs`, `disk` (which disk
    it is a part of), `removable`, `spins` (None: it doesn't say). Asked once for as long as it stays plugged in."""
    if system() == WINDOWS:
        return {}
    try:
        st = os.stat(root)
        return dict(_disk(os.path.abspath(root), st.st_dev, st.st_ino))
    except OSError:
        return {}


# ------------------------------------------------------------------ files, all the way to the drive and back
def to_drive(fd: int) -> None:
    """Have what was written on the drive itself. A Mac's own `fsync` stops at the drive's memory, which a pulled plug empties."""
    if system() == MAC:
        import fcntl

        try:
            fcntl.fcntl(fd, fcntl.F_FULLFSYNC)
            return
        except OSError:  # a drive that doesn't know it
            pass
    os.fsync(fd)


def forget_cached(path: str) -> None:
    """Mac: let go of what is in memory of a file, so that reading it back reads the drive. Best effort."""
    libc = ctypes.CDLL(None, use_errno=True)
    libc.mmap.restype = ctypes.c_void_p
    libc.mmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int64]
    libc.msync.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int]
    libc.munmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
    with open(path, "rb") as f:
        size = os.fstat(f.fileno()).st_size
        if not size:
            return
        at = libc.mmap(None, size, 1, 1, f.fileno(), 0)  # PROT_READ, MAP_SHARED
        if at in (None, ctypes.c_void_p(-1).value):
            return
        libc.msync(at, size, 2)  # MS_INVALIDATE
        libc.munmap(at, size)


# ------------------------------------------------------------------ memory and processor on a Mac
class _Usage(ctypes.Structure):  # rusage_info_v0
    _fields_ = [("uuid", ctypes.c_uint8 * 16)] + [(n, ctypes.c_uint64) for n in (
        "user_time", "system_time", "pkg_idle_wkups", "interrupt_wkups", "pageins", "wired_size", "resident_size", "phys_footprint",
        "proc_start", "proc_exit")]


def _mac_usage(pid: int) -> _Usage | None:
    out = _Usage()
    ok = ctypes.CDLL("/usr/lib/libproc.dylib").proc_pid_rusage(ctypes.c_int(pid), 0, ctypes.byref(out)) == 0
    return out if ok else None


def mac_memory_of(pid: int | None = None) -> int:
    u = _mac_usage(pid or os.getpid())
    return int(u.resident_size) if u else 0


@functools.lru_cache(maxsize=1)
def _tick() -> float:
    class Base(ctypes.Structure):
        _fields_ = [("numer", ctypes.c_uint32), ("denom", ctypes.c_uint32)]

    b = Base()
    ctypes.CDLL(None).mach_timebase_info(ctypes.byref(b))
    return b.numer / b.denom / 1e9


def mac_cpu_seconds(pid: int) -> float:
    u = _mac_usage(pid)
    return (u.user_time + u.system_time) * _tick() if u else 0.0


def parse_vm_stat(text: str) -> int:
    """Bytes a Mac can hand out without squeezing anything, from `vm_stat`."""
    lines = text.splitlines()
    page = int("".join(ch for ch in lines[0].partition("page size of")[2] if ch.isdigit()) or 4096)
    n = {k.strip(): int(v.strip().rstrip(".") or 0) for k, _, v in (x.partition(":") for x in lines[1:]) if v.strip().rstrip(".").isdigit()}
    return page * sum(n.get(k, 0) for k in ("Pages free", "Pages inactive", "Pages speculative", "Pages purgeable"))


def mac_memory() -> tuple[int, int] | None:
    """(total, available) bytes of a Mac's memory."""
    total = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    out = subprocess.run(["/usr/bin/vm_stat"], capture_output=True, text=True, timeout=10, check=True).stdout
    return total, min(total, parse_vm_stat(out))


def file_mark(path: str, name: str) -> str:
    """A note macOS keeps with a file (an extended attribute), as text. "" without one, and on other systems."""
    if system() != MAC:
        return ""
    get = ctypes.CDLL(None).getxattr
    get.restype = ctypes.c_ssize_t
    get.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_int]
    buf = ctypes.create_string_buffer(1024)
    n = get(os.fsencode(path), name.encode(), buf, len(buf), 0, 0)
    return buf.raw[:n].decode("utf-8", "replace") if n > 0 else ""


@functools.lru_cache(maxsize=1)
def mac_name() -> str:
    """What this Mac is called in an iPhone's AirDrop list."""
    if system() != MAC:
        return ""
    try:
        return subprocess.run(["/usr/sbin/scutil", "--get", "ComputerName"], capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


class WebServer(http.server.ThreadingHTTPServer):
    """Python's own asks the network for this computer's name before it starts, which nothing here uses. On a Mac that took up to 40
    seconds, and made the Mac ask whether the app may look for devices on the network the moment it was opened."""

    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def handle_error(self, request, client_address) -> None:
        """A phone or a page that hung up isn't worth a page of the log, which hid what was."""
        if not isinstance(sys.exc_info()[1], OSError):
            super().handle_error(request, client_address)
