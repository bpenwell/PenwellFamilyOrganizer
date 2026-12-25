"""Hand-Down Drive on the desktop of this computer.

There is no setup program: the app is one file that runs from anywhere, updates itself and is carried on the photo drive.
What people miss from a setup program is the icon on the desktop, so the app offers it on its first page (the list of
drives) and in Manage › App on your desktop. Nothing happens until somebody presses the button.

An icon that points at a USB drive stops working when the drive gets another letter, and one that points into Downloads when
that folder is tidied. So the app first saves a copy of itself in this person's own programs folder (`installed_exe`; no
administrator needed) and the icon opens that one. An app that already sits in a lasting place on this computer gets only the icon.

`keep_up`: starting a newer app from the drive renews the copy on this computer, if its icon is still there. The copy updates
itself like any other, and `note_running` writes down which version it is, so an older one never replaces it.
Only the app's own copy and its own icon are ever removed. Photos, names and settings aren't touched.

On Linux the icon goes into the list of apps (`~/.local/share/applications`), which every desktop has, and the copy into `~/Applications`.
On a Mac nothing is needed: people drag the app to Applications, and it's in the Dock and Launchpad from there.
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import tempfile

from . import APP_NAME, __version__, paths, platforms, portable, updater

LINK_NAME = APP_NAME + ".lnk"
MENU_NAME = "handdowndrive.desktop"
KEY = "desktop_icon"  # settings.json: {link, target, version}
NO_THANKS = "desktop_icon_no"  # settings.json: don't offer it on the first page again
DESKTOP = "{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}"
DOWNLOADS = "{374DE290-123F-4565-9164-39C4925E467B}"

log = logging.getLogger("familyphotos")


class CantAdd(Exception):
    pass


def supported() -> bool:
    return platforms.system() in (platforms.WINDOWS, platforms.LINUX)


def _in_menu() -> bool:
    """Linux: a place in the list of apps, not an icon on the desktop."""
    return platforms.system() == platforms.LINUX and not (portable.running_exe() or "").lower().endswith(".exe")


def _share() -> str:
    return os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")


def known_folder(guid: str) -> str | None:
    """Where Windows keeps this person's Desktop or Downloads now (OneDrive and people move them)."""
    if sys.platform != "win32":
        return None
    import ctypes

    out = ctypes.c_wchar_p()
    get = ctypes.WinDLL("shell32").SHGetKnownFolderPath
    get.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_wchar_p)]
    free = ctypes.WinDLL("ole32").CoTaskMemFree
    free.argtypes, free.restype = [ctypes.c_void_p], None
    hr = get(_guid(guid), 0, None, ctypes.byref(out))
    try:
        return out.value if hr == 0 else None
    finally:
        free(out)


def _guid(text: str):
    import ctypes
    import uuid

    return ctypes.create_string_buffer(uuid.UUID(text).bytes_le, 16)


def _icon_file() -> str:
    return os.path.join(_share(), "icons", "hicolor", "scalable", "apps", "handdowndrive.svg")


def write_menu_entry(link: str, target: str) -> None:
    """Linux: the app in this person's list of apps, with its picture."""
    icon = _icon_file()
    os.makedirs(os.path.dirname(icon), exist_ok=True)
    os.makedirs(os.path.dirname(link), exist_ok=True)
    shutil.copyfile(os.path.join(paths.web_dir(), "logo.svg"), icon)
    # inside quotes these mean something to the desktop, and a % does everywhere
    run = "".join("\\" + ch if ch in '"`$\\' else ch for ch in target).replace("\\", "\\\\").replace("%", "%%")
    with open(link, "w", encoding="utf-8") as f:
        f.write(f"[Desktop Entry]\nType=Application\nName={APP_NAME}\nComment=Your family's photos\nExec=\"{run}\"\nIcon={icon}\n"
                "Terminal=false\nCategories=Graphics;Photography;\nStartupWMClass=HandDownDrive\n")
    try:  # some desktops only look again when told to
        subprocess.run(["update-desktop-database", os.path.dirname(link)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
    except (OSError, subprocess.SubprocessError):
        pass


def write_link(link: str, target: str) -> None:
    """Make (or replace) a Windows shortcut, through the same part of Windows that Explorer uses."""
    import ctypes

    ole = ctypes.OleDLL("ole32")  # raises OSError when a call fails
    ole.CoCreateInstance.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p]

    def call(obj, slot, *args, types=()):
        table = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        return ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, *types)(table[slot])(obj, *args)

    def release(obj):
        table = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(table[2])(obj)

    text = (ctypes.c_wchar_p,)
    try:
        ole.CoInitializeEx(None, 2)
        ours = True
    except OSError:  # this thread was set up another way already, which works too
        ours = False
    try:
        shell, file = ctypes.c_void_p(), ctypes.c_void_p()
        ole.CoCreateInstance(_guid("{00021401-0000-0000-C000-000000000046}"), None, 1,
                             _guid("{000214F9-0000-0000-C000-000000000046}"), ctypes.byref(shell))  # IShellLinkW
        try:
            call(shell, 20, target, types=text)  # SetPath
            call(shell, 9, os.path.dirname(target), types=text)  # SetWorkingDirectory
            call(shell, 7, "Your family's photos", types=text)  # SetDescription
            call(shell, 17, target, 0, types=(ctypes.c_wchar_p, ctypes.c_int))  # SetIconLocation
            call(shell, 0, _guid("{0000010B-0000-0000-C000-000000000046}"), ctypes.byref(file),
                 types=(ctypes.c_void_p, ctypes.c_void_p))  # QueryInterface: IPersistFile
            try:
                call(file, 6, link, True, types=(ctypes.c_wchar_p, ctypes.c_int))  # Save
            finally:
                release(file)
        finally:
            release(shell)
    finally:
        if ours:
            ole.CoUninitialize()


