"""Buying in a real browser: leaving the payment page and coming back. Skipped where there is no Playwright browser."""
import os
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(HERE), str(HERE / "backend")]

import dev_server  # noqa: E402
from kinshelf_web.app import App  # noqa: E402
from kinshelf_web.config import Settings  # noqa: E402

sync_api = pytest.importorskip("playwright.sync_api")


@pytest.fixture
def shop():
    app = App(Settings(licence_key="11" * 32))
    srv = ThreadingHTTPServer(("127.0.0.1", 0), dev_server.make_handler(app))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    with sync_api.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except sync_api.Error as e:
            srv.shutdown()
            pytest.skip(f"no browser: {e}")
        yield app, browser.new_page(viewport={"width": 390, "height": 844}), f"http://127.0.0.1:{srv.server_port}"
        browser.close()
    srv.shutdown()


def pay_page(page, button):
    """One press on a button, and the payment page asks for the email."""
    page.click(button)
    page.wait_for_url("**/mock-checkout.html*")
    page.fill("#mc-email", "ann@example.com")


def test_the_link_name_survives_a_cancelled_payment(shop):
    app, page, url = shop
    # a customer's browser: one run by a program is counted as ours, under the name "mine" (analytics.js)
    page.add_init_script("Object.defineProperty(Navigator.prototype, 'webdriver', {get: () => false})")
    page.goto(url + "/prices?ref=fb")
    pay_page(page, '#tiers [data-tier="personal"]')
    page.click("text=Cancel")
    pay_page(page, "#unfinished [data-order]")
    page.click("text=Cancel")
    page.click("#unfinished [data-forget]")
    pay_page(page, '#tiers [data-tier="family"]')
    assert [(o["tier"], o["ref"]) for o in app.store.orders.values()] == [("personal", "fb"), ("personal", "fb"), ("family", "fb")]


def test_someone_who_paid_is_not_asked_to_pay_again(shop):
    app, page, url = shop
    page.goto(url + "/prices")
    pay_page(page, '#tiers [data-tier="personal"]')
    page.goto(f"{url}/thanks?session={next(iter(app.store.orders))}")   # paid, but Stripe's news isn't here yet
    page.click("text=Prices")
    page.wait_for_selector("#tiers [data-order]")
    assert not page.is_visible("#unfinished")


def test_a_refunded_buyers_keys_page_has_no_null(shop):
    app, page, url = shop
    page.goto(url + "/prices")
    pay_page(page, '#tiers [data-tier="personal"]')
    page.click("#mc-pay")
    page.wait_for_url("**/thanks*")
    app.take_back_order(app.store.get_order(next(iter(app.store.orders))), "refunded")
    page.goto(f"{url}/account#link={app._link(app.store.get_user('ann@example.com'))}")
    page.wait_for_selector("#acct:not(.hidden)")
    text = page.inner_text("#acct").lower()
    assert "null" not in text and "no working key" in text and "each key works" not in text


def test_the_keys_page_shows_a_key_only_when_asked(shop):
    app, page, url = shop
    page.goto(url + "/prices")
    pay_page(page, '#tiers [data-tier="personal"]')
    page.click("#mc-pay")
    page.wait_for_url("**/thanks*")
    user = app.store.get_user("ann@example.com")
    page.goto(f"{url}/account#link={app._link(user)}")
    page.wait_for_selector("#acct:not(.hidden)")
    assert "KS1." not in page.content() and "ann@example.com" in page.inner_text("#ac-how")
    page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    page.click("text=Copy my key")
    page.wait_for_selector("text=Copied")
    assert page.evaluate("navigator.clipboard.readText()") == user["licences"][0]["key"] and "KS1." not in page.content()
    page.click("text=Show my key")
    assert page.inner_text("#key-0") == user["licences"][0]["key"]
    page.click("text=Hide my key")
    assert "KS1." not in page.content()
    page.evaluate("() => { navigator.clipboard.writeText = () => Promise.reject(new Error('no')); }")   # refused: shown and selected
    page.click("text=Copy my key")
    page.wait_for_function("getSelection().toString().startsWith('KS1.')")


