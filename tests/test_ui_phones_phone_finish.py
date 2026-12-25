"""Browser test for the phone page of Import from phone when nothing is left to send: one finish screen, nothing else."""
import json
import os

import pytest

from familyphotos import server as srv_mod

from .sample_drive import _img
from .test_app import env  # noqa: F401  (fixture)
from .test_localsend import App
from .test_phones import IPHONE
from .test_ui_phones import page  # noqa: F401  (fixture)
from .manage_boxes import open_tool

ANDROID = "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Mobile Safari/537.36"
SHOTS = os.environ.get("PHONE_FINISH_SHOTS")  # a folder: save pictures of each screen there
VISIBLE = """() => [...document.body.children].filter((e) => e.getClientRects().length && !['fin-say', 'file'].includes(e.id))
    .map((e) => e.id || e.className)"""


@pytest.fixture()
def rx(page):  # noqa: F811
    open_tool(page, "phones")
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
    assert text(ph, "#fin-title") == "3 photos and videos saved to the drive"
    assert "until you've made a second copy" in text(ph, "#fin-keep")
    top = ph.locator("#finish-btn").bounding_box()["y"]
    in_library(ph)
    assert ph.locator("#finish-btn").bounding_box()["y"] == top  # the line changed, the buttons stayed
    assert ph.evaluate("window.said") == ["3 photos and videos saved to the drive"]  # announced once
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
    assert text(ph, "#fin-title") == "4 photos and videos saved to the drive"

    ph.click("#finish-btn")
    finish_only(ph)
    assert text(ph, "#fin-title") == "All done"
    assert "can remove its copies (about" in text(ph, "#fin-line") and "Photos app" in text(ph, "#fin-line")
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
    assert text(ph, "#fin-title") == "1 photo saved to the drive"
    ph.evaluate("reopen()")
    ph.set_input_files("#file", files)
    ph.wait_for_function("() => /^2 photos/.test(document.getElementById('fin-title').textContent)", timeout=15000)
    in_library(ph)
    assert text(ph, "#fin-line") == "In the photo library"
    shot(ph, "sent-android")
    ph.click("#finish-btn")
    finish_only(ph)
    assert text(ph, "#fin-title") == "All done" and text(ph, "#fin-line") == "You can close this page."
    shot(ph, "done-android")
    ph = opened(ANDROID)
    ph.set_input_files("#file", files)
    finish_only(ph)
    assert text(ph, "#fin-title") == "2 photos and videos checked, all already on the drive" and text(ph, "#fin-line") == ""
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
    assert text(ph, "#fin-title") == "5 photos and videos checked, 3 new ones saved to the drive, 2 didn't copy"
    assert ph.locator("#alldone button:visible").all_inner_texts() == ["Try again", "Done"]
    rows = ph.locator("#alldone .files li:visible")
    assert rows.count() == 2 and "photo drive is full" in rows.first.inner_text()
    assert "big" in ph.locator("#retry").get_attribute("class") and "second" in ph.locator("#finish-btn").get_attribute("class")
    shot(ph, "failed-320")
    bad[0] = False
    ph.click("#retry")
    ph.wait_for_function("() => /^5 photos and videos saved/.test(document.getElementById('fin-title').textContent)", timeout=15000)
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


IPAD_AS_MAC = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Safari/605.1.15"
WINDOWS = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
APPLE, GOOGLE = "https://apps.apple.com/app/id1661733229", "https://play.google.com/store/apps/details?id=org.localsend.localsend_app"


@pytest.mark.parametrize("agent,stores", [(IPHONE, [APPLE]), (IPAD_AS_MAC, [APPLE]), (ANDROID, [GOOGLE]), (WINDOWS, [APPLE, GOOGLE])],
                         ids=["iphone", "ipad", "android", "other"])
def test_the_app_comes_first_with_the_right_store(page, opened, agent, stores):  # noqa: F811
    if agent == IPAD_AS_MAC:  # an iPad says it is a Mac, but a Mac has no touch screen
        ph = opened(agent, 820, 1180)
        ph.add_init_script("Object.defineProperty(navigator, 'platform', { value: 'MacIntel' }); Object.defineProperty(navigator, 'maxTouchPoints', { value: 5 });")
        ph.reload()
    else:
        ph = opened(agent, 320, 568)
    links = ph.locator("#ls-card a:visible")
    assert [a.get_attribute("href") for a in links.all()] == stores
    assert ph.locator("#ls-get").get_attribute("href") == stores[0]
    if len(stores) == 1:
        assert links.first.inner_text() == "No, get LocalSend"
    assert ph.locator("#ls-card h1").count() == 1 and ph.locator("#ls-card .how li").count() == 3
    card = text(ph, "#ls-card")
    for words in ("local network", "Media", "Hand-Down Drive", "Connected to the computer", "Full-size originals"):
        assert words in card, words
    assert ph.evaluate(VISIBLE) == ["brand", "ls-card", "fallback"]
    assert ph.evaluate("document.documentElement.scrollWidth <= innerWidth")
    # nothing comes from outside: the page is one file
    assert "src=" not in ph.content() and "url(" not in ph.content()


