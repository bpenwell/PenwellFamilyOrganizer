"""Import with the LocalSend app (localsend.py). `App` sends the way LocalSend 1.19's code does: register, prepare-upload
(waits for the answer), then every accepted file as a chunked body on a connection that is kept open."""
import http.client
import json
import os
import socket
import threading
import time

import pytest

from familyphotos import localsend, phones

from .sample_drive import _img
from .test_app import env  # noqa: F401
from .test_phones import setup, wifi  # noqa: F401

API = "/api/localsend/v2/"
INFO = {"alias": "Nice Orange", "version": "2.2", "deviceModel": "iPhone", "deviceType": "mobile", "fingerprint": "ab" * 32,
        "port": 53317, "protocol": "https", "download": False}


class App:
    def __init__(self, rx, **info):
        self.rx, self.info = rx, {**INFO, **info}
        self.conn = http.client.HTTPConnection(rx.ip, rx.localsend.port, timeout=20)

    def post(self, path, body=b"", chunked=False):
        if isinstance(body, dict):
            body = json.dumps(body).encode()
        if chunked:
            self.conn.request("POST", API + path, body=iter([body[i:i + 50_000] for i in range(0, len(body), 50_000)]), encode_chunked=True,
                              headers={"Transfer-Encoding": "chunked"})
        else:
            self.conn.request("POST", API + path, body=body, headers={"Content-Type": "application/json"})
        r = self.conn.getresponse()
        raw = r.read()
        return r.status, json.loads(raw) if raw else None

    def prepare(self, files):
        self.files = {f"id{i}": f for i, f in enumerate(files)}
        return self.post("prepare-upload", {"info": self.info, "files": {
            k: {"id": k, "fileName": os.path.basename(p), "size": os.path.getsize(p), "fileType": "image/jpeg",
                "metadata": {"modified": "2025-03-04T05:06:07.123Z"}} for k, p in self.files.items()}})

    def upload(self, got, fid, chunked=True):
        with open(self.files[fid], "rb") as f:
            return self.post(f"upload?sessionId={got['sessionId']}&fileId={fid}&token={got['files'][fid]}", f.read(), chunked)


def _photos(tmp_path, n, first=8100):
    out = []
    for i in range(n):
        out.append(str(tmp_path / f"IMG_{first + i}.JPG"))
        _img(out[-1], ((first + i * 37) % 255, (i * 53) % 255, 90), exif_date="2025:03:04 05:06:07")
    return out


def _until(what, secs=10):
    end = time.time() + secs
    while time.time() < end:
        got = what()
        if got:
            return got
        time.sleep(0.05)
    raise AssertionError("waited too long")


def _say(rx, yes=True):
    """Someone at the computer answers as soon as the question is there."""
    def go():
        rx.localsend.answer(_until(lambda: rx.localsend.status()["ask"] and rx.localsend.status()["ask"]["new"] is not None and rx.localsend.status()["ask"])["id"], yes)

    threading.Thread(target=go, daemon=True).start()


def test_photos_come_in_and_the_progress_card_follows(wifi, tmp_path):  # noqa: F811
    _, rx = wifi
    app = App(rx)
    st, me = app.post("register", app.info)
    assert st == 200 and me["alias"] == "Hand-Down Drive - Test" and rx.status()["localsend"]["nearby"]
    files = _photos(tmp_path, 4)
    _say(rx)
    st, got = app.prepare(files)
    assert st == 200 and len(got["files"]) == 4
    p = rx.status()["phones"][0]
    assert (p["device"], p["phase"], p["batch_total"]) == ("iPhone", "sending", 4)
    for i, fid in enumerate(got["files"]):
        assert app.upload(got, fid, chunked=i != 1) == (200, None)  # one connection, with and without chunks
    p = rx.status()["phones"][0]
    assert (p["phase"], p["sent"]) == ("finished", 4) and rx.added == 4
    assert rx.folders() == ["From phones/iPhone/2025-03"]
    got_ = os.path.join(rx.lib.abs_path("From phones/iPhone/2025-03"), "IMG_8100.JPG")
    assert open(got_, "rb").read() == open(files[0], "rb").read()

    # the same photos and one more: only the new one is asked for, and nobody has to answer again
    st, got = app.prepare(files + _photos(tmp_path, 1, 8200))
    assert st == 200 and list(got["files"]) == ["id4"]
    assert app.upload(got, "id4")[0] == 200 and rx.added == 5
    assert app.prepare(files) == (204, None)  # nothing new: LocalSend says Finished