def test_a_third_computer_replaces_one(shop):
    app, page, url = shop
    app.give_key("ann@example.com", "personal")
    lic, pc = app.store.get_user("ann@example.com")["licences"][0], ["a" * 32, "b" * 32, "c" * 32]
    assert app._use(lic, pc[0]) and app._use(lic, pc[1])
    page.goto(url)
    page.evaluate("""(pc) => fetch('/api/unlock/ask', {method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({email: 'ann@example.com', computer: pc})}).then((r) => r.json())""", pc[2])
    page.goto(f"{url}/account#link={app._link(app.store.get_user('ann@example.com'))}")
    page.wait_for_selector("text=already on 2 computers")
    assert not page.is_visible("#as-yes")
    page.click(f"[data-replace='{pc[0]}']")
    page.wait_for_selector("#as-msg:has-text('Approved')")
    assert [c["id"] for c in app.store.get_seats(lic["id"])["computers"]] == pc[1:] and "2 of 2 computers" in page.inner_text("#ac-keys")
    page.on("dialog", lambda d: d.accept())
    page.click(f"[data-off='{pc[1]}']")
    page.wait_for_selector("text=Used on 1 of 2 computers")


def test_the_buyer_approves_a_relative_on_the_keys_page(shop):
    app, page, url = shop
    page.goto(url + "/prices")
    pay_page(page, '#tiers [data-tier="family"]')
    page.click("#mc-pay")
    page.wait_for_url("**/thanks*")
    page.evaluate("""fetch('/api/unlock/ask', {method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({email: 'ann@example.com', mine: 'kid@example.com'})}).then((r) => r.json())""")
    page.goto(f"{url}/account#link={app._link(app.store.get_user('ann@example.com'))}")
    page.wait_for_selector("#ac-asking:not(.hidden)")
    says = page.inner_text("#ac-asking")
    assert "kid@example.com" in says and "just now" in says and "one of your 4" in says
    assert not page.is_visible("#ac-keys") and not page.is_visible("#ac-how")   # one question at a time
    page.click("#as-yes")
    page.wait_for_selector("#as-msg:has-text('Approved')")
    assert not page.is_visible("#ac-asking") and page.is_visible("#ac-keys") and "kid@example.com" in page.inner_text("#ac-members")
    assert app.store.get_user("ann@example.com")["unlock"]["state"] == "yes"


def test_the_waitlist_box_asks_which_device(shop):
    app, page, url = shop
    app.s.tiers["sales_open"] = False
    page.goto(url + "/prices")
    page.wait_for_selector("#tiers [data-waitlist]")
    page.evaluate("Object.defineProperty(navigator, 'userAgent', {configurable: true, get: () => 'Mozilla/5.0 (iPhone)'})")

    def join(button, email, pick=None):
        page.click(button)
        chosen = page.evaluate("(document.querySelector('[name=device]:checked') || {}).value || null")
        page.fill("#wait-email", email)
        if pick:
            page.check(f"[name=device][value={pick}]")
        page.click("#wait-go")
        if chosen or pick:
            page.wait_for_selector("#wait-done:not(.hidden)")
            page.click("#wait-done [data-close-wait]")
        return chosen
    hero = "#tiers [data-want=personal]"
    assert join(hero, "a@example.com") is None and page.is_visible("#wait-ask")   # nothing picked: the browser asks for it
    assert app.store.waitlist() == []
    page.click("#wait [data-close-wait]")
    assert join(hero, "a@example.com", "android") is None
    assert join("#tiers [data-want=family]", "b@example.com", "unsure") is None
    assert join("[data-waitlist=ios]", "c@example.com") == "ios"
    assert sorted((r["email"], r["platform"]) for r in app.store.waitlist()) == [
        ("a@example.com", "android"), ("b@example.com", "windows"), ("c@example.com", "ios")]
    page.evaluate("Object.defineProperty(navigator, 'userAgent', {configurable: true, get: () => 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'})")
    assert join(hero, "d@example.com") == "windows"


def test_once_on_sale_the_box_offers_no_windows_list(shop):
    app, page, url = shop
    page.goto(url + "/prices")
    page.wait_for_selector("#tiers [data-order]")
    page.click("[data-waitlist=ios]")
    assert page.is_checked("[value=ios]") and not page.is_visible("[value=windows]") and not page.is_visible("[value=unsure]")
    page.fill("#wait-email", "a@example.com")
    page.click("#wait-go")
    page.wait_for_selector("#wait-done:not(.hidden)")
    assert [r["platform"] for r in app.store.waitlist()] == ["ios"]


