"""Update Hand-Down Drive from its GitHub releases, from inside the app.

How an update works on Windows and Linux (the exe is 'HandDownDrive.exe', or the '.AppImage' on Linux; copies from before the renames
are 'Kinshelf.exe' or 'Family Photos.exe'):
  1. download the new exe next to the running one as '<name>.exe.download'
  2. check it: size matches, SHA-256 matches GitHub's digest when GitHub gives one, starts like a program
  3. wait for a task that wouldn't go on by itself in the new version (`server.must_finish`), such as a delete or a copy.
     Everything else is stopped and carries on after the restart, so it is never mentioned
  4. rename the running exe to '<name>.exe.old' (Windows allows renaming a running program)
     and the download to '<name>.exe'
  5. start the new exe with --restart (it waits for this one to free the port and opens no new tab)
  6. this one shuts down; the browser page reloads itself when the new version answers.
If anything fails before step 5 finishes, the old exe is put back.
The '.old' file is deleted the next time the app starts.
On a Mac the same steps are taken with 'Hand-Down Drive.app', a folder: `unpack_mac` takes the new one out of the downloaded .dmg and
checks its signature first. When the running app is signed by a known maker, the new one must be signed by the same.

The new exe always takes the running file's name, so a copy installed as 'Kinshelf.exe' or 'Family Photos.exe' keeps
that name (and any shortcut to it) after updating to Hand-Down Drive. Releases carry exactly one .exe: copies
from before a rename look for 'Kinshelf' or 'Family Photos' in the asset name and otherwise take the first .exe.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

from . import __version__, diag, platforms
from .changelog import without_footer

log = logging.getLogger("familyphotos")

REPO = "bpenwell/PenwellFamilyOrganizer"
RELEASES_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
CHECK_EVERY = 300  # seconds between automatic checks (every 5 minutes)
BUSY = ("downloading", "waiting", "installing", "restarting")


def releases_url() -> str:
    return os.environ.get("FAMILYPHOTOS_UPDATE_URL") or RELEASES_URL


def releases_list_url(many: int = 30) -> str | None:
    if os.environ.get("FAMILYPHOTOS_UPDATE_URL"):
        return os.environ.get("FAMILYPHOTOS_UPDATE_LIST_URL")
    return f"https://api.github.com/repos/{REPO}/releases?per_page={many}"


def parse_version(v: str) -> tuple:
    v = (v or "").strip().lstrip("vV")
    parts = []
    for p in v.split("."):
        digits = "".join(ch for ch in p if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


def _version(release: dict) -> str:
    return str(release.get("tag_name") or "").lstrip("vV")


def is_newer(latest: str, current: str = __version__) -> bool:
    return parse_version(latest) > parse_version(current)


def exe_path() -> str | None:
    """The running 'HandDownDrive.exe' (or 'Kinshelf.exe' / 'Family Photos.exe'), or None when running from source.
    FAMILYPHOTOS_EXE lets tests point at a stand-in file."""
    if os.environ.get("FAMILYPHOTOS_EXE"):
        return os.environ["FAMILYPHOTOS_EXE"]
    return platforms.running_app()


def _for_mac(exe: str) -> bool:
    return exe.endswith(".app")


def install_blocker() -> str | None:
    """Why this copy can't update itself, or None if it can."""
    exe = exe_path()
    if not exe:
        return "This is a developer copy of the app, so it doesn't update itself."
    if _for_mac(exe) and ("/AppTranslocation/" in exe or exe.startswith("/Volumes/")):
        return "Move Hand-Down Drive to your Applications folder first, then open it from there. After that it can update itself."
    folder = os.path.dirname(os.path.abspath(exe))
    if not os.access(folder, os.W_OK):
        return "This computer doesn't let the app update itself here. Download the new version and open that instead."
    return None


def _http_json(url: str, timeout: int = 15) -> dict:
    req = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": "FamilyPhotos-updater",
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def pick_asset(release: dict) -> dict | None:
    """The download for this computer in a release."""
    ending = platforms.asset_ending()
    exe = exe_path() or ""
    if ending != ".exe" and not exe.lower().endswith(".exe"):
        return next((a for a in release.get("assets") or [] if str(a.get("name", "")).lower().endswith(ending)), None)
    exes = [a for a in release.get("assets") or [] if str(a.get("name", "")).lower().endswith(".exe")]
    if not exes:
        return None
    # GitHub turns the space in 'Family Photos.exe' into a dot
    for want in ("handdowndrive", "hand-down drive", "kinshelf", "family photos"):
        for a in exes:
            if a["name"].lower().replace(".", " ").startswith(want):
                return a
    return exes[0]


