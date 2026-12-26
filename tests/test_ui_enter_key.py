"""Enter does what the main button of a dialog does (enterInDialog and enterPresses in app.js), and never a red one."""
import os

import pytest

from .test_app import env  # noqa: F401  (fixture)
from .test_ui import app_url, page  # noqa: F401  (fixtures)


def _lib():
    from familyphotos import server as srv_mod
    return srv_mod.STATE.lib


def _tags(pid):
    return {(r[0], r[1]) for r in _lib().conn().execute(
        "SELECT t.grp, t.name FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id WHERE pt.photo_id=? AND pt.status!='rejected'", (pid,))}


def _count(sql, *a):
    return _lib().conn().execute(sql, a).fetchone()[0]


@pytest.fixture()
def pid(page):  # noqa: F811
    return page.evaluate("S.items.find((x) => x.kind === 'photo').id")


def _shot(page, name):  # noqa: F811
    if os.environ.get("ENTER_SHOT_DIR"):
        page.screenshot(path=os.path.join(os.environ["ENTER_SHOT_DIR"], name + ".png"))


def _gone(page):  # noqa: F811
    page.wait_for_selector(".modal", state="detached")


def test_enter_adds_the_tag_and_escape_cancels(page, pid):  # noqa: F811
    page.evaluate("(id) => addTagDialog([id])", pid)
    page.locator(".modal select").select_option("Things")
    box = page.locator(".modal input[type=text]")
    box.press("Enter")  # nothing typed yet: it says so, and stays open
    page.wait_for_function("document.querySelector('#toast').textContent.includes('Type a tag')")
    box.fill("Not this one")
    box.press("Escape")
    _gone(page)
    assert ("Things", "Not this one") not in _tags(pid)
    page.evaluate("(id) => addTagDialog([id])", pid)
    page.locator(".modal select").select_option("Things")
    box.fill("Washing machine")
    _shot(page, "1-typed")
    box.press("Enter")
    _gone(page)
    page.wait_for_function("document.querySelector('#toast').textContent.includes('Tag added')")
    _shot(page, "2-added")
    assert ("Things", "Washing machine") in _tags(pid)
    assert not page.errors


def test_enter_in_a_list_of_names_picks_first(page, pid):  # noqa: F811
    lib = _lib()
    lib.set_tag(pid, "Things", "Washing machine", "user", 1.0, "ok")
    lib.conn().commit()
    page.evaluate("(id) => { S.tagsCache = null; addTagDialog([id]); }", pid)
    page.locator(".modal select").select_option("Things")
    page.wait_for_selector(".modal datalist option[value='Washing machine']", state="attached")  # the list has loaded
    box = page.locator(".modal input[type=text]")
    page.evaluate("() => { window.pressed = 0; document.querySelector('.modal .primary').addEventListener('click', (e) => { window.pressed++; e.stopImmediatePropagation(); }, true); }")
    key = "(k) => document.activeElement.dispatchEvent(new KeyboardEvent('keydown', { key: k, bubbles: true, cancelable: true }))"
    box.fill("wash")
    page.evaluate(key, "ArrowDown")
    page.evaluate(key, "Enter")  # goes to the list
    assert page.evaluate("window.pressed") == 0
    page.evaluate(key, "Enter")
    assert page.evaluate("window.pressed") == 1
    # a name was picked from the list: the box changed, so the next Enter is the button's
    page.evaluate(key, "ArrowDown")
    box.fill("Washing machine")
    page.evaluate(key, "Enter")
    assert page.evaluate("window.pressed") == 2
    # no name in the list fits: nothing to pick
    box.fill("zzz")
    page.evaluate(key, "ArrowDown")
    page.evaluate(key, "Enter")
    assert page.evaluate("window.pressed") == 3
    # a held key presses once
    page.evaluate("() => document.activeElement.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', repeat: true, bubbles: true, cancelable: true }))")
    assert page.evaluate("window.pressed") == 3


