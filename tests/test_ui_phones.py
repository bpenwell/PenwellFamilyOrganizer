"""Browser test for Import from phone: the start of the page, a memory card, the finish screen, and a phone sending."""
import http.client
import os
import shutil
import threading
import time

import pytest

from familyphotos import drives, phones
from familyphotos.catalog import Library

from .sample_drive import _img
from .test_app import env, scan  # noqa: F401  (fixture and helpers)
from .test_phones import IPHONE, _card, _req

if os.environ.get("FAMILYPHOTOS_REQUIRE_UI_TESTS"):
    import playwright.sync_api as playwright
else:
    playwright = pytest.importorskip("playwright.sync_api")


@pytest.fixture()
def page(env, tmp_path, monkeypatch):  # noqa: F811
    from familyphotos import server as srv_mod

    card = str(tmp_path / "card")
    d = _card(card)
    shutil.copy2(os.path.join(env, "Pictures", "2005 Lake Trip", "DSC0001.jpg"), os.path.join(d, "DSC0001.jpg"))
    monkeypatch.setenv("FAMILYPHOTOS_ROOTS", env + os.pathsep + card)
    monkeypatch.setenv("FAMILYPHOTOS_NO_UPDATE_CHECK", "1")
    monkeypatch.setenv("FAMILYPHOTOS_LAN_IP", "127.0.0.1")
    dr = next(x for x in drives.list_drives() if x["root"] == os.path.abspath(env))
    lib = Library.create(dr["root"], os.path.join(dr["root"], drives.LIB_DIR), "Test", dr["volume_id"], "drive")
    scan(lib)
    srv_mod.STATE.__init__()
    srv_mod.open_library(dr["volume_id"])
    srv = srv_mod.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    with playwright.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as e:
            if os.environ.get("FAMILYPHOTOS_REQUIRE_UI_TESTS"):
                raise
            pytest.skip(f"no browser: {e}")
        pg = browser.new_page(viewport={"width": 1280, "height": 900})
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.goto(url + "#/manage")
        pg.wait_for_selector(".tool-card")
        pg.errors = errors
        pg.drive = env
        yield pg
        browser.close()
    if srv_mod.STATE.wifi:
        srv_mod.STATE.wifi.stop("closed")
    srv.shutdown()
    srv.server_close()
    for job in (srv_mod.STATE.warmer, srv_mod.STATE.posters, srv_mod.STATE.looks, srv_mod.STATE.sharp):
        if job:
            job.stop.set()


SETUP = (".ph-qr", ".ph-how", ".ph-lead", ".ph-found", ".ph-help", ".ph-finish")


def test_import_from_a_card_sorts_them_and_shows_their_year(page):
    page.click(".tool-card[data-tool=phones]")
    page.wait_for_selector(".ph-qr")  # the phone is the way in; a card that's plugged in gets one line
    assert page.locator(".ph-found").inner_text().endswith("Found card. Import from it")
    page.click(".ph-found button")
    page.wait_for_selector(".ph-go", timeout=15000)
    assert "4 new" in page.locator(".ph-summary").inner_text()
    assert "already in your library" in page.locator(".ph-summary").inner_text()
    assert page.locator(".ph-tile img").count() >= 2
    page.click(".ph-where-box summary")
    page.fill(".ph-name", "Sam's camera")
    assert "Sam's camera" in page.locator(".ph-where").inner_text()
    page.click(".ph-go")
    page.wait_for_selector(".ph-done", timeout=30000)
    assert "4 photos and videos saved to your drive" in page.locator(".ph-done-title").inner_text()
    assert os.path.exists(os.path.join(page.drive, "Photos", "2024", "July", "IMG_0001.JPG"))
    assert not os.path.exists(os.path.join(page.drive, "From phones", "Sam's camera"))
    page.click(".ph-year:has-text('2024')")
    page.wait_for_selector(".chip:has-text('Year 2024')")
    page.wait_for_function("() => document.querySelectorAll('.cell').length >= 2")
    assert not page.errors, page.errors


