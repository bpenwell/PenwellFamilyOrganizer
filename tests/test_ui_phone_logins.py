"""The phones on the import page: a name before the first one signs in, the list, a second phone while the first one sends, and why a phone went quiet."""
from familyphotos import immich, phonelogins

from .test_app import env  # noqa: F401
from .test_immich import Phone
from .test_immich_live import Line
from .test_localsend import _photos
from .test_ui_phones import page  # noqa: F401
from .test_ui_phones_immich import _open
from .test_ui_phones_localsend import _shot


def _fits(page):  # noqa: F811
    for w in (900, 700, 400):
        page.set_viewport_size({"width": w, "height": 800})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), w
    page.set_viewport_size({"width": 1280, "height": 900})


def test_two_phones_each_with_their_own_sign_in(page, tmp_path):  # noqa: F811
    rx = _open(page)
    page.fill(".ph-whose", "Mom")
    page.wait_for_selector(".ph-type:has-text('mom@home')")
    page.wait_for_function("document.querySelector('.ph-in-qr').naturalWidth > 0")
    _shot(page, "1-first-phone")
    mom = Phone(rx)
    mom.sign_in(page.locator(".ph-type").all_inner_texts()[2])
    mom.ask("GET", "/api/users/me")
    page.wait_for_selector(".ph-phones li[data-state=here] b:has-text(\"Mom's phone\")")
    assert not page.is_visible(".ph-sign-in") and "Mom's phone is here!" in page.inner_text(".ph-connected")
    _fits(page)
    mom.send(_photos(tmp_path, 1)[0])
    page.wait_for_selector(".ph-line:has-text(\"from Mom's phone so far\")")
    page.click(".ph-phones-foot .ph-add-phone")  # Dad joins while Mom's phone sends
    page.wait_for_selector(".modal .ph-type:has-text('http://')")
    page.fill(".modal .ph-whose", "Dad")
    page.wait_for_selector(".modal .ph-type:has-text('dad@home')")
    _fits(page)
    _shot(page, "2-add-another")
    dad = Phone(rx)
    dad.sign_in(page.locator(".modal .ph-type").all_inner_texts()[2])
    page.wait_for_selector(".modal .ph-connected:has-text(\"Dad's phone is signed in\")")
    page.click(".modal .actions button")
    files = _photos(tmp_path, 5, 8300)
    for f in files[:3]:
        dad.send(f)
    for f in files[3:]:
        mom.send(f)
    page.wait_for_selector(".ph-line:has-text(\"from Dad's phone so far\")")
    page.wait_for_function("document.querySelectorAll('.ph-phones-foot li[data-state=sending]').length === 2")
    _shot(page, "3-both-sending")
    page.wait_for_selector(".ph-finale .ph-done-line:has-text(\"3 from Dad's phone\")", timeout=45000)
    assert "3 from Mom's phone" in page.inner_text(".ph-done-line")
    _shot(page, "4-done")
    row = page.locator(".ph-phones-foot li", has_text="Dad's phone")
    row.locator("text=Rename").click()
    page.fill(".modal .ph-whose", "Grandpa")
    page.keyboard.press("Enter")
    page.wait_for_selector(".ph-phones-foot li:has-text(\"Grandpa's phone\")")
    page.locator(".ph-phones-foot li", has_text="Mom's phone").locator("text=Remove").click()
    page.click(".modal .danger")
    page.wait_for_function("document.querySelectorAll('.ph-phones-foot li').length === 1")
    assert mom.ask("GET", "/api/users/me")[0] == 401
    assert not page.errors, page.errors


