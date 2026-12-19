"""Start Family Photos: run the local server and open it in the default browser."""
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
            try:
                s.bind(("127.0.0.1", preferred))
                return preferred
            except OSError:
                if time.time() >= deadline:
                    s.bind(("127.0.0.1", 0))
                    return s.getsockname()[1]
        time.sleep(0.5)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="Family Photos")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--restart", action="store_true", help="started by an update: reuse the port, no new tab")
    args = ap.parse_args(argv)

    from .claude_tags import refresh_all_connected

    # bring in Claude's overnight results and queue the next batch for every connected library
    threading.Thread(target=refresh_all_connected, daemon=True).start()

    from . import updater

    threading.Thread(target=updater.clean_old, daemon=True).start()
    if not os.environ.get("FAMILYPHOTOS_NO_UPDATE_CHECK"):
        threading.Thread(target=updater.UPDATER.check, daemon=True).start()

    # after an update the old copy needs a moment to let go of the port the open tab is using
    port = _free_port(args.port, wait=30 if args.restart else 0)
    srv = make_server(port)
    url = f"http://127.0.0.1:{port}/"
    print(f"Family Photos {__version__}")
    print(f"Open {url} in your browser if it didn't open by itself.")
    print("Keep this window open while you browse. Close it to quit.")
    if not args.no_browser and not args.restart and not os.environ.get("FAMILYPHOTOS_NO_BROWSER"):
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