@pytest.mark.parametrize("agent", [IPHONE, ANDROID], ids=["iphone", "android"])
def test_sending_from_the_page_is_folded_away(page, opened, tmp_path, agent):  # noqa: F811
    ph = opened(agent)
    shot(ph, "start-" + ("iphone" if agent == IPHONE else "android"))
    assert not ph.evaluate("document.getElementById('fallback').open") and not ph.is_visible("#pick")
    summary = ph.locator("#fallback summary")
    assert summary.inner_text() == "Can't use the app? Send from this page instead"
    assert summary.bounding_box()["height"] >= 44
    summary.click()
    assert ph.locator("#pick").bounding_box()["height"] >= 44 and ph.is_visible("#batch-tip")
    assert ph.is_visible("#opt-tip") == (agent == IPHONE)  # Options > Current is an iPhone thing
    shot(ph, "fallback-" + ("iphone" if agent == IPHONE else "android"))
    with ph.expect_file_chooser() as chooser:
        ph.click("#pick")
    assert ph.evaluate(VISIBLE) == ["brand", "waiting"]
    ph.evaluate("document.getElementById('file').dispatchEvent(new Event('cancel'))")
    assert ph.is_visible("#pick") and ph.is_visible("#ls-card")  # back, still open
    with ph.expect_file_chooser() as chooser:
        ph.focus("#pick")
        ph.keyboard.press("Enter")
    chooser.value.set_files(photos(tmp_path, 2))
    finish_only(ph)
    assert text(ph, "#fin-title") == "2 photos and videos saved to the drive"


def test_coming_back_after_the_app_sent_the_photos(rx, opened):
    """The tab stayed open while LocalSend did the work: it never says that nothing was sent."""
    ph = opened()
    look = "document.dispatchEvent(new Event('visibilitychange'))"
    ph.evaluate(look)
    ph.wait_for_function("() => pc !== null")
    assert text(ph, "#ls-side") == ""
    rx.added = 12
    ph.evaluate(look)
    ph.wait_for_selector("#ls-side:text('12 photos and videos saved to the drive')")
    shot(ph, "back-from-app")
    rx.stop("finished")
    ph.route("**/state", lambda r: r.fulfill(json={"on": False, "added": 12, "library_added": 12, "stopped_reason": "finished"}))
    ph.evaluate(look)
    finish_only(ph)
    assert text(ph, "#fin-title") == "12 photos and videos saved to the drive" and "scan the new code" in text(ph, "#fin-line")
    assert "fail" not in ph.get_attribute("#alldone", "class").split()
    shot(ph, "app-finished")


def test_the_page_notices_the_app(rx, opened):
    """No web page can see which apps a phone has, but LocalSend answers the computer once it's open."""
    ph = opened()
    assert ph.is_visible("#ls-get") and ph.locator(".checks li.ok").count() == 2
    ph.evaluate("document.getElementById('ls-get').addEventListener('click', (e) => e.preventDefault())")
    ph.click("#ls-get")  # to the store and back
    ph.wait_for_selector("#ls-title:text('Now open LocalSend')")
    assert "Local Network" in text(ph, "#ls-note")
    shot(ph, "app-not-yet")
    app = App(rx)
    app.post("register", app.info)
    ph.wait_for_selector("#ls-title:text('LocalSend is ready')")
    assert not ph.is_visible("#ls-get") and ph.locator(".checks li.ok").count() == 3 and ph.locator(".how li.did").count() == 1
    shot(ph, "app-ready")
    rx.localsend.apps.clear()  # another day: remembered on the phone, with a way back to the store
    ph.reload()
    assert text(ph, "#ls-title") == "Open LocalSend" and not ph.is_visible("#ls-get")
    shot(ph, "app-known")
    ph.click("#ls-again")
    assert ph.is_visible("#ls-get") and ph.locator(".checks li.ok").count() == 2


def test_someone_who_has_the_app_says_so_and_isnt_sent_to_the_store(rx, opened):
    """LocalSend can't answer while it's closed, so the page asks instead of telling everyone to get it."""
    ph = opened()
    assert text(ph, "#ls-ask") == "Is LocalSend on this phone already?"
    shot(ph, "app-question")
    ph.click("#ls-have")
    assert text(ph, "#ls-title") == "Open LocalSend" and not ph.is_visible("#ls-stores")
    assert ph.locator(".checks li.ok").count() == 2  # not ticked on a promise: LocalSend hasn't answered
    shot(ph, "app-have-it")
    ph.evaluate("""() => { const see = (v) => { Object.defineProperty(document, 'hidden', { value: v, configurable: true });
        document.dispatchEvent(new Event('visibilitychange')); }; see(true); see(false); }""")
    ph.wait_for_selector("#ls-note:text('Local Network')")  # opened it, came back, and it still wasn't seen
    ph.reload()
    assert not ph.is_visible("#ls-stores")  # asked once
    ph.click("#ls-again")
    assert ph.is_visible("#ls-have") and ph.is_visible("#ls-get") and text(ph, "#ls-title") == "Send your photos home"
    ph.click("#ls-have")
    app = App(rx)
    app.post("register", app.info)
    ph.wait_for_selector("#ls-title:text('LocalSend is ready')")
    assert not ph.is_visible("#ls-again") and ph.locator(".checks li.ok").count() == 3
