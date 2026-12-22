"""Browser test for Import from phone while it's under way: both screens show the workflow, and Cancel is heard."""
import json
import os
import time

import pytest

from .test_app import env  # noqa: F401  (fixture)
from .test_phones import IPHONE, _req
from .test_ui_phones import page  # noqa: F401  (fixture)
from .test_ui_phones_edges import _photos

SHOTS = os.environ.get("PHONE_SHOTS")
PHONE_SETUP = ("h1", "#pick", "#ls-card", "#ls-or", "#opt-tip", "#batch-tip", "#tips-again", "#years-count", "#tips-ios", "#pickfail")


def shot(pg, name):
    if SHOTS:
        pg.screenshot(path=os.path.join(SHOTS, f"{name}.png"))


@pytest.fixture()
def pair(page):  # noqa: F811
    from familyphotos import server as srv_mod

    page.click(".tool-card[data-tool=phones]")
    page.wait_for_selector(".ph-qr")
    rx = srv_mod.STATE.wifi
    rx.GOODBYE = 6  # slow test machines
    ctx = page.context.browser.new_context(user_agent=IPHONE, viewport={"width": 390, "height": 844})
    phone = ctx.new_page()
    phone.errors = []
    phone.on("pageerror", lambda e: phone.errors.append(str(e)))
    phone.goto(rx.url)
    yield page, phone, rx
    assert not page.errors and not phone.errors, (page.errors, phone.errors)
    ctx.close()


def say(rx, phase, **kw):
    assert _req(rx, "POST", f"/{rx.token}/state", json.dumps({"session": "s1", "phase": phase, **kw}))[0] == 200


def only_the_step(phone, step):
    phone.wait_for_selector(f".step:visible:has-text('{step}')", timeout=8000)
    for gone in PHONE_SETUP:
        assert not phone.is_visible(gone), gone


def cancelled(page, phone):  # noqa: F811
    page.click(".ph-cancel")
    phone.wait_for_selector("#fin-title:text('The import was cancelled on the computer')", timeout=10000)
    assert phone.locator("#fin-line").inner_text() == "Nothing was sent."
    assert [b.inner_text() for b in phone.locator("button").all() if b.is_visible()] == ["Done"]
    page.wait_for_selector(".ph-qr:visible", timeout=10000)


def test_phone_shows_only_its_step_and_hears_cancel(pair):
    page, phone, rx = pair  # noqa: F811
    phone.evaluate("() => document.dispatchEvent(new Event('visibilitychange'))")  # back from another app, nothing picked
    page.wait_for_timeout(2000)
    assert page.locator(".ph-qr").is_visible()
    with phone.expect_file_chooser():
        phone.click("#pick")
    only_the_step(phone, "Step 1 of 5")
    phone.evaluate("() => { pickOpened -= 30000; }")
    only_the_step(phone, "Step 2 of 5")
    shot(phone, "phone-preparing")
    assert phone.locator("#wait-again").is_visible()  # a picker closed without a word isn't a dead end
    page.wait_for_selector(".ph-phone[data-phase=preparing]")
    cancelled(page, phone)
    shot(phone, "phone-cancelled")


def test_cancel_while_the_phone_asks_about_copies(pair, tmp_path):
    page, phone, rx = pair  # noqa: F811
    phone.evaluate("() => { findCopies = async () => ({ photos: 1, videos: 0 }); }")
    phone.set_input_files("#file", _photos(tmp_path, 2))
    phone.wait_for_selector("#copies:visible")
    only_the_step(phone, "Step 3 of 5")
    page.wait_for_selector(".ph-phone[data-phase=held]")
    cancelled(page, phone)


def test_closing_the_picker_after_the_copies_question_starts_over(pair, tmp_path):
    page, phone, rx = pair  # noqa: F811
    phone.evaluate("() => { findCopies = async () => ({ photos: 1, videos: 0 }); }")
    phone.set_input_files("#file", _photos(tmp_path, 2))
    phone.wait_for_selector("#copies:visible")
    with phone.expect_file_chooser():
        phone.click("#copies-again")
    phone.evaluate("() => document.getElementById('file').dispatchEvent(new Event('cancel'))")
    phone.wait_for_selector("#pick:visible")
    assert phone.locator("#pick").inner_text() == "Choose photos and videos" and phone.is_visible("#years")
    page.wait_for_selector(".ph-qr:visible")


def test_a_stopped_phone_hears_cancel(pair):
    page, phone, rx = pair  # noqa: F811
    phone.evaluate("""() => { const f = new File(['x'], 'IMG_1.JPG'); const q = { file: f, state: 'stopped', sent: 0 };
      row(q); queue.push(q); setPhase('stopped'); draw(); }""")
    phone.wait_for_selector("#retry:visible")
    page.wait_for_selector(".ph-phone-stopped")
    page.click(".ph-cancel")
    phone.wait_for_selector("#fin-line:has-text('cancelled on the computer')", timeout=10000)
    assert not phone.is_visible("#retry")