def test_the_page_says_why_a_phone_went_quiet(page, tmp_path, monkeypatch):  # noqa: F811
    there = {"yes": True}
    monkeypatch.setattr(phonelogins, "answers", lambda ip, wait=4.0: there["yes"])
    monkeypatch.setattr(phonelogins.Links, "EVERY", 0.1)
    monkeypatch.setattr(phonelogins.Links, "QUIET", 1)
    monkeypatch.setattr(immich.Immich, "QUIET", 4)
    rx = _open(page)
    monkeypatch.setattr(type(rx), "PHONE_STALE", 2)
    im, phone = rx.immich, Phone(rx)
    im.rename("", "Mom")
    phone.sign_in()
    files = _photos(tmp_path, 4)
    phone.send(files[0])
    page.wait_for_selector(".ph-line:has-text('1 photo from')")
    there["yes"] = False
    page.wait_for_selector(".ph-finale .ph-next:has-text(\"Mom's phone seems to be on mobile data\")", timeout=20000)
    assert "then open Immich" in page.inner_text(".ph-next") and "Stopped" in page.inner_text(".ph-done-title")
    assert "Seems to be on mobile data" in page.inner_text(".ph-phones-foot")
    _shot(page, "5-mobile-data")
    there["yes"] = True
    for f in files[1:3]:
        phone.send(f)
    page.wait_for_selector(".ph-phones-foot:has-text('Sending'), .ph-phones-foot:has-text('Connected')")
    im.pace["Mom's phone"]["at"] -= 301
    phone.send(files[3])
    page.wait_for_selector(".ph-phone.stale .ph-line:has-text('waiting for photos kept in iCloud')", timeout=15000)
    assert "Free up space on the phone" in page.inner_text(".ph-why") and page.locator(".bar:visible").count() == 1
    _shot(page, "6-icloud")
    assert not page.errors, page.errors


def test_the_page_says_when_immich_is_open_but_stopped(page, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(immich.Immich, "QUIET", 4)
    rx = _open(page)
    monkeypatch.setattr(type(rx), "PHONE_STALE", 2)
    im, phone = rx.immich, Phone(rx)
    im.rename("", "Mom")
    phone.sign_in()
    line = Line(phone).hello()
    files = _photos(tmp_path, 3)
    for f in files[:2]:
        phone.send(f)
    page.wait_for_selector(".ph-finale .ph-next:has-text(\"Immich on Mom's phone has stopped sending\")", timeout=20000)
    assert "home screen, then open Immich again" in page.inner_text(".ph-next") and "2" in page.inner_text(".ph-done-title")
    assert "not sending" in page.inner_text(".ph-phones-foot") and page.locator(".ph-next").count() == 1  # said once
    page.wait_for_selector(".ph-finale .ph-see:not([disabled])")
    _fits(page)
    _shot(page, "9-open-but-stopped")
    row = page.locator(".ph-phones-foot li", has_text="Mom's phone")
    row.locator("text=Rename").click()
    page.fill(".modal .ph-whose", "MOM")
    page.keyboard.press("Enter")
    page.wait_for_selector(".ph-phones-foot li:has-text(\"MOM's phone\")")
    assert phone.send(files[2])[0] == 201  # it goes on under the new name
    page.wait_for_selector(".ph-phones-foot li[data-state=sending]:has-text(\"MOM's phone\")")
    page.wait_for_selector(".ph-line:has-text(\"from MOM's phone so far\")")
    _shot(page, "10-renamed-and-sending")
    line.close()
    assert not page.errors, page.errors


def test_no_phone_at_all_and_the_page_on_the_phone(page, monkeypatch):  # noqa: F811
    rx = _open(page)
    monkeypatch.setattr(type(rx), "FIREWALL_HINT_AFTER", 1)
    page.wait_for_selector(".ph-no-phone:has-text('No phone yet')")
    _shot(page, "7-no-phone")
    rx.immich.rename("", "Mom")
    p = page.context.browser.new_page(viewport={"width": 390, "height": 844}, device_scale_factor=2)
    p.goto(f"{rx.url}in/{rx.immich.password}")
    assert p.locator("code").all_inner_texts() == [rx.immich.status()["url"], "mom@home", rx.immich.password]
    p.locator(".copy").nth(2).click()
    assert p.locator(".copy").nth(2).inner_text() == "Copied"
    _shot(p, "8-on-the-phone")
    page.wait_for_selector(".ph-connected:has-text('Now sign in to Immich')")  # it is on this Wi-Fi: the computer says so
    assert page.locator(".ph-how li.done").count() == 1
