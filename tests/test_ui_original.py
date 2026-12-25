"""Browser test for Manage › Original folders."""
from .manage_boxes import open_tool
from .test_app import env  # noqa: F401
from .test_ui_organize import page  # noqa: F401
from .waiting import until


def test_an_old_folder_opens_by_its_name_after_a_sort(page):  # noqa: F811
    run = page.evaluate("api('/api/reorganize/preview', { options: { layout: 'year' } })")["run"]
    page.evaluate("run => api('/api/reorganize/apply', { run, confirm: true })", run)
    until(page, "(await api('/api/reorganize')).job.state === 'done'")
    open_tool(page, "original")
    page.wait_for_selector(".orig-card[data-path=Pictures] img")
    page.fill(".orig-find", "lake")
    page.click(".orig-card[data-path='Pictures/2005 Lake Trip']")
    page.wait_for_selector("text=been sorted into other folders since")
    page.wait_for_selector(".orig-tile")
    page.locator(".orig-tile").first.click()
    page.wait_for_selector(".viewer img")
    page.locator(".viewer .info button", has_text="Pictures/2005 Lake Trip/").click()  # and back to its folder from the photo
    page.wait_for_selector(".orig-crumbs >> text=2005 Lake Trip")
    page.click(".orig-crumbs >> text=All folders")
    page.wait_for_selector(".orig-card[data-path=Pictures]")
    assert not page.errors
