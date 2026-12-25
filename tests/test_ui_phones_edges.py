"""Import from phone in a browser when things go wrong: lost Wi-Fi, Stop on either side, a closed tab, a full drive,
files the phone can't read. Both screens say what happened, nothing is lost and nothing comes in twice."""
import os
import socket
import time
from collections import namedtuple

import pytest

from familyphotos import phones

from .sample_drive import _img
from .test_app import env  # noqa: F401
from .test_phones import IPHONE
from .test_ui_phones import page  # noqa: F401
from .manage_boxes import open_tool

SHOTS = os.environ.get("KINSHELF_SHOTS", "")
Usage = namedtuple("Usage", "total used free")


@pytest.fixture()
def pair(page):  # noqa: F811
    """The computer's page on Over Wi-Fi, and a phone with the import page open."""
    from familyphotos import server as srv_mod

    open_tool(page, "phones")
    page.wait_for_selector(".ph-qr")
    rx = srv_mod.STATE.wifi
    # photos stay where they were saved, to be counted there; a test about adding them puts it back
    rx.adds, rx.on_quiet = rx.on_quiet, None
    ctx = page.context.browser.new_context(user_agent=IPHONE, viewport={"width": 390, "height": 844})
    phone = ctx.new_page()
    errors = []
    phone.on("pageerror", lambda e: errors.append(str(e)))
    phone.goto(rx.url)
    phone.evaluate("napMax = 300")
    yield page, phone, rx
    assert not errors, errors
    assert not page.errors, page.errors
    ctx.close()


def _photos(tmp_path, n, first=7100):
    out = []
    for i in range(n):
        p = str(tmp_path / f"IMG_{first + i}.JPG")
        _img(p, ((first + i * 37) % 255, (i * 53) % 255, 90), exif_date="2025:03:04 05:06:07")
        out.append(p)
    return out


def _video(tmp_path, name, size):
    p = str(tmp_path / name)
    with open(p, "wb") as f:
        f.write(b"\x00\x00\x00\x18ftypqt  " + os.urandom(size - 16))
    return p


def _slow(phone, rate):
    """Uploads at `rate` bytes a second (0: full speed)."""
    cdp = phone.context.new_cdp_session(phone)
    cdp.send("Network.enable")
    cdp.send("Network.emulateNetworkConditions", {"offline": False, "latency": 0, "downloadThroughput": -1,
                                                 "uploadThroughput": rate or -1})
    return cdp


def _wait(what, secs=10.0):
    end = time.time() + secs
    while time.time() < end:
        if what():
            return True
        time.sleep(0.03)
    return False


def _cut(bodies):
    """The connections under way break."""
    for b in bodies:
        try:
            b.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass  # over already


def _hold(rx, gate):
    """The computer takes uploads only while gate is open: a send that can be caught in the middle."""
    orig = rx.receive

    def slow(*a, **k):
        while not gate[0] and not rx.stop_event.is_set():
            time.sleep(0.02)
        return orig(*a, **k)

    rx.receive = slow


def _counting(rx):
    calls = []
    orig = rx.receive

    def count(rfile, length, name, *a, **k):
        calls.append(name)
        return orig(rfile, length, name, *a, **k)

    rx.receive = count
    return calls


def _on_drive(page):  # noqa: F811
    out = []
    for d, _, files in os.walk(os.path.join(page.drive, "From phones")):
        out += [f for f in files if phones.STAGING not in d]
    return sorted(out)


def _shot(pg, name):
    if SHOTS:
        for scheme in ("light", "dark"):
            pg.emulate_media(color_scheme=scheme)
            pg.wait_for_timeout(300)
            pg.screenshot(path=os.path.join(SHOTS, f"{name}-{scheme}.png"))
        pg.emulate_media(color_scheme="light")