def test_the_steps_show_at_once_and_a_noticed_phone_ticks_the_first(page):
    """Before the computer has answered anything the page is there: the steps, a place for the code, what to do."""
    from familyphotos import server as srv_mod

    held = []
    page.route("**/api/phones", lambda r: held.append(r))
    page.click(".tool-card[data-tool=phones]")
    page.wait_for_selector(".ph-flow li.now:has-text('Connect the phone')")
    assert page.locator(".ph-flow li").count() == 4 and page.locator(".ph-how li").count() == 3
    assert page.locator(".ph-qr-frame").is_visible() and page.locator(".ph-qr").count() == 0
    before = page.locator(".ph-qr-frame").bounding_box()
    held[0].continue_()
    page.unroute("**/api/phones")
    page.wait_for_selector(".ph-qr-frame.ready .ph-qr")
    assert page.locator(".ph-qr-frame").bounding_box() == before  # filled in where it stands
    for w in (900, 700, 400):
        page.set_viewport_size({"width": w, "height": 800})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), w
    srv_mod.STATE.wifi.localsend.seen = time.time()  # LocalSend was opened on a phone
    page.wait_for_selector(".ph-flow li.now:has-text('Pick photos')", timeout=8000)
    assert "is here!" in page.locator(".ph-wifi-status").inner_text() and page.locator(".ph-how li.done").count() == 2
    srv_mod.STATE.wifi.localsend.seen = 0  # a nap doesn't take the ticks back
    page.wait_for_timeout(2000)
    assert page.locator(".ph-how li.done").count() == 2
    assert not page.errors, page.errors


def test_a_card_put_in_and_taken_out(page, tmp_path):
    page.click(".tool-card[data-tool=phones]")
    page.wait_for_selector(".ph-found")
    dcim, away = str(tmp_path / "card" / "DCIM"), str(tmp_path / "card" / "elsewhere")
    os.rename(dcim, away)
    page.wait_for_selector(".ph-found", state="detached", timeout=10000)
    os.rename(away, dcim)
    page.click(".ph-found button", timeout=10000)
    page.wait_for_selector(".ph-go", timeout=15000)
    os.rename(dcim, away)
    page.wait_for_selector("#toast.on:has-text('taken out')", timeout=10000)
    page.wait_for_selector(".ph-qr")
    assert page.locator(".ph-found").count() == 0 and page.locator(".ph-go").count() == 0
    os.rename(away, dcim)
    page.click(".ph-found button", timeout=10000)  # opened again from the header, the page starts with the phone
    page.wait_for_selector(".ph-back")
    page.click("header.top .phones-btn")
    page.wait_for_selector(".ph-qr")
    assert not page.errors, page.errors


def test_header_button_and_wifi_import(page, tmp_path):
    from familyphotos import server as srv_mod

    page.goto(page.url.split("#")[0] + "#/photos")
    page.wait_for_selector("header.top .phones-btn")
    page.click("header.top .phones-btn")
    page.wait_for_selector(".ph-qr")
    url = page.locator(".ph-url").inner_text()
    assert url.startswith("http://127.0.0.1:")
    page.wait_for_function("() => { const i = document.querySelector('.ph-qr'); return i && i.complete && i.naturalWidth > 0; }")
    rx = srv_mod.STATE.wifi
    assert rx and rx.url == url
    # the phone sends a photo
    p = str(tmp_path / "IMG_7000.JPG")
    _img(p, (90, 10, 200), exif_date="2025:02:03 04:05:06")
    data = open(p, "rb").read()
    c = http.client.HTTPConnection(rx.ip, rx.port, timeout=10)
    c.request("POST", f"/{rx.token}/upload?name=IMG_7000.JPG&size={len(data)}&offset=0", body=data,
              headers={"Host": f"{rx.ip}:{rx.port}", "User-Agent": IPHONE})
    assert c.getresponse().status == 200
    page.wait_for_selector(".ph-recv :text('1 saved to your drive')", timeout=10000)
    assert "iPhone is here!" in page.locator(".ph-wifi-status").inner_text()
    page.click(".ph-finish")
    page.wait_for_selector(".ph-done")
    assert "1 photo or video saved to your drive" in page.locator(".ph-done-title").inner_text()
    assert not rx.on
    # sorted by itself into its year, and not left behind in From phones as well
    page.wait_for_selector(".ph-year:has-text('2025')", timeout=20000)
    found = [os.path.relpath(os.path.join(d, n), page.drive).replace(os.sep, "/") for d, _, names in os.walk(page.drive)
             for n in names if "IMG_7000" in n and "_PhotoLibrary" not in d]
    assert len(found) == 1 and "/2025/" in found[0] and not found[0].startswith("From phones/"), found
    assert not page.errors, page.errors


