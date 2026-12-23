"""Buying in a real browser: leaving the payment page and coming back. Skipped where there is no Playwright browser."""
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
    page.click(button)
    page.fill("#buy-email", "ann@example.com")
    page.click("#buy-go")
    page.wait_for_url("**/mock-checkout.html*")


def test_the_link_name_survives_a_cancelled_payment(shop):
    app, page, url = shop
    # a customer's browser: one run by a program is counted as ours, under the name "mine" (analytics.js)
    page.add_init_script("Object.defineProperty(Navigator.prototype, 'webdriver', {get: () => false})")
    page.goto(url + "/?ref=fb")
    pay_page(page, '#tiers [data-tier="personal"]')
    page.click("text=Cancel")
    pay_page(page, "#unfinished [data-order]")
    page.click("text=Cancel")
    page.click("#unfinished [data-forget]")
    pay_page(page, '#tiers [data-tier="family"]')
    assert [(o["tier"], o["ref"]) for o in app.store.orders.values()] == [("personal", "fb"), ("personal", "fb"), ("family", "fb")]


def test_someone_who_paid_is_not_asked_to_pay_again(shop):
    app, page, url = shop
    page.goto(url)
    pay_page(page, '#tiers [data-tier="personal"]')
    page.goto(f"{url}/thanks.html?session={next(iter(app.store.orders))}")   # paid, but Stripe's news isn't here yet
    page.click("text=Prices")
    page.wait_for_selector("#tiers [data-order]")
    assert not page.is_visible("#unfinished")


def test_a_refunded_buyers_keys_page_has_no_null(shop):
    app, page, url = shop
    page.goto(url)
    pay_page(page, '#tiers [data-tier="personal"]')
    page.click("#mc-pay")
    page.wait_for_url("**/thanks.html*")
    app.take_back_order(app.store.get_order(next(iter(app.store.orders))), "refunded")
    page.goto(f"{url}/account.html#link={app._link(app.store.get_user('ann@example.com'))}")
    page.wait_for_selector("#acct:not(.hidden)")
    text = page.inner_text("#acct").lower()
    assert "null" not in text and "no working key" in text and "each key works" not in text
