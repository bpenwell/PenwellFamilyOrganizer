"""Start Family Photos: run the local server and open it in the default browser."""
from __future__ import annotations

import argparse
import os
import socket
import sys
import threading
import webbrowser

from . import __version__
from .server import make_server


def _free_port(preferred: int) -> int:
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", preferred))
            return preferred
        except OSError:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="Family Photos")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args(argv)

    from .claude_tags import refresh_all_connected

    # bring in Claude's overnight results and queue the next batch for every connected library
    threading.Thread(target=refresh_all_connected, daemon=True).start()

    port = _free_port(args.port)
    srv = make_server(port)
    url = f"http://127.0.0.1:{port}/"
    print(f"Family Photos {__version__}")
    print(f"Open {url} in your browser if it didn't open by itself.")
    print("Keep this window open while you browse. Close it to quit.")
    if not args.no_browser and not os.environ.get("FAMILYPHOTOS_NO_BROWSER"):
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