def test_lost_wifi_carries_on_by_itself_from_where_it_was(pair, tmp_path):
    page, phone, rx = pair  # noqa: F811
    rx.STALLED = 0.3
    size = 30_000_000  # more than fits in the connection's buffers
    clip = _video(tmp_path, "IMG_7001.MOV", size)
    cdp = _slow(phone, 400_000)
    offsets, bodies = [], []
    cut = [False]
    orig = rx.receive

    def until_cut(body):
        """Going offline lets go of the slow speed, and on a busy computer the whole clip could arrive before the
        cut: past 300 kB the computer reads no more of it until the connection is gone."""
        read1, got = body.read1, [0]

        def held(n):
            while got[0] > 300_000 and not cut[0] and not rx.stop_event.is_set():
                time.sleep(0.02)
            buf = read1(n)
            got[0] += len(buf)
            return buf

        body.read1 = held

    def note(rfile, length, name, size_, offset, *a, **k):
        if name.endswith(".MOV"):
            if not offsets:
                until_cut(rfile)
            offsets.append(offset)
        bodies.append(rfile)
        return orig(rfile, length, name, size_, offset, *a, **k)

    rx.receive = note
    phone.set_input_files("#file", [clip] + _photos(tmp_path, 3))
    assert _wait(lambda: any(a["done"] > 300_000 for a in rx.active.values()))
    phone.context.set_offline(True)
    cdp.send("Network.emulateNetworkConditions", {"offline": True, "latency": 0, "downloadThroughput": -1, "uploadThroughput": -1})
    _cut(bodies)
    cut[0] = True
    was = phone.evaluate("stallLimit")
    phone.evaluate("stallLimit = 1500")  # the browser doesn't always say the connection broke: the page gives up on it by itself
    phone.wait_for_function("() => offline === true", timeout=8000)
    phone.wait_for_timeout(2500)  # longer than the tries of a real error would last
    assert phone.evaluate("counts().failed") == 0 and phone.evaluate("queue.every((f) => (f.tries || 0) <= 1)")
    _shot(phone, "phone-offline")
    phone.evaluate(f"stallLimit = {was}")
    phone.context.set_offline(False)
    cdp.send("Network.emulateNetworkConditions", {"offline": False, "latency": 0, "downloadThroughput": -1, "uploadThroughput": -1})
    phone.wait_for_selector("#alldone:not(.hide):not(.fail)", timeout=15000)
    assert phone.evaluate("counts().sent") == 4 and phone.evaluate("offline") is False
    assert offsets[-1] > 200_000, offsets  # not from the start
    assert rx.added == 4 and len(_on_drive(page)) == 4
    got = next(os.path.join(d, "IMG_7001.MOV") for d, _, names in os.walk(os.path.join(page.drive, "From phones")) if "IMG_7001.MOV" in names)
    with open(clip, "rb") as a, open(got, "rb") as b:
        assert a.read() == b.read()


def test_lost_for_too_long_stops_with_try_again(pair, tmp_path):
    page, phone, rx = pair  # noqa: F811
    gate = [False]
    _hold(rx, gate)
    phone.evaluate("lostLimit = 500")
    phone.set_input_files("#file", _photos(tmp_path, 5))
    assert _wait(lambda: phone.evaluate("counts().left") == 5 and phone.evaluate("workers") == 3)
    phone.context.set_offline(True)
    phone.evaluate("queue.forEach((f) => f.x && f.x.abort())")
    phone.wait_for_selector("#alldone.fail", timeout=10000)
    assert "Lost the connection" in phone.locator("#fin-line").inner_text()
    assert "0 of 5 saved" in phone.locator("#fin-title").inner_text()
    assert not phone.is_visible("#list")  # one message, not five
    _shot(phone, "phone-lost")
    phone.context.set_offline(False)
    gate[0] = True
    phone.click("#retry")
    phone.wait_for_function("() => counts().sent === 5", timeout=15000)
    phone.wait_for_selector("#fin-title:text('5 photos and videos saved to the drive')", timeout=5000)
    assert len(_on_drive(page)) == 5


def test_the_answer_got_lost_but_the_photo_arrived(pair, tmp_path):
    page, phone, rx = pair  # noqa: F811
    orig = rx.receive
    calls = []

    def cut(*a, **k):  # it's saved, but the phone only sees a broken connection
        r = orig(*a, **k)
        calls.append(r)
        a[0].sock.shutdown(socket.SHUT_RDWR)
        return r

    rx.receive = cut
    # count what the page sends: Chromium repeats a request by itself on every connection it had kept open
    phone.evaluate("() => { window.sends = 0; const orig = send; send = (f) => { window.sends++; return orig(f); }; }")
    phone.set_input_files("#file", _photos(tmp_path, 1))
    phone.wait_for_selector("#alldone:not(.hide):not(.fail)", timeout=10000)
    assert calls and phone.evaluate("window.sends") == 1  # the page asks what arrived instead of sending it again
    assert phone.evaluate("counts().sent") == 1 and rx.added == 1 and len(_on_drive(page)) == 1


