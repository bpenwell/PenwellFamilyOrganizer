"""Search-box autocomplete: /api/suggest and the dropdown under the search boxes (headless Chromium).

Browser tests are skipped when Playwright or a Chromium build isn't installed. CI installs both.
"""
import json
import os

import pytest

from familyphotos import server as srv_mod

from .test_app import lib, env, scan  # noqa: F401  (fixtures and helper)
from .test_ui import app_url  # noqa: F401  (fixture)

if os.environ.get("FAMILYPHOTOS_REQUIRE_UI_TESTS"):
    import playwright.sync_api as playwright
else:
    playwright = pytest.importorskip("playwright.sync_api")


def test_suggest_terms(lib):  # noqa: F811
    lib.set_person("Alex", None, "Lexi")
    s = srv_mod.suggest_terms
    assert [(x["label"], x["kind"], x["query"]) for x in s(lib, "al")] == [("Alex", "Person", "Alex")]
    assert s(lib, "lex")[0]["label"] == "Alex"  # by nickname
    # completes the word being typed, keeps the rest
    beach = next(x for x in s(lib, "Alex bea") if x["label"] == "beach")
    assert beach["query"] == "Alex beach" and beach["count"] == 1 and beach["kind"] == "Tag"
    # places answer to any part of their path; several words at once
    assert s(lib, "bar har")[0]["query"] == "Bar Harbor"
    assert any(x["label"] == "Maine" and x["kind"] == "Place" for x in s(lib, "mai"))
    # years and decades, most photos first
    y = s(lib, "200")
    assert y[0] == {"label": "2000s", "kind": "Decade", "count": 6, "query": "2000s", "typed": "200"}
    assert ("2005", "Year", 5) in [(x["label"], x["kind"], x["count"]) for x in y]
    assert s(lib, "") == [] and s(lib, "Alex ") == [] and s(lib, "Alex") == []
    assert len(s(lib, "2")) <= 8
    # a suggestion that starts with the words before it doesn't repeat them
    assert srv_mod._without_overlap("Grandpa", "Grandpa Walt") == ""
    assert srv_mod._without_overlap("Alex at", "At the lake 1994") == "Alex"
    assert srv_mod._without_overlap("Alex", "beach") == "Alex"


@pytest.fixture()
def home(app_url):  # noqa: F811
    with playwright.sync_playwright() as p:
        exe = next((x for x in ("/usr/bin/google-chrome", "/opt/pw-browsers/chromium") if os.path.exists(x)), None)
        try:
            browser = p.chromium.launch(executable_path=exe) if exe and exe.endswith("chrome") else p.chromium.launch()
        except Exception as e:
            if os.environ.get("FAMILYPHOTOS_REQUIRE_UI_TESTS"):
                raise
            pytest.skip(f"no browser: {e}")
        pg = browser.new_page()
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.add_init_script("localStorage.setItem('fp.recent', " + json.dumps(json.dumps(["beach in 2005"])) + ")")
        pg.goto(app_url)
        pg.wait_for_selector(".hero-input")
        pg.errors = errors
        yield pg
        browser.close()


def test_api_suggest_over_http(home, app_url):  # noqa: F811
    r = home.request.get(app_url + "api/suggest?q=" + "Alex%20bea")
    assert r.ok
    assert {"label": "beach", "kind": "Tag", "count": 1, "query": "Alex beach", "typed": "bea"} in r.json()["suggestions"]


def test_hero_suggestions_keyboard(home):
    box = home.locator(".hero-input")
    box.click()
    # an empty box shows recent searches
    home.wait_for_selector(".hero-box .sg-box .sg-item.recent")
    assert "beach in 2005" in home.inner_text(".hero-box .sg-box")
    # The page searches by itself 350 ms after the last key and replaces this box, list and all. On a slow computer
    # that came before the list was up, so hold that search back: this test is about picking from the list.
    home.evaluate("""() => { const real = window.setTimeout;
      window.setTimeout = (fn, ms, ...rest) => real(fn, ms === 350 ? 60000 : ms, ...rest); }""")
    box.press_sequentially("Alex ba")
    item = home.locator(".hero-box .sg-item", has_text="Bar Harbor")
    item.wait_for()
    assert "Place" in item.inner_text() and "1" in item.locator(".sg-count").inner_text()
    assert home.locator(".hero-box .sg-item .sg-hit").first.inner_text().lower() == "ba"
    # Down + Enter picks the first suggestion, which completes the word being typed
    first = home.locator(".hero-box .sg-item").first.locator(".sg-label").inner_text()
    box.press("ArrowDown")
    assert "on" in home.locator(".hero-box .sg-item").first.get_attribute("class")
    box.press("Enter")
    top = home.locator("header.top input[type=search]")
    home.wait_for_function("document.querySelector('header.top input[type=search]').value.startsWith('Alex ')")
    assert first.startswith(top.input_value())
    home.wait_for_selector("#chips .total")
    assert not home.locator("header.top .sg-box").is_visible()
    assert not home.errors


def test_header_suggestions_mouse_tab_escape(home):
    home.locator(".hero-input").press_sequentially("beach")
    top = home.locator("header.top input[type=search]")
    top.wait_for()
    home.wait_for_selector("#chips .total")
    assert top.get_attribute("data-suggest") == "1"
    top.fill("")
    top.press_sequentially("Ma")
    home.wait_for_selector("header.top .sg-box .sg-item")
    top.press("Escape")
    assert not home.locator("header.top .sg-box").is_visible()
    # Tab fills in the suggestion and keeps typing
    top.press_sequentially("i")
    home.wait_for_selector("header.top .sg-item", state="visible")
    top.press("Tab")
    assert top.input_value() == "Maine "
    assert top.evaluate("el => el === document.activeElement")
    # mouse click runs the search
    top.fill("")
    top.press_sequentially("bea")
    home.locator("header.top .sg-item:not(.recent)", has_text="beach").click()
    home.wait_for_function("document.querySelector('header.top input[type=search]').value === 'beach'")
    assert not home.locator("header.top .sg-box").is_visible()
    assert "beach" in json.loads(home.evaluate("localStorage.getItem('fp.recent')"))
    # leaving the box closes the list
    top.fill("")
    top.press_sequentially("Al")
    home.wait_for_selector("header.top .sg-item", state="visible")
    top.evaluate("el => el.blur()")
    assert not home.locator("header.top .sg-box").is_visible()
    assert not home.errors


def test_exact_phrase_and_its_hint(home):
    tip = home.locator(".hero-box .info-tip")
    assert '"double quotes"' in tip.get_attribute("data-tip")
    home.locator(".hero-input").fill('"bar harbor"')
    home.wait_for_selector("#chips .chip")
    assert "bar harbor" in home.inner_text("#chips .chip") and "1 item" in home.inner_text("#chips .total")
    top_tip = home.locator("header.top .search .info-tip")
    top_tip.hover()
    assert top_tip.evaluate("e => getComputedStyle(e, '::after').display") == "block"
    # only where exactly that was said, as whole words
    assert home.evaluate("""() => ['Happy  Birthday!', 'happy birthdays', 'unhappy birthday'].map((s) => phraseRx('happy birthday').test(s))""") == [True, False, False]
    assert home.evaluate("() => phraseRx('a.b (c) - [d]/$').source.length > 0")
    assert not home.errors