class DownloadProblem(Exception):
    """str() is what the family reads; the technical reason goes to the error details."""

    def __init__(self, message: str, reason: str = ""):
        super().__init__(message)
        if reason:
            self.add_note(reason)


def check_problem(e: Exception) -> str:
    """Why looking for a new version didn't work, in plain words."""
    if isinstance(e, OSError) and not isinstance(e, urllib.error.HTTPError):  # URLError, timeouts, dropped connections
        return "Couldn't look for a new version. Is this computer online? The app tries again by itself."
    return "Couldn't look for a new version just now. The app tries again by itself in a few minutes."


class Updater:
    def __init__(self):
        self.lock = threading.Lock()
        self.info: dict | None = None
        self.checked_at = 0.0
        self.state = "idle"  # idle | downloading | waiting | installing | restarting | failed
        self.progress = 0.0
        self.error: str | None = None
        self._asset: dict | None = None
        self._checking = False
        self.waiting: dict | None = None  # the task that is finished first: label, eta_seconds, paused
        self._wake = threading.Event()    # somebody answered while it waits
        self._answer = ""                 # "now" (don't wait) or "later" (no update after all)

    # -- checking
    def check(self, force: bool = False) -> dict:
        with self.lock:
            fresh = self.info is not None and time.time() - self.checked_at < CHECK_EVERY
            if fresh and not force:
                return self.status()
        try:
            rel = _http_json(releases_url())
            latest = _version(rel)
            asset, not_yet, rels = pick_asset(rel), None, []
            if latest and is_newer(latest):
                # Mac files come later than the others, and some releases never get them: look further back then
                list_url = releases_list_url(30 if asset else 100)
                try:  # every version between this one and the newest, newest first. Never above "latest": a bad release is taken back that way
                    rels = [r for r in (_http_json(list_url) if list_url else []) if not r.get("draft") and not r.get("prerelease")
                            and is_newer(_version(r)) and not is_newer(_version(r), latest)]
                    rels.sort(key=lambda r: parse_version(_version(r)), reverse=True)
                except Exception:
                    pass
                if not asset:
                    ours = next((r for r in rels if pick_asset(r)), None)
                    if ours:
                        rel, latest, asset = ours, _version(ours), pick_asset(ours)
                        rels = [r for r in rels if not is_newer(_version(r), latest)]
                    else:
                        not_yet = latest
            info = {
                "changes": [{"version": _version(r), "notes": without_footer(r.get("body") or ""), "url": r.get("html_url")} for r in rels or [rel]],
                "latest": latest,
                "available": bool(latest and asset and is_newer(latest)),
                "not_yet": not_yet,
                "notes": without_footer(rel.get("body") or "")[:4000],
                "url": rel.get("html_url"),
                "size": asset and asset.get("size"),
                "error": None,
            }
            with self.lock:
                self._asset = asset
        except Exception as e:  # offline, rate-limited, GitHub down: say so, keep what we knew
            prev = self.info if self.info and self.info.get("latest") else None
            info = dict(prev) if prev else {"changes": [], "latest": None, "available": False, "notes": "",
                                            "url": None, "size": None}
            log.info("update check failed: %s: %s", type(e).__name__, e)
            info["error"] = check_problem(e)
        with self.lock:
            self.info = info
            self.checked_at = time.time()
            return self.status()

    def refresh(self) -> dict:
        """The status now, and a check with GitHub in the background if the last one is older than
        CHECK_EVERY. The open app asks for this regularly, so a new version shows up while it's in use,
        not only when the app starts. It never installs anything by itself."""
        with self.lock:
            stale = time.time() - self.checked_at >= CHECK_EVERY and not self._checking and self.state == "idle"
            if stale:
                self._checking = True
        if stale:
            def run():
                try:
                    self.check(force=True)
                finally:
                    self._checking = False

            threading.Thread(target=run, daemon=True).start()
        return self.status()

    def status(self) -> dict:
        info = self.info or {}
        return {
            "current": __version__,
            "latest": info.get("latest"),
            "available": bool(info.get("available")),
            "not_yet": info.get("not_yet"),  # a newer version is out, but none for this kind of computer
            "notes": info.get("notes", ""),
            "changes": info.get("changes", []),
            "url": info.get("url"),
            "size": info.get("size"),
            "check_error": info.get("error"),
            "checked_at": self.checked_at or None,
            "can_install": install_blocker() is None,
            "blocker": install_blocker(),
            "state": self.state,
            "waiting": self.waiting if self.state == "waiting" else None,
            "progress": round(self.progress, 3),
            "error": self.error,
        }

    # -- installing
    def start_install(self, on_ready, must_finish=lambda: None) -> dict:
        """on_ready(new_exe) is called after the swap; it must start the new copy and stop this one.
        must_finish() names the task that has to end before that ({"label", ...}), or None.

        Always asks GitHub again first, so the newest release is installed even if the card was
        showing an older one (it may have been on screen for hours)."""
        if self.state not in BUSY:
            self.check(force=True)
        with self.lock:
            if self.state in BUSY:
                return self.status()
            blocker = install_blocker()
            if blocker:
                raise RuntimeError(blocker)
            if not (self.info and self.info.get("available") and self._asset):
                raise RuntimeError("You already have the newest version.")
            self.state, self.progress, self.error = "downloading", 0.0, None
            self.waiting, self._answer = None, ""
            self._wake.clear()
            asset = dict(self._asset)
        threading.Thread(target=self._install, args=(asset, on_ready, must_finish), daemon=True).start()
        return self.status()

    def answer(self, what: str) -> dict:
        """While it waits for a task: "now" restarts without waiting, "later" leaves this version as it is."""
        with self.lock:
            if self.state == "waiting" and what in ("now", "later"):
                self._answer = what
                self._wake.set()
        return self.status()

    def _wait_for(self, must_finish) -> bool:
        """Wait until nothing is at work that a restart would cut off for good. False: somebody chose to update later."""
        while not self._answer:
            try:
                task = must_finish()
            except Exception as e:  # noqa: BLE001 - better to ask again than to cut something off
                diag.record("Looking for tasks before an update", e)
                task = self.waiting or {"label": "Finishing up"}
            with self.lock:
                if self._answer:
                    break
                if task is None:
                    self.waiting, self.state = None, "installing"
                    return True
                self.waiting, self.state = task, "waiting"
            self._wake.wait(0.5)
        return self._answer == "now"

    def _install(self, asset: dict, on_ready, must_finish=lambda: None) -> None:
        exe = os.path.abspath(exe_path())
        dl, old = exe + ".download", exe + ".old"
        try:
            download(asset, dl, self._set_progress)
            if not self._wait_for(must_finish):
                _clear(dl)
                self.state = "idle"  # last: another update may begin now
                return
            self.state = "installing"
            if _for_mac(exe):
                unpack_mac(dl, exe)
                from . import portable

                portable.preload()  # the rest of this version's code, while it's still where it was
            else:
                from . import portable

                portable.copy_mode(exe, dl)
            swap_in(exe, dl, old)
            try:
                on_ready(exe)
            except Exception:
                roll_back(exe, old)
                raise
            self.state = "restarting"
        except Exception as e:
            diag.record("Updating the app", e)
            self.error = diag.plain(e, "Something went wrong while updating. Try again in a moment.")
            try:
                _clear(dl)
            except OSError:
                pass
            self.state = "failed"  # last: whoever sees it can read the error too

    def _set_progress(self, p: float) -> None:
        self.progress = p