def installed_exe() -> str:
    """The app's own copy on this computer. Outside the app data folder, which people are told holds only settings."""
    if _in_menu():
        return os.path.join(os.path.expanduser("~"), "Applications", platforms.LINUX_FILE)
    base = os.environ.get("LOCALAPPDATA") or paths.app_data_dir()
    return os.path.join(base, "Programs", APP_NAME, portable.exe_name())


def _same(a: str, b: str) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _on_the_desktop_itself(exe: str) -> bool:
    if _in_menu():
        return False
    desk = known_folder(DESKTOP)
    return bool(desk) and _same(os.path.dirname(exe), desk)


def _stays_put(exe: str) -> bool:
    """Is the running app in a place on this computer where it can be expected to stay?"""
    if portable.runs_from_removable():
        return False
    passing = [os.path.expanduser("~/Downloads") if _in_menu() else known_folder(DOWNLOADS), tempfile.gettempdir()]
    return not any(p and portable._inside(exe, p) for p in passing)


def _icon() -> dict | None:
    """What was put on the desktop, if the icon and the app it opens are both still there."""
    got = paths.settings().get(KEY)
    if not isinstance(got, dict) or not got.get("link") or not got.get("target"):
        return None
    return got if os.path.isfile(got["link"]) and os.path.isfile(got["target"]) else None


def _remember(value: dict | None) -> None:
    s = paths.settings()
    s.pop(KEY, None)
    if value:
        s[KEY] = value
    paths.save_settings(s)


def status() -> dict:
    exe = portable.running_exe()
    out = {"can": False, "on_desktop": False, "offer": False, "itself": False, "copies": False, "size": None, "blocker": None, "menu": False}
    if not supported():
        out["blocker"] = "On a Mac, drag Hand-Down Drive to your Applications folder. To keep it in the Dock, right-click its icon there and pick Options, then Keep in Dock."
        return out
    out["menu"] = _in_menu()
    if not exe:
        out["blocker"] = "This is a developer copy of the app, so there is no app file to put on the desktop."
        return out
    out["itself"] = _on_the_desktop_itself(exe)
    out["on_desktop"] = out["itself"] or _icon() is not None
    if not out["menu"] and not known_folder(DESKTOP):
        out["blocker"] = "The app can't find the desktop on this computer."
        return out
    out["can"] = True
    out["copies"] = not _stays_put(exe)
    try:
        out["size"] = os.path.getsize(exe)
    except OSError:
        pass
    out["offer"] = not out["on_desktop"] and not paths.settings().get(NO_THANKS)
    return out


def add() -> dict:
    """The app saved on this computer (when it runs from a place that may go away) and its icon on the desktop."""
    st = status()
    if not st["can"]:
        raise CantAdd(st["blocker"])
    if st["itself"]:
        return st
    exe = portable.running_exe()
    target = exe if _stays_put(exe) else installed_exe()
    if not _same(exe, target):
        os.makedirs(os.path.dirname(target), exist_ok=True)
        try:
            portable.copy_exe(exe, target, "on this computer")
        except PermissionError as e:
            raise CantAdd("This computer didn't let the app save a copy of itself on this computer. "
                          "Restart the computer, then try again.") from e
    link = os.path.join(_share(), "applications", MENU_NAME) if st["menu"] else os.path.join(known_folder(DESKTOP), LINK_NAME)
    try:
        (write_menu_entry if st["menu"] else write_link)(link, target)
    except OSError as e:
        raise CantAdd("This computer didn't let the app add its icon. Security software can block that.") from e
    _remember({"link": link, "target": target, "version": __version__})
    log.info("put an icon on the desktop for %s", target)
    return status()


def remove() -> dict:
    """The icon goes, and the app's own copy on this computer with it. Any other copy of the app stays."""
    got = _icon()
    if got:
        os.remove(got["link"])
        if _in_menu() and os.path.isfile(_icon_file()):
            os.remove(_icon_file())
        own, exe = installed_exe(), portable.running_exe()
        if _same(got["target"], own) and not (exe and _same(exe, own)):  # Windows can't remove an app that is open
            try:
                os.remove(own)
            except OSError as e:
                log.info("the copy on this computer stays: %s", e)
        _remember(None)
    no_thanks()
    return status()


def no_thanks() -> dict:
    s = paths.settings()
    s[NO_THANKS] = True
    paths.save_settings(s)
    return status()


def keep_up() -> bool:
    """At start: the copy on this computer writes down its version, and a newer app started from elsewhere renews it."""
    try:
        exe, got = portable.running_exe(), _icon()
        if not (supported() and exe and got) or not _same(got["target"], installed_exe()):
            return False
        if not _same(exe, got["target"]):
            if not updater.is_newer(__version__, got.get("version") or "0"):
                return False
            portable.copy_exe(exe, got["target"], "on this computer")
        elif got.get("version") == __version__:
            return False
        _remember({**got, "version": __version__})
        return True
    except (OSError, portable.CantCopy) as e:  # open just now, or a full disk: the next start tries again
        log.info("the copy on this computer wasn't renewed: %s", e)
        return False