def test_every_kind_of_phone_gets_the_name_its_browser_would_give():
    for model, kind, name in (("iPhone", "mobile", "iPhone"), ("iPad", "mobile", "iPad"), ("Samsung", "mobile", "Android phone"),
                              (None, "MOBILE", "Android phone"), ("Google", "mobile", "Android phone"), ("iPod touch", "mobile", "iPhone"),
                              ("Windows", "desktop", "Phone"), (None, None, "Phone")):
        assert localsend._device({"deviceModel": model, "deviceType": kind}) == name


def test_an_android_phone_sends_the_same_way(wifi, tmp_path):  # noqa: F811
    _, rx = wifi
    rx.localsend.let_in(rx.ip)  # it scanned the code: nobody has to answer at the computer
    app = App(rx, alias="Kind Pear", deviceModel="Samsung")
    st, got = app.prepare(_photos(tmp_path, 1))
    assert st == 200 and app.upload(got, "id0") == (200, None)
    p = rx.status()["phones"][0]
    assert (p["device"], p["phase"], rx.folders()) == ("Android phone", "finished", ["From phones/Android phone/2025-03"])


def test_nobody_gets_in_without_a_yes(wifi, tmp_path):  # noqa: F811
    _, rx = wifi
    files = _photos(tmp_path, 1)
    _say(rx, yes=False)
    assert App(rx).prepare(files)[0] == 403
    rx.localsend.ASK_FOR = 0.5
    assert App(rx).prepare(files)[0] == 403  # nobody answered
    rx.localsend.ASK_FOR = 60
    app = App(rx)
    threading.Thread(target=lambda: pytest.raises(Exception, app.prepare, files), daemon=True).start()
    _until(lambda: rx.localsend.status()["ask"])
    assert App(rx).prepare(files)[0] == 409  # one phone at a time
    app.conn.sock.shutdown(socket.SHUT_RDWR)  # the phone stopped waiting: the question goes away
    _until(lambda: rx.localsend.status()["ask"] is None)
    assert rx.added == 0 and not rx.localsend.allowed


def test_the_phone_hears_finished_only_after_the_page_does(wifi, tmp_path, monkeypatch):  # noqa: F811
    _, rx = wifi
    _say(rx)
    app = App(rx)
    st, got = app.prepare(_photos(tmp_path, 2))
    report = rx.localsend._report

    def slow(s, phase):
        if phase == "finished":
            time.sleep(1.5)  # longer than one look of the upload that waits for it
        report(s, phase)

    monkeypatch.setattr(rx.localsend, "_report", slow)
    for fid in got["files"]:
        assert app.upload(got, fid) == (200, None)
    p = rx.status()["phones"][0]
    assert (p["phase"], p["sent"]) == ("finished", 2)


def test_a_no_reaches_a_phone_that_is_still_sending(wifi):  # noqa: F811
    """The answer comes before the file is all here: the connection isn't broken off before the phone has read it."""
    import socket

    _, rx = wifi
    _say(rx)
    for part in (b"x" * 1000, b"x" * 300_000):
        with socket.create_connection((rx.ip, rx.localsend.port), timeout=10) as c:
            c.sendall(f"POST {API}upload?sessionId=x&fileId=y&token=z HTTP/1.1\r\nHost: x\r\nContent-Length: {len(part) * 2}\r\n\r\n".encode())
            c.sendall(part)
            time.sleep(0.2)
            c.sendall(part)  # a connection that was broken off fails here, or loses the answer below
            assert c.recv(100).startswith(b"HTTP/1.1 403")