def test_an_import_under_way_takes_over_the_page(page):
    """Once the phone starts, the page shows only the workflow: the steps, and the step it's on, big."""
    import json

    from familyphotos import server as srv_mod

    page.click(".tool-card[data-tool=phones]")
    page.wait_for_selector(".ph-qr")
    rx = srv_mod.STATE.wifi
    _req(rx, "POST", f"/{rx.token}/state", json.dumps({"session": "s1", "phase": "preparing"}))
    page.wait_for_selector(".ph-focus-view .ph-phone[data-phase=preparing]", timeout=10000)
    text = page.locator(".ph-focus-view").inner_text()
    assert "iPhone is getting the photos ready to send" in text and "so far" in text and "Nothing is stuck" in text
    assert page.locator(".ph-flow li.now").inner_text().endswith("Pick photos")
    assert page.locator(".ph-flow li.done").count() == 1
    for gone in SETUP:
        assert not page.locator(gone).first.is_visible(), gone
    assert page.locator(".ph-glisten").is_visible() and page.locator(".ph-shimmer").is_visible()
    # sending: the bar moves, no list of file names
    _req(rx, "POST", f"/{rx.token}/state", json.dumps({"session": "s1", "phase": "sending", "total": 10, "sent": 4,
                                                       "bytes_total": 1000, "bytes_sent": 400}))
    page.wait_for_selector(".ph-focus-view .ph-phone[data-phase=sending]", timeout=10000)
    assert page.locator(".ph-flow li.now").inner_text().endswith("Saving to the drive")
    assert "Receiving 5 of 10" in page.locator(".ph-focus-view").inner_text()
    assert page.locator(".ph-recv-list").count() == 0
    assert not page.errors, page.errors


def test_every_stage_shows_the_steps_and_only_cancel(page):
    """From the first pick to the end: the four steps and Cancel, never the setup, the options or Finish."""
    import json

    from familyphotos import server as srv_mod

    page.click(".tool-card[data-tool=phones]")
    page.wait_for_selector(".ph-qr")
    rx = srv_mod.STATE.wifi

    def say(phase, **kw):
        assert _req(rx, "POST", f"/{rx.token}/state", json.dumps({"session": "s1", "phase": phase, **kw}))[0] == 200

    def workflow(phase, step):
        page.wait_for_selector(f".ph-focus-view .ph-phone[data-phase={phase}]", timeout=10000)
        assert page.locator(".ph-flow li").count() == 4
        assert page.locator(".ph-flow li.now").inner_text().endswith(step)
        for gone in SETUP:
            assert not any(x.is_visible() for x in page.locator(gone).all()), (phase, gone)
        assert [b.inner_text() for b in page.locator(".ph-body button").all() if b.is_visible()] == ["Cancel"], phase
        if os.environ.get("PHONE_SHOTS"):
            page.screenshot(path=os.path.join(os.environ["PHONE_SHOTS"], f"flow-{phase}.png"))

    say("choosing")
    workflow("choosing", "Pick photos")
    say("cancelled")  # the picker was closed without picking: back to the code
    page.wait_for_selector(".ph-qr:visible")
    assert not page.locator(".ph-cancel").is_visible()
    say("picker_failed")
    workflow("picker_failed", "Pick photos")
    say("preparing")
    workflow("preparing", "Pick photos")
    say("checking", total=10)
    workflow("checking", "Saving to the drive")
    say("held", total=10)
    workflow("held", "Saving to the drive")
    say("sending", total=10, sent=4, bytes_total=1000, bytes_sent=400)
    workflow("sending", "Saving to the drive")
    assert page.locator(".ph-qr-again").count() == 0
    rx.phones["s1"]["at"] -= 60  # gone quiet: the code to open the page again is right there
    page.wait_for_selector(".ph-phone.stale .ph-qr-again:visible", timeout=8000)
    say("stopped", unsent=6)
    workflow("stopped", "Saving to the drive")
    page.wait_for_function("() => document.querySelector('.ph-phone-stopped .ph-qr-again').naturalWidth > 0")
    assert not page.errors, page.errors


def test_cancel_before_anything_came_in_starts_over(page):
    import json

    from familyphotos import server as srv_mod

    page.click(".tool-card[data-tool=phones]")
    page.wait_for_selector(".ph-qr")
    rx = srv_mod.STATE.wifi
    _req(rx, "POST", f"/{rx.token}/state", json.dumps({"session": "s1", "phase": "preparing"}))
    page.click(".ph-cancel")
    page.wait_for_selector(".ph-qr:visible", timeout=10000)
    assert not rx.on and srv_mod.STATE.wifi is not rx and srv_mod.STATE.wifi.on
    assert page.locator(".ph-finale").count() == 0 and page.locator(".ph-flow li.now").inner_text().endswith("Connect the phone")
    assert not page.errors, page.errors