def test_the_thank_you_page_says_two_drives_before_deleting(shop):
    app, page, url = shop
    page.goto(url + "/thanks")
    assert not page.is_visible("#th-safe")
    page.goto(url + "/prices")
    pay_page(page, '#tiers [data-tier="personal"]')
    page.click("#mc-pay")
    page.wait_for_selector("#th-safe:not(.hidden)")
    assert "Don't delete from your phone until the photos open on two drives." in page.inner_text("#th-safe")


def test_an_ad_opens_the_page_with_its_own_words(shop):
    app, page, url = shop
    family, story, phone = "Enjoy your family's photos again, without putting them in the cloud.", "I made an app to search my dad's photos.", "Your phone is full. Keep your photos on a hard drive you own."
    for ref, head, where in (("", family, "/"), ("ad-story-2", story, "/"), ("ad-story-3", story, "/"), ("ad-storyx", family, "/"), ("ad-tapesx", family, "/"), ("ad-fuller", family, "/"),
                             ("ad-tapes-2", "You paid to digitize them. Now watch them.", "/"),
                             ("ad-names", "Keep the names with your family's photos.", "/"),
                             ("ad-full", phone, "/phone-photos"), ("ad-full-2", phone, "/phone-photos"), ("ad-bill", phone, "/phone-photos")):
        page.goto(f"{url}/?ref={ref}")
        top, own = ".hero .heropic", ref.startswith(("ad-tapes-", "ad-names")) or where != "/"   # these ads have a picture of their own; the others show the app
        assert page.locator(top + (" img" if own else " video.demo")).count() == 1 and page.locator("video.demo").count() == 1
        if own:
            page.wait_for_function("(i => i.complete && i.naturalWidth)(document.querySelector('.hero .heropic img'))")   # its picture is there
        assert " ".join(page.inner_text(".hero h1").split()) == head and page.url == f"{url}{where}?ref={ref}"
        main = page.locator(".hero .cta .btn.big")
        assert (main.inner_text(), main.get_attribute("href")) == (("Download it free", "download#start") if where == "/" else ("Get the full app, $39", "prices#pricing"))


@pytest.mark.parametrize("ref", ["", "ad-story-3", "ad-names", "ad-tapes"])
def test_the_download_button_shows_without_scrolling_on_a_small_laptop(shop, ref):
    """1366 x 625 is what a browser leaves of a 1366 x 768 screen. Most visitors never scroll, so what the app does and the button are there at once."""
    app, page, url = shop
    page.set_viewport_size({"width": 1366, "height": 625})
    page.goto(f"{url}/?ref={ref}")
    page.evaluate("document.fonts.ready")
    box = page.locator(".hero .cta .btn.big").bounding_box()
    assert box["y"] + box["height"] <= 625
    if ref in ("", "ad-story-3"):
        assert "Name someone once, and the app looks for them in your other photos." in page.inner_text(".hero .lead")
        page.wait_for_function("!document.querySelector('.hero video.demo').paused")   # plays by itself


def test_old_links_to_the_prices_lead_to_their_page(shop):
    app, page, url = shop
    for part in ("prices", "pricing", "drives", "gift"):
        page.goto(f"{url}/?ref=app#{part}")
        page.wait_for_url(f"{url}/prices?ref=app#{part}")
    page.wait_for_selector("#gift-buttons [data-order]:visible")   # a link to one question opens it


