"""Browser test for the offer of speech to text (speech.js). Skipped when Playwright or a Chromium build isn't installed."""
import os

from familyphotos import licensing, transcribe

from .test_app import env  # noqa: F401  (fixture)
from .test_speech_offer import HOUR, speech_works_here, tape  # noqa: F401  (fixture and helpers)
from .test_ui import app_url, page  # noqa: F401  (fixtures)


def shot(pg, name):
    folder = os.environ.get("SPEECH_SHOTS")
    if folder:
        pg.wait_for_timeout(600)
        pg.screenshot(path=os.path.join(folder, name + ".png"))


def home(pg, url):
    pg.goto(url + "#/photos")
    pg.reload()


def test_not_now_is_remembered(page, app_url, monkeypatch):  # noqa: F811
    from familyphotos import server as srv

    real = transcribe.SETUP.status
    monkeypatch.setattr(transcribe.SETUP, "status", lambda: {**real(), "installed": False, "download_mb": 476})
    for i in range(6):
        tape(srv.STATE.lib, f"Tape {i + 1}.avi", 2 * HOUR)
    home(page, app_url)
    page.wait_for_selector(".home-notes .speech-offer")
    words = page.inner_text(".speech-offer")
    assert "6 long videos, about 12 hours in all" in words and "on this computer" in words and "476 MB" in words and "hours, and you can pause it" in words
    shot(page, "home-light")
    page.click("#tabs button[data-tab=videos]")
    page.wait_for_selector(".videos-page .speech-offer")
    shot(page, "videos-light")
    page.fill("header.top input[type=search]", "garden party")  # looking for something: it stays out of the way
    page.wait_for_selector("#vchips .chip")
    assert page.locator(".speech-offer").count() == 0
    page.click("#vchips button.link")
    page.click(".speech-later")
    page.wait_for_selector(".speech-offer", state="detached")
    page.reload()
    page.wait_for_selector(".vcard")
    page.wait_for_load_state("networkidle")
    assert page.locator(".speech-offer").count() == 0
    home(page, app_url)
    page.wait_for_selector(".hero-input")
    page.wait_for_load_state("networkidle")
    assert page.locator(".speech-offer").count() == 0
    assert not page.errors, page.errors


def test_the_button_opens_speech_to_text(page, app_url):  # noqa: F811
    from familyphotos import server as srv

    tape(srv.STATE.lib, "Tape 1.avi", 2 * HOUR)
    page.evaluate("localStorage.setItem('fp.theme', '\"dark\"')")
    home(page, app_url)
    page.wait_for_selector(".speech-offer")
    assert "downloads" not in page.inner_text(".speech-offer"), "the tool is here already"
    shot(page, "home-dark")
    page.click(".speech-go")
    page.wait_for_selector("button:text-is('Start')")
    assert srv.STATE.transcribe is None, "nothing starts before they press Start"
    assert not page.errors, page.errors


def test_without_a_key_it_says_what_a_key_adds(page, app_url, monkeypatch):  # noqa: F811
    from familyphotos import server as srv

    st = {**licensing.status(), "unlocked": False, "level": "viewer", "keys_on_sale": True, "ask": None, "has_key": False}
    monkeypatch.setattr(licensing, "status", lambda *a, **k: st)
    monkeypatch.setattr(licensing, "unlocked_for", lambda *a, **k: st["unlocked"])
    tape(srv.STATE.lib, "Tape 1.avi", 3 * HOUR)
    page.set_viewport_size({"width": 390, "height": 844})
    home(page, app_url)
    page.wait_for_selector(".speech-offer")
    assert "With a key" in page.inner_text(".speech-offer") and page.locator(".speech-go").count() == 0
    shot(page, "home-free-phone")
    page.click(".speech-key")
    page.wait_for_selector(".unlock-chip")
    assert "3 hours of home videos to search by what people say" in page.inner_text(".unlock-waiting")
    home(page, app_url)
    page.wait_for_selector(".hero-input")
    page.wait_for_load_state("networkidle")
    assert page.locator(".speech-offer").count() == 0, "answered"
    st["unlocked"] = True  # they bought a key: now it's something they can use
    home(page, app_url)
    page.wait_for_selector(".speech-go")
    assert not page.errors, page.errors
