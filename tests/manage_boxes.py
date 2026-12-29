"""Open a tool the way the family does on Manage: its box, then its row (web/boxes.js)."""


def open_tool(page, key):
    page.wait_for_selector(".box-card")
    box = page.evaluate("k => boxOf(k).key", key)
    page.click(f".box-card[data-box={box}]")
    if key == "longtasks":  # its box opens it
        return
    page.wait_for_selector(".box-row")
    row = f".box-row:is([data-tool={key}], [data-place={key}])"
    if not page.is_visible(row):
        page.click(".box-more > summary")
    page.click(row)


def open_checklist(page):
    page.click(".box-card[data-box=checklist]")
    page.wait_for_selector(".checklist .step")


def open_import(page):
    """Phone photos, from the Import button at the top (an import under way opens straight away)."""
    page.click("header.top .phones-btn")
    page.wait_for_selector(".box-row[data-tool=phones], .ph-body")
    if page.locator(".box-row[data-tool=phones]").count():
        page.click(".box-row[data-tool=phones]")


def by_hand(page):
    """The import page explains Immich first. This presses "Selected photos" (LocalSend) and waits for its code."""
    page.wait_for_selector(".ph-apps [data-app=localsend]")
    if page.get_attribute(".ph-apps [data-app=localsend]", "aria-pressed") != "true":
        page.click(".ph-apps [data-app=localsend]")
    page.wait_for_selector(".ph-qr")


def open_drives(page):
    """Drive photos: another drive, a memory card, or this drive."""
    page.click("header.top .phones-btn")
    page.click(".box-row[data-tool=drive]")
    page.wait_for_selector(".ph-pick")


def from_card(page):
    """The memory card that is plugged in, from its line on Drive photos."""
    open_drives(page)
    page.click(".ph-found button", timeout=10000)