def test_a_page_tells_how_far_somebody_got(shop):
    """Opened, scrolled, a question, a button: once each, in one go, and nothing about who it was."""
    app, page, url = shop
    # the agent is set for the whole browser: a page's own isn't used for what it sends while it closes
    browser = page.context.browser.browser_type.launch(args=[f"--user-agent={WINDOWS}"])
    page = browser.new_page(viewport={"width": 1280, "height": 720})
    page.add_init_script("Object.defineProperty(Navigator.prototype, 'webdriver', {get: () => false})")
    page.goto(url + "/?ref=ad-story-2")
    page.mouse.move(200, 200)
    for _ in range(2):
        page.evaluate("scrollTo({top: document.documentElement.scrollHeight, behavior: 'instant'})")
        page.click("[data-ask=warning] summary")
    page.wait_for_timeout(200)
    page.route("https://github.com/**", a_file)
    page.click("[data-track-cta=end_download]")
    page.wait_for_selector("text=Your download has started.")   # by itself
    assert page.url == url + "/download?ref=ad-story-2"   # without #start, so a reload doesn't download it again
    page.click("[data-file=windows]")
    page.goto("about:blank")
    page.wait_for_timeout(500)
    browser.close()
    rows = app.store.stats("2000-01-01", "PAGES")
    home, got = (next(v for k, v in rows.items() if k.endswith(f"#{p}.pc")) for p in ("home", "download"))
    assert {k: v for k, v in home.items() if not k.startswith("ref:")} == {k[15:]: v for k, v in home.items() if k.startswith("ref:ad-story-2:")}
    assert set(home.values()) == {1} and {"open", "did", "s25", "s50", "s75", "s100", "at-questions", "q-warning", "b-end-download"} <= set(home)
    assert got["open"] == got["b-download"] == 1
    (day,) = app.store.stats("2000-01-01").values()
    assert day["visit"] == day["download"] == 1


WINDOWS, MAC, LINUX = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64)", "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)", "Mozilla/5.0 (X11; Linux x86_64)")
PHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 26_1 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148 [FBAN/FBIOS;FBAV/540]"


def a_file(route):
    """GitHub's answer to a download, so no test fetches the real app."""
    route.fulfill(body="x", headers={"Content-Disposition": "attachment; filename=HandDownDrive.exe"})


def on_a_phone(page):
    """A customer's phone (a program's browser would be counted as ours)."""
    phone = page.context.browser.new_page(user_agent=PHONE, viewport={"width": 390, "height": 844})
    phone.add_init_script("Object.defineProperty(Navigator.prototype, 'webdriver', {get: () => false});")
    return phone


def sent_count(app):
    return sum(day.get("sent", 0) for day in app.store.stats("2000-01-01").values())


@pytest.mark.parametrize("path", ["/", "/phone-photos", "/download"])
def test_a_phone_gets_the_download_link_by_email(shop, path):
    app, page, url = shop
    phone = on_a_phone(page)
    phone.goto(url + path + "?ref=ad-tapes")
    if path != "/download":   # there the box is open already
        phone.click(".hero >> text=Download it free")
    phone.fill("#topc-email", "ann@gmial.com")
    phone.click("#topc >> text=Email me the download")
    phone.wait_for_selector("text=Did you mean ann@gmail.com?")
    phone.fill("#topc-email", "ann@example.com")
    with phone.expect_response("**/api/hit"):
        phone.click("#topc >> text=Email me the download")
    phone.wait_for_selector("text=Sent to ann@example.com.")
    (mail,) = app.mail.sent
    assert mail["to"] == "ann@example.com" and "/download?ref=ad-tapes#start" in mail["text"]
    assert sent_count(app) == 1 and not phone.query_selector("[data-file]:visible") and phone.url == url + path + "?ref=ad-tapes"
    assert phone.evaluate("document.documentElement.scrollWidth") == 390


def test_a_computer_has_no_email_box(shop):
    _, page, url = shop
    page.route("https://github.com/**", a_file)
    page.goto(url)
    page.click(".hero >> text=Download it free")
    page.wait_for_selector("#get", state="visible")
    assert page.url.startswith(url + "/download")
    assert not page.query_selector("#topc")


def test_a_mac_picks_its_chip_before_anything_downloads(shop):
    _, page, url = shop
    page = page.context.browser.new_page(user_agent=MAC)
    page.route("https://api.github.com/**", lambda r: r.abort())
    page.goto(url + "/download#start")
    page.wait_for_selector("text=Mac with an Apple chip")
    assert page.url == url + "/download" and not page.is_visible("#started")


@pytest.mark.parametrize("agent,where,files,says", [
    (WINDOWS, "", ["HandDownDrive.exe"], "Run anyway"), (MAC, "", ["HandDownDrive-mac-apple.dmg", "HandDownDrive-mac-intel.dmg"], "Open Anyway"),
    (LINUX, "", ["HandDownDrive-linux.AppImage"], "Allow the file to run"), (LINUX, "#windows", ["HandDownDrive.exe"], "Run anyway")])
