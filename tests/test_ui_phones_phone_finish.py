"""Browser test for the phone page of Import from phone when nothing is left to send: one finish screen, nothing else."""
import json
import os

import pytest

from familyphotos import server as srv_mod

from .sample_drive import _img
from .test_app import env  # noqa: F401  (fixture)
from .test_phones import IPHONE
from .test_ui_phones import ANDROID, page  # noqa: F401  (fixture)

SHOTS = os.environ.get("PHONE_FINISH_SHOTS")  # a folder: save pictures of each screen there
VISIBLE = """() => [...document.body.children].filter((e) => e.getClientRects().length && e.id !== 'fin-say')
    .map((e) => e.id || e.className)"""


@pytest.fixture()
def rx(page):  # noqa: F811
    page.click(".tool-card[data-tool=phones]")
    page.wait_for_selector(".ph-qr")
    srv_mod.STATE.wifi.QUIET_ADD = 0.5
    return srv_mod.STATE.wifi


@pytest.fixture()
def opened(page, rx):  # noqa: F811
    """Open the phone page as an iPhone or Android phone; no script error is allowed on any of them."""
    made, errors = [], []

    def go(agent=IPHONE, width=390, height=844, **kw):
        ctx = page.context.browser.new_context(user_agent=agent, viewport={"width": width, "height": height},
                                               reduced_motion="reduce", **kw)
        made.append(ctx)
        ph = ctx.new_page()
        ph.on("pageerror", lambda e: errors.append(str(e)))
        ph.goto(rx.url)
        return ph

    yield go
    for ctx in made:
        ctx.close()
    assert not errors, errors


def photos(tmp_path, n, first=7100):
    out = []
    for i in range(n):
        p = str(tmp_path / f"IMG_{first + i}.JPG")
        _img(p, ((first + i * 37) % 255, (i * 61) % 255, first % 251), exif_date="2025:03:04 05:06:07")
        out.append(p)
    return out


def shot(ph, name):
    if SHOTS:
        for scheme in ("light", "dark"):
            ph.emulate_media(color_scheme=scheme, reduced_motion="reduce")
            ph.screenshot(path=os.path.join(SHOTS, f"{name}-{scheme}.png"))


def text(ph, sel):
    return ph.locator(sel).inner_text()


def finish_only(ph):
    """The finish screen is up, alone, fits the phone's width, and its buttons are big enough to tap."""
    ph.wait_for_selector("#alldone:not(.hide)", timeout=30000)
    assert ph.evaluate(VISIBLE) == ["brand", "alldone"]
    assert ph.evaluate("document.documentElement.scrollWidth <= innerWidth")
    for b in ph.locator("#alldone button:visible, #alldone summary:visible").all():
        assert b.bounding_box()["height"] >= 44


def in_library(ph):
    ph.wait_for_function("() => /In the photo library/.test(document.getElementById('fin-line').textContent)", timeout=30000)


