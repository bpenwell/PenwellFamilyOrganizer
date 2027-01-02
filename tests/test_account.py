"""Signing in with an email when the app opens (account.py), against the real website code."""
import json
import re
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

WEBSITE = Path(__file__).resolve().parents[1] / "website"
sys.path[:0] = [str(WEBSITE), str(WEBSITE / "backend")]

from familyphotos import account, licensing, paths  # noqa: E402

from .test_licensing import PRIVATE, call, data, key, on_sale, server  # noqa: E402,F401


@pytest.fixture()
def shop(on_sale, monkeypatch):  # noqa: F811
    """The website, really answering. Gives (its App, its address)."""
    import dev_server
    from kinshelf_web.app import App
    from kinshelf_web.config import TIERS_FILE, Settings, load_tiers

    opened = on_sale / "tiers.json"
    opened.write_text(json.dumps({**json.loads(TIERS_FILE.read_text("utf-8")), "sales_open": True}), "utf-8")
    site = App(Settings(licence_key=PRIVATE, tiers=load_tiers(opened)))
    srv = ThreadingHTTPServer(("127.0.0.1", 0), dev_server.make_handler(site))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_port}"
    monkeypatch.setenv("KINSHELF_SITE_URL", url)
    monkeypatch.setenv("KINSHELF_SIGN_IN", "1")
    monkeypatch.setattr(account, "_later", False)
    monkeypatch.setattr(account, "_trouble", False)
    yield site, url
    srv.shutdown()
    srv.server_close()


def link(site, email="ann@example.com"):
    return re.search(r"/signin#t=\S+", next(m for m in reversed(site.mail.sent) if m["to"] == email)["text"]).group()


def press(site, yes=True, email="ann@example.com"):
    return licensing._site_post("/api/signin/answer", {"token": link(site, email).split("#t=")[1], "yes": yes})


def buy(email):
    sid = licensing._site_post("/api/checkout", {"tier": "personal", "email": email})["session"]
    licensing._site_post("/api/mock/complete", {"session": sid})


def test_the_app_waits_for_an_email_once_on_each_computer(shop):
    site, _ = shop
    assert account.status()["need"] and account.reach() == {"open": True, "late": False}
    with pytest.raises(ValueError, match="Type your email first"):
        account.ask(" ", True)
    with pytest.raises(ValueError, match="gmail.com"):   # the website's own words
        account.ask("ann@gmial.com", True)
    account.ask(" ann@example.com ", True)
    st = account.status()
    assert st["need"] and st["waiting"] == "ann@example.com" and "ask" not in st   # the secret stays out of the page
    assert account.ask_status()["state"] == "waiting"
    with pytest.raises(ValueError, match="website is there"):
        account.later()
    press(site)
    assert account.ask_status() == {"state": "yes", "email": "ann@example.com", "key": ""}
    st = account.status()
    assert not st["need"] and st["email"] == "ann@example.com" and not st["waiting"] and account.ask_status() == {"state": "none"}
    assert licensing.status()["level"] == "viewer"   # free
    assert account.sign_out()["need"]


def test_no_and_a_link_that_ran_out(shop, monkeypatch):
    site, _ = shop
    account.ask("ann@example.com", False)
    press(site, yes=False)
    assert account.ask_status()["state"] == "no" and account.status()["need"] and not account.status()["waiting"]
    account.ask("ann@example.com", False)
    assert account.cancel()["waiting"] == ""
    account.ask("ann@example.com", False)
    later = time.time() + 2 * 86400
    monkeypatch.setattr(account.time, "time", lambda: later)
    assert account.status()["waiting"] == "" and account.ask_status() == {"state": "none"}


def test_the_key_comes_along_and_a_full_one_is_offered(shop, monkeypatch):
    site, _ = shop
    buy("ann@example.com")
    account.ask("ann@example.com", False)
    press(site)
    assert account.ask_status()["key"] == "saved" and licensing.status()["level"] == "licensed"
    bought = licensing.current_key()
    for n in range(3):   # other computers took its places
        licensing._site_post("/api/licences/use", {"key": bought, "computer": str(n + 7) * 32})
    paths.save_settings({})
    account.ask("ann@example.com", False)
    press(site)
    assert account.ask_status()["key"] == "full" and not account.status()["need"]
    assert licensing.status()["level"] == "viewer" and paths.settings()["licence_key"] == bought


def test_a_working_key_counts_as_signed_in(shop):
    paths.save_settings({"licence_key": key()})
    assert not account.status()["need"]
    paths.save_settings({"licence_key": "KS1.made.up"})
    assert account.status()["need"]


