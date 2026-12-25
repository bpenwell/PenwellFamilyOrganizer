"""Browser test for Import from another drive: pick the drive, open folders, leave some out, see what's new, bring them over."""
import os

from familyphotos import drives

from .sample_drive import _img
from .test_app import env  # noqa: F401  (fixture)
from .test_ui_phones import page  # noqa: F401  (fixture)
from .manage_boxes import open_tool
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
    page.wait_for_selector(".ph-other")
    _shot(page, "import-start.jpg")
    page.click(".ph-pick-open")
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


def test_scan_box_opens_folders(page):  # noqa: F811
    page.evaluate("scanDialog(S.drive, true)")
    page.wait_for_selector(".tree [aria-label='Folders in Pictures']")
    page.click("[aria-label='Folders in Pictures']")
    maine = page.locator(".tree input[value='Pictures/Maine']")
    maine.uncheck()
    assert page.locator(".tree input[value='']").evaluate("(b) => b.indeterminate")
    _shot(page, "scan-folders.jpg")
    page.on("dialog", lambda d: d.accept())
    page.click("text=Start looking")
    until(page, "(await api('/api/scan')).state === 'done'")
    assert page.evaluate("async () => (await api('/api/folders?volume_id=' + S.drive.volume_id)).picked") == {"take": [], "skip": ["Pictures/Maine"]}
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
    page.click(".ph-pick-open")
    page.check(f".ph-drive input[value='{vid}']")
    page.check(".tree input[value='Lighthouse trip']")
    page.click(".ph-pick-go")
    page.wait_for_selector(".ph-go", timeout=15000)
    assert not page.is_checked(".ph-docs") and "2 PDF, Word and similar files" in page.inner_text(".ph-docs-row")
    assert page.inner_text(".ph-go") == "Import 1 photo or video"
    page.check(".ph-docs")
    assert page.inner_text(".ph-go") == "Import 1 photo or video and 2 documents"
    _shot(page, "import-documents.jpg")
    page.click(".ph-go")
    page.wait_for_selector(".ph-see-docs:enabled", timeout=60000)
    assert page.inner_text(".ph-done-title") == "1 photo or video and 2 documents saved to your drive"
    _shot(page, "import-documents-done.jpg")
    page.click(".ph-see-docs")
    page.wait_for_selector(".doc-row")
    assert page.locator(".doc-row").count() == 2 and page.locator("#tabs button.on").inner_text() == "Documents"
    assert not page.errors
