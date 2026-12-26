"""Browser test for printed dates (printed.js). Skipped when Playwright or a Chromium build isn't installed."""
from familyphotos import printed

from .manage_boxes import open_tool
from .test_app import env  # noqa: F401  (fixture)
from .test_printed import SAYS, SURE
from .test_ui import app_url, page  # noqa: F401  (fixtures)


def _ready(monkeypatch):
    monkeypatch.setattr(printed, "support", lambda: {"ok": True, "models_ready": True, "download_mb": 27})
    monkeypatch.setattr(printed, "engine", lambda: type("E", (), {"analyze": lambda self, img: SAYS[SURE]})())


def _lib():
    from familyphotos import server as srv_mod

    return srv_mod.STATE.lib


def test_fix_the_date_offers_the_printed_one(page, monkeypatch):  # noqa: F811
    _ready(monkeypatch)
    pid = _lib().conn().execute("SELECT id FROM photos WHERE date_source='file' AND kind='photo' AND status='ok'").fetchone()[0]
    page.evaluate("id => { fixDateDialog([id]); }", pid)
    row = page.locator(".modal .pd-found")
    row.wait_for()
    assert "June 22, 1998" in row.inner_text() and "Printed on the photo" in row.inner_text()
    page.wait_for_function("document.querySelector('.pd-strip').naturalWidth > 0")
    row.locator("button").click()
    page.wait_for_function("document.querySelector('#toast').textContent.includes('Date fixed.')")
    assert tuple(_lib().conn().execute("SELECT taken_at, date_source FROM photos WHERE id=?", (pid,)).fetchone()) == ("1998-06-22T12:00:00", "user")
    assert not page.errors


def test_dates_page_reads_shows_and_saves(page, monkeypatch):  # noqa: F811
    _ready(monkeypatch)
    page.evaluate("S.view = 'manage'; S.tool = null; renderView()")
    open_tool(page, "dates")
    page.click(".pd-panel button:has-text('for a printed date')")
    page.wait_for_selector(".pd-tile")
    page.wait_for_function("!document.querySelector('.pd-panel .bar')", timeout=60000)
    n = page.locator(".pd-tile").count()
    assert n == printed.waiting(_lib()) and n > 1
    page.locator(".pd-tile input").first.uncheck()
    page.click(f".pd-panel button:has-text('Use {'this date' if n == 2 else f'these {n - 1} dates'}')")
    page.wait_for_function("document.querySelector('#toast').textContent.includes('Date fixed for')")
    page.wait_for_function("document.querySelectorAll('.pd-tile').length === 1")
    assert not page.locator(".pd-tile input").first.is_checked()
    page.wait_for_selector(".fd-plan")  # the fixed dates wait below, ready to be saved in the files
    page.click("#toast button:has-text('Undo')")
    page.wait_for_function(f"document.querySelectorAll('.pd-tile').length === {n}")
    assert not page.errors


def test_a_sheet_with_several_dates_is_ticked(page, monkeypatch):  # noqa: F811
    monkeypatch.setattr(printed, "support", lambda: {"ok": True, "models_ready": True, "download_mb": 27})
    sheet = printed.Found(["1999-12-25"], "DEC 25 1999", 0.95, (0.5, 0.8, 0.4, 0.08), ["1999-11-27", "1999-12-13"])
    monkeypatch.setattr(printed, "engine", lambda: type("E", (), {"analyze": lambda self, img: sheet})())
    pid = _lib().conn().execute("SELECT id FROM photos WHERE date_source='file' AND kind='photo' AND status='ok'").fetchone()[0]
    page.evaluate("id => { fixDateDialog([id]); }", pid)
    ticks = page.locator(".pd-ticks label")
    ticks.first.wait_for()
    assert [t.strip() for t in ticks.all_inner_texts()] == ["November 27, 1999", "December 13, 1999", "December 25, 1999"]
    assert page.locator(".pd-ticks input:checked").count() == 0  # nobody wants them all, so none is ticked for them
    ticks.nth(0).click()
    ticks.nth(2).click()
    page.wait_for_function("document.querySelector('.fd-says').textContent.includes('also shows up for December 25, 1999')")
    page.locator(".modal input[aria-label=Date]").press("Enter")
    page.wait_for_function("document.querySelector('#toast').textContent.includes('Date fixed.')")
    assert _lib().conn().execute("SELECT taken_at FROM photos WHERE id=?", (pid,)).fetchone()[0].startswith("1999-11-27")
    assert [r[0] for r in _lib().conn().execute("SELECT day FROM photo_dates WHERE photo_id=?", (pid,))] == ["1999-12-25"]
    assert not page.errors
