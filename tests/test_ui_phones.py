"""Browser test for Import from phone: by cable (a memory card here), the Done screen, Organize these, and Wi-Fi."""
import http.client
import os
import shutil
import threading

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


def test_import_from_a_card_then_organize_these(page):
    page.click(".tool-card[data-tool=phones]")
    page.wait_for_selector(".ph-qr")  # Wi-Fi is the way in; the card is under "Other ways"
    assert not page.locator(".ph-choice[data-mode=cable]").is_visible()
    assert "Found" in page.locator(".ph-found").inner_text()
    page.click(".ph-other summary")
    assert page.locator(".ph-choice").count() == 2
    page.click(".ph-choice[data-mode=cable]")
    page.wait_for_selector(".ph-go", timeout=15000)  # the only card is picked and read by itself
    assert "4 new" in page.locator(".ph-summary").inner_text()
    assert "already in your library" in page.locator(".ph-summary").inner_text()
    assert page.locator(".ph-tile img").count() >= 2
    page.click(".ph-where-box summary")
    page.fill(".ph-name", "Sam's camera")
    assert "Sam's camera" in page.locator(".ph-where").inner_text()
    page.click(".ph-go")
    page.wait_for_selector(".ph-done", timeout=30000)
    assert "4 photos and videos added" in page.locator(".ph-done-title").inner_text()
    assert os.path.exists(os.path.join(page.drive, "From phones", "Sam's camera", "2024-07", "IMG_0001.JPG"))
    page.click(".ph-organize")
    page.wait_for_selector(".org-preset")
    assert page.locator("input[name=org-scope][value=folder]").is_checked()
    assert page.locator(".org-folder").input_value() == "From phones/Sam's camera"
    page.click(".org-go")
    page.wait_for_selector(".org-apply")
    assert "From phones/Sam's camera/2024-07/IMG_0001.JPG" in page.locator(".org-moves").text_content()
    assert "Pictures/" not in page.locator(".org-moves").text_content()
    assert not page.errors, page.errors


def test_header_button_and_wifi_import(page, tmp_path):
    from familyphotos import server as srv_mod

    page.goto(page.url.split("#")[0] + "#/photos")
    page.wait_for_selector("header.top .phones-btn")
    page.click("header.top .phones-btn")
    page.wait_for_selector(".ph-choice[data-mode=wifi]")
    page.click(".ph-choice[data-mode=wifi]")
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
    page.wait_for_selector(".ph-recv :text('1 received')", timeout=10000)
    assert "iPhone connected" in page.locator(".ph-wifi-status").inner_text()
    page.click(".ph-finish")
    page.wait_for_selector(".ph-done")
    assert "1 photo or video added" in page.locator(".ph-done-title").inner_text()
    assert not rx.on
    assert os.path.exists(os.path.join(page.drive, "From phones", "iPhone", "2025-02", "IMG_7000.JPG"))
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
    assert "iPhone is getting the photos ready to send" in text and "so far" in text and "Please be patient" in text
    assert page.locator(".ph-flow li.now").inner_text().endswith("Phone gets them ready")
    assert page.locator(".ph-flow li.done").count() == 1
    for gone in (".ph-qr", ".ph-head", ".ph-choices", ".ph-finish", ".ph-steplist"):
        assert not page.locator(gone).first.is_visible(), gone
    assert page.locator(".ph-glisten").is_visible() and page.locator(".ph-shimmer").is_visible()
    # sending: the bar moves, no list of file names
    _req(rx, "POST", f"/{rx.token}/state", json.dumps({"session": "s1", "phase": "sending", "total": 10, "sent": 4,
                                                       "bytes_total": 1000, "bytes_sent": 400}))
    page.wait_for_selector(".ph-focus-view .ph-phone[data-phase=sending]", timeout=10000)
    assert page.locator(".ph-flow li.now").inner_text().endswith("Sending")
    assert "Receiving 5 of 10" in page.locator(".ph-focus-view").inner_text()
    assert page.locator(".ph-recv-list").count() == 0
    assert not page.errors, page.errors


SETUP = (".ph-qr", ".ph-head", ".ph-choices", ".ph-other", ".ph-steplist", ".ph-tip", ".ph-finish")


