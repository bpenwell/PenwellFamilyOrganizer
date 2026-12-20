"""In-app updates: check GitHub (a fake here), download, verify, swap the exe, roll back on failure."""
import hashlib
import http.server
import json
import os
import threading
import time

import pytest

from familyphotos import __version__, updater


def _serve(files: dict):
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = files.get(self.path)
            if body is None:
                self.send_response(404); self.end_headers(); return
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


@pytest.fixture
def fake(tmp_path, monkeypatch):
    new_exe = b"MZ" + b"new version " * 5000
    exe = tmp_path / "Family Photos.exe"
    exe.write_bytes(b"MZ old version")
    files = {}
    srv, base = _serve(files)

    def release(version="99.0.0", digest=None, body=new_exe):
        files["/dl/Family.Photos.exe"] = body
        files["/latest"] = json.dumps({
            "tag_name": "v" + version, "body": "Notes", "html_url": base + "/rel",
            "assets": [{"name": "Family.Photos.exe", "size": len(new_exe),
                        "browser_download_url": base + "/dl/Family.Photos.exe",
                        "digest": digest or "sha256:" + hashlib.sha256(new_exe).hexdigest()}],
        }).encode()

    monkeypatch.setenv("FAMILYPHOTOS_UPDATE_URL", base + "/latest")
    monkeypatch.setenv("FAMILYPHOTOS_EXE", str(exe))
    yield exe, new_exe, release
    srv.shutdown()


def _wait(u):
    for _ in range(200):
        if u.state in ("failed", "restarting"):
            return
        time.sleep(0.05)


def test_versions():
    assert updater.is_newer("0.10.0", "0.9.9")
    assert updater.is_newer("v1.0", "0.9.9")
    assert not updater.is_newer("0.5.0", "0.5.0")
    assert not updater.is_newer("", "0.5.0")


def test_no_update_when_same_version(fake):
    exe, new_exe, release = fake
    release(version=__version__)
    st = updater.Updater().check()
    assert st["latest"] == __version__ and not st["available"]


def test_update_swaps_exe_and_restarts(fake):
    exe, new_exe, release = fake
    release()
    u = updater.Updater()
    st = u.check()
    assert st["available"] and st["can_install"] and st["latest"] == "99.0.0"
    started = []
    u.start_install(lambda path: started.append(path))
    _wait(u)
    assert u.state == "restarting", u.error
    assert started == [os.path.abspath(str(exe))]
    assert exe.read_bytes() == new_exe
    old = str(exe) + ".old"
    assert open(old, "rb").read() == b"MZ old version"
    updater.clean_old()
    assert not os.path.exists(old)


def test_bad_checksum_keeps_old_exe(fake):
    exe, new_exe, release = fake
    release(digest="sha256:" + "0" * 64)
    u = updater.Updater()
    u.check()
    u.start_install(lambda path: None)
    _wait(u)
    assert u.state == "failed" and "checksum" in u.error
    assert exe.read_bytes() == b"MZ old version"
    assert not os.path.exists(str(exe) + ".download")


def test_failed_restart_rolls_back(fake):
    exe, new_exe, release = fake
    release()
    u = updater.Updater()
    u.check()

    def boom(path):
        raise OSError("could not start")

    u.start_install(boom)
    _wait(u)
    assert u.state == "failed"
    assert exe.read_bytes() == b"MZ old version"


def test_offline_check_says_so(monkeypatch):
    monkeypatch.setenv("FAMILYPHOTOS_UPDATE_URL", "http://127.0.0.1:9/nothing")
    st = updater.Updater().check()
    assert not st["available"] and st["check_error"]


def test_source_checkout_cannot_self_install(monkeypatch):
    monkeypatch.delenv("FAMILYPHOTOS_EXE", raising=False)
    assert updater.install_blocker()


def test_install_takes_the_newest_even_if_an_older_one_was_shown(fake):
    """The card said 99.0.0, but 100.0.0 came out since: install 100.0.0."""
    exe, new_exe, release = fake
    release(version="99.0.0")
    u = updater.Updater()
    assert u.check()["latest"] == "99.0.0"
    release(version="100.0.0")  # published while the card was on screen
    st = u.start_install(lambda path: None)
    assert st["latest"] == "100.0.0"
    _wait(u)
    assert u.state == "restarting", u.error


def test_new_version_found_while_the_app_is_open(fake):
    """The open app asks for the status regularly; that checks GitHub again once the last check is old."""
    exe, new_exe, release = fake
    u = updater.Updater()
    assert not u.check()["available"]  # nothing newer when the app started
    release("99.0.0")
    assert not u.refresh()["available"], "a recent check isn't repeated"
    u.checked_at -= updater.CHECK_EVERY + 1
    u.refresh()
    for _ in range(100):
        if u.status()["available"]:
            break
        time.sleep(0.05)
    st = u.status()
    assert st["available"] and st["latest"] == "99.0.0"
    assert u.state == "idle", "it never installs by itself"
    assert exe.read_bytes() == b"MZ old version"