def test_trouble_keeps_nobody_from_their_photos(shop, monkeypatch):
    site, _ = shop
    # no email after ten minutes, also when another one was sent meanwhile
    account.ask("ann@example.com", True)
    paths.save_settings({**paths.settings(), "account_ask": {**paths.settings()["account_ask"], "at": time.time() - 601}})
    account.ask("ann@example.com", True)
    assert account.reach() == {"open": True, "late": True}
    account.cancel()
    # emails don't go out
    monkeypatch.setattr(site.mail, "send", lambda *a, **k: (_ for _ in ()).throw(OSError("no mail")))
    with pytest.raises(ValueError, match="can't reach our website"):
        account.ask("ann@example.com", True)
    assert account.reach()["open"] is False
    monkeypatch.setattr(account, "_trouble", False)
    # the website says it isn't open for this, or isn't there
    assert account.can_ask()
    site.s.tiers["sign_in"] = False
    assert not account.can_ask()
    monkeypatch.setenv("KINSHELF_SITE_URL", "http://127.0.0.1:9")
    assert account.reach()["open"] is False and not account.later()["need"]
    monkeypatch.setattr(account, "_later", False)   # the next start asks again
    assert account.status()["need"]


def test_from_source_nobody_is_asked(data, server, monkeypatch):  # noqa: F811
    monkeypatch.delenv("KINSHELF_SIGN_IN", raising=False)
    monkeypatch.setenv("KINSHELF_SITE_URL", "http://127.0.0.1:9")
    monkeypatch.setattr(account, "_later", False)
    assert call(server, "/api/account")[1]["need"] is False
    monkeypatch.setenv("KINSHELF_SIGN_IN", "1")
    assert call(server, "/api/account")[1]["need"] is True
    st, body = call(server, "/api/account/ask", {"email": "ann@example.com", "tips": True})
    assert st == 400 and "can't reach our website" in body["error"]
    assert call(server, "/api/drives")[0] == 200   # only the page waits
    assert call(server, "/api/account/later", {})[1]["need"] is False


def test_signing_in_on_the_page(shop, server):  # noqa: F811
    """Type an email in the app, press the button on the page the link opens, and the app goes on by itself."""
    import os

    if os.environ.get("FAMILYPHOTOS_REQUIRE_UI_TESTS"):
        import playwright.sync_api as playwright
    else:
        playwright = pytest.importorskip("playwright.sync_api")
    site, url = shop
    with playwright.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except playwright.Error as e:
            if os.environ.get("FAMILYPHOTOS_REQUIRE_UI_TESTS"):
                raise
            pytest.skip(f"no browser: {e}")
        pg = browser.new_page(viewport={"width": 1280, "height": 800})
        errors, shots = [], os.environ.get("KINSHELF_SHOTS")
        shot = (lambda q, name: q.screenshot(path=f"{shots}/{name}.png", full_page=True)) if shots else (lambda *a: None)
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.goto(server)
        pg.wait_for_selector("#sign-in-email")
        assert pg.evaluate("document.activeElement.id") == "sign-in-email" and pg.is_checked(".sign-in-tips input")
        shot(pg, "app-1")
        pg.fill("#sign-in-email", "ann@gmial.com")
        pg.keyboard.press("Enter")
        pg.wait_for_selector(".sign-in [role=alert]:visible")
        shot(pg, "app-2")
        pg.fill("#sign-in-email", "ann@example.com")
        pg.uncheck(".sign-in-tips input")
        pg.keyboard.press("Enter")
        pg.wait_for_selector("text=Check your email")
        assert pg.locator(".sign-in-offline").is_hidden()
        shot(pg, "app-3")
        pg.reload()   # closing the app to look for the email loses nothing
        pg.wait_for_selector("text=Check your email")
        phone = browser.new_page(viewport={"width": 390, "height": 844})
        phone.on("pageerror", lambda e: errors.append(str(e)))
        phone.goto(url + link(site))
        phone.wait_for_selector("#si-yes")
        shot(phone, "web-1")
        phone.click("#si-yes")
        phone.wait_for_selector("text=signed in")
        shot(phone, "web-2")
        pg.wait_for_selector(".sign-in", state="detached", timeout=10000)
        pg.wait_for_timeout(300)
        shot(pg, "app-4")
        assert account.status()["email"] == "ann@example.com" and site.store.waitlist("account")[0]["tips"] is False
        # offline: the photos open anyway
        account.sign_out()
        site.s.tiers["sign_in"] = False
        pg.reload()
        pg.wait_for_selector("text=Open my photos")
        shot(pg, "app-5")
        pg.click("text=Open my photos")
        pg.wait_for_selector(".sign-in", state="detached", timeout=10000)
        assert not errors
        browser.close()
