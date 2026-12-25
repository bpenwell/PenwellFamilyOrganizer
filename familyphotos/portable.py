"""Hand-Down Drive carried on the photo drive itself.

The family plugs the drive into any Windows computer and double-clicks 'HandDownDrive.exe' at the top of it.
What that needs from the app:

* `home_drive` / `home_volume_id`: the drive the running exe lives on. The start page opens that drive's library
  by itself (a new computer has no "opened last time"), and the drive picker lists it first.
* `copy_to_drive`: Manage › App on this drive puts a copy of the running exe at the top of the drive, so a drive
  set up on the family computer carries the app. It only adds (or replaces) that one file and
  `_PhotoLibrary/app.json` (which version is on the drive); family files are never touched.
* `preload`: the exe's Python code is read from the exe file itself. When the exe sits on a USB drive that is
  pulled out, or comes back under another letter, any module not imported yet can't be loaded any more. So a copy
  running from a drive other than the system drive imports everything it may need while the drive is there.

Settings, the log and the fast tile cache stay on each computer (`paths.app_data_dir`). The product key is kept on
the drive too (`licensing.DRIVE_FILE`), but never goes along on a copy handed to family.
"""
from __future__ import annotations

import importlib
import logging
import os
import pkgutil
import sys

from . import __version__, drives, paths, platforms

INFO = "app.json"  # in _PhotoLibrary: the version of the app at the top of the drive
OLD_NAMES = ("Kinshelf.exe", "Family Photos.exe")
APP_NAMES = (platforms.WINDOWS_FILE,) + OLD_NAMES + (platforms.LINUX_FILE,)  # what the app can be called at the top of a drive

log = logging.getLogger("familyphotos")


def running_exe() -> str | None:
    """The running exe (FAMILYPHOTOS_EXE in tests), or None when running from source."""
    from . import updater

    exe = updater.exe_path()
    return os.path.abspath(exe) if exe else None


def kind_of(name: str) -> str:
    """Which kind of computer an app file is for, from its ending."""
    return {".exe": platforms.WINDOWS, ".appimage": platforms.LINUX, ".app": platforms.MAC}.get(os.path.splitext(name)[1].lower(), platforms.system())


def exe_name() -> str:
    """What the running app is called when it's put on a drive or on this computer."""
    kind = kind_of(running_exe() or "")
    return {platforms.WINDOWS: platforms.WINDOWS_FILE, platforms.LINUX: platforms.LINUX_FILE}.get(kind, platforms.MAC_APP)


def _norm(p: str) -> str:
    return os.path.normcase(os.path.abspath(p)).rstrip("\\/")


def _inside(path: str, root: str) -> bool:
    p, r = _norm(path), _norm(root)
    if not r:  # "/" or "C:" after the strip
        r = os.path.normcase(os.path.abspath(root))
        return p.startswith(r)
    return p == r or p.startswith(r + os.sep) or p.startswith(r + "/")


def system_drive_root() -> str:
    if sys.platform == "win32":
        return (os.environ.get("SystemDrive") or "C:") + "\\"
    return os.path.expanduser("~")


def is_system_drive(root: str) -> bool:
    return _norm(root) == _norm(system_drive_root())


def home_drive(drive_list: list[dict] | None = None) -> dict | None:
    """The connected drive the running exe lives on (the one with the longest matching root)."""
    exe = running_exe()
    if not exe:
        return None
    best = None
    for d in drive_list if drive_list is not None else drives.list_drives():
        if _inside(exe, d["root"]) and (best is None or len(_norm(d["root"])) > len(_norm(best["root"]))):
            best = d
    return best


def home_volume_id(drive_list: list[dict] | None = None) -> str | None:
    """The drive to open by itself: the exe's own drive, when it isn't the system drive and holds a library."""
    d = home_drive(drive_list)
    if not d or is_system_drive(d["root"]) or not d.get("library"):
        return None
    return d["volume_id"]


def runs_from_removable() -> bool:
    """True when the running exe is on a drive other than the system drive (a USB drive, most likely)."""
    exe = running_exe()
    if not exe:
        return False
    if sys.platform == "win32":
        return os.path.splitdrive(exe)[0].upper() != (os.environ.get("SystemDrive") or "C:").upper()
    if os.environ.get("FAMILYPHOTOS_ROOTS"):
        return not _inside(exe, system_drive_root())
    return any(_inside(exe, root) for root in drives._plugged_in())  # not /Applications, /opt or /usr


def preload() -> int:
    """Import every module the app may need later, while the drive the exe is on is still there."""
    import familyphotos

    n = 0
    for m in pkgutil.iter_modules(familyphotos.__path__):
        if m.name in ("__main__", "desktop") or m.name.startswith("_"):
            continue
        try:
            importlib.import_module(f"familyphotos.{m.name}")
            n += 1
        except Exception as e:  # a missing optional part must not stop the app
            log.info("preload: %s not loaded (%s)", m.name, e)
    for name in ("numpy", "cv2", "piexif", "pi_heif", "imageio_ffmpeg", "sqlite3", "json", "email",
                 "http.client", "urllib.request", "concurrent.futures", "logging.handlers", "zipfile", "uuid"):
        try:
            importlib.import_module(name)
        except Exception:
            pass
    try:
        from PIL import Image

        Image.init()  # every picture format's reader, which Pillow otherwise loads on the first odd file
    except Exception:
        pass
    return n