def test_only_the_files_and_the_phone_that_were_let_in(wifi, tmp_path):  # noqa: F811
    _, rx = wifi
    note = tmp_path / "notes.txt"
    note.write_text("x")
    _say(rx)
    app = App(rx)
    st, got = app.prepare(_photos(tmp_path, 2) + [str(note)])
    assert st == 200 and sorted(got["files"]) == ["id0", "id1"]  # not the text file
    ls = rx.localsend
    for bad in (f"sessionId=x&fileId=id0&token={got['files']['id0']}", f"sessionId={got['sessionId']}&fileId=id0&token=x",
                f"sessionId={got['sessionId']}&fileId=id2&token=x"):
        assert App(rx).post("upload?" + bad, b"abc")[0] in (400, 403)
    assert ls.find(got["sessionId"], "192.168.1.99") is None
    for path in ("prepare-download", "../../x", "download"):
        assert App(rx).post(path, b"{}")[0] == 404
    assert App(rx).post("prepare-upload", b"[1]")[0] == 400 and rx.added == 0


def test_a_cut_file_can_be_sent_again_and_cancel_says_what_is_left(wifi, tmp_path):  # noqa: F811
    _, rx = wifi
    _say(rx)
    app = App(rx)
    st, got = app.prepare(_photos(tmp_path, 3))
    data = open(app.files["id0"], "rb").read()
    s = socket.create_connection((rx.ip, rx.localsend.port))
    s.sendall((f"POST {API}upload?sessionId={got['sessionId']}&fileId=id0&token={got['files']['id0']} HTTP/1.1\r\nHost: x\r\n"
               f"Transfer-Encoding: chunked\r\n\r\n{len(data):x}\r\n").encode() + data[:len(data) // 2])
    _until(lambda: rx.active)
    s.close()
    _until(lambda: not rx.active and not rx.localsend.session["busy"])
    assert rx.added == 0
    assert app.upload(got, "id0") == (200, None) and _until(lambda: rx.added == 1)
    assert app.post(f"cancel?sessionId={got['sessionId']}")[0] == 200
    p = rx.status()["phones"][0]
    assert (p["phase"], p["sent"], p["unsent"]) == ("stopped", 1, 2) and rx.localsend.session is None


def test_it_shows_itself_on_the_home_network_and_stops_with_the_import(wifi, monkeypatch):  # noqa: F811
    _, rx = wifi
    ls = rx.localsend
    sent = []

    class Sock:
        def __init__(self, *a): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def setsockopt(self, *a): pass
        def sendto(self, msg, to): sent.append((json.loads(msg), to))

    monkeypatch.setattr(localsend.socket, "socket", Sock)
    ls.ANNOUNCE_EVERY = 0.05
    msg, to = _until(lambda: sent and sent[0])
    monkeypatch.undo()
    assert to == ("224.0.0.167", 53317) and msg["announce"] is True and msg["protocol"] == "http"
    assert msg["port"] == ls.port and msg["alias"] == "Hand-Down Drive - Test"
    rx.stop("closed")
    with pytest.raises(OSError):
        App(rx).post("register", INFO)


def test_a_batch_is_added_while_the_next_one_comes_in(wifi, tmp_path):  # noqa: F811
    _, rx = wifi
    rx.QUIET_ADD = 600  # only the end of a batch counts here
    calls, free = [], [False]
    rx.on_quiet = lambda folders, n: (calls.append((n, len(rx.active))), free[0])[1]
    app = App(rx)
    _say(rx)
    _, got = app.prepare(_photos(tmp_path, 3))
    assert app.upload(got, "id0")[0] == 200
    time.sleep(2.5)
    assert not calls and not rx.batch_waits  # halfway through a batch it waits
    assert [app.upload(got, f)[0] for f in ("id1", "id2")] == [200, 200]
    _until(lambda: calls)
    # the batch before that one is still being added: this one keeps its place, and the phone goes on at once
    assert rx.status()["batch_waits"] and rx.unscanned == 3
    _, got = app.prepare(_photos(tmp_path, 2, 8200))
    assert got and app.upload(got, "id0")[0] == 200
    rx.active["slow"] = {"key": "x", "name": "x", "size": 9, "done": 1, "device": "iPhone", "at": time.time(), "over": False}
    free[0] = True
    try:
        _until(lambda: not rx.batch_waits)
        assert calls[-1] == (4, 1) and rx.unscanned == 0  # with a file still on its way
    finally:
        rx.active.pop("slow")
    assert app.upload(got, "id1")[0] == 200
    _until(lambda: calls[-1][0] == 1)


def test_the_next_batch_comes_in_after_one_that_partly_failed(wifi, tmp_path):  # noqa: F811
    _, rx = wifi
    app = App(rx)
    _say(rx)
    _, got = app.prepare(_photos(tmp_path, 2))
    assert app.upload(got, "id0")[0] == 200  # and the phone gives up on the other one without a word
    st, got = app.prepare(_photos(tmp_path, 1, 8200))
    assert st == 200 and app.upload(got, "id0")[0] == 200
    assert [p["phase"] for p in rx.status()["phones"]] == ["finished", "stopped"]
    rx.localsend.allowed.add("192.168.1.9")
    st, got = app.prepare(_photos(tmp_path, 1, 8300))
    rx.localsend.session["ip"] = "192.168.1.9"
    assert app.prepare(_photos(tmp_path, 1, 8400))[0] == 409  # another phone's batch is never pushed aside


def test_many_batches_are_remembered_and_it_waits_for_the_next_with_the_page_closed(wifi):  # noqa: F811
    _, rx = wifi
    rx.phone_seen = time.time()
    for i in range(35):
        rx.phone_state({"session": f"localsend-{i}", "phase": "finished", "total": 999, "sent": 999}, "iPhone")
    assert len(rx.status()["phones"]) == 35
    t = time.time()
    assert not rx._background_over(t + 5 * 60) and rx._background_over(t + rx.BACKGROUND_IDLE + 5)


def test_a_photo_sent_again_is_counted_once(wifi, tmp_path):  # noqa: F811
    _, rx = wifi
    rx.localsend.let_in(rx.ip)
    note = tmp_path / "notes.txt"
    note.write_text("x")
    app, files = App(rx), _photos(tmp_path, 4)
    nums = lambda: [(p["phase"], p["total"], p["sent"], p["have"], p["skipped"], p["unsent"]) for p in rx.status()["phones"]]  # noqa: E731
    _, got = app.prepare(files[:3] + [str(note)])
    assert app.upload(got, "id0")[0] == 200  # and the phone gives up on the others
    _, got = app.prepare([files[1], files[3]])  # one of those, and one more
    assert app.upload(got, "id0")[0] == 200 and app.upload(got, "id1")[0] == 200
    assert nums() == [("finished", 2, 2, 0, 0, 0), ("stopped", 3, 1, 0, 1, 1)]
    _, got = app.prepare(files + [str(note)])  # all of them: only the one that is missing is asked for
    assert list(got["files"]) == ["id2"] and app.upload(got, "id2")[0] == 200
    now, second, first = sorted(rx.status()["phones"], key=lambda p: p["total"], reverse=True)
    assert nums()[0] == ("finished", 5, 1, 3, 1, 0)
    assert now["again"] == {first["session"]: 1, second["session"]: 2}
    assert (first["phase"], first["total"], first["unsent"], first["skipped"]) == ("finished", 1, 0, 0) and rx.added == 4


def test_the_name_has_the_drive_and_the_phone_knows_it_again(wifi):  # noqa: F811
    """Two drives open on two computers aren't both "Hand-Down Drive", and a second import isn't a second device."""
    from types import SimpleNamespace as NS

    _, rx = wifi
    assert localsend.fingerprint() == rx.localsend.fingerprint and len(rx.localsend.fingerprint) == 64
    assert localsend.name_for(NS(info={"name": "  Ben's \n drive "})) == "Hand-Down Drive - Ben's drive"
    assert localsend.name_for(NS(info={})) == localsend.name_for(NS(info=None)) == "Hand-Down Drive"
    page = phones.phone_page("Hand-Down Drive - <Sam>")
    assert "Tap <b>Hand-Down Drive - &lt;Sam&gt;</b>" in page and "__NAME__" not in phones.phone_page()