def test_all_sent_then_more_then_done(page, opened, tmp_path):  # noqa: F811
    ph = opened(width=320, height=568)
    ph.evaluate("""() => { window.said = []; new MutationObserver(() => { const t = document.getElementById('fin-say').textContent;
        if (t) window.said.push(t); }).observe(document.getElementById('fin-say'), { childList: true }); }""")
    ph.set_input_files("#file", photos(tmp_path, 3))
    finish_only(ph)
    assert text(ph, "#fin-title") == "3 photos and videos sent"
    top = ph.locator("#finish-btn").bounding_box()["y"]
    in_library(ph)
    assert ph.locator("#finish-btn").bounding_box()["y"] == top  # the line changed, the buttons stayed
    assert ph.evaluate("window.said") == ["3 photos and videos sent"]  # announced once
    assert ph.locator("#alldone button:visible").all_inner_texts() == ["Done", "Send more"]
    shot(ph, "sent-320")

    # Send more opens the same picker, on the sending view; giving up comes back here
    with ph.expect_file_chooser() as chooser:
        ph.click("#fin-more")
    assert ph.is_visible("#waiting") and ph.is_visible("#wait-step") and not ph.is_visible("#alldone")
    assert not ph.is_visible("#progress")  # not the last batch's full bar
    page.wait_for_selector(".ph-phone[data-phase=choosing]", timeout=10000)
    ph.evaluate("document.getElementById('file').dispatchEvent(new Event('cancel'))")
    finish_only(ph)
    with ph.expect_file_chooser() as chooser:
        ph.click("#fin-more")
    chooser.value.set_files(photos(tmp_path, 1, 7200))
    finish_only(ph)
    assert text(ph, "#fin-title") == "4 photos and videos sent"

    ph.click("#finish-btn")
    finish_only(ph)
    assert text(ph, "#fin-title") == "All done"
    assert "Close this tab to free about" in text(ph, "#fin-line") and "Photos app" in text(ph, "#fin-line")
    assert ph.evaluate("document.activeElement.id") == "fin-title"
    assert not ph.locator("#alldone button:visible").count()
    assert "Close This Tab" not in text(ph, "#alldone")  # the how-to is folded away
    shot(ph, "closetab-320")
    ph.click("#fin-how summary")
    assert "Close This Tab" in text(ph, "#fin-how")
    shot(ph, "closetab-open-320")
    page.wait_for_selector(".ph-finale", timeout=20000)
    # coming back to the tab doesn't tell the computer that nothing was sent
    ph.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    ph.wait_for_timeout(1500)
    assert [p["sent"] for p in srv_mod.STATE.wifi.phones.values()] == [4]


def test_nothing_new_and_android(opened, tmp_path):
    files = photos(tmp_path, 2)
    ph = opened(ANDROID)
    ph.set_input_files("#file", files[:1])
    finish_only(ph)
    assert text(ph, "#fin-title") == "1 photo sent"
    ph.evaluate("reopen()")
    ph.set_input_files("#file", files)
    ph.wait_for_function("() => /^2 photos/.test(document.getElementById('fin-title').textContent)", timeout=15000)
    in_library(ph)
    assert text(ph, "#fin-line") == "1 was already there · In the photo library"
    shot(ph, "sent-android")
    ph.click("#finish-btn")
    finish_only(ph)
    assert text(ph, "#fin-title") == "All done" and text(ph, "#fin-line") == "You can close this page."
    shot(ph, "done-android")
    ph = opened(ANDROID)
    ph.set_input_files("#file", files)
    finish_only(ph)
    assert text(ph, "#fin-title") == "Nothing new to send" and text(ph, "#fin-line") == "The computer already has these."
    shot(ph, "nothing-new")


def test_some_failed_try_again(opened, tmp_path):
    ph = opened(width=320, height=568)
    bad = [True]

    def full(route):
        if bad[0] and ("IMG_7101" in route.request.url or "IMG_7103" in route.request.url):
            route.fulfill(status=507, content_type="application/json", body=json.dumps({"error": "The photo drive is full."}))
        else:
            route.continue_()

    ph.route("**/upload?**", full)
    ph.set_input_files("#file", photos(tmp_path, 5))
    finish_only(ph)
    assert text(ph, "#fin-title") == "3 sent, 2 didn't make it"
    assert ph.locator("#alldone button:visible").all_inner_texts() == ["Try again", "Done"]
    rows = ph.locator("#alldone .files li:visible")
    assert rows.count() == 2 and "photo drive is full" in rows.first.inner_text()
    assert "big" in ph.locator("#retry").get_attribute("class") and "second" in ph.locator("#finish-btn").get_attribute("class")
    shot(ph, "failed-320")
    bad[0] = False
    ph.click("#retry")
    ph.wait_for_function("() => /^5 photos/.test(document.getElementById('fin-title').textContent)", timeout=15000)
    finish_only(ph)
    assert not ph.locator("#alldone .files li:visible").count()
    assert ph.locator("#alldone button:visible").all_inner_texts() == ["Done", "Send more"]


def test_computer_stopped(opened, tmp_path):
    ph = opened()
    ph.route("**/upload?**", lambda r: r.fulfill(status=503, content_type="application/json", body="{}")
             if "IMG_7100" not in r.request.url else r.continue_())
    ph.set_input_files("#file", photos(tmp_path, 12))
    finish_only(ph)
    assert text(ph, "#fin-title").startswith("Stopped: ")
    assert "stopped receiving" in text(ph, "#fin-line") and "scan the new code" in text(ph, "#fin-line")
    assert ph.locator("#alldone button:visible").all_inner_texts() == ["Done"]  # trying again can't work
    shot(ph, "stopped")