def test_an_upload_that_stands_still_is_started_again(pair, tmp_path):
    page, phone, rx = pair  # noqa: F811
    phone.evaluate("stallLimit = 1500")
    held = []
    phone.route("**/upload?*", lambda r: held.append(r) if not held else r.continue_())
    phone.set_input_files("#file", _photos(tmp_path, 1))
    phone.evaluate("setTimeout(() => queue.forEach((f) => { f.allOut = false; }), 300)")
    phone.wait_for_selector("#alldone:not(.hide):not(.fail)", timeout=15000)
    assert held and rx.added == 1


def test_stop_sending_keeps_what_arrived_and_can_send_the_rest(pair, tmp_path):
    page, phone, rx = pair  # noqa: F811
    gate = [True]
    calls = _counting(rx)
    _hold(rx, gate)
    assert not phone.is_visible("#stop-send")
    files = _photos(tmp_path, 12)
    phone.set_input_files("#file", files[:4])
    phone.wait_for_function("() => counts().sent === 4", timeout=10000)
    assert not phone.is_visible("#stop-send")
    gate[0] = False
    phone.set_input_files("#file", files[4:])
    phone.wait_for_selector("#stop-send:visible")
    assert _wait(lambda: phone.evaluate("workers") == 3)
    _shot(phone, "phone-sending")
    phone.click("#stop-send")
    phone.wait_for_selector("#fin-title:text('Stopped: 4 of 12 saved')")
    assert not phone.is_visible("#stop-send") and phone.locator("#retry").inner_text() == "Send the rest"
    assert phone.evaluate("[counts().failed, counts().unsent, counts().left, workers]") == [0, 8, 0, 0]
    page.wait_for_selector(".ph-phone-stopped", timeout=8000)
    text = page.locator(".ph-phone-stopped").inner_text()
    assert "4 of 12 saved" in text and "8 still to go" in text and "finished" not in text
    _shot(phone, "phone-stopped")
    _shot(page, "computer-stopped")
    gate[0] = True
    n = len(calls)
    phone.wait_for_timeout(1500)
    assert len(calls) <= n + 3 and phone.evaluate("workers") == 0  # nothing starts again by itself
    phone.click("#retry")
    phone.wait_for_function("() => counts().sent === 12", timeout=15000)
    phone.wait_for_selector("#fin-title:text('12 photos and videos saved to the drive')", timeout=5000)
    assert len(_on_drive(page)) == 12 and rx.added == 12


def test_reloaded_halfway_and_picked_again(pair, tmp_path):
    page, phone, rx = pair  # noqa: F811
    gate = [True]
    _hold(rx, gate)
    files = _photos(tmp_path, 6)
    phone.set_input_files("#file", files[:2])
    phone.wait_for_function("() => counts().sent === 2", timeout=10000)
    gate[0] = False
    phone.set_input_files("#file", files[2:])
    assert _wait(lambda: phone.evaluate("workers") == 3)
    phone.on("dialog", lambda d: d.accept())
    phone.goto("about:blank")  # the tab is closed
    page.wait_for_selector(".ph-phone-stopped", timeout=8000)  # known at once, not after minutes
    assert "4 still to go" in page.locator(".ph-phone-stopped").inner_text()
    gate[0] = True
    phone.goto(rx.url)
    phone.set_input_files("#file", files)
    phone.wait_for_selector("#alldone:not(.hide):not(.fail)", timeout=15000)
    assert phone.evaluate("counts().failed") == 0 and phone.evaluate("counts().sent + counts().have") == 6
    assert _on_drive(page) == sorted(os.path.basename(f) for f in files)


