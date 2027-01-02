"""Browser test for Manage › Folders (web/folders.js, web/labels.js) and "Move to folder…"."""
import os

from .manage_boxes import open_tool
from .test_app import env  # noqa: F401
from .test_ui_organize import page  # noqa: F401


def watch_for_scan(page):
    """Notes that the page that waits for a scan came up: it never may here. On these few photos it can be gone again at once,
    and so can a message: "All done" takes its place, so every message is kept (`said`)."""
    page.evaluate("""() => new MutationObserver(() => {
      (window.toasts = window.toasts || []).push(document.querySelector('#toast').textContent);
      if ([...document.querySelectorAll('h1')].some((e) => e.textContent.startsWith('Looking through'))) window.sawScan = true;
    }).observe(document.body, { childList: true, subtree: true })""")


def said(page, words):
    page.wait_for_function("w => (window.toasts || []).some((t) => t.includes(w))", arg=words)


def read_in_the_background(page):
    page.wait_for_function("async () => { const s = await api('/api/scan'); return s.state === 'done' && !s.waiting && !stillArriving(); }")
    assert not page.evaluate("window.sawScan") and page.locator(".fo-crumbs").count()


def open_folders(page, path=""):
    open_tool(page, "labels")
    page.wait_for_selector(".fo-crumbs b")
    page.wait_for_selector(".fo-row, .fo-none")
    page.evaluate("p => { S.folderAt = p; renderView(); }", path)
    page.wait_for_function("p => S.folderAt === p && document.querySelector('.fo-list > *')", arg=path)


def row(page, path):
    return page.locator(f".fo-row[data-path='{path}']")


def menu(page, words):
    page.locator(".pop-menu button", has_text=words).first.click()


def label(page, path, words):
    row(page, path).locator(".fo-tag").click()
    menu(page, words)


def test_a_folder_leaves_the_album_and_comes_back(page):  # noqa: F811
    open_folders(page, "Pictures")
    maine = row(page, "Pictures/Maine")
    page.wait_for_selector(".fo-row[data-path='Pictures/Maine'] .fo-n:has-text('photo')")
    label(page, "Pictures/Maine", "Private")
    page.locator(".modal .actions button", has_text="Cancel").click()  # not sure after all: nothing changes
    assert maine.locator(".fo-tag").inner_text().startswith("Family")
    label(page, "Pictures/Maine", "Private")
    page.locator(".modal .primary").click()
    page.wait_for_selector(".fo-row[data-path='Pictures/Maine'] .fo-tag.out:has-text('Private')")
    r = page.evaluate("api('/api/folders?volume_id=' + encodeURIComponent(S.drive.volume_id) + '&path=Pictures')")
    assert next(f for f in r["folders"] if f["name"] == "Maine")["label"] == "private"
    watch_for_scan(page)
    label(page, "Pictures/Maine", "Work")  # only a label: private stays private, and nothing is read
    page.wait_for_selector(".fo-row[data-path='Pictures/Maine'] .fo-tag.out:has-text('Work · Private')")
    assert page.evaluate("api('/api/folder-labels?path=Pictures').then((r) => r.folders.find((f) => f.name === 'Maine').label)") == "private"
    label(page, "Pictures/Maine", "Add its photos")
    page.wait_for_selector(".fo-row[data-path='Pictures/Maine'] .fo-tag:not(.out):has-text('Work')")
    read_in_the_background(page)
    page.wait_for_selector(".fo-row[data-path='Pictures/Maine'] .fo-n:has-text('photo')")
    assert not page.errors


def test_a_label_on_a_folder_that_was_not_added_yet_never_makes_anybody_wait(page):  # noqa: F811
    page.evaluate("api('/api/folder-labels', { path: 'Pictures', hold_back: true })")
    open_folders(page, "Pictures")
    page.wait_for_selector(".fo-row[data-path='Pictures/Maine'] .fo-tag:has-text('Not added yet')")
    watch_for_scan(page)
    label(page, "Pictures/Maine", "Property")
    said(page, "Maine is labeled Property now")
    page.wait_for_selector(".fo-row[data-path='Pictures/Maine'] .fo-tag.other:has-text('Property')")
    read_in_the_background(page)
    page.wait_for_selector(".fo-row[data-path='Pictures/Maine'] .fo-n:has-text('photo')")
    assert not page.errors


