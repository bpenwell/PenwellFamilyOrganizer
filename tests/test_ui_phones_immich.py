"""Whole albums with Immich, the first choice on the import page, with LocalSend beside it."""
import os
import socket
import time

from .manage_boxes import by_hand, open_import, open_tool
from .test_app import env  # noqa: F401
from .test_immich import Phone
from .test_localsend import _photos
from .test_ui_phones import page  # noqa: F401
from .test_ui_phones_localsend import _shot

GO_ON = "Open Immich on your phone to continue"


def _open(page):  # noqa: F811
    from familyphotos import server as srv_mod

    open_tool(page, "phones")
    page.wait_for_selector(".ph-type:has-text('http://')")
    return srv_mod.STATE.wifi


def test_immich_comes_first_and_the_page_counts_up(page, tmp_path, monkeypatch):  # noqa: F811
    from familyphotos import immich, phones

    rx = _open(page)
    first = page.locator(".ph-apps button").first
    assert "Whole albums" in first.inner_text() and "Recommended" in first.inner_text() and first.get_attribute("aria-pressed") == "true"
    said = page.locator(".ph-type").all_inner_texts()
    assert said == [f"http://{rx.ip}:{rx.immich.port}", "me@home", rx.immich.password]
    assert not page.is_visible(".ph-qr") and "Enable Backup" in page.inner_text(".ph-how") and "Free Up Space" in page.inner_text(".ph-do")
    assert "open Immich again. Keep it open while it sends" in page.inner_text(".ph-how") and page.is_visible(".ph-later")
    _shot(page, "pc-immich")
    for w in (900, 700, 400):
        page.set_viewport_size({"width": w, "height": 800})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), w
    page.set_viewport_size({"width": 1280, "height": 900})

    phone = Phone(rx)
    assert phone.sign_in(said[2])[0] == 201
    page.wait_for_selector(".ph-connected:has-text('Choose albums in Immich')")
    assert page.locator(".ph-how li.done").count() == 2
    by_hand(page)  # there and back: the other way in is still there
    assert "LocalSend" in page.inner_text(".ph-how") and not page.is_visible(".ph-type-box") and not page.is_visible(".ph-later")
    _shot(page, "pc-by-hand")
    page.click(".ph-apps [data-app=immich]")

    monkeypatch.setattr(immich.Immich, "QUIET", 4)
    check = phones.check_saved
    monkeypatch.setattr(phones, "check_saved", lambda *a, **k: (time.sleep(0.7), check(*a, **k))[1])  # a slow drive
    for f in _photos(tmp_path, 3):
        assert phone.send(f)[0] == 201
    page.wait_for_selector(".ph-line:has-text('3 photos from iPhone so far')")
    assert page.inner_text(".ph-numbers") == ""  # the title says it
    assert page.inner_text(".ph-phones-foot .ph-phone-state") == "Sending" and "saved" not in page.inner_text(".ph-phones-foot")  # the big line counts them
    assert "Keep Immich open" in page.inner_text(".ph-stay") and "shows how many are left" in page.get_attribute(".ph-stay .info-tip", "data-tip")
    assert page.locator(".bar:visible").count() == 1 and not page.is_visible("#workbar.on")
    _shot(page, "pc-immich-sending")
    page.wait_for_selector(".ph-finale", timeout=20000)
    assert "3" in page.inner_text(".ph-done-title") and "Stopped" not in page.inner_text(".ph-done-title")
    assert "free space" in page.get_attribute(".ph-next .info-tip", "data-tip") and "last batch" not in page.inner_text(".ph-finale")
    assert "Waiting for more photos" in page.inner_text(".ph-next") and GO_ON in page.inner_text(".ph-next") and "LocalSend" not in page.inner_text(".ph-finale")
    assert page.locator(".ph-more").count() == 0 and page.locator(".ph-check.ph-waits svg").count() == 1  # the import is still on: nothing to press for more
    page.wait_for_selector(".ph-finale .ph-see:not([disabled])")
    _shot(page, "pc-immich-done")
    assert phone.send(_photos(tmp_path, 1, 8400)[0])[0] == 201  # Immich is open again: it goes on by itself
    page.wait_for_selector(".ph-line:has-text('4 photos from iPhone so far')")
    page.wait_for_selector(".ph-done-title:has-text('4 photos saved')", timeout=20000)
    page.click(".ph-finish-now")
    page.wait_for_selector(".ph-more")  # it is off now, so this starts it again
    assert "4 photos saved" in page.inner_text(".ph-done-title") and page.locator(".ph-next").count() == 0 and not rx.on
    page.click(".ph-more")
    page.wait_for_selector(".ph-phones li")
    assert page.inner_text(".ph-phone-sent") == "4 photos saved"
    assert not page.errors, page.errors


