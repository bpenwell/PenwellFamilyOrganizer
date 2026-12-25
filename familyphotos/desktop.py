"""Show the app in its own desktop window (Edge WebView2 on Windows, the Mac's own WebKit) instead of a browser tab.

No console window and no browser tab: the exe is built windowed. Closing the window quits the app.
If WebView2 or pywebview isn't available, it falls back to the default browser.

On Linux there is no such part that every computer has and that plays home videos. There the app looks for a Chrome-like browser and opens
a window of its own in it (`app_window`), with nothing of the person's own browser in it. Without one it's a tab in the default browser; then
the page has a Close button (`IN_BROWSER`), because closing a tab doesn't end the app.
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import threading
import time
import webbrowser

from . import paths, platforms

log = logging.getLogger("familyphotos")
WINDOW = {"w": None}
IN_BROWSER = {"url": None}  # where the app is open, when it's in a browser and not in a window of its own
CHROMES = ("google-chrome", "google-chrome-stable", "microsoft-edge", "microsoft-edge-stable", "brave-browser", "chromium", "chromium-browser")


def _saved_geometry() -> dict:
    g = paths.settings().get("window") or {}
    out = {"width": int(g.get("width") or 1400), "height": int(g.get("height") or 900)}
    if g.get("x") is not None and g.get("y") is not None and g["x"] > -10000 and g["y"] > -10000:
        out["x"], out["y"] = int(g["x"]), int(g["y"])
    return out


def _save_geometry(win) -> None:
    try:
        s = paths.settings()
        s["window"] = {"width": win.width, "height": win.height, "x": win.x, "y": win.y}
        paths.save_settings(s)
    except Exception:
        pass


def bring_to_front() -> bool:
    """Called when someone opens the app again while it's running. Answers at once: these calls wait until the
    window is up, and the second copy must hear quickly that this one is running."""
    win = WINDOW["w"]
    if not win and IN_BROWSER["url"]:
        threading.Thread(target=webbrowser.open, args=(IN_BROWSER["url"],), daemon=True).start()
        return True
    if not win:
        return False
    if isinstance(win, _ChromeWindow):
        threading.Thread(target=win.again, daemon=True).start()
        return True

    def go():
        try:
            win.restore()
            win.show()
            win.on_top = True
            threading.Timer(0.5, lambda: setattr(win, "on_top", False)).start()
        except Exception as e:
            log.info("the window couldn't be brought forward: %s", e)

    threading.Thread(target=go, daemon=True).start()
    return True


def close_window() -> None:
    win = WINDOW["w"]
    if isinstance(win, _ChromeWindow):
        win.close()
    elif win:
        try:
            _save_geometry(win)
            win.destroy()
        except Exception:
            pass


def icon_path() -> str | None:
    """The Hand-Down Drive icon for the window and taskbar (bundled into the exe, or assets/ when run from source)."""
    here = os.path.dirname(os.path.abspath(__file__))
    for base in (getattr(sys, "_MEIPASS", None), os.path.dirname(here)):
        if base:
            p = os.path.join(base, "assets", "kinshelf.ico")
            if os.path.isfile(p):
                return p
    return None


def _chrome() -> str | None:
    """A Chrome-like browser that can show a page as a window. Not one from a Snap or Flatpak: those can't keep their things where the app says."""
    for name in CHROMES:
        p = shutil.which(name)
        if not p or "/snap" in os.path.realpath(p) or "flatpak" in os.path.realpath(p):
            continue
        try:
            with open(p, "rb") as f:
                if b"snap" in f.read(4096):  # Ubuntu's chromium-browser is a script that starts the Snap
                    continue
        except OSError:
            continue
        return p
    return None


class _ChromeWindow:
    """A window in a Chrome-like browser. Its own settings folder makes it a program of its own, which ends with its window."""

    def __init__(self, program: str, url: str):
        self.cmd = [program, f"--app={url}", f"--user-data-dir={os.path.join(paths.app_data_dir(), 'window')}", "--no-first-run",
                    "--no-default-browser-check", "--disable-sync", "--disable-background-mode", "--class=HandDownDrive", "--window-size=1400,900"]
        self.proc = subprocess.Popen(self.cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def again(self) -> None:
        subprocess.run(self.cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)

    def close(self) -> None:
        self.proc.terminate()


def _chrome_window(url: str) -> bool:
    program = _chrome()
    if not program:
        return False
    began = time.monotonic()
    try:
        win = WINDOW["w"] = _ChromeWindow(program, url)
        code = win.proc.wait()
    except OSError as e:
        log.warning("no window in %s: %s", program, e)
        return False
    finally:
        WINDOW["w"] = None
    if code and time.monotonic() - began < 5:  # it never showed one
        log.warning("%s ended with %s", program, code)
        return False
    return True


def run_window(url: str, on_closed) -> bool:
    """Open the window and block until it is closed. Returns False if no window could be shown."""
    if platforms.system() == platforms.LINUX:
        return _chrome_window(url)
    try:
        import webview
    except Exception as e:  # not bundled, or no GUI toolkit (Linux without GTK/Qt)
        log.warning("no desktop window (%s); using the browser", e)
        return False
    try:
        webview.settings["ALLOW_DOWNLOADS"] = True
        webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
    except Exception:
        pass
    from . import APP_NAME, __version__

    win = webview.create_window(f"{APP_NAME} {__version__}", url, min_size=(800, 560),
                                text_select=True, **_saved_geometry())
    WINDOW["w"] = win
    win.events.closing += lambda: _save_geometry(win)
    win.events.closed += on_closed
    storage = os.path.join(paths.app_data_dir(), "webview")
    try:
        kw = {"icon": icon_path()} if icon_path() else {}
        webview.start(gui="edgechromium" if os.name == "nt" else None, private_mode=False, storage_path=storage, **kw)
    except Exception as e:
        log.exception("desktop window failed: %s", e)
        WINDOW["w"] = None
        return False
    WINDOW["w"] = None
    return True


def open_browser(url: str) -> None:
    IN_BROWSER["url"] = url
    threading.Timer(0.6, lambda: webbrowser.open(url)).start()