def apps_on(root: str) -> list[str]:
    """The app files at the top of a drive, one for each kind of computer."""
    found = {}
    for name in APP_NAMES:
        p = os.path.join(root, name)
        if kind_of(name) not in found and os.path.isfile(p):
            found[kind_of(name)] = p
    return list(found.values())


def _exe_on(drive: dict) -> str | None:
    """The one for the kind of computer this is."""
    return next((p for p in apps_on(drive["root"]) if kind_of(p) == kind_of(exe_name())), None)


def status(lib, drive: dict | None) -> dict:
    """What Manage › App on this drive shows."""
    exe = running_exe()
    out = {"current": __version__, "can_copy": False, "here": False, "on_drive": False,
           "drive_version": None, "up_to_date": False, "blocker": None, "size": None, "file": exe_name(), "for": platforms.NAMES[kind_of(exe_name())]}
    if not drive:
        out["blocker"] = "No drive is open."
        return out
    on = _exe_on(drive)
    out["here"] = bool(exe and _inside(exe, drive["root"]))  # this copy runs from the drive (top or any folder)
    out["on_drive"] = bool(on) or out["here"]
    info = paths.read_json(os.path.join(lib.lib_dir, INFO), {}) if lib else {}
    if out["here"]:
        out["drive_version"] = __version__
    elif on:
        said = info or {}
        out["drive_version"] = said.get("version") if kind_of(str(said.get("file") or on)) == kind_of(on) else None
    out["up_to_date"] = bool(out["drive_version"]) and out["drive_version"] == __version__
    if not exe:
        out["blocker"] = "This is a developer copy of the app, so there is no app file to put on the drive."
    elif drive.get("read_only"):
        out["blocker"] = "This drive is locked against changes."
    elif out["file"] == platforms.MAC_APP:
        out["blocker"] = "A Mac app can't be carried on a photo drive. On another Mac, get the app at handdowndrive.com, plug in the drive and press Open."
    elif out["here"]:
        out["blocker"] = None  # already running from the drive: it updates itself there
    else:
        try:
            out["size"] = os.path.getsize(exe)
            out["can_copy"] = True
        except OSError:
            out["blocker"] = "Can't read this copy of the app."
    return out


def note_running(lib, drive: dict | None) -> None:
    """A copy running from the drive notes its version on the drive (after it updated itself, too)."""
    exe = running_exe()
    if not (lib and drive and exe) or not _inside(exe, drive["root"]):
        return
    if lib.info.get("stored_on") == "computer":
        return
    try:
        path = os.path.join(lib.lib_dir, INFO)
        if (paths.read_json(path, {}) or {}).get("version") != __version__:
            paths.write_json(path, {"version": __version__, "file": os.path.basename(exe)})
    except OSError:
        pass


class CantCopy(Exception):
    pass


def copy_mode(src: str, dest: str) -> None:
    """Linux only starts a file that is marked as a program. A drive that can't remember that has every file marked."""
    if sys.platform != "win32":
        try:
            os.chmod(dest, (os.stat(src).st_mode | 0o100) & 0o777)
        except OSError:
            pass


def copy_exe(src: str, dest: str, where: str = "on the drive", chunk: int = 4 << 20) -> None:
    """One app file copied to `dest`, whole or not at all. PermissionError: the app there is open."""
    size = os.path.getsize(src)
    try:
        import shutil

        have = os.path.getsize(dest) if os.path.exists(dest) else 0
        if shutil.disk_usage(os.path.dirname(dest)).free + have < size + (64 << 20):
            raise CantCopy(f"There isn't enough free space {where} for the app.")
    except OSError:
        pass
    tmp = dest + ".download"
    try:
        # a plain byte copy: only the program itself is copied
        with open(src, "rb") as fi, open(tmp, "wb") as fo:
            while True:
                b = fi.read(chunk)
                if not b:
                    break
                fo.write(b)
            fo.flush()
            platforms.to_drive(fo.fileno())
        if os.path.getsize(tmp) != size:
            raise CantCopy("The app didn't copy completely. Try again.")
        copy_mode(src, tmp)
        os.replace(tmp, dest)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def copy_to_drive(lib, drive: dict) -> dict:
    """Put a copy of the running app at the top of the drive (replacing an older copy)."""
    st = status(lib, drive)
    if st["here"]:
        return {"copied": False, "path": running_exe(), "status": st}
    if not st["can_copy"]:
        raise CantCopy(st["blocker"] or "The app can't be copied to this drive.")
    dest = os.path.join(drive["root"], exe_name())
    try:
        copy_exe(running_exe(), dest)
    except PermissionError:
        raise CantCopy("The app on the drive is open on this computer. Close it, then try again.")
    if lib and lib.info.get("stored_on") != "computer":
        try:
            paths.write_json(os.path.join(lib.lib_dir, INFO), {"version": __version__, "file": exe_name()})
        except OSError:
            pass
    log.info("put Hand-Down Drive %s on the drive at %s", __version__, dest)
    return {"copied": True, "path": dest, "status": status(lib, drive)}