def test_whole_years_are_a_workflow_too(pair):
    page, phone, rx = pair  # noqa: F811
    rx.add_count(2020, 3)
    rx.pick_years([2020])
    page.wait_for_selector(".ph-phone[data-phase=preparing] :text('years 2020')", timeout=8000)
    assert not page.locator(".ph-qr").is_visible()
    rx.shortcut_job("iPhone")
    rx._plan_step("sent", "IMG_1.HEIC")
    only_the_step(phone, "Step 3 of 5")
    assert "Sending 2 of 3" in phone.locator("#years-body").inner_text()
    shot(phone, "phone-years")
    page.wait_for_selector(".ph-phone[data-phase=sending]")
    page.click(".ph-cancel")
    phone.wait_for_selector("#fin-title:text('Stopped: 1 of 3 sent')", timeout=10000)
    assert "cancelled on the computer" in phone.locator("#fin-line").inner_text()


def test_a_sending_phone_comes_before_the_cable_page(pair):
    page, phone, rx = pair  # noqa: F811
    say(rx, "cancelled")  # the code was scanned
    page.click(".ph-other summary")
    page.click(".ph-choice[data-mode=cable]")
    page.wait_for_selector(".ph-go", timeout=15000)
    say(rx, "sending", total=5, sent=1)
    page.wait_for_selector(".ph-phone[data-phase=sending]", timeout=10000)
    assert page.locator(".ph-go").count() == 0 and page.locator(".ph-cancel").is_visible()


def test_reasons_dead_codes_and_turning_off(pair):
    page, phone, rx = pair  # noqa: F811
    rx.received.append({"name": "IMG_1.JPG", "outcome": "added", "path": "x"})
    rx.added = 1
    rx.errors.append({"name": "IMG_2.JPG", "error": "It couldn't be read."})
    say(rx, "stopped", total=3, sent=1, failed=1, unsent=1)
    page.wait_for_selector(".ph-reasons:visible :text('IMG_2.JPG')", timeout=8000)
    assert not page.locator(".ph-roam").is_visible() and page.locator(".ph-qr-again").is_visible()
    real, rx.net_state = rx.net_state, lambda ips=None: "changed"  # this code is dead now
    page.wait_for_selector(".ph-net .ph-check:visible", timeout=8000)
    assert page.locator(".ph-qr-again").count() == 0 and "scan the code again" not in page.locator(".ph-phone").inner_text()
    rx.net_state = real


def test_turned_off_with_nothing_received_shows_no_dead_code(pair):
    page, phone, rx = pair  # noqa: F811
    assert not page.locator(".ph-finish").is_visible()  # nothing to finish yet
    say(rx, "preparing")
    page.wait_for_selector(".ph-phone[data-phase=preparing]")
    rx.stop("idle")
    page.wait_for_selector(".ph-off", timeout=8000)
    assert page.locator(".ph-qr").count() == 0 and page.locator(".ph-flow").count() == 0
    page.click(".ph-off button")
    page.wait_for_selector(".ph-qr:visible")


def test_drive_pulled_out_before_the_last_photos_are_added(pair):
    page, phone, rx = pair  # noqa: F811
    lib_dir = rx.lib.lib_dir
    say(rx, "sending", total=1)
    page.wait_for_selector(".ph-phone[data-phase=sending]")
    rx.added = rx.unscanned = 1
    rx.last_upload = time.time() - 60
    real = os.path.isdir
    from familyphotos import phones

    class Path:
        def __getattr__(self, k):
            return getattr(os.path, k) if k != "isdir" else (lambda p: p != lib_dir and real(p))

    class Os:
        path = Path()

        def __getattr__(self, k):
            return getattr(os, k)

    old, phones.os = phones.os, Os()
    try:
        say(rx, "done", sent=1)
        page.wait_for_selector(".ph-trouble .ph-warn:visible", timeout=10000)
        assert not page.locator(".ph-cancel").is_visible()
    finally:
        phones.os = old
        rx.added = rx.unscanned = 0


def test_a_failed_pick_shows_in_the_bottom_bar(pair):
    page, phone, rx = pair  # noqa: F811
    say(rx, "picker_failed")
    page.wait_for_selector(".ph-phone[data-phase=picker_failed] .ph-qr-again", timeout=8000)
    page.click("#tabs button[data-tab=photos]")
    page.wait_for_selector("#workbar.on :text(\"couldn't hand over\")", timeout=10000)
    page.click(".wb-import")
    page.wait_for_selector(".ph-phone[data-phase=picker_failed]")
