"""Photos on their way out never leave a page empty: the lists are filled with the ones after them, however long the delete takes."""
import json
import threading

import pytest

from familyphotos import dupes

from .test_app import call, env  # noqa: F401  (fixture and helper)
from .manage_boxes import open_tool
from .test_ui_manage import page as manage_page  # noqa: F401  (fixture)


@pytest.fixture()
def held(manage_page, monkeypatch):  # noqa: F811
    """The page, and an event that lets the deletes go ahead: until then every one of them waits, like on a slow drive."""
    go, real = threading.Event(), dupes.delete_files

    def slow(*a, **kw):
        assert go.wait(60)
        return real(*a, **kw)
    monkeypatch.setattr(dupes, "delete_files", slow)
    yield manage_page, go
    go.set()


def base(page):  # noqa: F811
    return page.url.split("/#")[0]


def ask(page, path):  # noqa: F811
    return json.loads(call(base(page), path)[1])


def delete_page(page):  # noqa: F811
    page.click("button:text-is('Select this page')")
    page.click(".blur-bar button.danger")
    if page.locator(".modal .archive-choice").count():
        page.click(".modal button.danger")
    page.wait_for_selector(".modal .last-copy input, .modal .actions button.danger:enabled")
    if page.locator(".modal .last-copy input").count():  # there is no other copy of these
        page.check(".modal .last-copy input")
    page.click(".modal .actions button.danger:text-matches('^Delete [0-9]+ files')")
    page.wait_for_selector(".modal", state="detached")


def blurry_ids(page):  # noqa: F811
    return page.evaluate("[...document.querySelectorAll('.blur-tile img')].map((i) => +i.src.match(/thumb.(\\d+)/)[1])")


def test_blurry_page_fills_up_again_while_the_deleted_photos_are_still_going(held):
    page, go = held
    page.evaluate("BL.per = 24")
    open_tool(page, "blurry")
    page.wait_for_selector(".blur-tile")
    total = ask(page, "/api/blurry")["total"]
    first = blurry_ids(page)
    assert len(first) == 24 and total >= 40
    delete_page(page)
    page.wait_for_function(f"document.querySelector('.pager').innerText.includes('of {total - 24}')")
    after = blurry_ids(page)
    assert len(after) == min(24, total - 24) and not set(first) & set(after)
    assert f"All ({total - 24})" in page.locator("select[aria-label=Show]").inner_text()  # says the same as the pages
    go.set()
    page.wait_for_selector("#toast:has-text('Deleted 24 files')")
    assert ask(page, "/api/blurry")["total"] == total - 24
    assert not page.errors


def test_an_older_answer_never_draws_over_a_newer_one(held):
    page, go = held
    page.evaluate("BL.per = 24")
    open_tool(page, "blurry")
    page.wait_for_selector(".blur-tile")
    # the first of two answers comes last
    page.evaluate("""async () => {
      const real = window.fetch; let held = null, n = 0;
      window.fetch = (u, o) => (String(u).startsWith('/api/blurry?') && !n++ ? new Promise((ok) => { held = () => ok(real(u, o)); }) : real(u, o));
      const v = document.querySelector('.blur-view').parentElement;
      BL.page = 0; const a = viewBlurry(v, true);
      BL.page = 1; await viewBlurry(v, true);
      held(); await a;
      window.fetch = real;
    }""")
    assert "25–" in page.locator(".pager").first.inner_text()
    want = [x["id"] for x in ask(page, "/api/blurry?limit=24&offset=24")["items"]]
    assert blurry_ids(page) == want
    assert not page.errors


