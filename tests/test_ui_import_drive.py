"""Browser test for Import from another drive: pick the drive, open folders, leave some out, see what's new, bring them over."""
import os

from familyphotos import drives

from .sample_drive import _img
from .test_app import env  # noqa: F401  (fixture)
from .test_ui_phones import page  # noqa: F401  (fixture)
from .manage_boxes import open_drives, open_tool
from .waiting import until

SHOTS = os.environ.get("IMPORT_SHOT_DIR")


def _shot(pg, name):
    if SHOTS:
        pg.wait_for_timeout(300)
        pg.screenshot(path=os.path.join(SHOTS, name))


def test_pick_folders_on_another_drive(page, tmp_path, monkeypatch):  # noqa: F811
    root = str(tmp_path / "Old drive")
    colors = [(40, 90, 160), (190, 120, 60), (70, 140, 90), (150, 70, 110), (90, 90, 150), (200, 170, 90)]
    for i, (folder, when) in enumerate([("Pictures/Lighthouse trip", "2014:06:02"), ("Pictures/Lighthouse trip", "2014:06:03"), ("Pictures/Garden party", "2016:07:09"),
                                        ("Pictures/From a friend", "2015:03:04"), ("Work/Site visit", "2017:02:01"), ("Cars", "2012:05:05")]):
        _img(os.path.join(root, *folder.split("/"), f"P{i}.jpg"), colors[i], exif_date=when + " 10:00:00")
    monkeypatch.setenv("FAMILYPHOTOS_ROOTS", os.environ["FAMILYPHOTOS_ROOTS"] + os.pathsep + root)
    vid = next(d for d in drives.list_drives() if d["root"] == os.path.abspath(root))["volume_id"]

    open_tool(page, "phones")
    page.wait_for_selector(".ph-apps")
    _shot(page, "import-start.jpg")
    open_drives(page)
    page.wait_for_selector(".ph-drive")
    page.check(f".ph-drive input[value='{vid}']")
    page.wait_for_selector(".ph-pick-go")
    assert page.locator(".ph-pick-go").is_disabled()  # nothing is ticked for them
    page.check(".tree input[value='Pictures']")
    page.click("[aria-label='Folders in Pictures']")
    friend = page.locator(".tree input[value='Pictures/From a friend']")
    friend.wait_for()
    assert friend.is_checked()  # follows the folder it's in
    friend.uncheck()
    assert page.locator(".tree input[value='Pictures']").evaluate("(b) => b.indeterminate")
    assert "1 folder, without 1 folder inside" in page.locator(".ph-pick").inner_text()
    _shot(page, "import-folders.jpg")
    page.click(".ph-pick-go")
    page.wait_for_selector(".ph-go", timeout=15000)
    assert "3 new" in page.locator(".ph-summary").inner_text()
    assert "Lighthouse trip" in page.locator(".ph-folders").inner_text() and page.locator(".ph-name").count() == 0
    _shot(page, "import-new.jpg")
    page.click(".ph-back")  # Change the folders: still as they were picked
    page.wait_for_selector(".ph-pick-go:enabled")
    assert page.locator(".tree input[value='Pictures']").evaluate("(b) => b.indeterminate")
    page.click(".ph-pick-go")
    page.wait_for_selector(".ph-go", timeout=15000)
    page.click(".ph-go")
    page.wait_for_selector(".ph-see:enabled", timeout=60000)
    _shot(page, "import-done.jpg")
    assert os.path.isfile(os.path.join(page.drive, "Photos", "2014", "June", "P0.jpg"))
    assert not page.errors