def test_every_stage_shows_the_steps_and_only_cancel(page):
    """From the first pick to the end: the five steps and Cancel, never the setup, the options or Finish."""
    import json

    from familyphotos import server as srv_mod

    page.click(".tool-card[data-tool=phones]")
    page.wait_for_selector(".ph-qr")
    rx = srv_mod.STATE.wifi

    def say(phase, **kw):
        assert _req(rx, "POST", f"/{rx.token}/state", json.dumps({"session": "s1", "phase": phase, **kw}))[0] == 200

    def workflow(phase, step):
        page.wait_for_selector(f".ph-focus-view .ph-phone[data-phase={phase}]", timeout=10000)
        assert page.locator(".ph-flow li").count() == 5
        assert page.locator(".ph-flow li.now").inner_text().endswith(step)
        for gone in SETUP:
            assert not any(x.is_visible() for x in page.locator(gone).all()), (phase, gone)
        assert [b.inner_text() for b in page.locator(".ph-body button").all() if b.is_visible()] == ["Cancel"], phase
        if os.environ.get("PHONE_SHOTS"):
            page.screenshot(path=os.path.join(os.environ["PHONE_SHOTS"], f"flow-{phase}.png"))

    say("choosing")
    workflow("choosing", "Pick on the phone")
    say("cancelled")  # the picker was closed without picking: back to the code
    page.wait_for_selector(".ph-qr:visible")
    assert not page.locator(".ph-cancel").is_visible()
    say("picker_failed")
    workflow("picker_failed", "Pick on the phone")
    say("preparing")
    workflow("preparing", "Phone gets them ready")
    say("checking", total=10)
    workflow("checking", "Sending")
    say("held", total=10)
    workflow("held", "Sending")
    say("sending", total=10, sent=4, bytes_total=1000, bytes_sent=400)
    workflow("sending", "Sending")
    assert page.locator(".ph-qr-again").count() == 0
    rx.phones["s1"]["at"] -= 60  # gone quiet: the code to open the page again is right there
    page.wait_for_selector(".ph-phone.stale .ph-qr-again:visible", timeout=8000)
    say("stopped", unsent=6)
    workflow("stopped", "Sending")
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
    assert page.locator(".ph-finale").count() == 0 and not page.locator(".ph-flow").is_visible()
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
    assert "2 photos and videos added" in page.locator("#toast").inner_text()
    page.click("#toast .toast-act")
    page.wait_for_function("() => document.querySelectorAll('.cell').length === 2", timeout=10000)
    page.wait_for_function("() => !document.querySelector('#workbar.on')", timeout=10000)
    assert rx.in_library == 2
    assert not page.errors, page.errors


def test_stuck_iphone_can_be_reconnected_from_the_page(page, monkeypatch):
    from familyphotos import phones

    dev = {"name": "Apple iPhone", "apple": True, "state": "locked", "title": "Locked", "message": phones.IPHONE_LOCKED,
           "stuck": True, "path": "", "pnp_id": "USB\\VID_05AC&PID_12A8\\0001", "serial": "", "storages": []}
    monkeypatch.setattr(phones, "usb_devices", lambda: ([dev], None))
    monkeypatch.setattr(phones.USB, "devices", [dev])
    asked = []
    monkeypatch.setattr(phones, "reconnect", lambda d: asked.append(d) or "Reconnected. Keep the phone unlocked.")
    page.click(".tool-card[data-tool=phones]")
    page.wait_for_selector(".ph-qr")
    page.click(".ph-other summary")
    page.click(".ph-choice[data-mode=cable]")
    page.wait_for_selector(".ph-waiting[data-state=locked]")
    assert "Reconnect it for me" in page.locator(".ph-waiting").inner_text()
    assert "Use Wi-Fi instead" in page.locator(".ph-stuck").inner_text()
    page.click(".ph-reconnect-btn")
    page.wait_for_selector(".ph-reconnect :text('Reconnected')")
    assert asked and asked[0]["pnp_id"] == dev["pnp_id"]
    assert not page.errors, page.errors