@pytest.mark.parametrize("left", [True, False])
def test_the_computer_stops_receiving(pair, tmp_path, left):
    page, phone, rx = pair  # noqa: F811
    gate = [True]
    _hold(rx, gate)
    files = _photos(tmp_path, 9)
    phone.set_input_files("#file", files[:2])
    phone.wait_for_function("() => counts().sent === 2", timeout=10000)
    if left:
        gate[0] = False
        phone.set_input_files("#file", files[2:])
        assert _wait(lambda: phone.evaluate("workers") == 3)
    rx.ctl.cancel()  # Stop in the bottom bar
    if left:
        phone.wait_for_selector("#alldone.fail:visible", timeout=8000)
        assert "The computer stopped receiving" in phone.locator("#fin-line").inner_text()
        assert "2 of 9 saved" in phone.locator("#fin-title").inner_text()
        assert phone.evaluate("[counts().failed, counts().unsent, offline]") == [0, 7, False]
        for gone in ("#pick", "#stop-send", "#retry"):
            assert not phone.is_visible(gone), gone
        _shot(phone, "phone-computer-stopped")
    assert _wait(lambda: rx.ctl.finished_at is not None)
    assert not os.path.exists(os.path.join(page.drive, "From phones", phones.STAGING))
    page.wait_for_selector(".ph-finale", timeout=8000)
    assert page.locator(".ph-done-title").inner_text() == ("Stopped: " if left else "") + "2 photos and videos saved to your drive"


def test_a_full_drive_stops_the_batch_at_once(pair, tmp_path, monkeypatch):
    page, phone, rx = pair  # noqa: F811
    calls = _counting(rx)
    monkeypatch.setattr(phones.shutil, "disk_usage", lambda p: Usage(10 ** 12, 10 ** 12, 1000))
    phone.set_input_files("#file", _photos(tmp_path, 30))
    phone.wait_for_selector("#alldone.fail:visible", timeout=10000)
    assert "drive is full" in phone.locator("#fin-line").inner_text()
    phone.wait_for_timeout(500)
    assert len(calls) <= 3 and phone.evaluate("[counts().failed, workers]") == [30, 0]
    assert not phone.is_visible("#list")
    page.wait_for_selector(".ph-trouble :text('drive is full')", timeout=8000)
    assert "Error" not in page.locator(".ph-trouble").inner_text()
    _shot(phone, "phone-full")
    _shot(page, "computer-full")
    monkeypatch.undo()
    phone.click("#retry")
    phone.wait_for_function("() => counts().sent === 30", timeout=20000)
    page.wait_for_function("() => !document.querySelector('.ph-trouble .ph-warn')", timeout=8000)
    assert len(_on_drive(page)) == 30


def test_files_the_phone_cant_read_fail_alone_with_a_reason(pair, tmp_path):
    page, phone, rx = pair  # noqa: F811
    files = _photos(tmp_path, 3)
    empty = str(tmp_path / "IMG_8000.JPG")
    open(empty, "wb").close()
    phone.evaluate("() => { const orig = findCopies; findCopies = async (f) => { await window.go; return orig(f); }; window.go = new Promise((r) => { window.open_ = r; }); }")
    phone.set_input_files("#file", [files[0], empty, files[1], files[2]])
    os.remove(files[1])  # in iCloud only, or deleted since it was picked
    phone.evaluate("window.open_()")
    phone.wait_for_selector("#retry:visible", timeout=10000)
    assert phone.evaluate("[counts().sent, counts().failed, offline]") == [2, 2, False]
    text = phone.locator("#list").inner_text()
    assert "can't read it" in text and "empty file" in text and "Lost" not in text
    _shot(phone, "phone-unreadable")


def test_the_same_photo_twice_in_one_batch(pair, tmp_path):
    page, phone, rx = pair  # noqa: F811
    calls = _counting(rx)
    phone.evaluate("""() => { const body = new Uint8Array(200000).map((_, i) => i % 251);
      const f = () => new File([body], 'IMG_9001.JPG', { lastModified: 1741064767000 });
      addFiles([f(), f(), f()], ''); }""")
    phone.wait_for_selector("#alldone:not(.hide):not(.fail)", timeout=10000)
    assert phone.evaluate("[counts().sent, counts().failed]") == [3, 0]
    assert len(calls) == 3 and rx.added == 1 and rx.dupes == 2 and _on_drive(page) == ["IMG_9001.JPG"]


