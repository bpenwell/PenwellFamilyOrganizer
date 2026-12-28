"""The live line of the Immich app (immichlive.py): open or stopped, asking for the list again, the drive's real space, and another name while a phone is sending."""
import base64
import http.client
import os
import socket
import struct
import threading
import time

import pytest

from familyphotos import diag, immich, immichlive, phonelogins

from .test_app import env  # noqa: F401
from .test_immich import ASK, Phone, phone  # noqa: F401
from .test_localsend import _photos, _until
from .test_phones import setup, wifi  # noqa: F401


class Line:
    """What the app says and hears on its line."""

    def __init__(self, p, key=None):
        self.s = socket.create_connection((p.rx.ip, p.im.port), 10)
        self.s.sendall((f"GET /api/socket.io/?EIO=4&transport=websocket HTTP/1.1\r\nHost: {p.rx.ip}:{p.im.port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                        f"Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nCookie: immich_access_token={p.key if key is None else key}\r\n\r\n").encode())
        self.f = self.s.makefile("rb")
        self.status = int(self.f.readline().split()[1])
        self.head = {}
        while (ln := self.f.readline().strip()):
            k, v = ln.decode().split(": ", 1)
            self.head[k.lower()] = v

    def hello(self):
        assert self.hear().startswith('0{"sid"')
        self.say("40")
        assert self.hear().startswith('40{"sid"')
        return self

    def say(self, text, kind=1, cut=None):
        data, key = text.encode(), os.urandom(4)
        parts = [data[:cut], data[cut:]] if cut else [data]
        for i, d in enumerate(parts):
            head = bytes([(0x80 if i == len(parts) - 1 else 0) | (kind if i == 0 else 0)])
            size = bytes([0x80 | len(d)]) if len(d) < 126 else b"\xfe" + struct.pack("!H", len(d))
            self.s.sendall(head + size + key + bytes(b ^ key[n % 4] for n, b in enumerate(d)))

    def hear(self, wait=5):
        self.s.settimeout(wait)
        a, n = self.f.read(2)
        n = struct.unpack("!H", self.f.read(2))[0] if n == 126 else n
        d = self.f.read(n)
        return d.decode() if a & 15 == 1 else (a & 15, d)

    def close(self):
        self.f.close()
        self.s.close()


def _login(p):
    return p.im.seen.phone(p.key)["login"]


def test_the_line_opens_only_for_a_phone_that_is_signed_in(phone):  # noqa: F811
    assert Line(phone, key="").status == 401
    ln = Line(phone)
    assert ln.status == 101 and ln.head["sec-websocket-accept"] == "s3pPLMBiTxaQ9kYGzzhZRbK+xOo="  # (the example in the public description)
    assert not phone.im.live.any()  # only once it said hello
    ln.hello()
    _until(lambda: phone.im.live.any(_login(phone)))
    ln.say('42["something",{"long":"' + "x" * 300 + '"}]', cut=100)  # taken apart, understood, and of no interest
    ln.say("yes?", kind=9)
    assert ln.hear() == (10, b"yes?")
    ln.say("41")
    _until(lambda: not phone.im.live.any())
    assert phone.ask("GET", "/api/users/me")[0] == 200


LONG = b"\xfe\xff\xff" + b"abcd" + b"x" * 65535


@pytest.mark.parametrize("bad", [b"\x81\x05hello", b"\x81\xff" + b"\x7f" * 8 + b"abcd", b"\x01" + LONG + (b"\x00" + LONG) * 20], ids=["not masked", "far too long", "never ends"])
def test_nonsense_on_the_line_ends_it(phone, bad):  # noqa: F811
    ln = Line(phone).hello()
    try:
        ln.s.sendall(bad)
    except OSError:
        pass
    _until(lambda: not phone.im.live.any())


def test_a_phone_that_fell_asleep_is_noticed(phone, monkeypatch):  # noqa: F811
    monkeypatch.setattr(immichlive, "EVERY", 0.3)
    monkeypatch.setattr(immichlive, "WAIT", 1.0)
    ln = Line(phone).hello()
    for _ in range(3):
        assert ln.hear() == "2"
        ln.say("3")
        assert phone.im.live.any()
    assert ln.hear() == "2"  # and no answer
    _until(lambda: not phone.im.live.any())


def test_a_line_is_open_from_its_first_moment(phone, monkeypatch):  # noqa: F811
    at = time.time()
    monkeypatch.setattr(immichlive.time, "time", lambda: at)  # Windows' clock goes in steps of 16 ms
    ln = Line(phone).hello()
    assert phone.im.live.any(_login(phone)) and not phone.im.live.any("somebody else")
    ln.close()


def test_an_import_that_ends_closes_the_line(phone):  # noqa: F811
    ln = Line(phone).hello()
    threads = threading.active_count()
    phone.rx.stop("closed")
    assert ln.f.read() is not None  # over, not hanging
    _until(lambda: threading.active_count() < threads)


def test_immich_that_is_open_but_stopped_is_told_from_one_that_was_closed(phone, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(immich.Immich, "QUIET", 0.6)
    files = _photos(tmp_path, 2)
    im, ln = phone.im, Line(phone).hello()
    time.sleep(0.8)
    assert im.why("iPhone") == ""  # open, and nothing was turned on yet: that isn't a standstill
    phone.send(files[0])
    assert im.why("iPhone") == ""
    _until(lambda: im.why("iPhone") == "idle")
    _until(lambda: [(x["why"], x["state"]) for x in im.status()["phones"]] == [("idle", "here")])
    phone.send(files[1])
    assert im.why("iPhone") == ""  # it goes on
    _until(lambda: im.why("iPhone") == "idle")
    ln.close()
    _until(lambda: im.why("iPhone") == "")


def test_the_import_stays_on_while_immich_is_open(phone):  # noqa: F811
    rx = phone.rx
    later = time.time() + rx.BACKGROUND_IDLE + 60
    assert rx._background_over(later)
    ln = Line(phone).hello()
    _until(phone.im.live.any)
    assert not rx._background_over(later)  # it may be getting thousands of photos ready
    ln.close()
    _until(lambda: rx._background_over(later))


def test_a_list_that_grew_is_asked_for_again_without_closing_immich(phone, monkeypatch):  # noqa: F811
    monkeypatch.setattr(immich.Immich, "TELL_EVERY", 0.1)
    im = phone.im
    im.seen.on_drive(im.lib_id, [(base64.b64encode(b"a" * 20).decode(), "photo", None)], 1)
    phone.sync()  # another drive was open before: start over
    phone.sync()
    assert len(phone.here) == 1
    ln = Line(phone).hello()
    im.seen.on_drive(im.lib_id, [(base64.b64encode(b"b" * 20).decode(), "photo", None)], 1)
    assert im.seen.untold(im.lib_id, _login(phone))
    assert not im.status()["known"]["untold"]  # nobody has to do anything
    assert ln.hear(8) == immichlive.CHANGED
    assert not im.live.nudge(_login(phone))  # not again at once
    phone.sync()
    assert len(phone.here) == 2
    ln.close()
    im.seen.on_drive(im.lib_id, [(base64.b64encode(b"c" * 20).decode(), "photo", None)], 1)
    _until(lambda: im.status()["known"]["untold"])  # closed: the page says to open it


def test_immich_shows_how_full_the_drive_is(phone):  # noqa: F811
    assert phone.ask("GET", "/api/users/me")[1]["isAdmin"]  # what the app wants to see before it shows it
    room = phone.ask("GET", "/api/server/storage")[1]
    assert room["diskSizeRaw"] >= room["diskUseRaw"] > 0 and room["diskUse"].endswith("GiB")


def test_a_phone_that_signed_in_before_hears_it_too(phone):  # noqa: F811
    phone.sync()
    phone.sync()
    assert not any(t.startswith("AuthUser") for t in phone.sync())
    key = phone.im.seen.phone(phone.key)["key"]
    phone.im.seen.save_acks(key, lambda old: {**old, **{k: f"{k}|{phone.im.lib_id}|1" for k in ("AuthUserV1", "AuthUserV2")}})
    lines = [x for x in phone.ask("POST", "/api/sync/stream", {"types": ASK})[1] if x["type"].startswith("AuthUser")]
    assert len(lines) == 2 and all(x["data"]["isAdmin"] for x in lines)


@pytest.mark.parametrize("first,then", [("ben", "Ben"), ("Mom", "Grandma")])
def test_a_new_name_in_the_middle_of_sending_changes_nothing_else(wifi, tmp_path, monkeypatch, first, then):  # noqa: F811
    monkeypatch.setattr(immich.Immich, "QUIET", 1.0)
    rx = wifi[1]
    rx.use_immich()
    im = rx.immich
    im.rename("", first)
    p = Phone(rx)
    p.sign_in()
    line = Line(p).hello()
    old, new = phonelogins.label(first), phonelogins.label(then)
    files = _photos(tmp_path, 4)
    assert p.send(files[0])[0] == 201
    with open(files[1], "rb") as f:  # half of a photo is here when the name changes
        body, h = p.form("IMG_9001.JPG", f.read())
    c = http.client.HTTPConnection(rx.ip, im.port, timeout=20)
    c.putrequest("POST", "/api/assets")
    for k, v in {**h, "Content-Length": str(len(body)), "Cookie": f"immich_access_token={p.key}"}.items():
        c.putheader(k, v)
    c.endheaders()
    c.send(body[:len(body) // 2])
    _until(lambda: any(a["done"] for a in rx.active.values()))
    im.rename(_login(p), then)
    assert {a["device"] for a in rx.active.values()} == {new}
    c.send(body[len(body) // 2:])
    assert c.getresponse().status == 201
    for f in files[2:]:
        assert p.send(f)[0] == 201  # the same key goes on
    assert im.live.any(_login(p))
    st = rx.status()
    assert st["devices"] == [new] and [(x["device"], x["sent"]) for x in st["phones"]] == [(new, 4)] and rx.added == 4
    assert [(x["name"], x["sent"], x["signed"]) for x in st["immich"]["phones"]] == [(new, 4, True)]
    folders = {f.split("/")[1] for f in rx.folders()}
    assert folders == ({old} if old.casefold() == new.casefold() else {old, new})  # one folder where only a capital changed
    _until(lambda: im.why(new) == "idle")
    c = rx.lib.conn()
    _until(lambda: [r[0] for r in c.execute("SELECT name FROM phone_logins WHERE gone=0")] == [new])  # the drive has it too
    line.close()


def test_a_phone_that_hangs_up_leaves_no_page_in_the_log(phone, capsys):  # noqa: F811
    server = phone.im.servers[0]
    for e, said in ((ConnectionAbortedError("gone"), False), (KeyError("x"), True)):
        try:
            raise e
        except Exception:  # noqa: BLE001
            server.handle_error(None, ("127.0.0.1", 1))
        assert bool(capsys.readouterr().err) == said


def test_what_happened_is_in_report_a_problem(phone, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(immich.Immich, "QUIET", 0.5)
    phone.im.rename(_login(phone), "Mom")
    ln = Line(phone).hello()
    phone.send(_photos(tmp_path, 1)[0])
    said = _until(lambda: next((s for s in [diag.report(phone.rx.lib)] if "stopped sending after 1 photos" in s), None))
    part = said[said.index("== Phones with Immich"):].split("\n==")[0]
    assert "signed in" in part and "Immich is open" in part and "Mom" not in part and "IMG_" not in part
    ln.close()
