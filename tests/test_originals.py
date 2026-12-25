"""Originals or the smaller copies the iPhone's photo picker makes (originals.py) and the phone page that asks."""
import io
import json
import time

import pytest
from PIL import Image

from familyphotos import originals

from .manage_boxes import open_import
from .test_app import env  # noqa: F401
from .test_phones import IPHONE, _req, setup, wifi  # noqa: F401
from .test_ui_phones import page  # noqa: F401


def jpg(model="iPhone 15 Pro", software="18.1.1", make="Apple", color=(9, 90, 200)):
    ex = Image.Exif()
    for k, v in ((271, make), (272, model), (305, software)):
        if v:
            ex[k] = v
    ex.get_ifd(0x8769)[36867] = "2025:05:06 07:08:09"
    b = io.BytesIO()
    Image.new("RGB", (640, 480), color).save(b, "JPEG", exif=ex)
    return b.getvalue()


def box(kind, body):
    return (len(body) + 8).to_bytes(4, "big") + kind + body


def mov(codec=b"avc1", model=b"iPhone 15 Pro", software=b"18.1.1"):
    val = lambda t: box(b"data", b"\x00\x00\x00\x01\x00\x00\x00\x00" + t)  # noqa: E731
    return box(b"moov", box(b"trak", box(b"stsd", codec)) + box(b"ilst", val(b"Apple") + val(model) + val(software)))


@pytest.mark.parametrize("model,software,yes", [
    ("iPhone 7", "11.0", True), ("iPhone 15 Pro", "18.1.1", True), ("iPhone X", "12.4", True), ("iPhone XR", "17.0", True),
    ("iPhone SE (2nd generation)", "15.1", True), ("iPhone Air", "26.0", True),
    ("iPhone SE", "15.1", False), ("iPhone 6s", "14.2", False), ("iPhone 7", "10.3.3", False),
    ("iPhone 15", "", False), ("iPhone 15", "Adobe Lightroom", False), ("Pixel 8", "14.0", False), ("", "18.0", False)])
def test_which_iphones_save_heic(model, software, yes):
    assert originals.saves_heic(model, software) is yes


def test_looks_at_photos_and_videos():
    assert originals.looks(jpg()) == "copy"
    assert originals.looks(jpg()[:1000]) in ("copy", "unknown")
    assert originals.looks(jpg(model="iPhone 6s")) == "unknown"
    assert originals.looks(jpg(make="Canon", model="EOS")) == "unknown"
    assert originals.looks(jpg(make="", model="", software="")) == "unknown"
    assert originals.looks(b"\x00\x00\x00\x18ftypheic") == "original"
    assert originals.looks(b"") == "unknown"
    for data, want in ((mov(), "copy"), (mov(b"hvc1"), "original"), (mov(b"apch"), "original"),
                       (mov(model=b"iPhone 6s"), "unknown"), (mov(model=b"Other", software=b"x"), "unknown"),
                       (b"\x00\x00\x00\x00junk" * 9, "unknown")):
        assert originals.looks(data) == want


def test_the_phone_page_asks_about_a_photo_before_sending_it(wifi):  # noqa: F811
    _, rx = wifi
    st, raw = _req(rx, "POST", f"/{rx.token}/looks", jpg())
    assert st == 200 and json.loads(raw) == {"looks": "copy"}
    assert _req(rx, "GET", f"/{rx.token}/looks")[0] == 404


def test_phone_page_holds_copies_until_asked(page):  # noqa: F811
    from familyphotos import server as srv_mod

    open_import(page)
    page.wait_for_selector(".ph-qr")
    rx = srv_mod.STATE.wifi
    ctx = page.context.browser.new_context(user_agent=IPHONE, viewport={"width": 390, "height": 844})
    phone = ctx.new_page()
    errors = []
    phone.on("pageerror", lambda e: errors.append(str(e)))
    phone.goto(rx.url)
    assert phone.locator("#file").get_attribute("accept") == "image/*,video/*"
    phone.click("#fallback summary")  # sending from the browser is folded away under the LocalSend steps
    assert "Current" in phone.locator("#opt-tip").inner_text()
    f = lambda name, data, mime="image/jpeg": {"name": name, "mimeType": mime, "buffer": data}  # noqa: E731

    phone.set_input_files("#file", [f("IMG_1.JPG", jpg()), f("IMG_2.MOV", mov(), "video/quicktime")])
    phone.wait_for_selector("#copies:not(.hide)")
    assert "smaller copies" in phone.locator("#copies-title").inner_text()
    assert not phone.is_visible("#pick") and not phone.is_visible("#progress")
    page.wait_for_selector(".ph-phone[data-phase=held]", timeout=10000)
    assert "picked 2" in page.locator(".ph-phone").inner_text()
    rx._sync_job()  # with the import page closed, a phone waiting for an answer keeps the import on
    assert not rx._background_over(time.time()) and "waiting for an answer" in rx.ctl.note
    assert rx.added == 0
    # choose again, now with the originals: they go straight through
    with phone.expect_file_chooser() as chooser:
        phone.click("#copies-again")
    chooser.value.set_files([f("IMG_1.HEIC", b"\x00\x00\x00\x18ftypheic" + b"\x03" * 4000, "image/heic"),
                             f("IMG_9.JPG", jpg(color=(1, 2, 3)))])
    phone.wait_for_selector("#alldone:not(.hide)", timeout=15000)
    assert not phone.is_visible("#copies") and rx.added == 2
    # copies again: the text now says they may well be the originals, and sending them works
    phone.set_input_files("#file", [f("IMG_4.JPG", jpg(color=(70, 7, 7)))])
    phone.wait_for_selector("#copies:not(.hide)")
    assert "Still" in phone.locator("#copies-title").inner_text()
    phone.click("#copies-send")
    phone.wait_for_function("() => /^3 photos and videos saved to the drive/.test(document.getElementById('fin-title').textContent)", timeout=15000)
    assert rx.added == 3
    # answered once: not asked again on this page
    phone.set_input_files("#file", [f("IMG_5.JPG", jpg(color=(7, 70, 7)))])
    phone.wait_for_function("() => /^4 photos and videos saved to the drive/.test(document.getElementById('fin-title').textContent)", timeout=15000)
    assert not errors and not page.errors, (errors, page.errors)
    ctx.close()


def test_nothing_is_held_when_the_files_dont_say(page):  # noqa: F811
    from familyphotos import server as srv_mod

    open_import(page)
    page.wait_for_selector(".ph-qr")
    rx = srv_mod.STATE.wifi
    ctx = page.context.browser.new_context(user_agent=IPHONE, viewport={"width": 390, "height": 844})
    phone = ctx.new_page()
    phone.goto(rx.url)
    phone.set_input_files("#file", [{"name": "saved.jpg", "mimeType": "image/jpeg", "buffer": jpg(make="", model="", software="")},
                                    {"name": "old.jpg", "mimeType": "image/jpeg", "buffer": jpg(model="iPhone 5", software="9.1", color=(3, 3, 90))}])
    phone.wait_for_selector("#alldone:not(.hide)", timeout=15000)
    assert rx.added == 2 and not phone.is_visible("#copies")
    ctx.close()
