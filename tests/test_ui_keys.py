"""Browser tests for the keyboard shortcuts (keys.js), run in headless Chromium.

Skipped when Playwright or a Chromium build isn't installed. CI installs both.
"""
import os

import pytest

from .manage_boxes import open_tool
from .test_app import env, scan  # noqa: F401  (fixture and helper)
from .test_ui import app_url, page  # noqa: F401  (fixtures)

if os.environ.get("FAMILYPHOTOS_REQUIRE_UI_TESTS"):
    import playwright.sync_api  # noqa: F401
else:
    pytest.importorskip("playwright.sync_api")


def _body(pg):
    pg.evaluate("document.activeElement && document.activeElement.blur()")


def test_question_mark_opens_help(page):
    _body(page)
    page.keyboard.press("?")
    page.wait_for_selector(".modal.keys-help")
    text = page.text_content(".modal.keys-help")
    for word in ("Anywhere", "Photos", "One photo", "Go to Manage"):
        assert word in text
    page.keyboard.press("Escape")
    page.wait_for_selector(".modal.keys-help", state="detached")
    page.keyboard.press("?")  # opens again after closing
    page.wait_for_selector(".modal.keys-help")
    assert not page.errors


def test_help_is_under_settings(page):
    assert page.locator("header.top button", has_text="?").count() == 0
    page.click("#tabs button[data-tab=manage]")
    open_tool(page, "help")
    page.wait_for_selector(".tool-body .help-item")
    page.click("text=Show the shortcuts")
    page.wait_for_selector(".modal.keys-help")
    assert not page.errors


def test_g_m_goes_to_manage_and_numbers(page):
    _body(page)
    page.keyboard.press("g")
    page.keyboard.press("m")
    page.wait_for_selector("#tabs button.on[data-tab=manage]")
    page.keyboard.press("1")
    page.wait_for_selector("#tabs button.on[data-tab=photos]")
    page.keyboard.press("g")
    page.keyboard.press("o")  # People opens under Manage
    page.wait_for_selector(".crumb .back")
    page.wait_for_selector("#tabs button.on[data-tab=manage]")
    assert not page.errors


def test_slash_focuses_search_and_typing_is_ignored(page):
    _body(page)
    page.keyboard.press("/")
    assert page.evaluate("document.activeElement.matches('header.top input[type=search]')")
    side = page.evaluate("document.querySelector('.layout').classList.contains('side-closed')")
    page.keyboard.type("gm f1?t")
    assert page.input_value("header.top input[type=search]") == "gm f1?t"
    assert page.evaluate("document.querySelector('#tabs button.on').dataset.tab") == "photos"
    assert not page.query_selector(".modal.keys-help")
    assert page.evaluate("document.querySelector('.layout').classList.contains('side-closed')") == side
    assert not page.errors


def test_f_toggles_sidebar(page):
    _body(page)
    assert not page.evaluate("document.querySelector('.layout').classList.contains('side-closed')")
    page.keyboard.press("f")
    assert page.evaluate("document.querySelector('.layout').classList.contains('side-closed')")
    page.keyboard.press("f")
    assert not page.evaluate("document.querySelector('.layout').classList.contains('side-closed')")
    assert not page.errors