def test_a_file_the_computer_keeps_calling_busy_ends(pair, tmp_path):
    page, phone, rx = pair  # noqa: F811
    asked = []

    def busy(route):
        asked.append(1)
        route.fulfill(status=409, json={"error": "This file is already being sent.", "offset": 0})

    phone.route("**/upload?*", busy)
    phone.set_input_files("#file", _photos(tmp_path, 1))
    phone.wait_for_selector("#retry:visible", timeout=10000)
    assert len(asked) == 4


def test_no_promise_to_keep_the_screen_on(pair, tmp_path):
    """The wake lock needs https, which this page isn't on a phone: used when it's there, nothing breaks without."""
    page, phone, rx = pair  # noqa: F811
    phone.evaluate("() => { window.locks = []; Object.defineProperty(navigator, 'wakeLock', { value: { request: async () => { const l = { released: false, release: async () => { l.released = true; } }; window.locks.push(l); return l; } }, configurable: true }); }")
    phone.set_input_files("#file", _photos(tmp_path, 2))
    phone.wait_for_selector("#alldone:not(.hide):not(.fail)", timeout=10000)
    phone.wait_for_timeout(200)
    assert phone.evaluate("window.locks.length > 0 && window.locks.every((l) => l.released)")
    phone.evaluate("() => { Object.defineProperty(navigator, 'wakeLock', { value: undefined }); }")
    phone.set_input_files("#file", _photos(tmp_path, 2, 7300))
    phone.wait_for_function("() => counts().sent === 4", timeout=10000)


# a file the phone never hands over (out of space, iCloud): reading it neither works nor fails
SILENT_FILES = """(bad) => {
  readLimit = 400; looksLimit = 600; stallLimit = 1000;
  const names = new Map();
  const slice = File.prototype.slice, read = Blob.prototype.arrayBuffer, post = XMLHttpRequest.prototype.send;
  const stuck = (f) => bad === 'all' || bad.includes(f.name);
  File.prototype.slice = function (...a) { const b = slice.apply(this, a); if (stuck(this)) names.set(b, 1); return b; };
  Blob.prototype.arrayBuffer = function () { return names.has(this) || (this.name && stuck(this)) ? new Promise(() => {}) : read.call(this); };
  XMLHttpRequest.prototype.send = function (b) { if (b && (names.has(b) || (b.name && stuck(b)))) { this.abort = () => this.onabort(); return; } post.call(this, b); };
}"""


def test_a_photo_the_phone_never_hands_over_does_not_hold_up_the_rest(pair, tmp_path):
    _, phone, rx = pair
    clip = _video(tmp_path, "IMG_7300.MOV", 40_000)  # looked at before anything is sent: is it the original?
    phone.evaluate(SILENT_FILES, ["IMG_7300.MOV"])
    phone.set_input_files("#file", [clip, *_photos(tmp_path, 5)])
    phone.wait_for_selector("body.over #fin-title", timeout=20000)
    assert phone.inner_text("#fin-title") == "6 photos and videos checked, 5 new ones saved to the drive, 1 didn't copy"
    assert "can't read it" in phone.inner_text("#alldone") and rx.added == 5


def test_a_phone_that_hands_over_nothing_stops_the_import_and_says_why(pair, tmp_path):
    _, phone, rx = pair
    phone.evaluate(SILENT_FILES, "all")
    phone.set_input_files("#file", [_video(tmp_path, f"IMG_{7400 + i}.MOV", 9000 + i) for i in range(40)])
    phone.wait_for_selector("body.over #fin-title", timeout=20000)  # not a wait for each of the 40
    assert "Stopped: 0 of 40 saved" in phone.inner_text("#fin-title")
    assert "stopped handing over" in phone.inner_text("#fin-line") and rx.added == 0


def test_a_big_batch_gets_through(pair, tmp_path):
    _, phone, rx = pair
    base = open(_photos(tmp_path, 1)[0], "rb").read()
    paths = []
    for i in range(1200):
        paths.append(str(tmp_path / f"BIG_{i:04d}.JPG"))
        with open(paths[-1], "wb") as f:
            f.write(base + b"%06d" % i)
    phone.set_input_files("#file", paths)
    phone.wait_for_selector("body.over #fin-title", timeout=120000)
    assert phone.inner_text("#fin-title") == "1,200 photos and videos saved to the drive" and rx.added == 1200