def test_phone_page_sends_many_with_progress_on_both_sides(page, tmp_path):
    """The phone page: 40 photos go 3 at a time, the phone reports its progress to the computer, the computer's
    side shows on the phone, and the photos reach the library without pressing Finish."""
    from familyphotos import server as srv_mod

    page.goto(page.url.split("#")[0] + "#/photos")
    page.wait_for_selector("header.top .phones-btn")
    page.click("header.top .phones-btn")
    page.wait_for_selector(".ph-choice[data-mode=wifi]")
    page.click(".ph-choice[data-mode=wifi]")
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
        phone.click("#pick")  # the picker opens: the computer hears about it
    page.wait_for_selector(".ph-phone[data-phase=choosing]", timeout=10000)
    assert "choosing photos" in page.locator(".ph-phone").inner_text()
    chooser.value.set_files(files)
    phone.wait_for_selector("#alldone:not(.hide)", timeout=60000)
    assert phone.locator("#fin-title").inner_text() == "40 photos and videos sent"
    assert max(seen_parallel) >= 2  # more than one file on its way at once
    # the computer's side reaches the phone, and the photos reach the library while the import is still open
    phone.wait_for_function("() => /In the photo library/.test(document.getElementById('fin-line').textContent)", timeout=30000)
    # the computer's page turns into the finish screen by itself
    page.wait_for_selector(".ph-finale", timeout=10000)
    assert page.locator(".ph-done-title").inner_text() == "40 photos and videos added"
    assert rx.on and rx.in_library == 40
    # nothing else on the phone: no list of 40 "Sent" rows, no bar, just the two next steps
    for gone in ("#list", "#progress", "#pick", "h1", "#retry", "#tips-again"):
        assert not phone.is_visible(gone), gone
    assert phone.locator("#finish-btn").inner_text() == "Done" and phone.locator("#fin-more").inner_text() == "Send more"
    phone.click("#finish-btn")
    assert phone.locator("#fin-title").inner_text() == "All done"
    assert "Close this tab to free about" in phone.locator("#fin-line").inner_text()
    assert not phone.is_visible("#pick") and not phone.is_visible("#progress") and not phone.is_visible("#fin-more")
    page.wait_for_timeout(2000)
    assert page.locator(".ph-done-title").inner_text() == "40 photos and videos added"
    assert not errors, errors
    assert not page.errors, page.errors
    ctx.close()


ANDROID = "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Mobile Safari/537.36"