def test_wifi_import_goes_on_when_you_leave_the_page(page, tmp_path):
    """Leaving the import page keeps the phone sending; the bottom bar shows it, and a note says what came in."""
    import json

    from familyphotos import server as srv_mod

    page.click(".tool-card[data-tool=phones]")
    page.wait_for_selector(".ph-qr")
    rx = srv_mod.STATE.wifi
    rx.QUIET_ADD = 0.5

    def say(**kw):
        assert _req(rx, "POST", f"/{rx.token}/state", json.dumps({"session": "s1", **kw}))[0] == 200

    say(phase="sending", total=2, sent=0, bytes_total=1000, bytes_sent=300)
    page.wait_for_selector("#workbar.on :text('Importing from iPhone')", timeout=10000)
    assert not page.locator(".wb-import").is_visible()  # already there
    page.click("#tabs button[data-tab=photos]")
    page.wait_for_selector(".wb-import:visible", timeout=10000)
    text = page.locator("#workbar .wb-text").inner_text()
    assert "Importing from iPhone" in text and "1 of 2" in text and "30%" in text
    page.wait_for_timeout(2500)
    assert rx.on  # it used to turn off here
    # photos sent now still arrive
    for i in range(2):
        p = str(tmp_path / f"IMG_{7300 + i}.JPG")
        _img(p, (90, 100 * i, 200), exif_date="2025:02:03 04:05:06")
        data = open(p, "rb").read()
        assert _req(rx, "POST", f"/{rx.token}/upload?name=IMG_{7300 + i}.JPG&size={len(data)}&offset=0", data)[0] == 200
    page.click(".wb-import")
    page.wait_for_selector(".ph-focus-view .ph-phone[data-phase=sending]", timeout=10000)
    assert srv_mod.STATE.wifi is rx  # the same import, not a new code
    page.click("#tabs button[data-tab=photos]")
    say(phase="done", sent=2, bytes_sent=1000)
    page.wait_for_selector("#toast.on :text('See them')", timeout=20000)
    assert "2 photos and videos from your phone or card are in your library" in page.locator("#toast").inner_text()
    page.click("#toast .toast-act")
    page.wait_for_function("() => document.querySelectorAll('.cell').length === 2", timeout=10000)
    page.wait_for_function("() => !document.querySelector('#workbar.on')", timeout=10000)
    assert rx.in_library == 2
    assert not page.errors, page.errors


def test_phone_page_sends_many_with_progress_on_both_sides(page, tmp_path):
    """The phone page: 40 photos go 3 at a time, the phone reports its progress to the computer, the computer's
    side shows on the phone, and the photos reach the library without pressing Finish."""
    from familyphotos import server as srv_mod

    page.goto(page.url.split("#")[0] + "#/photos")
    page.wait_for_selector("header.top .phones-btn")
    page.click("header.top .phones-btn")
    page.wait_for_selector(".ph-qr")
    rx = srv_mod.STATE.wifi
    rx.QUIET_ADD = 1.0
    seen_parallel = []
    orig = rx.receive

    def counting(*a, **k):
        seen_parallel.append(len(rx.active) + 1)
        return orig(*a, **k)

    rx.receive = counting
    files = []
    for i in range(40):
        p = str(tmp_path / f"IMG_{7100 + i}.JPG")
        _img(p, ((i * 37) % 255, (i * 11) % 255, 90), exif_date="2025:03:04 05:06:07")
        files.append(p)
    ctx = page.context.browser.new_context(user_agent=IPHONE, viewport={"width": 390, "height": 844})
    phone = ctx.new_page()
    errors = []
    phone.on("pageerror", lambda e: errors.append(str(e)))
    phone.goto(rx.url)
    with phone.expect_file_chooser() as chooser:
        phone.click("#fallback summary")
        phone.click("#pick")  # the picker opens: the computer hears about it
    page.wait_for_selector(".ph-phone[data-phase=choosing]", timeout=10000)
    assert "choosing photos" in page.locator(".ph-phone").inner_text()
    chooser.value.set_files(files)
    phone.wait_for_selector("#alldone:not(.hide)", timeout=60000)
    assert phone.locator("#fin-title").inner_text() == "40 photos and videos saved to the drive"
    assert max(seen_parallel) >= 2  # more than one file on its way at once
    # the computer's side reaches the phone, and the photos reach the library while the import is still open
    phone.wait_for_function("() => /In the photo library/.test(document.getElementById('fin-line').textContent)", timeout=30000)
    # the computer's page turns into the finish screen by itself
    page.wait_for_selector(".ph-finale", timeout=10000)
    assert page.locator(".ph-done-title").inner_text() == "40 photos and videos saved to your drive"
    assert rx.on and rx.in_library == 40
    # nothing else on the phone: no list of 40 "Sent" rows, no bar, just the two next steps
    for gone in ("#list", "#progress", "#pick", "h1", "#retry", "#tips-again"):
        assert not phone.is_visible(gone), gone
    assert phone.locator("#finish-btn").inner_text() == "Done" and phone.locator("#fin-more").inner_text() == "Send more"
    phone.click("#finish-btn")
    assert phone.locator("#fin-title").inner_text() == "All done"
    assert "can remove its copies (about" in phone.locator("#fin-line").inner_text()
    assert not phone.is_visible("#pick") and not phone.is_visible("#progress") and not phone.is_visible("#fin-more")
    page.wait_for_timeout(2000)
    assert page.locator(".ph-done-title").inner_text() == "40 photos and videos saved to your drive"
    assert not errors, errors
    assert not page.errors, page.errors
    ctx.close()