def test_the_download_page_shows_the_files_for_this_computer(shop, agent, where, files, says):
    app, page, url = shop
    page = page.context.browser.new_page(user_agent=agent)
    page.route("https://api.github.com/**", lambda r: r.abort())   # GitHub doesn't answer: the links from tiers.json stay
    page.goto(url + "/download" + where)
    page.wait_for_selector("[data-file][href]:visible")
    shown = lambda: [a.get_attribute("href").rsplit("/", 1)[1] for a in page.locator("[data-file]:visible").all()]  # noqa: E731
    assert shown() == files and page.is_visible(f"text={says}")
    if agent != LINUX or where:   # the one shown isn't offered
        page.click(".systems [data-os=linux]")
    assert shown() == ["HandDownDrive-linux.AppImage"]


def test_the_mac_files_come_from_the_newest_release_that_has_them(shop):
    """However many releases came out since."""
    app, page, url = shop
    page = page.context.browser.new_page(user_agent=MAC)
    file = lambda v, name: {"name": name, "state": "uploaded", "browser_download_url": f"https://github.com/x/y/releases/download/{v}/{name}"}  # noqa: E731
    macs = ["HandDownDrive-mac-apple.dmg", "HandDownDrive-mac-intel.dmg"]
    release = lambda n, *names: {"draft": False, "prerelease": False, "published_at": f"2026-12-01T00:{n:02}:00Z",  # noqa: E731
                                 "assets": [file(f"v{n}", x) for x in names]}
    releases = [release(n, "HandDownDrive.exe") for n in range(59, 2, -1)] + [release(1, *macs), release(2, *macs)]
    asked = []
    page.route("https://api.github.com/**", lambda r: (asked.append(r.request.url), r.fulfill(headers={"Access-Control-Allow-Origin": "*"}, json=releases)))
    page.goto(url + "/download")
    page.wait_for_selector('[data-file=mac_intel][href*="/v2/"]')
    assert [a.get_attribute("href").split("/")[-2] for a in page.locator("[data-file]:visible").all()] == ["v2", "v2"]
    assert len(asked) == 1 and asked[0].endswith("per_page=100")


def test_a_personal_key_moves_to_family_on_the_keys_page(shop):
    """A relative asks for a key that Personal can't give: the offer is right there, and afterwards the request can be approved."""
    app, page, url = shop
    page.goto(url + "/prices")
    pay_page(page, '#tiers [data-tier="personal"]')
    page.click("#mc-pay")
    page.wait_for_url("**/thanks*")
    page.evaluate("""fetch('/api/unlock/ask', {method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({email: 'ann@example.com', mine: 'kid@example.com'})}).then((r) => r.json())""")
    page.goto(f"{url}/account#link={app._link(app.store.get_user('ann@example.com'))}")
    page.wait_for_selector("#up-go")
    assert page.is_disabled("#as-yes") and page.inner_text("#up-go") == "Move to Family for $30"
    page.click("#up-go")
    page.wait_for_url("**/mock-checkout.html*")
    page.click("#mc-pay")
    page.wait_for_selector("text=Your key is a Family key now")
    page.click("#th-keys a.btn")
    page.wait_for_selector("#as-yes:enabled")
    assert not page.is_visible("#ac-upgrade")
    page.click("#as-yes")
    page.wait_for_selector("#ac-members:has-text('kid@example.com')")


def test_a_personal_key_moves_to_family_free_during_the_deal(shop):
    app, page, url = shop
    page.goto(url + "/prices")
    pay_page(page, '#tiers [data-tier="personal"]')
    page.click("#mc-pay")
    page.wait_for_url("**/thanks*")
    app.s.tiers["deal"] = {"tier": "family", "name": "Launch price", "price_cents": 3900, "last_day": "January 10", "ends": "2999-01-01T00:00:00Z"}
    page.goto(f"{url}/account#link={app._link(app.store.get_user('ann@example.com'))}")
    page.wait_for_selector("#up-go")
    assert page.inner_text("#up-go") == "Move to Family for free" and "through January 10" in page.inner_text("#up-text")
    page.click("#up-go")
    page.wait_for_selector("#iv-msg:has-text('You have Family now')")
    assert not page.is_visible("#ac-upgrade") and "(0 of 4 sent)" in page.inner_text("#ac-count")


