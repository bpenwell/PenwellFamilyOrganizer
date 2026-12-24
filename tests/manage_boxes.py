"""Open a tool the way the family does on Manage: its box, then its row (web/boxes.js)."""


def open_tool(page, key):
    page.wait_for_selector(".box-card")
    box = page.evaluate("k => boxOf(k).key", key)
    page.click(f".box-card[data-box={box}]")
    page.wait_for_selector(".box-row")
    row = f".box-row:is([data-tool={key}], [data-place={key}])"
    if not page.is_visible(row):
        page.click(".box-more > summary")
    page.click(row)


def open_import(page):
    """Photos from your phone, from the Import button at the top (an import under way opens straight away)."""
    page.click("header.top .phones-btn")
    page.wait_for_selector(".box-row[data-tool=phones], .ph-head")
    if page.locator(".box-row[data-tool=phones]").count():
        page.click(".box-row[data-tool=phones]")
