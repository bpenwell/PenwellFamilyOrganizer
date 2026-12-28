"""Import with the Immich phone app (immich.py). `Phone` asks what the app 4.0.1 asks, in the same order: is there a server,
sign in, what is there already, then a form for every file, three at a time, with the key in a cookie."""
import base64
import hashlib
import http.client
import json
import os
import random
import socket
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest

from familyphotos import immich, importclock, phones

from .sample_drive import _img
from .test_app import env  # noqa: F401
from .test_localsend import _photos, _until
from .test_phones import setup, wifi  # noqa: F401

WHEN = "2025-03-04T05:06:07.000Z"
ASK = ["AuthUsersV1", "AuthUsersV2", "UsersV1", "AssetsV2", "AlbumsV2"]


class Phone:
    def __init__(self, rx, model="iPhone 15", kind="iOS"):
        self.rx, self.im = rx, rx.immich
        self.key, self.names = "", {"deviceModel": model, "deviceType": kind}
        self.here = {}

    def ask(self, method, path, body=None, headers=None, conn=None):
        c = conn or http.client.HTTPConnection(self.rx.ip, self.im.port, timeout=20)
        h = {"Cookie": f"immich_access_token={self.key}"} if self.key else {}
        if isinstance(body, dict):
            body, h["Content-Type"] = json.dumps(body).encode(), "application/json"
        c.request(method, path, body=body, headers={**h, **(headers or {})})
        r = c.getresponse()
        self.head, raw = r.headers, r.read()
        if not conn:
            c.close()
        if "jsonlines" in (r.headers.get("Content-Type") or ""):
            return r.status, [json.loads(x) for x in raw.decode().splitlines()]
        return r.status, json.loads(raw) if raw else None

    def sign_in(self, password=None):
        st, got = self.ask("POST", "/api/auth/login", {"email": "me@home", "password": password or self.im.password}, self.names)
        if st == 201:
            self.key = next(v.split(";")[0].split("=")[1] for v in self.head.get_all("Set-Cookie") if v.startswith("immich_access_token="))
        return st, got

    def sync(self):
        """What is on the computer, as the app keeps it: fingerprint -> id."""
        _, lines = self.ask("POST", "/api/sync/stream", {"types": ASK})
        for x in lines:
            if x["type"] == "SyncResetV1":
                self.here.clear()
            elif x["type"] == "AssetV2":
                self.here[x["data"]["checksum"]] = x["data"]["id"]
        self.ask("POST", "/api/sync/ack", {"acks": list({x["type"]: x["ack"] for x in lines}.values())})
        return [x["type"] for x in lines]

    @staticmethod
    def form(name, data, **more):
        mark = "dart-http-boundary-" + uuid.uuid4().hex
        fields = {"deviceAssetId": "1", "fileCreatedAt": WHEN, "fileModifiedAt": WHEN, "isFavorite": "false", "duration": "0", **more}
        out = b"".join(f'--{mark}\r\ncontent-disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode() for k, v in fields.items())
        out += (f'--{mark}\r\ncontent-type: application/octet-stream\r\ncontent-disposition: form-data; name="assetData"; filename="{name}"\r\n\r\n'.encode()
                + data + f"\r\n--{mark}--\r\n".encode())
        return out, {"Content-Type": f"multipart/form-data; boundary={mark}"}

    def send(self, path, name=None, conn=None, **more):
        with open(path, "rb") as f:
            body, h = self.form(name or os.path.basename(path), f.read(), **more)
        return self.ask("POST", "/api/assets", body, h, conn)


def _sum(path):
    with open(path, "rb") as f:
        return base64.b64encode(hashlib.sha1(f.read()).digest()).decode()


@pytest.fixture()
def phone(wifi):  # noqa: F811
    _, rx = wifi
    rx.use_immich()
    p = Phone(rx)
    assert p.sign_in()[0] == 201
    return p


def test_nothing_listens_until_the_import_page_asks_for_it(wifi):  # noqa: F811
    _, rx = wifi
    assert rx.immich is None and rx.status()["immich"] is None
    rx.use_immich()
    im = rx.immich
    rx.use_immich()
    assert rx.immich is im and rx.status()["immich"]["url"] == f"http://127.0.0.1:{im.port}" and not rx.status()["immich"]["met"]
    assert rx.localsend is not None  # both are there
    rx.stop("closed")
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", im.port), 1).close()


def test_the_app_finds_the_computer_and_signs_in(wifi):  # noqa: F811
    _, rx = wifi
    rx.use_immich()
    p = Phone(rx)
    assert p.ask("GET", "/.well-known/immich") == (200, {"api": {"endpoint": "/api"}})
    assert p.ask("GET", "/api/server/ping") == (200, {"res": "pong"})
    assert p.ask("GET", "/api/server/version")[1]["major"] == immich.VERSION[0]
    assert p.ask("GET", "/api/server/features")[1]["passwordLogin"] and not p.ask("GET", "/api/server/features")[1]["trash"]
    assert p.ask("GET", "/api/users/me")[0] == 401 and p.ask("POST", "/api/sync/stream", {"types": ASK})[0] == 401
    st, got = p.sign_in(p.im.password.upper()[:4] + " " + p.im.password[4:])  # as a phone keyboard types it
    assert st == 201 and got["accessToken"] == p.key and got["shouldChangePassword"] is False
    assert p.ask("GET", "/api/users/me")[1]["id"] == got["userId"] and rx.status()["immich"]["met"] and "iPhone" in rx.status()["devices"]
    assert p.ask("GET", "/api/assets/x/thumbnail")[0] == 404
    assert p.ask("POST", "/api/auth/logout", {})[0] == 200 and p.ask("GET", "/api/users/me")[0] == 401


def test_guessing_the_password_gets_nowhere(wifi, monkeypatch):  # noqa: F811
    _, rx = wifi
    rx.use_immich()
    monkeypatch.setattr(immich.time, "sleep", lambda s: None)
    p, first = Phone(rx), rx.immich.password
    for _ in range(immich.Immich.WRONG_MOST):
        assert p.sign_in("not-it-1")[0] == 401
    assert rx.immich.password != first and p.sign_in(first)[0] == 401  # a new one, shown on the page
    assert p.sign_in()[0] == 201


def test_a_web_page_cannot_reach_it_by_another_name(phone):
    assert phone.ask("GET", "/api/server/ping", headers={"Host": f"evil.example:{phone.im.port}"})[0] == 404


def test_photos_come_in_checked_and_are_known_the_next_time(phone, tmp_path):
    rx = phone.rx
    assert phone.sync() == ["AuthUserV1", "AuthUserV2", "UserV1", "SyncCompleteV1"]
    files = _photos(tmp_path, 3)
    for f in files:
        st, got = phone.send(f)
        assert (st, got["status"]) == (201, "created")
    assert rx.added == 3 and rx.folders() == ["From phones/iPhone/2025-03"]
    there = os.path.join(rx.lib.abs_path("From phones/iPhone/2025-03"), "IMG_8100.JPG")
    assert open(there, "rb").read() == open(files[0], "rb").read()
    p = rx.status()["phones"][0]
    assert (p["device"], p["phase"], p["sent"], p["open"]) == ("iPhone", "sending", 3, True)
    assert "3 so far" in rx.ctl.note or _until(lambda: "3 so far" in rx.ctl.note)

    assert phone.sync() == ["AssetV2"] * 3 + ["SyncCompleteV1"] and set(phone.here) == {_sum(f) for f in files}
    assert phone.sync() == ["SyncCompleteV1"]  # only what is new since then
    st, got = phone.send(files[0])  # sent again all the same: not a second copy
    assert (st, got["status"], got["id"]) == (200, "duplicate", phone.here[_sum(files[0])]) and rx.added == 3
    assert not [f for f in os.listdir(rx.staging) if f.endswith(".part")]


def test_a_photo_is_answered_without_a_pause(phone, tmp_path):
    """The answer is two small pieces: the second one must not wait until the phone has confirmed the first (40 ms or more a photo)."""
    from familyphotos import localsend

    assert phones._PhoneHandler.disable_nagle_algorithm and localsend._Handler.disable_nagle_algorithm
    c = http.client.HTTPConnection(phone.rx.ip, phone.im.port, timeout=20)
    phone.ask("GET", "/api/server/ping", conn=c)
    took = []
    for _ in range(20):
        t = time.perf_counter()
        phone.ask("GET", "/api/server/version", conn=c)
        took.append(time.perf_counter() - t)
    c.close()
    assert sorted(took)[10] < 0.03


def test_it_says_what_the_import_waited_for(phone, tmp_path, monkeypatch):
    monkeypatch.setattr(immich.Immich, "QUIET", 0.2)
    for f in _photos(tmp_path, 3):
        assert phone.send(f)[0] == 201
    _until(lambda: phone.rx.timed)
    r = importclock.find(phone.rx.timed)
    assert r["files"] == 3 and r["bytes"] > 0 and r["at_once"] == 1 and not any(phone.im.runs)


def test_more_than_999_in_one_go(phone, tmp_path):
    """The reason for all this. Three at a time on connections that stay open, as the app does it."""
    n, one = 1010, open(_photos(tmp_path, 1)[0], "rb").read()
    lines = threading.local()

    def send(i):
        if not hasattr(lines, "c"):
            lines.c = http.client.HTTPConnection(phone.rx.ip, phone.im.port, timeout=60)
        body, h = phone.form(f"IMG_{i:05}.JPG", one + b"%05d" % i)
        return phone.ask("POST", "/api/assets", body, h, lines.c)[0]

    with ThreadPoolExecutor(3) as pool:
        assert set(pool.map(send, range(n))) == {201}
    phone.sync()
    assert phone.rx.added == n and len(phone.here) == n and phone.rx.status()["phones"][0]["sent"] == n


def test_localsend_and_immich_in_the_same_import(phone, tmp_path):
    from .test_localsend import App

    rx = phone.rx
    rx.localsend.let_in(rx.ip)
    app, files = App(rx), _photos(tmp_path, 4)
    st, got = app.prepare(files[:2])
    assert st == 200 and [app.upload(got, f)[0] for f in got["files"]] == [200, 200]
    assert [phone.send(f)[1]["status"] for f in files] == ["duplicate", "duplicate", "created", "created"]
    assert rx.added == 4 and app.prepare(files) == (204, None)  # and what Immich brought isn't asked for by LocalSend


def test_a_live_photo_arrives_whole(phone, tmp_path):
    photo, clip = _photos(tmp_path, 1)[0], tmp_path / "IMG_8100.MOV"
    clip.write_bytes(b"\0\0\0\x14ftypqt  \0\0\0\0qt  " + os.urandom(5000))
    st, c = phone.send(str(clip), visibility="hidden")
    assert st == 201 and phone.rx.added == 0  # it waits for its photo
    st, got = phone.send(photo, livePhotoVideoId=c["id"])
    assert st == 201 and phone.rx.added == 1
    folder = phone.rx.lib.abs_path("From phones/iPhone/2025-03")
    assert sorted(os.listdir(folder)) == ["IMG_8100.JPG", "IMG_8100.MOV"]
    assert open(os.path.join(folder, "IMG_8100.MOV"), "rb").read() == clip.read_bytes()
    phone.sync()
    assert set(phone.here) == {_sum(photo)}  # the app asks only about the photo


def test_a_clip_that_failed_is_told_until_it_comes_again(phone, tmp_path, monkeypatch):
    clip = tmp_path / "IMG_8100.MOV"
    clip.write_bytes(b"\0\0\0\x14ftypqt  \0\0\0\0qt  " + os.urandom(500))
    check, count = phones.check_saved, lambda: [(p["sent"], p["failed"], p["total"]) for p in phone.rx.status()["phones"]]

    def broken(*a, **k):
        raise ValueError("no")

    monkeypatch.setattr(phones, "check_saved", broken)
    assert phone.send(str(clip), visibility="hidden")[0] == 500 and count() == [(0, 1, 1)]
    monkeypatch.setattr(phones, "check_saved", check)
    assert phone.send(str(clip), visibility="hidden")[0] == 201 and count() == [(0, 0, 0)]


def test_a_photo_deleted_here_is_never_called_backed_up(phone, tmp_path, monkeypatch):
    f = _photos(tmp_path, 1)[0]
    monkeypatch.setattr(phone.rx, "_save", lambda *a, **k: {"outcome": "skipped", "removed": True})
    st, got = phone.send(f)
    assert st == 400 and "deleted" in got["message"]
    phone.sync()
    assert not phone.here


def test_a_file_that_was_not_saved_is_not_called_saved(phone, tmp_path, monkeypatch):
    def broken(*a, **k):
        raise phones._Reply(507, {"error": "The photo drive is full."})

    monkeypatch.setattr(phone.rx, "_save", broken)
    assert phone.send(_photos(tmp_path, 1)[0])[0] == 507
    monkeypatch.setattr(immich.Immich, "SLOW", 0.05)  # even when the answer had already begun
    monkeypatch.setattr(immich.Immich, "BEAT", 0.05)
    monkeypatch.setattr(phone.rx, "_save", lambda *a, **k: (time.sleep(0.4), broken()))
    with pytest.raises((http.client.HTTPException, OSError)):
        phone.send(_photos(tmp_path, 1, 8300)[0])
    phone.sync()
    assert not phone.here and phone.rx.status()["phones"][0]["failed"] == 2


def test_a_photo_that_failed_and_came_again_counts_once(phone, tmp_path, monkeypatch):
    rx, files = phone.rx, _photos(tmp_path, 2)
    save, quiet = rx._save, lambda: [(p["phase"], p["sent"], p["failed"], p["total"]) for p in rx.status()["phones"]]

    def broken(token, entry, *a, **k):
        raise rx._cant_save(ValueError("no"), entry["name"], entry["key"])

    monkeypatch.setattr(rx, "_save", broken)
    assert [phone.send(files[0])[0] for _ in range(2)] == [500, 500]  # tried twice, still one photo
    monkeypatch.setattr(rx, "_save", save)
    assert phone.send(files[1])[0] == 201 and quiet() == [("sending", 1, 1, 2)] and len(rx.status()["errors"]) == 1
    monkeypatch.setattr(immich.Immich, "QUIET", 0.2)
    _until(lambda: quiet()[0][0] == "finished" and not phone.im.runs)
    assert phone.send(files[0])[0] == 201  # a while later, in the next round
    assert sorted((sent, failed, total) for _, sent, failed, total in quiet()) == [(1, 0, 1), (1, 0, 1)] and not rx.status()["errors"]


def test_a_slow_drive_keeps_the_app_waiting(phone, tmp_path, monkeypatch):
    save = phone.rx._save
    monkeypatch.setattr(immich.Immich, "SLOW", 0.05)
    monkeypatch.setattr(immich.Immich, "BEAT", 0.05)
    monkeypatch.setattr(phone.rx, "_save", lambda *a, **k: (time.sleep(0.4), save(*a, **k))[1])
    st, got = phone.send(_photos(tmp_path, 1)[0])
    assert (st, got["status"]) == (201, "created") and phone.rx.added == 1


def test_a_cut_connection_leaves_nothing_and_the_photo_comes_again(phone, tmp_path):
    f = _photos(tmp_path, 1)[0]
    body, h = phone.form("IMG_8100.JPG", open(f, "rb").read() * 40)
    s = socket.create_connection((phone.rx.ip, phone.im.port), 5)
    head = f"POST /api/assets HTTP/1.1\r\nHost: {phone.rx.ip}:{phone.im.port}\r\nCookie: immich_access_token={phone.key}\r\nContent-Length: {len(body)}\r\nContent-Type: {h['Content-Type']}\r\n\r\n"
    s.sendall(head.encode() + body[:len(body) // 2])
    _until(lambda: phone.rx.active)
    s.close()
    _until(lambda: not phone.rx.active)
    assert not [x for x in os.listdir(phone.rx.staging) if x.endswith(".part")] and phone.rx.added == 0 and not phone.rx.trouble
    assert phone.send(f)[0] == 201


def test_a_phone_that_broke_off_is_asked_to_open_immich_again(phone, tmp_path, monkeypatch):
    """An iPhone stops sending when somebody leaves the app, and goes on once it is open again."""
    rx, im = phone.rx, phone.im
    monkeypatch.setattr(immich.Immich, "QUIET", 1)
    a, b = _photos(tmp_path, 2)
    assert phone.send(a)[0] == 201
    _until(lambda: rx.status()["phones"][0]["phase"] == "finished")
    assert not rx.status()["phones"][0]["cut"] and rx.ctl.note != rx.GO_ON  # nothing says there is more
    with open(b, "rb") as f:
        body, h = phone.form(b, f.read())
    s = socket.create_connection((rx.ip, im.port), 5)
    s.sendall((f"POST /api/assets HTTP/1.1\r\nHost: {rx.ip}:{im.port}\r\nCookie: immich_access_token={phone.key}\r\n"
               f"Content-Type: {h['Content-Type']}\r\nContent-Length: {len(body)}\r\n\r\n").encode() + body[:len(body) // 2])
    _until(lambda: rx.active)
    s.close()
    _until(lambda: rx.status()["phones"][0]["phase"] == "finished" and rx.status()["phones"][0]["cut"])
    rx._sync_job()
    assert rx.ctl.note == "open Immich on your phone to continue"
    assert phone.send(b)[0] == 201
    now = rx.status()["phones"][0]
    assert now["phase"] == "sending" and not now["cut"]


def test_only_photos_and_videos(phone, tmp_path):
    (tmp_path / "notes.txt").write_text("hello")
    (tmp_path / "IMG_1.JPG").write_bytes(b"")
    assert phone.send(str(tmp_path / "notes.txt"))[0] == 415 and phone.send(str(tmp_path / "IMG_1.JPG"))[0] == 400
    assert phone.send(_photos(tmp_path, 1)[0], name="../../../evil.JPG")[0] == 201
    assert phone.rx.folders() == ["From phones/iPhone/2025-03"]
    assert phone.ask("POST", "/api/assets", b"x" * 10, {"Content-Type": "text/plain"})[0] == 400


def test_a_boundary_may_fall_anywhere():
    data = b"\r\n--not the end\r\n-" * 50
    body, h = Phone.form("a.jpg", data)

    class Drips:
        def __init__(self, n):
            self.n, self.at = n, 0

        def wait(self, secs):
            return True

        def read1(self, most):
            piece = body[self.at:self.at + self.n]
            self.at += self.n
            return piece

    for n in (1, 2, 3, 7, 61, 100_000):
        got = bytearray()
        fields, name = immich._Form(Drips(n), h["Content-Type"].split("=")[1].encode(), lambda: True, 5).read(got.extend)
        assert (bytes(got), name, fields["fileCreatedAt"]) == (data, "a.jpg", WHEN)


def test_another_drive_starts_the_phones_list_over(phone, tmp_path):
    f = _photos(tmp_path, 1)[0]
    phone.send(f)
    phone.sync()
    assert phone.here
    phone.im.lib_id = "0123456789abcdef"  # the next drive that is opened
    assert phone.sync() == ["SyncResetV1"]
    assert "SyncCompleteV1" in phone.sync() and not phone.here  # so all of it is sent to that one too


def test_a_phone_stays_signed_in_for_the_next_import(phone):
    lib = phone.rx.lib
    phone.rx.stop("closed")
    rx = phones.WifiReceiver(lib, "From phones", port=0).start()
    try:
        rx.use_immich()
        again = Phone(rx)
        again.key = phone.key
        assert again.ask("GET", "/api/users/me")[0] == 200 and rx.immich.password != phone.im.password
    finally:
        rx.stop("closed")


def test_it_is_finished_once_nothing_more_comes(phone, tmp_path, monkeypatch):
    monkeypatch.setattr(immich.Immich, "QUIET", 0.2)
    phone.send(_photos(tmp_path, 1)[0])
    _until(lambda: phone.rx.status()["phones"][0]["phase"] == "finished")
    phone.send(_photos(tmp_path, 1, 8400)[0])  # and it can go on after that
    assert phone.rx.added == 2 and sum(p["sent"] for p in phone.rx.status()["phones"]) == 2


def test_an_android_phone_and_a_png(wifi, tmp_path):  # noqa: F811
    _, rx = wifi
    rx.use_immich()
    p = Phone(rx, "Pixel 9", "Android")
    p.sign_in()
    _img(str(tmp_path / "Screenshot.png"), (1, 2, 3))
    assert p.send(str(tmp_path / "Screenshot.png"))[0] == 201 and rx.folders() == ["From phones/Android phone/2025-03"]


# ------------------------------------------------------------------ staying where the phone looks
@pytest.fixture()
def home(wifi, monkeypatch):  # noqa: F811
    """A port of its own instead of 53319, which another test may have at the same time (picked once `wifi` has its ports)."""
    port = random.randrange(20000, 30000)  # (below the ones the system hands out)
    monkeypatch.setattr(immich.Immich.__init__, "__defaults__", (port,))
    monkeypatch.setattr(immich.Immich, "HOME_EVERY", 0.1)
    return port + 10 * int(os.environ.get("PYTEST_XDIST_WORKER", "gw0")[2:])  # (leftovers.py moves them for tests side by side)


def test_an_import_that_starts_while_the_last_one_closes_gets_its_address_back(wifi, home):  # noqa: F811
    """The phone went on calling 53319 while the new import had another port: timeouts there, and all fine here."""
    lib, rx = wifi
    rx.use_immich()
    p = Phone(rx)
    assert p.sign_in()[0] == 201 and p.im.port == home
    keeps = http.client.HTTPConnection(rx.ip, home, timeout=5)  # the app keeps its connection for the next question
    assert p.ask("GET", "/api/users/me", conn=keeps)[0] == 200
    new = phones.WifiReceiver(lib, "From phones", port=0).start()  # the last one still has the port
    try:
        new.use_immich()
        meanwhile = new.immich.port
        # (seen once on Windows, #361: say whether the first one had let go of the port by itself)
        assert meanwhile != home, (rx.on, rx.stopped_reason, rx.immich.closed.is_set(), rx.immich.home, rx.immich.port, rx.immich.ports(), new.immich.ports())
        rx.stop("finished")
        _until(lambda: new.immich.port == home)
        with pytest.raises((OSError, http.client.HTTPException)):  # not answered by the one that is over
            keeps.sock.settimeout(5)
            keeps.sock.sendall(f"GET /api/server/ping HTTP/1.1\r\nHost: {rx.ip}:{home}\r\n\r\n".encode())
            if not keeps.sock.recv(100):
                raise OSError("hung up")
        p.rx, p.im = new, new.immich
        assert p.ask("GET", "/api/users/me")[0] == 200  # still signed in, at the address it knows
        assert new.status()["immich"]["url"].endswith(f":{home}")
        c = http.client.HTTPConnection(new.ip, meanwhile, timeout=5)  # and a phone that signed in meanwhile isn't left behind
        assert p.ask("GET", "/api/server/ping", conn=c)[0] == 200
        c.close()
    finally:
        keeps.close()
        new.stop("closed")


def test_it_listens_anew_when_it_does_not_answer_any_more(wifi, home, monkeypatch, tmp_path):  # noqa: F811
    _, rx = wifi
    monkeypatch.setattr(immich.Immich, "CHECK_EVERY", 0.2)
    monkeypatch.setattr(immich.Immich, "CHECK_WAIT", 0.5)
    rx.use_immich()
    p = Phone(rx)
    p.sign_in()
    dead = rx.immich.servers[0]
    dead.shutdown()  # takes calls and never answers, like a listener that broke
    _until(lambda: rx.immich.servers and rx.immich.servers[0] is not dead and rx.immich.missed == 0, 15)
    assert rx.immich.port == home and not rx.status()["immich"]["deaf"] and p.send(_photos(tmp_path, 1)[0])[0] == 201
    monkeypatch.setattr(immich.Immich, "_answers", lambda self: False)
    _until(lambda: rx.status()["immich"]["deaf"], 15)  # it can't be helped from here: the page says so
    monkeypatch.setattr(rx, "net_state", lambda ips=None: "none")
    _until(lambda: not rx.immich.deaf(), 15)  # no network at all has its own words


def test_a_phone_that_knows_an_old_address_has_to_sign_in_again(phone):
    login = phone.im.seen.logins.all()[0]["id"]
    assert phone.ask("GET", "/api/users/me")[0] == 200
    assert phone.im.status()["phones"][0]["state"] == "here" and "address" not in phone.im.status()["phones"][0]
    phone.im.seen.logins.found(login, "10.0.0.9:53319")
    assert phone.im.status()["phones"][0]["state"] == "moved"
    assert phone.ask("GET", "/api/users/me")[0] == 200  # it found the new one
    assert phone.im.status()["phones"][0]["state"] == "here"


def test_a_phone_is_called_sending_from_its_first_photo_to_its_last(phone, tmp_path, monkeypatch):
    """The line on the import page said "Here now" between two photos and "Sending photos" during one."""
    monkeypatch.setattr(immich.Immich, "QUIET", 3)
    monkeypatch.setattr(immich.Immich, "_moving", lambda self, device: False)  # never seen in the middle of one
    state = lambda: phone.im.status()["phones"][0]["state"]  # noqa: E731
    assert phone.ask("GET", "/api/users/me")[0] == 200 and state() == "here"
    for f in _photos(tmp_path, 3):
        assert phone.send(f)[0] == 201 and state() == "sending"
    monkeypatch.setattr(type(phone.im.rx), "PHONE_STALE", 0.5)
    _until(lambda: state() == "paused")  # as the page above it says
    _until(lambda: state() == "here")
    phone.im.links.phones[phone.im.seen.logins.all()[0]["id"]]["at"] -= immich.Immich.HERE
    assert state() == "quiet"


def test_one_bad_look_does_not_end_the_import(wifi, monkeypatch):  # noqa: F811
    _, rx = wifi
    looks = []

    def look(self):
        looks.append(1)
        if len(looks) == 1:
            raise RuntimeError("something odd")

    monkeypatch.setattr(phones.WifiReceiver, "_look", look)
    _until(lambda: len(looks) >= 2, 15)
    assert rx.on


def test_the_computer_stays_awake_while_photos_come_in_but_not_while_it_waits(phone, tmp_path, monkeypatch):  # noqa: F811
    from familyphotos import jobs

    said = []
    monkeypatch.setattr(jobs.awake, "__enter__", lambda self: said.append("awake") or self)
    monkeypatch.setattr(jobs.awake, "__exit__", lambda self, *exc: said.append("may sleep"))
    rx = phone.rx
    time.sleep(2.5)  # it looks every two seconds
    assert not said
    assert phone.send(_photos(tmp_path, 1)[0])[0] == 201
    _until(lambda: said == ["awake"], 10)
    rx.last_upload -= rx.AWAKE + 1
    _until(lambda: said == ["awake", "may sleep"], 10)
    rx.last_upload = time.time()
    _until(lambda: said[2:] == ["awake"], 10)
    rx.stop("closed", wait=False)
    _until(lambda: said[3:] == ["may sleep"], 10)