def test_going_through_the_folders_one_at_a_time(page):  # noqa: F811
    open_folders(page)
    row(page, "Pictures").locator(".fo-more").click()
    menu(page, "one by one")
    page.locator(".modal .primary").click()  # leave them out until they're answered
    page.wait_for_selector(".lab-check .lab-shots img")
    n = int(page.locator(".lab-check-head span").inner_text().split(" of ")[1])
    first = page.locator(".lab-check h2").inner_text()
    page.keyboard.press("l")
    page.wait_for_function("t => document.querySelector('.lab-check h2').innerText !== t", arg=first)
    page.click("text=‹ Back")
    page.wait_for_function("t => document.querySelector('.lab-check h2').innerText === t", arg=first)
    assert page.locator(".lab-check .on").inner_text().startswith("No, leave them out")
    for i in range(n):
        page.wait_for_selector(f"text=folder {i + 1} of {n}")
        page.click(".lab-a-family" if i == 0 else ".lab-a-private")
    page.wait_for_selector(f"text=1 added, 0 left out, {n - 1} private.")
    watch_for_scan(page)
    page.click("text=Add them to your library")
    said(page, "being added in the background")
    read_in_the_background(page)
    assert not page.errors


def test_found_photos_are_picked_and_moved_to_a_new_folder(page, env):  # noqa: F811
    page.evaluate("() => { S.view = 'photos'; S.mode = 'gallery'; renderView(); }")
    page.wait_for_selector("#grid .cell")
    page.locator("#grid .cell").first.click(modifiers=["Control"])
    page.click(".actionbar button:has-text('Select all')")
    n = page.evaluate("S.total")
    assert page.evaluate("S.selected.size") == n > 1
    page.click(".actionbar button:has-text('Clear')")
    page.locator("#grid .cell").first.click(modifiers=["Control"])
    page.click(".actionbar button:has-text('Move to folder')")
    page.click(".fo-move button:has-text('New folder')")
    page.fill(".modal input[aria-label=Name]", "House projects")
    page.keyboard.press("Enter")
    page.wait_for_selector(".fo-chosen b:has-text('House projects')")
    page.click(".modal .primary:has-text('Move here')")
    page.wait_for_selector("#toast:has-text('Moved 1 photo to House projects')")
    assert len(os.listdir(os.path.join(env, "House projects"))) >= 1
    page.click("#toast .toast-act")
    page.wait_for_selector("#toast:has-text('Put back 1 photo')")
    assert not os.listdir(os.path.join(env, "House projects"))
    assert not page.errors


def test_labels_and_moving_on_the_page(page, env):  # noqa: F811
    open_folders(page, "Pictures/Maine")
    page.wait_for_selector(".fo-shot")
    page.click(".fo-shots-tools button")
    page.wait_for_selector(".fo-shot.selected")
    n = page.locator(".fo-shot.selected").count()
    assert n
    page.evaluate("api('/api/folders/new', { parent: '', name: 'House' })")
    page.click(".fo-bar button:has-text('Move to folder')")
    page.click(".fo-move .fo-nav-name:has-text('House')")
    page.click(".modal .primary:has-text('Move here')")
    page.wait_for_selector("#toast:has-text('to House.')")
    page.wait_for_function("!document.querySelector('.fo-shot')")
    page.click(".fo-crumbs button.link >> nth=0")
    row(page, "House").wait_for()
    label(page, "House", "Property")
    page.wait_for_selector(".fo-row[data-path=House] .fo-tag.other:has-text('Property')")
    page.wait_for_selector(".fo-labels button:has-text('Property')")
    label(page, "House", "New label")
    page.fill(".modal input", "Cabin")
    page.keyboard.press("Enter")
    page.wait_for_selector(".fo-row[data-path=House] .fo-tag.other:has-text('Cabin')")
    page.click(".fo-labels button:has-text('Cabin')")  # every photo with that label
    page.wait_for_selector("#grid .cell")
    assert page.evaluate("S.total") == n
    assert not page.errors