def _open_wifi(page):
    page.goto(page.url.split("#")[0] + "#/photos")
    page.wait_for_selector("header.top .phones-btn")
    page.click("header.top .phones-btn")


def test_wifi_page_names_the_network_and_helps_when_no_phone_comes(page, monkeypatch):
    from familyphotos import server as srv_mod

    monkeypatch.setattr(phones.NET, "get", lambda ip: {"name": "Sample Wi-Fi", "wifi": True, "public": True})
    monkeypatch.setattr(phones.WifiReceiver, "FIREWALL_HINT_AFTER", 3)
    _open_wifi(page)
    page.wait_for_selector(".ph-qr")
    assert "Sample Wi-Fi" in page.locator(".ph-how").inner_text()
    assert "Watching for your phone" in page.locator(".ph-none").inner_text()
    assert not page.is_visible(".ph-help-body")
    page.wait_for_selector(".ph-help-body", timeout=10000)  # nobody came: the help opens by itself
    text = page.locator(".ph-help-body").inner_text()
    for part in ("Same Wi-Fi", "Sample Wi-Fi", "Local Network", "Guest", "VPN", "hotspot", "Public"):
        assert part in text
    url = srv_mod.STATE.wifi.url
    page.click(".ph-help .ph-check")
    page.wait_for_selector(":text('The code is still good')")
    assert srv_mod.STATE.wifi.url == url
    page.click(".ph-help summary")  # closed by hand: it stays closed
    page.wait_for_timeout(2500)
    assert not page.is_visible(".ph-help-body")
    srv_mod.STATE.wifi.ip = "192.168.7.7"  # the computer moved to another Wi-Fi: a new code by itself
    page.wait_for_function("u => { const e = document.querySelector('.ph-url'); return e && e.dataset.url && e.dataset.url !== u; }", arg=url, timeout=10000)
    _req(srv_mod.STATE.wifi, "GET", f"/{srv_mod.STATE.wifi.token}/")
    page.wait_for_selector(".ph-connected", timeout=10000)
    assert page.locator(".ph-how li.done").count() == 1 and page.locator(".ph-flow li.now").inner_text().endswith("Pick photos")
    assert not page.errors, page.errors


def test_wifi_page_without_a_network_offers_try_again(page, monkeypatch):
    real = phones.lan_ips
    monkeypatch.setattr(phones, "lan_ips", lambda: [])
    _open_wifi(page)
    page.wait_for_selector(".ph-nostart")
    assert "same Wi-Fi" in page.locator(".ph-nostart").inner_text()
    monkeypatch.setattr(phones, "lan_ips", real)
    page.click(".ph-retry")
    page.wait_for_selector(".ph-qr")
    assert not page.errors, page.errors


def test_phone_page_says_when_it_is_off_the_wifi_and_carries_on(page, tmp_path):
    from familyphotos import server as srv_mod

    _open_wifi(page)
    page.wait_for_selector(".ph-qr")
    rx = srv_mod.STATE.wifi
    p = str(tmp_path / "IMG_7300.JPG")
    _img(p, (20, 120, 90), exif_date="2025:03:04 05:06:07")
    ctx = page.context.browser.new_context(user_agent=IPHONE, viewport={"width": 390, "height": 844})
    phone = ctx.new_page()
    phone.goto(rx.url)
    assert not phone.is_visible("#lost")
    ctx.set_offline(True)
    phone.set_input_files("#file", [p])
    phone.wait_for_selector("#lost:not(.hide)", timeout=15000)
    assert "same Wi-Fi" in phone.locator("#lost").inner_text()
    phone.click("#lost-retry")
    phone.wait_for_function("() => /Still can/.test(document.getElementById('lost-note').textContent)")
    ctx.set_offline(False)
    phone.wait_for_selector("#fin-title:text('1 photo saved to the drive')", timeout=60000)
    assert not phone.is_visible("#lost")
    ctx.close()
