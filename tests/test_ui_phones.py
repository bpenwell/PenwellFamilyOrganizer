"""Browser test for Import from phone: by cable (a memory card here), the Done screen, Organize these, and Wi-Fi."""
import http.client
import os
import shutil
import threading

import pytest

from familyphotos import drives
from familyphotos.catalog import Library

from .sample_drive import _img
from .test_app import env, scan  # noqa: F401  (fixture and helpers)
from .test_phones import IPHONE, _card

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
    page.wait_for_selector(".ph-choice[data-mode=cable]")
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
    assert "From phones/Sam's camera/2024-07/IMG_0001.JPG" in page.locator(".org-moves").inner_text()
    assert "Pictures/" not in page.locator(".org-moves").inner_text()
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
    phone.wait_for_selector(".done", timeout=60000)
    assert "Done" in phone.locator("#summary").inner_text()
    assert "40 sent to the computer" in phone.locator("#detail").inner_text()
    assert max(seen_parallel) >= 2  # more than one file on its way at once
    # the computer's side reaches the phone, and the photos reach the library while the import is still open
    phone.wait_for_function("() => /40 in the photo library/.test(document.getElementById('pc').textContent)", timeout=30000)
    page.wait_for_selector(".ph-phone[data-phase=done]", timeout=10000)
    assert "finished: 40 sent" in page.locator(".ph-phone").inner_text()
    page.wait_for_selector(".ph-inlib", timeout=10000)
    assert rx.on and rx.in_library == 40
    assert not errors, errors
    assert not page.errors, page.errors
    ctx.close()


def test_cable_import_by_year(page):
    from datetime import datetime

    d = os.path.join(os.path.dirname(page.drive), "card", "DCIM", "100APPLE")
    _img(os.path.join(d, "IMG_0500.JPG"), (40, 50, 60), exif_date="2019:01:02 03:04:05")
    ts = datetime(2019, 1, 2, 3, 4, 5).timestamp()
    os.utime(os.path.join(d, "IMG_0500.JPG"), (ts, ts))
    page.click(".tool-card[data-tool=phones]")
    page.click(".ph-choice[data-mode=cable]")
    page.wait_for_selector(".ph-go", timeout=15000)
    assert page.locator(".ph-year").count() == 2
    assert page.locator(".ph-go").inner_text() == "Import 5 photos and videos"
    page.click(".ph-year[data-year='2019']")
    assert page.locator(".ph-year[data-year='2019']").get_attribute("aria-pressed") == "false"
    assert page.locator(".ph-go").inner_text().startswith("Import 4 photos and videos from 2024 (")
    page.click(".ph-years button:text('None')")
    assert page.locator(".ph-go").is_disabled()
    page.click(".ph-year[data-year='2024']")
    page.click(".ph-go")
    page.wait_for_selector(".ph-done", timeout=30000)
    assert "4 photos and videos added" in page.locator(".ph-done-title").inner_text()
    assert os.path.exists(os.path.join(page.drive, "From phones", "Card", "2024-07", "IMG_0001.JPG")) or \
        any("IMG_0001.JPG" in f for _, _, fs in os.walk(os.path.join(page.drive, "From phones")) for f in fs)
    assert not any("IMG_0500" in f for _, _, fs in os.walk(os.path.join(page.drive, "From phones")) for f in fs)
    assert not page.errors, page.errors


def test_phone_page_big_video_in_pieces_and_whole_years_by_shortcut(page, tmp_path):
    from familyphotos import server as srv_mod

    page.goto(page.url.split("#")[0] + "#/photos")
    page.wait_for_selector("header.top .phones-btn")
    page.click("header.top .phones-btn")
    page.click(".ph-choice[data-mode=wifi]")
    page.wait_for_selector(".ph-qr")
    rx = srv_mod.STATE.wifi
    pieces = []
    orig = rx.receive

    def counting(*a, **k):
        pieces.append((a[4], a[1]))  # offset, length
        return orig(*a, **k)

    rx.receive = counting
    vid = str(tmp_path / "IMG_7300.MOV")
    with open(vid, "wb") as f:
        f.write(b"\x00\x00\x00\x14ftypqt  " + os.urandom(19 * 1024 * 1024))
    ctx = page.context.browser.new_context(user_agent=IPHONE, viewport={"width": 390, "height": 844})
    phone = ctx.new_page()
    errors = []
    phone.on("pageerror", lambda e: errors.append(str(e)))
    phone.goto(rx.url)
    with phone.expect_file_chooser() as chooser:
        phone.click("#pick")
    chooser.value.set_files([vid])
    phone.wait_for_selector(".done", timeout=60000)
    assert "1 sent to the computer" in phone.locator("#detail").inner_text()
    assert [p[0] for p in pieces] == [0, 8 * 1024 * 1024, 16 * 1024 * 1024], pieces
    assert os.path.getsize(os.path.join(page.drive, "From phones", "iPhone", rx.received[-1]["path"].split("iPhone/")[1])) \
        == os.path.getsize(vid)
    # whole years: the page asks the computer, then hands over to the Shortcuts app
    assert phone.locator("#years-ios").is_visible()
    phone.select_option("#y-from", "2019")
    phone.select_option("#y-to", "2021")
    phone.click("#y-go")
    phone.wait_for_function("() => /Sending 2019 to 2021/.test(document.getElementById('y-status').textContent)")
    assert rx.plan["years"] == [2019, 2020, 2021]
    # what the Shortcut does, by hand
    h = {"Host": f"{rx.ip}:{rx.port}", "User-Agent": IPHONE}
    c = http.client.HTTPConnection(rx.ip, rx.port, timeout=10)
    c.request("GET", f"/{rx.token}/start", headers=h)
    assert c.getresponse().read() == b"January 1, 2019"
    c.request("GET", f"/{rx.token}/note?phase=sending&total=2", headers=h)
    c.getresponse().read()
    p = str(tmp_path / "s.jpg")
    _img(p, (5, 99, 7), exif_date="2020:06:07 08:09:10")
    c.request("POST", f"/{rx.token}/upload?via=shortcut&name=IMG_0777&taken=2020-06-07T08:09:10Z", body=open(p, "rb").read(), headers=h)
    r = c.getresponse()
    assert r.status == 200, r.read()
    r.read()
    page.wait_for_selector(".ph-phone:has-text('Whole years 2019 to 2021 (Shortcut)')", timeout=10000)
    phone.wait_for_function("() => /Sent 1 of 2 new/.test(document.getElementById('y-status').textContent)", timeout=10000)
    c.request("GET", f"/{rx.token}/note?phase=done", headers=h)
    c.getresponse().read()
    phone.wait_for_function("() => /The Shortcut is done: 1 sent/.test(document.getElementById('y-status').textContent)", timeout=10000)
    page.wait_for_selector(".ph-phone[data-phase=done]:has-text('1 sent')", timeout=10000)
    assert os.path.exists(os.path.join(page.drive, "From phones", "iPhone", "2020-06", "IMG_0777.jpg"))
    assert not errors, errors
    assert not page.errors, page.errors
    ctx.close()