def test_the_deal_says_what_it_costs_after_and_goes_away(shop):
    import time
    from datetime import datetime
    app, page, url = shop
    app.s.tiers["deal"] = {"tier": "family", "name": "Launch price", "price_cents": 3900, "last_day": "January 10",
                           "ends": datetime.fromtimestamp(time.time() + 3600).astimezone().isoformat()}
    page.goto(url + "/prices")
    page.wait_for_selector("#deal:not(.hidden)")
    assert page.inner_text("h1") == "$39 for the full app. No monthly bill."
    banner = page.inner_text("#deal")
    assert "Get a Family key for the price of a Personal key" in banner and "The full app for 5 people, $39." in banner
    assert "Through January 10, then $69." in banner and "then $69" in page.inner_text("#tiers")
    assert page.query_selector("#tiers .was") is None   # never a crossed-out price
    app.s.tiers["deal"] = None
    page.goto(url + "/prices")
    page.wait_for_selector("#tiers [data-order]")
    assert not page.is_visible("#deal") and "$69" in page.inner_text("#tiers")
    for cards in ("#tiers", "#drive-cards", "#gift-buttons"):   # the Family key first, with or without the deal
        assert page.eval_on_selector_all(f"{cards} [data-order]", "b => b.map(x => x.dataset.tier)") == ["family", "personal"]


def test_a_gift_from_the_order_to_the_key(shop):
    app, page, url = shop
    page.goto(url + "/prices#gift")
    page.click('#gift-buttons [data-tier="family"]')
    page.wait_for_url("**/mock-checkout.html*")
    page.click("text=Cancel")
    page.wait_for_selector("#unfinished:not(.hidden)")   # the prices have to load first
    assert "as a gift" in page.inner_text("#unfinished")   # still a gift when they come back to it
    pay_page(page, "#unfinished [data-order]")
    page.click("#mc-pay")
    page.wait_for_url("**/thanks*")
    page.wait_for_selector("text=Nothing was sent to anyone else")
    assert not page.is_visible("#th-keys")

    code = next(o["gift_code"] for o in app.store.orders.values() if o.get("gift_code"))
    page.goto(f"{url}/gift-card#code={code}")
    page.fill("#gc-to", "Grandma Jo")
    page.fill("#gc-note", "For all the photos <b>only you</b> can name.")
    page.emulate_media(media="print")
    card = page.inner_text("main")
    assert "A gift for Grandma Jo" in card and "<b>only you</b>" in card and code[:4] in card and "Changed your mind" not in card
    page.emulate_media(media="screen")

    page.goto(f"{url}/gift")
    page.fill("#gf-code", code.lower())
    page.fill("#gf-email", "jo@example.com")
    page.click("#gf-go")
    page.wait_for_selector("#gf-done:not(.hidden)")
    assert "jo@example.com" in page.inner_text("#gf-text") and app.mail.sent[-1]["to"] == "jo@example.com"


def test_an_ordinary_order_isnt_a_gift(shop):
    app, page, url = shop
    page.goto(url + "/prices#gift")
    page.wait_for_selector("#gift-drive-buttons [data-order]:visible")
    pay_page(page, '#tiers [data-tier="personal"]')
    assert "gift" not in next(iter(app.store.orders.values()))
    page.goto(url + "/prices")
    page.click("text=We email you a card to print")   # the question with the gift buttons opens
    pay_page(page, '#gift-drive-buttons [data-tier="personal"]')
    assert [(o["drive"], o.get("gift")) for o in app.store.orders.values()][-1] == ("drive-2tb", True)


@pytest.mark.parametrize("where", ["/", "/phone-photos"])
def test_one_press_on_the_landing_pages_leads_to_paying(shop, where):
    app, page, url = shop
    page.add_init_script("Object.defineProperty(Navigator.prototype, 'webdriver', {get: () => false})")
    app.s.tiers["deal"] = {"tier": "family", "name": "Launch price", "price_cents": 3900, "last_day": "January 10", "ends": "2999-01-01T00:00:00Z"}
    page.goto(f"{url}{where}?ref=fb")
    page.wait_for_selector("[data-key-what]:has-text('5 people')")
    assert "$39 through January 10, then $69." in page.inner_text("[data-key-what]")
    pay_page(page, "a[data-buy]")
    page.click("text=Cancel")
    page.wait_for_selector("#unfinished:has-text('Family key')")
    app.s.tiers["deal"] = None
    page.goto(url + where)
    page.wait_for_selector("[data-key-what]:has-text('for 1 person')")
    pay_page(page, "a[data-buy]")
    page.click("#mc-pay")
    page.wait_for_selector("#th-wrong:visible")
    assert [(o["tier"], o["ref"]) for o in app.store.orders.values() if "tier" in o] == [("family", "fb"), ("personal", "fb")]