def test_photos_tab_fills_up_again(held):
    page, go = held
    n = ask(page, "/api/photos?limit=1000")["total"]
    ids = [x["id"] for x in ask(page, "/api/photos?limit=30&order=desc")["items"]]
    page.evaluate("""(ids) => archiveJob('delete', [{ ids, keep_id: null }], ids.length, null, null, true)""", ids)
    page.wait_for_function("GOING.size === 30")
    r = page.evaluate("api('/api/photos?limit=30&order=desc')")
    assert r["total"] == n - 30 and len(r["items"]) == min(30, n - 30) and not {x["id"] for x in r["items"]} & set(ids)
    f = page.evaluate("api('/api/facets?order=desc')")
    assert sum(y["n"] for y in f["years"]) <= n - 30
    go.set()
    page.wait_for_function("GOING.size === 0")
    assert ask(page, "/api/photos?limit=1000")["total"] == n - 30


def test_archiving_from_an_open_photo_goes_on_to_the_next_one(held, monkeypatch):
    """Nobody waits, and nobody is sent back to the start: not in the open photo, not on the page behind it, not for a video."""
    from familyphotos import archive

    page, go = held
    real = archive.archive_files

    def slow(*a, **kw):
        assert go.wait(60)
        return real(*a, **kw)
    monkeypatch.setattr(archive, "archive_files", slow)
    page.evaluate("location.hash = '#/photos?mode=gallery'")
    page.wait_for_selector(".cell")
    ids = page.evaluate("S.items.map((x) => x.id)")
    top = "document.scrollingElement.scrollTop"
    page.locator(".cell").nth(12).click()
    for k in (12, 13):
        page.wait_for_selector(".viewer button:has-text('Archive or delete')")
        page.click(".viewer button:has-text('Archive or delete')")
        page.click(".modal button.primary:has-text('Archive it')")
        page.wait_for_selector(".modal", state="detached")
        page.wait_for_function(f"document.querySelector('.viewer') && S.items[viewerIdx].id === {ids[k + 1]}")
        page.wait_for_function(f"document.querySelector('.viewer').innerText.includes('13 of {len(ids) - k + 11}')")
    page.keyboard.press("Escape")
    page.wait_for_selector(".viewer", state="detached")
    assert page.evaluate("S.items.map((x) => x.id)") == ids[:12] + ids[14:]
    # picked photos leave the page where it is, and the ones after them open as themselves
    page.evaluate("document.querySelectorAll('.cell')[20].scrollIntoView({ block: 'center' })")
    at = page.evaluate(top)
    assert at > 0
    page.locator(".cell").nth(20).click(modifiers=["Control"])
    page.click(".actionbar button:has-text('Archive or delete')")
    page.click(".modal button.primary:has-text('Archive it')")
    page.wait_for_function(f"!S.items.some((x) => x.id === {ids[22]})")
    assert abs(page.evaluate(top) - at) < 400
    page.locator(".cell").nth(20).click()
    page.wait_for_function(f"document.querySelector('.viewer') && S.items[viewerIdx].id === {ids[23]}")
    page.keyboard.press("Escape")
    page.wait_for_selector("#workbar:has-text('Archiving Photos')")
    go.set()
    page.wait_for_selector("#toast:has-text('Archived 3 files')")
    assert not page.errors


def test_archive_fills_up_again_and_a_photo_that_stayed_comes_back(held, monkeypatch):
    page, go = held
    ids = [x["id"] for x in ask(page, "/api/blurry?limit=40")["items"]]
    page.evaluate("(ids) => archiveJob('archive', [{ ids, keep_id: null }], ids.length)", ids)
    page.wait_for_function("GOING.size === 0")
    page.evaluate("AR.per = 24; location.hash = '#/archive'")
    page.wait_for_selector(".archive-tile")
    assert page.locator(".archive-tile").count() == 24

    def refused(lib, some, *a, **kw):
        assert go.wait(60)
        return {"moved": 0, "deleted": 0, "freed": 0, "errors": [{"path": "", "error": "It's open in another program."} for _ in some]}
    monkeypatch.setattr(dupes, "delete_files", refused)
    delete_page(page)
    page.wait_for_function("document.querySelectorAll('.archive-tile').length === 16")
    go.set()
    page.wait_for_function("document.querySelectorAll('.archive-tile').length === 24")  # none of them went: they're all here again
    assert not page.errors