def test_years_from_the_iphone_shortcut(rx, opened):
    rx.add_count(2024, 3)
    rx.add_count(2023, 5)
    ph = opened()
    ph.route("shortcuts://**", lambda r: r.abort())
    other = opened()  # another phone with the page open: its owner sent nothing
    ph.wait_for_selector("#years-ios .years li")

    def send(what):
        ph.locator(".years input").first.check()
        ph.locator("#years-body .big").click()
        ph.wait_for_function("() => Number(localStorage.getItem('ks-plan')) > 0")
        assert rx.shortcut_job("iPhone")["do"] == "send"
        for w in what:
            rx._plan_step(w, "IMG_1.HEIC")
        rx.shortcut_finished()

    send(["sent", "sent", "have"])
    finish_only(ph)
    assert text(ph, "#fin-title") == "2 photos and videos sent" and text(ph, "#fin-line") == "1 was already there"
    assert ph.locator("#alldone button:visible").all_inner_texts() == ["Done", "Send other years"]
    shot(ph, "years-iphone")
    other.wait_for_selector("#years-body :text('Done!')", timeout=10000)
    assert not other.is_visible("#alldone")
    ph.click("#fin-more")
    assert ph.locator("#years-body .years li").count() == 2 and not ph.is_visible("#alldone")
    assert not ph.locator("#years-body input:checked").count()
    ph.wait_for_timeout(3000)  # the next looks at the computer don't bring the finished run back
    assert ph.locator("#years-body .years li").count() == 2 and not ph.is_visible("#alldone")
    shot(ph, "years-again-iphone")

    send(["sent", "failed"])
    finish_only(ph)
    assert text(ph, "#fin-title") == "1 sent, 1 didn't make it"
    assert ph.locator("#alldone button:visible").all_inner_texts() == ["Try again", "Done"]
    ph.click("#retry")
    ph.wait_for_selector("#alldone", state="hidden")
    assert rx.years_plan["phase"] == "ready" and rx.years_plan["years"] == [2024]
    rx.shortcut_job("iPhone")
    rx._plan_step("have", "IMG_1.HEIC")
    rx.shortcut_finished()
    finish_only(ph)
    assert text(ph, "#fin-title") == "Nothing new to send"
    ph.click("#finish-btn")
    assert text(ph, "#fin-line") == "You can close this page."  # the shortcut leaves no copies in the tab
    ph.wait_for_timeout(3000)
    finish_only(ph)
    ph.reload()
    ph.wait_for_timeout(500)
    assert ph.is_visible("#pick") and not ph.is_visible("#alldone")


def test_years_from_an_android_folder(rx, opened, tmp_path):
    cam = tmp_path / "Camera"
    cam.mkdir()
    for i, name in enumerate(("IMG_20230105_101010.jpg", "IMG_20240607_080808.jpg")):
        _img(str(cam / name), (i * 90, 30, 60), exif_date=f"{name[4:8]}:01:05 10:10:10")
    ph = opened(ANDROID)
    ph.set_input_files("#folder", str(cam))
    ph.wait_for_selector("#folder-body .years li")
    ph.locator("#folder-body .years input").first.check()
    ph.locator("#folder-body .big").click()
    finish_only(ph)
    assert ph.locator("#alldone button:visible").all_inner_texts() == ["Done", "Send other years"]
    ph.click("#fin-more")
    rows = ph.locator("#folder-body .years li")
    assert "All on the computer" in rows.nth(0).inner_text() and "1 new" in rows.nth(1).inner_text()
    ph.wait_for_timeout(3500)  # the computer's answers don't bring the finish screen back over the years
    assert ph.is_visible("#folder-body .years") and not ph.is_visible("#progress")
    shot(ph, "years-again-android")
    rows.nth(1).locator("input").check()
    ph.locator("#folder-body .big").click()
    finish_only(ph)
    assert text(ph, "#fin-title") == "2 photos and videos sent"