def test_a_story_keeps_enter_for_new_lines(page, pid):  # noqa: F811
    page.evaluate("async (id) => storyDialog(await api(`/api/photo/${id}`))", pid)
    story = page.locator(".modal textarea")
    story.fill("The old washing machine.")
    story.press("Enter")
    story.press_sequentially("Grandpa fixed it twice.")
    assert story.input_value() == "The old washing machine.\nGrandpa fixed it twice."
    _shot(page, "3-story")
    story.press("Control+Enter")
    _gone(page)
    assert _count("SELECT COUNT(*) FROM stories") == 1
    # in the one-line boxes a plain Enter saves
    page.evaluate("async (id) => storyDialog(await api(`/api/photo/${id}`))", pid)
    page.locator(".modal textarea").fill("Another one.")
    page.locator(".modal input[type=text]").first.press("Enter")
    _gone(page)
    assert _count("SELECT COUNT(*) FROM stories") == 2


def test_each_box_of_the_event_dialog_has_its_own_button(page, pid):  # noqa: F811
    page.evaluate("async (id) => { changeEventDialog([id], await api(`/api/photo/${id}`), () => {}); }", pid)
    name = page.locator(".modal input[aria-label='New event name']")
    name.fill("Laundry day")
    name.press("Enter")
    _gone(page)
    assert _count("SELECT e.name FROM photos p JOIN events e ON e.id=p.event_id WHERE p.id=?", pid) == "Laundry day"
    page.evaluate("async (id) => { changeEventDialog([id], await api(`/api/photo/${id}`), () => {}); }", pid)
    name = page.locator(".modal input[aria-label='Event name']")
    name.fill("Laundry day 1994")
    name.press("Enter")
    _gone(page)
    assert _count("SELECT e.name FROM photos p JOIN events e ON e.id=p.event_id WHERE p.id=?", pid) == "Laundry day 1994"


def test_enter_never_deletes_or_says_yes_by_accident(page, pid):  # noqa: F811
    sent = []
    page.on("request", lambda r: r.method == "POST" and sent.append(r.url))
    page.evaluate("(id) => deleteFlow([{ ids: [id], keep_id: null }], () => {})", pid)
    page.wait_for_selector(".modal .danger:not([disabled])")
    sent.clear()
    page.keyboard.press("Enter")
    page.locator(".modal .danger").wait_for()
    _shot(page, "4-delete-stays")
    page.keyboard.press("Escape")
    _gone(page)
    page.evaluate("(id) => deleteForGood([{ ids: [id], keep_id: null }], 1, () => {})", pid)
    page.wait_for_selector(".modal .danger:not([disabled])")
    sent.clear()
    page.keyboard.press("Enter")
    assert page.locator(".modal").count() == 1
    page.keyboard.press("Escape")
    # putting two people together can't be undone, so it waits for a click
    page.evaluate("() => confirmMerge('A', 'B', document.body)")
    page.keyboard.press("Enter")
    assert page.locator(".modal").count() == 1
    page.keyboard.press("Escape")
    # typing in a box whose only button is red
    page.evaluate("() => modal('Sure?', h('input', { type: 'text' }), (c) => [h('button', { class: 'danger', onclick: c }, 'Delete')])")
    page.locator(".modal input").press("Enter")
    assert page.locator(".modal").count() == 1
    page.keyboard.press("Escape")
    # a harmless question without a box: Enter is its main button
    page.evaluate("() => modal('Copy?', h('p', {}, 'x'), (c) => [h('button', {}, 'Cancel'), h('button', { class: 'primary', onclick: c }, 'Copy')])")
    page.keyboard.press("Enter")
    _gone(page)
    assert not [u for u in sent if "/api/delete" in u and "look" not in u or "merge" in u]


def test_enter_names_an_event_on_the_events_page(page):  # noqa: F811
    page.evaluate("() => openTab('events')")
    page.locator(".event button:has-text('Rename'), .event button:has-text('Name')").first.click()
    box = page.locator(".event input[type=text]").first
    box.fill("Washday")
    box.press("Enter")
    page.locator(".event", has_text="Washday").wait_for()
    assert _count("SELECT COUNT(*) FROM events WHERE name='Washday'") == 1
