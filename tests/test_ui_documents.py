"""Browser test for the Documents tab (documents.js)."""
import pytest

from .test_app import env  # noqa: F401  (fixture)
from .test_ui import app_url, page  # noqa: F401  (fixtures)


def _add_word_file(lib):  # noqa: F811
    from .test_app import scan

    with open(lib.abs_path("Documents/family tree.docx"), "wb") as f:
        f.write(b"PK" + b"x" * 90)
    scan(lib)


@pytest.fixture
def docs(page, app_url):  # noqa: F811
    from familyphotos import server as srv_mod

    _add_word_file(srv_mod.STATE.lib)
    page.goto(app_url + "#/documents")
    page.reload()
    page.wait_for_selector(".doc-card")
    return page


def test_list_filters_and_reload(docs):
    pg = docs
    assert pg.locator(".doc-card").count() == 3 and pg.locator("#tabs button.on").inner_text() == "Documents"
    pg.locator("#dside .facet", has_text="Word").click()
    pg.wait_for_function("document.querySelectorAll('.doc-card').length === 1")
    assert "type=word" in pg.url and pg.locator(".doc-kind").text_content() == "Word"
    pg.reload()
    pg.wait_for_selector(".doc-card")
    assert pg.locator(".doc-card").count() == 1 and "family tree.docx" in pg.inner_text(".doc-card")
    pg.fill("header.top input[type=search]", "grandma")
    pg.wait_for_selector(".doc-card:has-text('letter from grandma')")
    assert "Put it back" in pg.inner_text("#dchips")  # new words start a fresh search
    assert "only count documents that match" in pg.inner_text("#dside")
    pg.click("#dchips .chip.word button")
    pg.wait_for_function("document.querySelectorAll('.doc-card').length === 3")
    pg.fill("header.top input[type=search]", "zebra")
    pg.wait_for_selector(".doc-grid .empty")
    pg.click("#dchips >> text=Clear all")
    pg.wait_for_function("document.querySelectorAll('.doc-card').length === 3")
    pg.go_back()
    pg.wait_for_selector(".doc-grid .empty")
    assert not pg.errors


def test_opening_one(docs):
    pg = docs
    sent = []
    pg.route("**/api/documents/open", lambda r: (sent.append(r.request.post_data_json), r.fulfill(json={"ok": True})))
    pg.locator(".doc-card", has_text="letter from grandma").click()
    pg.wait_for_selector(".viewer iframe.doc-frame")
    pg.wait_for_selector(".viewer .info .doc-open")
    assert "the garden is doing well" in pg.frame_locator(".viewer iframe").locator("body").inner_text()
    info = pg.inner_text(".viewer .info")
    assert "Add tag" in info and "This is…" not in info and "Priority" not in info
    pg.keyboard.press("Escape")
    pg.wait_for_selector(".viewer", state="detached")
    pg.locator(".doc-card", has_text="family tree").click()
    pg.wait_for_selector(".viewer .doc-cant")
    pg.wait_for_selector(".viewer .info h2")
    pg.click(".viewer .doc-cant [data-doc-open=program]")
    pg.click(".viewer .doc-cant [data-doc-open=folder]")
    pg.wait_for_timeout(200)
    assert [x["how"] for x in sent] == ["program", "folder"]
    pg.click(".viewer .info dd button:has-text('Documents')")  # its folder, on this tab
    pg.wait_for_selector(".viewer", state="detached")
    pg.wait_for_function("location.hash.includes('folder=Documents')")
    # (the test's own start script can't reach localStorage inside the letter's sandbox, which is the point of it)
    assert not [e for e in pg.errors if "sandboxed" not in e], pg.errors


def test_photos_say_how_many_documents_match(docs):
    pg = docs
    pg.click("#tabs [data-tab=photos]")
    pg.wait_for_selector(".hero-box")
    pg.fill("header.top input[type=search], .hero-input >> visible=true", "grandma")
    pg.wait_for_selector("#docnote:not([hidden])")
    assert "1 document matches too" in pg.inner_text("#docnote") and not pg.locator(".cell .noimg:has-text('📄')").count()
    pg.click("#docnote button")
    pg.wait_for_selector(".doc-card")
    assert pg.locator(".doc-card").count() == 1 and pg.input_value("header.top input[type=search]") == "grandma"
    assert not pg.errors


def test_keys_and_narrow_window(docs):
    pg = docs
    pg.locator(".doc-card").first.focus()
    pg.keyboard.press("ArrowRight")
    assert pg.evaluate("document.activeElement === document.querySelectorAll('.doc-card')[1]")
    pg.keyboard.press("g")
    pg.keyboard.press("m")
    pg.wait_for_selector("#tabs button.on[data-tab=manage]")
    pg.keyboard.press("g")
    pg.keyboard.press("d")
    pg.wait_for_selector(".doc-card")
    pg.set_viewport_size({"width": 390, "height": 800})
    pg.select_option("#dnarrow select >> nth=0", "word")
    pg.wait_for_function("document.querySelectorAll('.doc-card').length === 1")
    assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not pg.errors


def test_no_tab_without_documents(page, app_url):  # noqa: F811
    from familyphotos import server as srv_mod

    c = srv_mod.STATE.lib.conn()
    c.execute("UPDATE photos SET status='missing' WHERE kind='document'")
    c.commit()
    srv_mod._summary_last.clear()  # changed behind the app's back: while a check still runs, the counts are kept for a moment
    page.reload()
    page.wait_for_selector("#tabs")
    assert not page.locator("#tabs [data-tab=documents]").is_visible()
    page.goto(app_url + "#/documents")
    page.wait_for_selector(".doc-grid .empty")
    assert "Include documents" in page.inner_text(".doc-grid") and not page.errors


def test_pictures_come_by_themselves_and_a_word_file_opens(docs):
    from familyphotos import server as srv_mod

    from . import sample_documents as papers
    from .test_app import scan

    pg, lib = docs, srv_mod.STATE.lib
    pg.wait_for_selector(".doc-card:has-text('recipe card') .doc-page img")
    pg.wait_for_selector(".doc-card:has-text('family tree') .doc-blank.never", state="attached")  # not really a Word file: shown by its name
    papers.docx(lib.abs_path("Documents/pie.docx"), "Apple pie", ["- 6 apples", "<script>window.parent.hacked = 1</script>"])
    papers.xlsx(lib.abs_path("Documents/budget.xlsx"), [["What", "Paid"], ["Oil", 310]])
    scan(lib)
    pg.reload()
    pg.wait_for_selector(".doc-card:has-text('pie.docx') .doc-page img")  # nobody pressed anything
    pg.wait_for_function("(() => { const i = [...document.querySelectorAll('.doc-card')].find((c) => c.innerText.includes('pie.docx')).querySelector('img');"
                         " return i.complete && i.naturalHeight === 800; })()")
    pg.locator(".doc-card", has_text="pie.docx").click()
    frame = pg.frame_locator(".viewer iframe.doc-frame")
    frame.locator("h1").wait_for()
    assert frame.locator("h1").inner_text() == "Apple pie" and "6 apples" in frame.locator("body").inner_text()
    assert "<script>" in frame.locator("body").inner_text() and pg.evaluate("window.hacked === undefined")
    frame.locator("h1").click()
    pg.keyboard.press("Escape")  # also while the page itself has the keyboard
    pg.wait_for_selector(".viewer", state="detached")
    pg.locator(".doc-card", has_text="budget").click()
    frame = pg.frame_locator(".viewer iframe.doc-frame")
    assert "$310.00" in frame.locator(".sheet").inner_text()
    assert not [e for e in pg.errors if "sandboxed" not in e], pg.errors
