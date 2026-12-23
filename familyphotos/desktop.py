"""Show the app in its own desktop window (Edge WebView2 on Windows) instead of a browser tab.

No console window and no browser tab: the exe is built windowed. Closing the window quits the app.
If WebView2 or pywebview isn't available, it falls back to the default browser.
"""
from __future__ import annotations

import logging
import os
import threading
import webbrowser

from . import paths

log = logging.getLogger("familyphotos")
WINDOW = {"w": None}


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
    if not win:
        return False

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
    if win:
        try:
            _save_geometry(win)
            win.destroy()
        except Exception:
            pass


def icon_path() -> str | None:
    """The Hand-Down Drive icon for the window and taskbar (bundled into the exe, or assets/ when run from source)."""
    import sys

    here = os.path.dirname(os.path.abspath(__file__))
    for base in (getattr(sys, "_MEIPASS", None), os.path.dirname(here)):
        if base:
            p = os.path.join(base, "assets", "kinshelf.ico")
            if os.path.isfile(p):
                return p
    return None


def run_window(url: str, on_closed) -> bool:
    """Open the window and block until it is closed. Returns False if no window could be shown."""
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
    threading.Timer(0.6, lambda: webbrowser.open(url)).start()