def download(asset: dict, dest: str, progress=lambda p: None) -> None:
    url = asset["browser_download_url"]
    size = int(asset.get("size") or 0)
    want = str(asset.get("digest") or "")
    want_sha = want.split(":", 1)[1].lower() if want.lower().startswith("sha256:") else None
    req = urllib.request.Request(url, headers={"User-Agent": "FamilyPhotos-updater", "Accept": "application/octet-stream"})
    sha = hashlib.sha256()
    got = 0
    with urllib.request.urlopen(req, timeout=60) as r, open(dest, "wb") as f:
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
            sha.update(chunk)
            got += len(chunk)
            if size:
                progress(min(got / size, 1.0))
    head = _starts_like(dest)
    if size and got != size:
        raise DownloadProblem("The download stopped partway. Check the internet connection and try again.",
                              f"{got} of {size} bytes")
    if want_sha and sha.hexdigest() != want_sha:
        raise DownloadProblem("The download got damaged on the way, so it wasn't used. Try again.", "SHA-256 mismatch")
    if head != kind_of_file(str(asset.get("name") or "")):
        raise DownloadProblem("The download didn't come through right, so it wasn't used. Try again.", f"starts like {head or 'nothing known'}")
    progress(1.0)


def kind_of_file(name: str) -> str:
    low = name.lower()
    return "dmg" if low.endswith(".dmg") else "linux" if low.endswith(".appimage") else "windows"