def test_whole_years_on_the_phone_page(page, tmp_path):
    """iPhone: years the Shortcut counted are ticked on the phone page; Android: years from a whole folder."""
    from familyphotos import server as srv_mod

    page.click("header.top .phones-btn")
    page.click(".ph-choice[data-mode=wifi]")
    page.wait_for_selector(".ph-qr")
    rx = srv_mod.STATE.wifi
    # an empty "Hand-Down Drive" shortcut: Shortcuts comes back (x-success) but the computer never heard from it
    ctx = page.context.browser.new_context(user_agent=IPHONE, viewport={"width": 390, "height": 844})
    phone = ctx.new_page()
    phone.goto(rx.url)
    phone.wait_for_selector("#years-ios:not([hidden])")
    phone.evaluate("localStorage.setItem('ks-ran', String(Date.now() - 3000))")
    phone.goto("about:blank")
    phone.goto(rx.url + "#shortcut-ran")
    phone.wait_for_selector("#years-missing:visible", timeout=8000)
    assert "probably empty" in phone.locator("#years-missing").inner_text()
    assert "Build the iPhone shortcut" in phone.locator("#years-first").inner_text()
    ctx.close()
    page.click(".ph-build summary")
    assert "Hand-Down Drive (exactly)" in page.locator(".ph-build").inner_text()
    phones.SHORTCUT_URL = "https://www.icloud.com/shortcuts/0123456789abcdef"
    ctx = page.context.browser.new_context(user_agent=IPHONE, viewport={"width": 390, "height": 844})
    phone = ctx.new_page()
    phone.goto(rx.url)
    phone.wait_for_selector("#years-add:visible")
    assert phone.locator("#years-add").get_attribute("href") == phones.SHORTCUT_URL
    assert phone.locator("#years-count").inner_text() == "2. Count my photos by year"
    rx.shortcut_job("iPhone")  # the shortcut ran once and counted: it's installed and built
    rx.add_count(2022, 1)
    phone.wait_for_selector("#years-add", state="hidden")
    ctx.close()
    phones.SHORTCUT_URL = ""
    rx.add_count(2024, 3)
    rx.add_count(2023, 5)
    ctx = page.context.browser.new_context(user_agent=IPHONE, viewport={"width": 390, "height": 844})
    phone = ctx.new_page()
    errors = []
    phone.on("pageerror", lambda e: errors.append(str(e)))
    phone.goto(rx.url)
    phone.wait_for_selector("#years-ios .years li")
    assert "2024" in phone.locator(".years").inner_text() and "5 photos and videos" in phone.locator(".years").inner_text()
    phone.route("shortcuts://**", lambda r: r.abort())
    phone.locator(".years input").first.check()
    assert phone.locator("#years-body .big").inner_text() == "Send 3 photos and videos"
    phone.locator("#years-body .big").click()
    phone.wait_for_function("() => document.querySelector('#years-body .big') && /Getting ready|Send/.test(document.querySelector('#years-body .big').textContent)")
    for _ in range(50):
        if rx.years_plan:
            break
        phone.wait_for_timeout(100)
    assert rx.years_plan["years"] == [2024] and rx.years_plan["total"] == 3
    assert rx.shortcut_job("iPhone")["do"] == "send"  # the Shortcut starts
    rx._plan_step("sent", "IMG_1.HEIC")
    phone.wait_for_selector("#years-body :text('Sending 2 of 3')", timeout=10000)
    page.wait_for_selector(".ph-phone[data-phase=sending]:has-text('Years 2024')", timeout=10000)
    assert not errors, errors
    ctx.close()

    # Android: the Camera folder, grouped by year from the file names
    cam = tmp_path / "DCIM" / "Camera"
    cam.mkdir(parents=True)
    for name, d in (("IMG_20230105_101010.jpg", "2023:01:05 10:10:10"), ("PXL_20240607_080808.jpg", "2024:06:07 08:08:08"),
                    ("IMG_20240608_090909.jpg", "2024:06:08 09:09:09")):
        _img(str(cam / name), (len(name) * 5 % 255, 30, 60), exif_date=d)
    (cam / ".thumbnails").mkdir()
    _img(str(cam / ".thumbnails" / "x.jpg"), (1, 2, 3))
    ctx = page.context.browser.new_context(user_agent=ANDROID, viewport={"width": 412, "height": 900})
    phone = ctx.new_page()
    phone.on("pageerror", lambda e: errors.append(str(e)))
    phone.goto(rx.url)
    phone.wait_for_selector("#years-folder:not([hidden])")
    phone.set_input_files("#folder", str(cam))
    phone.wait_for_selector("#folder-body .years li")
    txt = phone.locator("#folder-body .years").inner_text()
    assert "2024" in txt and "2 new" in txt and "2023" in txt and "1 new" in txt
    phone.locator("#folder-body .years input").first.check()
    phone.locator("#folder-body .big").click()
    phone.wait_for_selector("#alldone:not(.hide)", timeout=15000)
    assert rx.added == 2
    assert os.path.exists(os.path.join(page.drive, "From phones", "Android phone", "2024-06", "PXL_20240607_080808.jpg"))
    assert not errors, errors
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
    assert "Sample Wi-Fi" in page.locator(".ph-join").inner_text()
    assert "Waiting for your phone" in page.locator(".ph-none").inner_text()
    assert not page.is_visible(".ph-help-body")
    page.wait_for_selector(".ph-help-body", timeout=10000)  # nobody came: the help opens by itself
    text = page.locator(".ph-help-body").inner_text()
    for part in ("same Wi-Fi", "Sample Wi-Fi", "Guest", "VPN", "hotspot", "Public"):
        assert part in text
    url = srv_mod.STATE.wifi.url
    page.click(".ph-help .ph-check")
    page.wait_for_selector(":text('The code is still good')")
    assert srv_mod.STATE.wifi.url == url
    page.click(".ph-help summary")  # closed by hand: it stays closed
    page.wait_for_timeout(2500)
    assert not page.is_visible(".ph-help-body")
    srv_mod.STATE.wifi.ip = "192.168.7.7"  # the computer moved to another Wi-Fi: a new code by itself
    page.wait_for_function("u => { const e = document.querySelector('.ph-url'); return e && e.textContent !== u; }", arg=url, timeout=10000)
    _req(srv_mod.STATE.wifi, "GET", f"/{srv_mod.STATE.wifi.token}/")
    page.wait_for_selector(".ph-connected", timeout=10000)
    assert not page.is_visible(".ph-help")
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
    phone.wait_for_selector("#fin-title:text('1 photo sent')", timeout=60000)
    assert not phone.is_visible("#lost")
    ctx.close()