def test_a_phone_that_stopped_sending_says_open_immich(page, tmp_path, monkeypatch):  # noqa: F811
    """Somebody leaves Immich in the middle of a photo: the page and the bottom bar say what to do, and it goes on by itself."""
    from familyphotos import immich

    rx = _open(page)
    monkeypatch.setattr(type(rx), "PHONE_STALE", 2)
    monkeypatch.setattr(immich.Immich, "QUIET", 4)
    phone = Phone(rx)
    assert phone.sign_in()[0] == 201
    files = _photos(tmp_path, 3)
    assert phone.send(files[0])[0] == 201
    with open(files[1], "rb") as f:
        body, h = phone.form(files[1], f.read())
    s = socket.create_connection((rx.ip, rx.immich.port), 5)
    s.sendall((f"POST /api/assets HTTP/1.1\r\nHost: {rx.ip}:{rx.immich.port}\r\nCookie: immich_access_token={phone.key}\r\n"
               f"Content-Type: {h['Content-Type']}\r\nContent-Length: {len(body)}\r\n\r\n").encode() + body[:len(body) // 2])
    page.wait_for_selector(f".ph-phone.stale .ph-line:has-text('{GO_ON}')", timeout=15000)
    assert not page.is_visible("#workbar.on") and page.locator(".bar:visible").count() == 1  # this page says it already
    page.wait_for_function("WORK.jobs.some((j) => j.phone && jobSegment(j).text.includes('open Immich on your phone to continue'))", timeout=12000)  # the bottom bar on any other page
    tip = page.locator(".ph-phone.stale .info-tip")
    assert "free space" in tip.get_attribute("data-tip") and "iCloud" in tip.get_attribute("data-tip")
    tip.click()
    page.wait_for_timeout(2000)  # the page looked again meanwhile: what somebody is reading stays open
    assert "show" in tip.get_attribute("class")
    _shot(page, "pc-immich-stopped")
    s.close()
    page.wait_for_selector(f".ph-finale .ph-next:has-text('Waiting for the rest'):has-text('{GO_ON}')", timeout=20000)
    assert page.inner_text(".ph-done-title").startswith("Stopped: 1 photo saved")
    _shot(page, "pc-immich-stopped-later")
    for f in files[1:]:  # Immich is open again
        assert phone.send(f)[0] == 201
    page.wait_for_selector(".ph-line:has-text('from iPhone so far')", timeout=8000)
    page.wait_for_selector(".ph-done-title:has-text('3 photos saved')", timeout=20000)
    assert "Stopped" not in page.inner_text(".ph-done-title")
    assert not page.errors, page.errors


def test_cancel_while_immich_sends_says_it_was_stopped(page, tmp_path):  # noqa: F811
    """Immich never says how many are left, so the page can't count them: it still wasn't all of it."""
    rx = _open(page)
    if rx.immich is None:
        page.click(".ph-apps [data-app=immich]")
    page.wait_for_selector(f".ph-type:has-text('{rx.ip}')")
    phone = Phone(rx)
    assert phone.sign_in(rx.immich.password)[0] == 201
    for f in _photos(tmp_path, 2):
        assert phone.send(f)[0] == 201
    page.wait_for_selector(".ph-cancel:visible")
    page.wait_for_function("document.querySelector('.ph-focus-view').textContent.includes('2')")
    page.click(".ph-cancel")
    page.wait_for_selector(".ph-finale.partly")
    said = page.inner_text(".ph-finale")
    assert page.inner_text(".ph-done-title") == "Stopped: 2 photos saved to your drive"
    assert "second copy" not in said and "read back" not in said
    assert page.locator(".ph-finale .ph-check").inner_text() == "!" and page.locator(".ph-flow:visible").count() == 0
    page.wait_for_selector(".ph-finale .ph-see:not([disabled])")
    _shot(page, "pc-immich-cancelled")
    assert not page.errors, page.errors


def test_photos_that_are_here_already_leave_no_empty_places(page, env, tmp_path, monkeypatch):  # noqa: F811
    """The first time, Immich sends whole albums: long runs of photos the drive has, with a new one here and there."""
    from familyphotos import immich

    rx = _open(page)
    monkeypatch.setattr(immich.Immich, "QUIET", 120)
    phone = Phone(rx)
    assert phone.sign_in()[0] == 201
    here = os.path.join(env, "Pictures", "2005 Lake Trip", "DSC0001.jpg")

    def copies(n):
        for _ in range(n):
            assert phone.send(here)[1]["status"] == "duplicate"

    copies(9)
    page.wait_for_selector(".ph-none-new:has-text('No new photos yet')", timeout=8000)
    assert page.locator(".ph-print-place").count() == 0 and not page.is_visible(".ph-prints")
    assert page.inner_text(".ph-numbers") == "9 already on your drive"
    _shot(page, "pc-immich-only-copies")
    for f in _photos(tmp_path, 2):
        assert phone.send(f)[1]["status"] == "created"
    page.wait_for_function("document.querySelectorAll('.ph-print').length === 2", timeout=8000)
    assert page.locator(".ph-print-place").count() == 2 and page.locator(".ph-none-new").count() == 0
    _shot(page, "pc-immich-two-new")
    # a long run of copies later the page is opened again: the new ones are still there to see
    copies(45)
    assert all(r["outcome"] == "dupe" for r in rx.status()["received"])
    page.goto(page.url.split("#")[0] + "#/photos")
    page.wait_for_selector("header.top .phones-btn")
    open_import(page)
    page.wait_for_function("document.querySelectorAll('.ph-print').length === 2", timeout=15000)
    assert page.locator(".ph-print-place").count() == 2
    assert not page.errors, page.errors


def test_the_page_says_when_no_phone_can_reach_this_computer(page, monkeypatch):  # noqa: F811
    from familyphotos import immich

    rx = _open(page)
    monkeypatch.setattr(immich.Immich, "deaf", lambda self: True)
    page.wait_for_selector(".ph-deaf:has-text('Close Hand-Down Drive and Immich')")
    _shot(page, "pc-immich-deaf")
    monkeypatch.setattr(immich.Immich, "deaf", lambda self: False)
    page.wait_for_selector(".ph-deaf", state="detached")
    assert rx.on and not page.errors, page.errors


def test_the_page_says_how_far_the_list_is_and_when_to_open_immich_again(page, monkeypatch):  # noqa: F811
    from familyphotos import homename, immich

    rx = _open(page)
    phone = Phone(rx)
    assert phone.sign_in()[0] == 201
    known = {"state": "working", "percent": 42, "eta": 720, "untold": False}
    status = immich.Immich.status
    monkeypatch.setattr(immich.Immich, "status", lambda self: {**status(self), "known": known, "home_url": f"http://{self.name_host}:53319"})
    page.wait_for_selector(".ph-known:has-text('Finding photos your phone can skip: 42%, about 12 min left')")
    assert "Enable Backup" in page.get_attribute(".ph-known .info-tip", "data-tip")
    _shot(page, "pc-immich-known")
    known.update(state="done", percent=100, eta=None, untold=True)
    page.wait_for_selector(".ph-known.now:has-text('Close Immich on your phone and open it again')")
    _shot(page, "pc-immich-known-again")
    known.update(untold=False)
    page.wait_for_selector(".ph-known", state="detached")
    page.click(".ph-add-phone")
    page.wait_for_selector(f".modal .ph-home-url:has-text('{homename.name_for(rx.immich.lib_id)}')")
    _shot(page, "pc-immich-home-name")
    page.set_viewport_size({"width": 400, "height": 800})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not page.errors, page.errors


def test_photos_on_the_drive_are_on_the_phones_list(page, env):  # noqa: F811
    """The whole app: signing in is enough, and Long tasks has it too."""
    from familyphotos import server as srv_mod

    from .test_immich import _sum

    rx = _open(page)
    phone = Phone(rx)
    assert phone.sign_in()[0] == 201
    phone.sync()
    assert _sum(os.path.join(env, "Pictures", "2005 Lake Trip", "DSC0001.jpg")) in phone.here
    rx.listing.thread.join(20)
    assert rx.listing.ctl.state == "done" and srv_mod.STATE.phone_sums is rx.listing
    row = next(t for t in srv_mod.tasks_overview()["tasks"] if t["key"] == "phonesums")
    assert (row["state"], row["left"]) == ("done", 0)