def test_a_buy_button_is_pressed_once_and_says_what_went_wrong(shop):
    app, page, url = shop
    real, asked = app.pay.checkout, []

    def refuse(*a, **k):
        from kinshelf_web.payments import PaymentError
        asked.append(1)
        raise PaymentError("no")
    app.pay.checkout = refuse
    page.goto(url + "/prices")
    button = '#tiers [data-tier="family"]'
    page.wait_for_selector(button)
    label = page.inner_text(button)
    page.evaluate("b => { b = document.querySelector(b); b.click(); b.click(); document.querySelector('#drive-cards [data-order]').click(); }", button)
    page.wait_for_selector("#tiers .buy-msg.bad:has-text('Nothing was charged')")
    assert len(asked) == 1 and page.inner_text(button) == label   # ready for another try
    app.pay.checkout = real
    pay_page(page, button)
    assert len(app.store.orders) == 1


def test_a_buy_link_works_before_the_prices_are_here(shop):
    app, page, url = shop
    page.route("**/api/tiers", lambda r: r.abort())
    page.goto(url)
    page.click("a[data-buy]")
    page.wait_for_url("**/prices*")


def test_a_mistyped_address_is_asked_about_after_paying(shop):
    app, page, url = shop
    page.goto(url + "/prices")
    pay_page(page, '#tiers [data-tier="personal"]')
    page.fill("#mc-email", "ann@gmial.com")
    page.click("#mc-pay")
    page.wait_for_selector("text=Did you mean gmail.com?")


def test_the_lasting_link_to_the_numbers_opens_anywhere_and_changes_nothing(shop):
    from kinshelf_web import numbers
    app, page, url = shop
    page.goto(numbers.make_link(app.s.session_key, url))
    page.wait_for_selector("#slice .box")
    page.click("#lasting-go")
    page.wait_for_function("document.querySelector('#lasting-msg').textContent")
    link = page.input_value("#lasting-link")
    assert link.startswith(url + "/numbers#view=")
    # the sign-in on this device runs out: the plain address still shows the numbers
    page.evaluate("localStorage.setItem('handdowndrive-numbers', 'run.out')")
    page.goto(url + "/numbers")
    page.wait_for_selector("body.viewing #slice .box")
    # another device, and again after a reload, as a bookmark does
    other = page.context.browser.new_page()
    other.goto(link)
    for _ in range(2):
        other.wait_for_selector("body.viewing #slice .box")
        assert not other.is_visible("#give") and not other.is_visible("#reader") and not other.is_visible("#slice form")
        assert other.is_visible("#in") and other.url == link
        other.reload()
    # replaced: the old one asks to sign in
    page.goto(numbers.make_link(app.s.session_key, url))
    page.on("dialog", lambda d: d.accept())
    page.click("#lasting-new")
    page.wait_for_function("document.querySelector('#lasting-msg').textContent.startsWith('The old link')")
    assert page.input_value("#lasting-link") != link
    other.reload()
    other.wait_for_selector("#ask:not(.hidden)")
    assert not other.is_visible("#page")


def test_the_steps_from_visit_to_order_can_be_one_links_alone(shop):
    from kinshelf_web import numbers
    app, page, url = shop
    for ref, steps in (("ad-story-3", ["visit", "visit", "pricing", "download"]), ("ad-tapes", ["visit"])):
        for event in steps:
            app.numbers.count(event, ref=ref)
    app.start_checkout(app._tier("family"), None, "a@example.com", "ad-story-3")
    for o in app.store.orders.values():
        o["live"] = True
    page.goto(numbers.make_link(app.s.session_key, url))
    table = lambda: dict(r.split("\t")[:2] for r in page.eval_on_selector_all(".path tbody tr", "rows => rows.map((r) => [...r.cells].map((c) => c.textContent).join('\\t'))"))
    page.wait_for_selector(".path select")
    assert table()["Visits"] == "3" and table()["Made a free account"] == "0"
    page.select_option(".path select", label="ad-story-3 (2 visits)")
    assert table() == {"Visits": "2", "Saw the prices": "1", "Pressed download": "1", "Pressed a buy or waitlist button": "0", "Joined the waitlist": "0", "Went to pay": "1", "Paid": "0"}
    page.click('.range button:has-text("7 days")')   # the link stays selected
    page.wait_for_function("document.querySelector('.path select').value === '=ad-story-3'")
    assert table()["Visits"] == "2"