def test_scan_box_adds_folders_and_never_takes_any_out(page):  # noqa: F811
    root = page.drive
    src = os.path.join(root, "Pictures", "Maine", "IMG_1001.jpg")
    page.evaluate("async () => { await api('/api/scan', { volume_id: S.drive.volume_id, folders: ['', 'Old PC/Keep'], skip: ['Old PC'] }); }")
    until(page, "(await api('/api/scan')).state === 'done'")
    for i, rel in enumerate(["Old PC/a/b", "Old PC/c", "Old PC/Keep"]):
        for n in range(i + 1):
            _img(os.path.join(root, *rel.split("/"), f"N{i}{n}.jpg"), (20 + 60 * i, 50 * n, 90), exif_date=f"2011:0{i + 1}:0{n + 1} 10:00:00")
    assert os.path.isfile(src)
    page.evaluate("async () => { await api('/api/scan', {}); }")
    until(page, "(await api('/api/scan')).state === 'done'")
    asked = []
    page.on("dialog", lambda d: (asked.append(d.message), d.accept()))
    page.evaluate("scanDialog(S.drive, true)")
    old = page.locator(".tree input[value='Old PC']")
    old.wait_for()
    row = page.locator(".tree-row", has=page.locator("input[value='Old PC']"))
    page.wait_for_function("[...document.querySelectorAll('.tree-row')].some((r) => r.innerText.includes('Old PC') && r.innerText.includes('6 photos') && !r.innerText.includes('so far'))")
    assert page.locator(".tree input[value='Pictures']").is_disabled() and page.locator(".tree input[value='Pictures']").is_checked()
    assert page.locator(".tree input[value='']").is_disabled() and old.is_enabled()
    assert not page.locator("label:has-text('Include documents') input").is_checked()
    # what's inside is there before it's clicked: nothing is asked for on the way
    page.evaluate("() => { window.asked = []; const f = window.fetch; window.fetch = (u, o) => { if (String(u).includes('/quick')) asked.push(u); return f(u, o); }; }")
    row.locator(".tree-turn").click()
    assert page.locator(".tree input[value='Old PC/c']").is_visible() and page.evaluate("asked.length") == 0
    keep = page.locator(".tree input[value='Old PC/Keep']")
    page.wait_for_function("document.querySelector(\".tree input[value='Old PC/Keep']\").disabled")
    assert keep.is_checked()
    old.check()
    assert page.locator(".tree input[value='Old PC/c']").is_checked()
    old.click()  # changed their mind: what was in the library before is still ticked
    assert keep.is_checked() and not page.locator(".tree input[value='Old PC/c']").is_checked()
    old.click()
    page.locator(".tree input[value='Old PC/c']").uncheck()
    _shot(page, "scan-folders.png")
    # the scans above are "done" as well: only ask how it stands once this one has begun
    with page.expect_response(lambda r: r.url.endswith("/api/scan") and r.request.method == "POST"):
        page.click("text=Start looking")
    until(page, "(await api('/api/scan')).state === 'done'")
    assert page.evaluate("async () => (await api('/api/folders?volume_id=' + S.drive.volume_id)).picked") == {"take": [], "skip": ["Old PC/c"]}
    assert not asked and not page.errors


def test_scan_box_with_very_many_folders(page):  # noqa: F811
    for i in range(450):
        os.makedirs(os.path.join(page.drive, "Many", f"F{i:03}", "in"))
    page.evaluate("scanDialog(S.drive, true)")
    page.click("[aria-label='Folders in Many']")
    page.wait_for_selector(".tree input[value='Many/F000']")
    assert page.locator(".tree input[value^='Many/F']").count() == 200
    page.locator(".tree-rest", has_text="250 more folders").wait_for()
    # The rest comes as the button at the end is scrolled to, once or more. It's done in one step, and as often as needed: the button
    # is a new one each time an answer about the folder comes in, and it may load twice before anyone sees "50 more folders".
    page.wait_for_function("""() => { const rest = document.querySelector(".tree-rest"); if (rest) rest.scrollIntoView();
                                      return document.querySelectorAll(".tree input[value^='Many/F']").length === 450; }""")
    page.wait_for_function("document.querySelectorAll('.tree-rest').length === 0")
    last = page.locator(".tree-row", has=page.locator("input[value='Many/F449']"))
    last.scroll_into_view_if_needed()  # the ones on screen are asked for, wherever they are
    last.locator(".tree-turn:not(.soft):not(.none)").wait_for()
    assert not page.errors


def test_documents_come_only_when_ticked(page, tmp_path, monkeypatch):  # noqa: F811
    root = str(tmp_path / "Old drive")
    _img(os.path.join(root, "Lighthouse trip", "P0.jpg"), (40, 90, 160), exif_date="2014:06:02 10:00:00")
    for name in ("hotel.pdf", "packing list.docx"):
        with open(os.path.join(root, "Lighthouse trip", name), "wb") as f:
            f.write(b"%PDF mine " + name.encode())
    monkeypatch.setenv("FAMILYPHOTOS_ROOTS", os.environ["FAMILYPHOTOS_ROOTS"] + os.pathsep + root)
    vid = next(d for d in drives.list_drives() if d["root"] == os.path.abspath(root))["volume_id"]
    open_tool(page, "phones")
    open_drives(page)
    page.check(f".ph-drive input[value='{vid}']")
    page.check(".tree input[value='Lighthouse trip']")
    page.click(".ph-pick-go")
    page.wait_for_selector(".ph-go", timeout=15000)
    assert not page.is_checked(".ph-docs") and "2 PDF, Word and similar files" in page.inner_text(".ph-docs-row")
    assert page.inner_text(".ph-go") == "Import 1 photo"
    page.check(".ph-docs")
    assert page.inner_text(".ph-go") == "Import 1 photo and 2 documents"
    _shot(page, "import-documents.jpg")
    page.click(".ph-go")
    page.wait_for_selector(".ph-see-docs:enabled", timeout=60000)
    assert page.inner_text(".ph-done-title") == "1 photo and 2 documents saved to your drive"
    _shot(page, "import-documents-done.jpg")
    page.click(".ph-see-docs")
    page.wait_for_selector(".doc-card")
    assert page.locator(".doc-card").count() == 2 and page.locator("#tabs button.on").inner_text() == "Documents"
    assert not page.errors
