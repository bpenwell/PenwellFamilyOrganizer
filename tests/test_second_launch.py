"""Opening the app while it is already open brings its window forward and never starts a second copy."""
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

from familyphotos import desktop
from familyphotos.__main__ import _already_running


def _serve(server_header, wait=0.0):
    class H(BaseHTTPRequestHandler):
        def version_string(self):
            return server_header

        def do_POST(self):
            time.sleep(wait)
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *a):
            pass

    s = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s


def test_a_slow_copy_still_counts_as_running():
    s = _serve("FamilyPhotos/1", wait=3)  # a busy computer: it used to be given up on after 2 seconds
    try:
        assert _already_running(s.server_port)
    finally:
        s.shutdown()
        s.server_close()


def test_a_free_port_or_another_program_is_not_the_app():
    with socket.socket() as k:
        k.bind(("127.0.0.1", 0))
        port = k.getsockname()[1]
    t = time.time()
    assert not _already_running(port)
    assert time.time() - t < 5
    s = _serve("Other/1")
    try:
        assert not _already_running(s.server_port)
    finally:
        s.shutdown()
        s.server_close()


def test_bringing_a_slow_window_forward_answers_at_once(monkeypatch):
    up, shown = threading.Event(), threading.Event()

    class Slow:
        on_top = False

        def restore(self):
            up.wait(10)  # the window isn't up yet

        def show(self):
            shown.set()

    monkeypatch.setitem(desktop.WINDOW, "w", Slow())
    t = time.time()
    assert desktop.bring_to_front()
    assert time.time() - t < 1
    up.set()
    assert shown.wait(5)
    monkeypatch.setitem(desktop.WINDOW, "w", None)
    assert not desktop.bring_to_front()