def _starts_like(path: str) -> str:
    with open(path, "rb") as f:
        head = f.read(4)
        if head[:2] == b"MZ":
            return "windows"
        if head == b"\x7fELF":
            return "linux"
        f.seek(0, os.SEEK_END)
        if f.tell() < 512:
            return ""
        f.seek(-512, os.SEEK_END)  # a .dmg says what it is at its end
        return "dmg" if f.read(4) == b"koly" else ""


def _clear(path: str) -> None:
    """An app file of ours that is done with (on a Mac it's a folder)."""
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    elif os.path.lexists(path):
        os.remove(path)


def _signed_by(app: str) -> str | None:
    """The maker's number in a Mac app's signature; None when it was signed without one."""
    out = subprocess.run(["/usr/bin/codesign", "-dv", app], capture_output=True, text=True, timeout=60).stderr
    m = re.search(r"^TeamIdentifier=(\w+)$", out, re.M)
    return m.group(1) if m else None


def unpack_mac(dl: str, exe: str) -> None:
    """Take the app out of the downloaded .dmg and put it in the download's place, once its signature is right."""
    at = tempfile.mkdtemp(prefix="handdowndrive-")
    fresh = dl + ".app"
    try:
        subprocess.run(["/usr/bin/hdiutil", "attach", dl, "-nobrowse", "-readonly", "-noautoopen", "-mountpoint", at],
                       capture_output=True, check=True, timeout=300, stdin=subprocess.DEVNULL)
        try:
            _clear(fresh)
            subprocess.run(["/usr/bin/ditto", os.path.join(at, platforms.MAC_APP), fresh], capture_output=True, check=True, timeout=600)
        finally:
            subprocess.run(["/usr/bin/hdiutil", "detach", at, "-force"], capture_output=True, timeout=120)
        subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", fresh], capture_output=True, check=True, timeout=300)
        maker = _signed_by(exe)
        if maker and _signed_by(fresh) != maker:
            raise DownloadProblem("The download didn't come through right, so it wasn't used. Try again.", "signed by somebody else")
        os.remove(dl)
        os.rename(fresh, dl)
    except subprocess.SubprocessError as e:
        said = getattr(e, "stderr", b"") or b""
        raise DownloadProblem("The download didn't come through right, so it wasn't used. Try again.", f"{e} {said.decode('utf-8', 'replace')}") from e
    finally:
        try:
            _clear(fresh)
            os.rmdir(at)
        except OSError:
            pass


def swap_in(exe: str, new: str, old: str) -> None:
    _clear(old)
    os.replace(exe, old)
    try:
        os.replace(new, exe)
    except Exception:
        os.replace(old, exe)
        raise


def roll_back(exe: str, old: str) -> None:
    try:
        if os.path.exists(old):
            if os.path.isdir(exe):  # a folder can't be replaced in one step
                _clear(exe)
            os.replace(old, exe)
    except OSError:
        pass


def clean_old() -> None:
    """Delete the previous version left behind by an update (it may still be closing, so retry)."""
    exe = exe_path()
    if not exe:
        return
    old = os.path.abspath(exe) + ".old"
    for _ in range(30):
        if not os.path.exists(old):
            return
        try:
            _clear(old)
            return
        except OSError:
            time.sleep(2)


def launch(exe: str, port: int) -> None:
    """Start the new copy. It waits for this one to let go of the port, then opens its window."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("_PYI", "_MEIPASS")) and k not in ("APPIMAGE", "APPDIR", "ARGV0", "OWD")}
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"  # a fresh copy, not a child of this one
    args = [exe, "--restart", "--port", str(port)]
    if _for_mac(exe):  # opened the way Finder does it, so the new version is its own app to the Mac
        ours = [x for k, v in env.items() if k.startswith("FAMILYPHOTOS_") for x in ("--env", f"{k}={v}")]
        subprocess.run(["/usr/bin/open", "-n", *ours, exe, "--args", *args[1:]], check=True, timeout=60, env=env)
        return
    flags = 0
    if sys.platform == "win32":
        # the exe is windowed (no console); DETACHED keeps it from inheriting anything of ours
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
    subprocess.Popen(args, env=env, creationflags=flags, close_fds=True,
                     cwd=os.path.dirname(exe) or None)


UPDATER = Updater()
