"""Browser test for Manage › Family, work and private."""
from .test_app import env  # noqa: F401
from .test_ui_organize import page  # noqa: F401


def test_a_folder_leaves_the_album_and_comes_back(page):  # noqa: F811
    page.click(".tool-card[data-tool=labels]")
    row = page.locator("li[data-path=Pictures]")
    row.wait_for()
    assert row.locator("> .lab-row .lab-family").get_attribute("aria-checked") == "true"
    row.locator("> .lab-row .tree-turn").click()
    inside = page.locator("li[data-path='Pictures/Maine'] > .lab-row")
    inside.locator(".lab-private").click()
    page.locator(".modal .actions button", has_text="Cancel").click()  # not sure after all: nothing changes
    page.wait_for_selector("li[data-path='Pictures/Maine'] > .lab-row .lab-family[aria-checked=true]")
    inside.locator(".lab-private").click()
    page.locator(".modal .primary").click()
    page.wait_for_selector("li[data-path='Pictures/Maine'] > .lab-row .lab-private[aria-checked=true]")
    page.wait_for_selector("text=some inside are private")
    assert not page.errors
    # the scan box shows it as private, and it can't be ticked there
    r = page.evaluate("api('/api/folders?volume_id=' + encodeURIComponent(S.drive.volume_id) + '&path=Pictures')")
    assert next(f for f in r["folders"] if f["name"] == "Maine")["label"] == "private"
    inside.locator(".lab-family").click()
    page.wait_for_selector("text=Looking through")
    assert not page.errors
