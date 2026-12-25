"""Browser test for "Make a second copy first?": the question, going on, and the line on Manage."""
import os

from familyphotos import copycheck

from .manage_boxes import open_tool
from .test_app import env  # noqa: F401  (fixture)
from .test_ui_organize import page  # noqa: F401  (fixture)

STATE = "fetch('/api/reorganize').then(r => r.json())"


def _preview(page):  # noqa: F811
    page.goto(page.url.split("#")[0] + "#/manage")
    open_tool(page, "organize")
    page.click(".org-go")
    page.click(".org-apply >> nth=0")
    page.click(".modal .actions button.primary")
    page.wait_for_selector(".copy-ask")


def test_the_question_before_a_sort(page, monkeypatch):  # noqa: F811
    monkeypatch.setattr(copycheck, "ASK", True)
    page.reload()
    page.wait_for_selector(".copy-state")
    assert "hasn't seen a second copy" in page.inner_text(".copy-state")
    _preview(page)
    assert "You're about to move" in page.inner_text(".copy-ask")
    page.click(".modal:has(.copy-ask) button:text-is('Cancel')")
    page.wait_for_selector(".copy-ask", state="detached")
    assert page.evaluate(f"() => {STATE}.then(r => r.job)") is None  # nothing started, and no error is shown
    assert page.locator(".toast:visible").count() == 0
    page.click(".modal .actions button.primary")  # the first dialog is still there
    page.click(".copy-go-on")
    page.wait_for_function(f"() => {STATE}.then(r => r.job && r.job.state === 'done')")
    page.goto(page.url.split("#")[0] + "#/manage")
    page.reload()
    page.wait_for_selector(".copy-state button.link")
    assert "sorting without a second copy" in page.inner_text(".copy-state")
    page.click(".copy-state button.link")
    page.wait_for_selector(".copy-state button.link", state="detached")
    assert not page.errors


def test_make_a_second_copy_leads_there(page, monkeypatch):  # noqa: F811
    monkeypatch.setattr(copycheck, "ASK", True)
    _preview(page)
    page.click(".copy-make")
    page.wait_for_selector(".modal", state="detached")
    page.wait_for_function("() => S.view === 'manage' && S.tool === 'clone'")
    assert not page.errors and os.listdir(copycheck.open_drive()["root"])


def test_a_copy_nobody_checked_takes_a_tick(page, monkeypatch, tmp_path):  # noqa: F811
    from familyphotos import relatives

    monkeypatch.setattr(copycheck, "ASK", True)
    monkeypatch.setattr(relatives, "related", lambda lib, drive: [{"volume_id": "V", "name": "Backup", "letter": "E:", "folder": "", "how": "same places"}])
    _preview(page)
    assert "Backup (E:) looks like a copy of this drive" in page.inner_text(".copy-ask")
    assert page.is_disabled(".copy-go-on") and page.is_visible(".copy-check")
    page.check(".copy-sure")
    page.click(".copy-go-on")
    page.wait_for_function(f"() => {STATE}.then(r => r.job && r.job.state === 'done')")
    page.evaluate("ids => { window.gone = deleteForGood([{ids, keep_id: null}], ids.length, () => {}); }", [1])
    page.check(".last-copy input")  # its own question comes first: no other copy on this drive
    page.click(".modal .actions button.danger")
    page.wait_for_selector(".copy-word")
    assert page.is_disabled(".copy-go-on")
    page.fill(".copy-word", "DELETE")
    assert page.is_enabled(".copy-go-on")
    page.click(".modal:has(.copy-ask) button:text-is('Cancel')")
    assert not page.errors
