"""Start Hand-Down Drive: run the local server and open it in the default browser."""
from __future__ import annotations

import argparse
import os
import socket
import sys
import threading
import time
import webbrowser

from . import __version__
from .server import make_server


def _free_port(preferred: int, wait: float = 0) -> int:
    """The preferred port if it's free (waiting up to `wait` seconds for it), else any free port."""
    deadline = time.time() + wait
    while True:
        with socket.socket() as s:
            if os.name != "nt":  # there a port rests for a minute after it was used, unless asked like this. On Windows this would take one in use
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("127.0.0.1", preferred))
                return preferred
            except OSError:
                if time.time() >= deadline:
                    s.bind(("127.0.0.1", 0))
                    return s.getsockname()[1]
        time.sleep(0.5)


def _start_server(preferred: int, wait: float = 0):
    """The app's server and its port. Another program can take a port between looking and using it: then look again, instead of not opening."""
    for left in (4, 3, 2, 1, 0):
        port = _free_port(preferred, wait)
        try:
            return make_server(port), port
        except OSError:
            if not left:
                raise
            time.sleep(0.5)


def _setup_logging() -> None:
    """The exe has no console, so keep a small log file in the app's data folder."""
    import logging
    from logging.handlers import RotatingFileHandler

    from . import paths

    try:
        path = os.path.join(paths.app_data_dir(), "family-photos.log")
        handler = RotatingFileHandler(path, maxBytes=1_000_000, backupCount=2, encoding="utf-8")
        logging.basicConfig(level=logging.INFO, handlers=[handler],
                            format="%(asctime)s %(levelname)s %(message)s")
        if sys.stderr is None:  # windowed build: tracebacks go to the log instead of nowhere
            sys.stderr = handler.stream
        if sys.stdout is None:
            sys.stdout = handler.stream
    except Exception:
        pass


def _already_running(port: int) -> bool:
    """If Hand-Down Drive is already open, bring its window forward instead of starting a second copy.

    A free port refuses at once. A copy that is still starting, or a busy computer, can take seconds to answer:
    giving up on it early would open a second copy on the same library."""
    import urllib.request

    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/focus", data=b"{}",
                                     headers={"X-Family-Photos": "1", "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.headers.get("Server", "").startswith("FamilyPhotos")
    except Exception:
        return False


def _end_old_copy(wait: float = 20) -> None:
    """After an update the old copy should be gone. Copies before 2.0.4 could stay running in the background
    (with face finding still going), keeping the catalog busy for the new one: "database is locked"."""
    import logging

    from . import diag

    end = time.time() + wait
    while diag.other_copies() and time.time() < end:
        time.sleep(1)
    left = diag.other_copies()
    if left:
        n = diag.close_other_copies()
        logging.getLogger("familyphotos").warning("the copy from before the update was still running: ended %s "
                                                  "process(es) %s", n, left)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="Hand-Down Drive")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--no-window", action="store_true", help="no desktop window: serve only (tests) or use the browser")
    ap.add_argument("--restart", action="store_true", help="started by an update: reuse the port")
    args = ap.parse_args(argv)
    _setup_logging()
    import logging

    log = logging.getLogger("familyphotos")
    log.info("Hand-Down Drive %s starting%s", __version__, " after an update" if args.restart else "")

    if not args.restart and _already_running(args.port):
        log.info("already running: brought the open window forward")
        return 0

    from . import jobs, onecopy, platforms, portable

    platforms.tidy_environment()

    # the port alone doesn't tell: a copy that is still starting has none yet, and people double-click again meanwhile
    if not onecopy.claim(onecopy.app_name(), wait=30 if args.restart else 0):
        if not args.restart and onecopy.first_copy(_already_running):
            log.info("another copy was already starting: brought its window forward")
            return 0
        log.warning("another copy of the app has been running without answering")

    if portable.runs_from_removable():
        # the app's code is read from the exe; load it all while the drive the exe is on is still plugged in
        log.info("running from a drive other than the system drive: %s", portable.running_exe())
        threading.Thread(target=portable.preload, daemon=True).start()

    # Opera GX style: the whole app, and every program it starts, stays under the processor limit
    if jobs.limit_whole_app():
        log.info("whole app capped at %s%% of the processor", jobs.cpu_limit())

    from . import crashwatch

    crashwatch.start()

    from .claude_tags import refresh_all_connected

    # bring in Claude's overnight results and queue the next batch for every connected library
    threading.Thread(target=refresh_all_connected, daemon=True).start()

    from . import updater

    threading.Thread(target=updater.clean_old, daemon=True).start()
    from . import desktopicon

    threading.Thread(target=desktopicon.keep_up, daemon=True).start()
    if not os.environ.get("FAMILYPHOTOS_NO_UPDATE_CHECK"):
        threading.Thread(target=updater.UPDATER.check, daemon=True).start()

    # after an update the old copy needs a moment to let go of the port
    srv, port = _start_server(args.port, wait=30 if args.restart else 0)
    if args.restart:
        threading.Thread(target=_end_old_copy, daemon=True).start()
    onecopy.answers_at(port)
    from . import server as _server

    if _server.open_home_drive():  # started from a photo drive: open its library straight away
        log.info("opened the library on the drive the app runs from")
    url = f"http://127.0.0.1:{port}/"
    print(f"Hand-Down Drive {__version__} at {url}")
    no_window = args.no_window or os.environ.get("FAMILYPHOTOS_NO_WINDOW") or os.environ.get("FAMILYPHOTOS_NO_BROWSER")
    want_browser = not args.no_browser and not args.restart and not os.environ.get("FAMILYPHOTOS_NO_BROWSER")
    try:
        if no_window:
            if want_browser:
                threading.Timer(0.6, lambda: webbrowser.open(url)).start()
            srv.serve_forever()
            return 0
        from . import desktop, server

        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        desktop.CLOSING["stops"] = server.closing_stops
        server.ON_SHUTDOWN.append(desktop.close_window)  # an update closes this window, the new copy opens its own
        if not desktop.run_window(url, on_closed=lambda: None):
            if args.restart:
                desktop.IN_BROWSER["url"] = url  # the page that is open loads itself again
            else:
                desktop.open_browser(url)
            t.join()  # no window: run until the server is stopped (by an update)
    except KeyboardInterrupt:
        pass
    finally:
        if not no_window:
            srv.shutdown()  # the window was closed: stop serving (returns at once if already stopped)
        srv.server_close()
        onecopy.let_go(onecopy.app_name())  # opening the app again needn't wait for the last bits of work to end
        crashwatch.end()
        log.info("Hand-Down Drive stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