def test_back_goes_up_and_the_address_keeps_the_folder(page):  # noqa: F811
    open_folders(page)
    row(page, "Pictures").locator(".fo-name").click()
    row(page, "Pictures/Maine").locator(".fo-name").click()
    page.wait_for_selector(".fo-crumbs b:has-text('Maine')")
    page.go_back()
    page.wait_for_selector(".fo-crumbs b:has-text('Pictures')")
    page.click(".fo-up")
    row(page, "Pictures").wait_for()
    assert not page.errors


def test_a_folder_gets_two_labels_and_a_new_one_guesses_its_own(page, env):  # noqa: F811
    open_folders(page, "Pictures")
    label(page, "Pictures/Maine", "More than one")
    page.locator(".fo-ticks label", has_text="Work").click()
    page.click(".modal .primary")
    page.wait_for_selector(".fo-row[data-path='Pictures/Maine'] .fo-tag:has-text('Family and Work')")
    page.click(".fo-crumbs button.link >> nth=0")
    row(page, "Pictures").locator(".fo-tag:has-text('+ Work')").wait_for()
    label(page, "Pictures", "Property")
    page.click(".modal button:has-text('Keep theirs')")
    page.wait_for_selector(".fo-row[data-path=Pictures] .fo-tag:has-text('Property')")
    page.click(".fo-head button:has-text('New folder')")
    page.fill(".modal input[aria-label=Name]", "Property photos")
    page.wait_for_function("document.querySelector('.modal select').value === 'Property'")
    page.keyboard.press("Enter")
    page.wait_for_selector(".fo-row[data-path='Property photos'] .fo-tag:has-text('Property')")
    row(page, "Property photos").locator(".fo-name").click()
    page.wait_for_selector("text=No photos in here yet.")  # and how to get some in
    page.wait_for_selector(".fo-here .fo-tag:has-text('Property')")
    assert not page.errors


def test_keys_and_the_right_button(page):  # noqa: F811
    open_folders(page, "Pictures/Maine")
    page.wait_for_selector(".fo-shot")
    page.keyboard.press("Control+a")
    page.wait_for_selector(".fo-bar:not([hidden])")
    page.keyboard.press("Escape")
    page.wait_for_selector(".fo-bar", state="hidden")
    page.click(".fo-up")
    row(page, "Pictures/Maine").click(button="right")
    page.wait_for_selector(".pop-menu button:has-text('Move to another folder')")
    page.keyboard.press("Escape")
    page.wait_for_selector(".pop-menu", state="detached")
    assert not page.errors


def test_photos_of_a_preview_go_to_another_folder(page, env):  # noqa: F811
    open_tool(page, "organize")
    page.click(".org-layout[data-layout=year]")
    page.click(".org-go")
    page.locator(".org-elsewhere").first.click()
    page.wait_for_selector(".modal h2:has-text('to a folder'), .modal h3:has-text('to a folder')")
    assert not page.errors


def test_the_labels_can_be_picked_before_the_page_knows_them_all(page):  # noqa: F811
    held = []
    page.route("**/api/folders/page*", lambda r: held.append(r))  # a busy drive: this answer takes a while
    open_folders(page, "Pictures")
    label(page, "Pictures/Maine", "More than one")
    page.locator(".fo-ticks label", has_text="Work").click()
    page.click(".modal .primary")
    page.wait_for_selector(".fo-row[data-path='Pictures/Maine'] .fo-tag:has-text('Family and Work')")
    row(page, "Pictures/Maine").locator(".fo-tag").click()
    assert page.locator(".pop-menu button.on").all_inner_texts() == ["Family", "Work"]
    assert held and not page.errors
