"""Browser tests for the header logo, the search home and the Rescan folder ticks (feedback from 2.x)."""
from .test_app import env  # noqa: F401
from .test_ui_polish import HEADER_SEARCH, app_url, on_home, page, search_from_home, settle  # noqa: F401


def test_logo_is_a_button_that_goes_home_like_the_library_name(page):  # noqa: F811
    logo = page.locator("header.top .logo-btn")
    title = page.locator("header.top .title")
    assert logo.evaluate("e => e.tagName") == "BUTTON"
    assert logo.get_attribute("aria-label") and logo.get_attribute("title") == title.get_attribute("title")
    assert logo.evaluate("e => getComputedStyle(e).cursor") == "pointer"
    for target in (logo, title):
        search_from_home(page, "Maine")
        assert not on_home(page)
        target.click()
        settle(page)
        assert on_home(page)
        assert page.locator(HEADER_SEARCH).input_value() == ""
    # reachable from the keyboard too
    search_from_home(page, "Maine")
    logo.focus()
    page.keyboard.press("Enter")
    settle(page)
    assert on_home(page)
    assert not page.errors


def test_import_button_only_in_header_not_on_search_home(page):  # noqa: F811
    assert on_home(page)
    assert page.locator("header.top .phones-btn").count() == 1
    assert page.locator("#view button", has_text="Import").count() == 0
    assert not page.errors


def test_scan_everything_follows_the_folder_ticks(page):  # noqa: F811
    page.evaluate("scanDialog(S.drive)")  # (looking for new photos keeps the folders in the library: test_ui_import_drive.py)
    page.wait_for_selector(".folders input[type=checkbox]")
    boxes = page.locator(".folders input[type=checkbox]")
    everything, folders = boxes.nth(0), [boxes.nth(i) for i in range(1, boxes.count())]
    assert folders, "the sample drive has folders"
    assert everything.is_checked() and all(b.is_checked() for b in folders)
    folders[0].uncheck()
    assert not everything.is_checked()
    folders[0].check()
    assert everything.is_checked()
    everything.uncheck()
    assert not any(b.is_checked() for b in folders)
    for b in folders:
        b.check()
    assert everything.is_checked()
    assert not page.errors


def test_search_words_stop_before_the_info_button(page):  # noqa: F811
    boxes = """() => [...document.querySelectorAll('.sg-host > input[type=search]')].map((i) => {
      const r = i.getBoundingClientRect(), t = i.parentElement.querySelector('.info-tip').getBoundingClientRect();
      return [i.className, r.right - parseFloat(getComputedStyle(i).paddingRight), t.left]; })"""
    page.wait_for_selector(".sg-host > input.hero-input")
    found = page.evaluate(boxes)
    assert len(found) == 2  # the one in the header and the big one on the search page
    assert all(text_end <= tip for _, text_end, tip in found), found
