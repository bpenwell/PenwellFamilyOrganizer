"""Browser test for Manage › Family, work and private."""
from .test_app import env  # noqa: F401
from .test_ui_organize import page  # noqa: F401
from .manage_boxes import open_tool


def watch_for_scan(page):
    """Notes that the scan screen came up. On these few photos it can be gone again before a wait would see it."""
    page.evaluate("""() => new MutationObserver(() => {
      if ([...document.querySelectorAll('h1')].some((e) => e.textContent.startsWith('Looking through'))) window.sawScan = true;
    }).observe(document.body, { childList: true, subtree: true })""")


def test_a_folder_leaves_the_album_and_comes_back(page):  # noqa: F811
    open_tool(page, "labels")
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
    watch_for_scan(page)
    inside.locator(".lab-family").click()
    page.wait_for_function("window.sawScan")
    assert not page.errors


def test_going_through_the_folders_one_at_a_time(page):  # noqa: F811
    open_tool(page, "labels")
    page.locator("li[data-path=Pictures] > .lab-row .lab-go").click()
    page.locator(".modal .primary").click()  # leave them out until they're answered
    page.wait_for_selector(".lab-check .lab-shots img")
    n = int(page.locator(".lab-check-head span").inner_text().split(" of ")[1])
    first = page.locator(".lab-check h2").inner_text()
    page.keyboard.press("w")
    page.wait_for_function("t => document.querySelector('.lab-check h2').innerText !== t", arg=first)
    page.click("text=‹ Back")
    page.wait_for_function("t => document.querySelector('.lab-check h2').innerText === t", arg=first)
    assert page.locator(".lab-check .on").inner_text().startswith("No, work")
    for i in range(n):
        page.wait_for_selector(f"text=folder {i + 1} of {n}")
        page.click(".lab-a-family" if i == 0 else ".lab-a-private")
    page.wait_for_selector(f"text=1 family, 0 work, {n - 1} private.")
    watch_for_scan(page)
    page.click("text=Add them to your library")
    page.wait_for_function("window.sawScan")
    assert not page.errors