def test_the_email_box_on_the_download_page_is_optional_and_hidden_until_switched_on(shop):
    app, page, url = shop
    page.goto(url + "/download")
    page.wait_for_selector("#get", state="visible")
    assert not page.is_visible("#tips")
    app.s.tiers["tips_emails"] = True
    page.reload()
    page.fill("#tips-email", "ann@example.com")
    page.click("#tips-go")
    page.wait_for_selector("text=The link is on its way to ann@example.com.")
    assert [r["platform"] for r in app.store.waitlist()] == ["tips"]


def test_somebody_tries_it_on_the_page_and_nothing_leaves_it(shop, tmp_path):
    """The drawn family first, then photos of their own. The faces part is stood in for: there are no real photos of people in this repo."""
    app, page, url = shop
    page.add_init_script("Object.defineProperty(Navigator.prototype, 'webdriver', {get: () => false})")
    sent = []
    page.on("request", lambda r: r.method == "POST" and sent.append(r.post_data or ""))
    page.goto(url + "/try?ref=ad-story-3-x1b")
    page.fill("#who", "Opa")
    page.press("#who", "Enter")
    page.wait_for_selector("#next:not(.hidden)")
    assert "9 photos of Opa" in page.inner_text("#count") and page.locator("#album li:visible").count() == 9
    page.click("#mine")
    assert "never sent to us" in page.inner_text("#agree") and page.evaluate("!window.TryFaces")   # nothing is fetched before the yes
    page.evaluate("""() => { window.TryFaces = { load: async () => {}, look: async (f) => ({ pic: Object.assign(document.createElement('canvas'), { width: 640, height: 480 }), faces: [{ x: 10, y: 10, w: 90, h: 90 }] }),
      group: (ps) => [[0, 1].map((n) => ({ n, f: ps[n].faces[0] }))] } }""")
    photos = [str(dev_server.SITE / "assets" / "try" / f"{n}.jpg") for n in ("1957-wedding", "1994-lake", "1997-school")]
    with page.expect_file_chooser() as chooser:
        page.click("#yes")
    chooser.value.set_files(photos)
    page.wait_for_selector("#yours:not(.hidden)")
    page.fill("#who2", "Secret Name")
    page.click("#ask2 button")
    page.wait_for_selector("#end:not(.hidden)")
    assert "Secret Name, in 2 photos out of 3" in page.inner_text("#endsays") and page.locator("#album li:visible").count() == 2
    page.evaluate("dispatchEvent(new Event('pagehide'))")   # leaving the page sends its counts
    page.wait_for_timeout(200)
    assert sent and all(len(s) < 400 and "Secret" not in s and "Opa" not in s and "wedding" not in s for s in sent)
    assert any("b-try-found" in s and "ad-story-3-x1b" in s for s in sent)


def test_the_faces_part_of_the_try_page_finds_the_same_person_twice(shop):
    """For real, in the browser: the drawn faces are good enough for it."""
    app, page, url = shop
    asked = []
    page.on("request", lambda r: asked.append((r.method, r.url)))
    page.goto(url + "/try")
    page.click("#ask button")
    page.wait_for_selector("#next:not(.hidden)")
    page.click("#mine")
    with page.expect_file_chooser() as chooser:
        page.click("#yes")
    chooser.value.set_files([str(dev_server.SITE / "assets" / "try" / "1994-lake.jpg"), str(dev_server.SITE / "assets" / "try" / "2000-sofa.jpg")])
    page.wait_for_selector("#yours:not(.hidden)", timeout=60000)
    page.fill("#who2", "Walt")
    page.click("#ask2 button")
    page.wait_for_selector("#end:not(.hidden)")
    assert page.inner_text("#endsays") == "That's Walt, in 2 photos out of 2."
    assert all(u.startswith((url, "blob:")) for _, u in asked) and not [u for m, u in asked if m == "POST" and "/api/" not in u]
