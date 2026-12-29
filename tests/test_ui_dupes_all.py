"""Browser tests for deleting on the Duplicates page: a set leaves at once, and "Archive or delete all" asks twice."""
import os
import shutil
import threading

import pytest

from familyphotos import dupes

from .manage_boxes import open_tool
from .test_app import env  # noqa: F401  (fixture)
from .test_ui_manage import page as manage_page  # noqa: F401  (fixture)

SETS = 6


@pytest.fixture()
def page(env, request):  # noqa: F811
    from .test_app import _textured

    os.makedirs(os.path.join(env, "Old phone"), exist_ok=True)
    for i in range(SETS):
        _textured(os.path.join(env, "Pictures", "Lake", f"Lake {i}.jpg"), blur_radius=i)
        with open(os.path.join(env, "Pictures", "Lake", f"Lake {i}.jpg"), "ab") as f:
            f.write(bytes([i]) * 9)
        shutil.copy(os.path.join(env, "Pictures", "Lake", f"Lake {i}.jpg"), os.path.join(env, "Old phone", f"IMG_{i} copy.jpg"))
    pg = request.getfixturevalue("manage_page")
    open_tool(pg, "dupes")
    pg.wait_for_selector(".dup")
    return pg


def copies(env):  # noqa: F811
    return len([f for f in os.listdir(os.path.join(env, "Old phone"))]) if os.path.isdir(os.path.join(env, "Old phone")) else 0


def test_a_set_leaves_at_once_and_the_next_can_go_meanwhile(page, env, monkeypatch):  # noqa: F811
    go, real = threading.Event(), dupes.delete_files

    def slow(*a, **kw):
        assert go.wait(60)
        return real(*a, **kw)
    monkeypatch.setattr(dupes, "delete_files", slow)
    asked = []
    page.on("request", lambda r: asked.append(r.url) if "/api/duplicates?" in r.url else None)
    n = page.locator(".dup").count()
    for k in (1, 2):
        page.locator(".dup", has_text="Old phone").first.locator("button.danger:has-text('Archive or delete the other')").click()
        page.click(".modal button.danger:text-is('Delete for good')")  # the only question
        page.wait_for_function(f"document.querySelectorAll('.dup').length === {n - k}")
        page.wait_for_selector(".modal", state="detached")
    assert copies(env) == SETS and not asked  # gone from the page only, and the list wasn't asked for again
    go.set()
    page.wait_for_selector("#toast:has-text('Deleted 2 files')")
    assert copies(env) == SETS - 2 and page.locator(".dup").count() == n - 2 and not asked
    assert not page.errors


def test_all_of_a_tab_asks_twice_and_needs_the_word(page, env):  # noqa: F811
    all_n = int(page.evaluate("DUP.data.tiers.exact.extra_files"))
    page.click(".dup-all")
    box = page.locator(".modal")
    assert f"all {all_n} " in box.inner_text() and "stays" in box.inner_text()
    assert page.locator(".dup-all-set figure.stays").count() == 3
    page.click(".modal button.danger")
    go = page.locator(".modal .actions button.danger")
    assert go.is_disabled()
    page.fill(".modal input", "delet")
    assert go.is_disabled()
    page.keyboard.press("Enter")
    assert copies(env) == SETS
    page.fill(".modal input", "delete")
    go.click()
    page.wait_for_selector(f".dup-all-panel:has-text('Deleted {all_n} photos')")
    assert copies(env) == 0 and page.evaluate("DUP.data.groups.filter((g) => g.tier === 'exact' && !g.items.some((x) => DUP.gone.has(x.id))).length") == 0
    assert not page.errors


def test_archive_all_undo_and_a_choice_that_holds(page, env):  # noqa: F811
    # the other photo of one set is marked Keep: that one stays, also after going to another tab and back
    card = page.locator(".dup", has_text="IMG_0 copy.jpg")
    card.locator(".dup-tile", has_text="IMG_0 copy.jpg").locator("input[type=radio]").check()
    page.click(".tier >> nth=2")
    page.click(".tier >> nth=0")
    page.click(".dup-all")
    page.click(".modal button.primary")
    page.wait_for_selector(".modal:has-text('You can put them all back')")
    page.click(".modal button.primary")
    page.wait_for_selector(".dup-all-panel:has-text('Archived')")
    assert os.listdir(os.path.join(env, "Old phone")) == ["IMG_0 copy.jpg"]
    assert not os.path.exists(os.path.join(env, "Pictures", "Lake", "Lake 0.jpg"))
    page.click(".dup-all-undo")
    page.wait_for_selector(".dup-all-panel", state="detached")
    page.wait_for_selector(".dup:has-text('IMG_3 copy.jpg')")
    assert copies(env) == SETS and os.path.exists(os.path.join(env, "Pictures", "Lake", "Lake 0.jpg"))
    assert not page.errors


def test_only_what_is_shown_goes(page):
    before = page.evaluate("allPlan(dupLeft(DUP.data).groups.filter((g) => g.tier === 'exact'), {}, false).n")
    later = page.locator(".dup", has_text="Old phone").first
    fewer = before - (later.locator(".dup-tile").count() - 1)
    later.locator("button:has-text('Later')").click()
    page.evaluate("DUP.reload()")
    page.wait_for_selector("text=Some are put off for later")
    page.click(".dup-all")
    assert f"all {fewer} " in page.locator(".modal").inner_text()
    assert not page.errors


def test_the_other_drive_is_only_asked_about_for_a_whole_tab(page, env, monkeypatch):  # noqa: F811
    from familyphotos import copycheck, relatives

    monkeypatch.setattr(copycheck, "ASK", True)
    monkeypatch.setattr(relatives, "related", lambda lib, drive: [{"volume_id": "V", "name": "Backup", "letter": "F:", "folder": "", "how": "same places"}])
    n = page.locator(".dup").count()
    page.locator(".dup", has_text="Old phone").first.locator("button.danger:has-text('Archive or delete the other')").click()
    page.click(".modal button.danger:text-is('Delete for good')")
    page.wait_for_selector("#toast:has-text('Deleted 1 file')")  # one set: one question, and nothing about Backup
    assert copies(env) == SETS - 1 and page.locator(".dup").count() == n - 1
    page.click(".dup-all")
    page.click(".modal button.danger")
    page.fill(".modal input", "DELETE")
    page.click(".modal .actions button.danger")
    page.wait_for_selector(".copy-ask")
    said, here = page.inner_text(".copy-ask"), copycheck.open_drive()["label"]
    assert f"Photos are only deleted from {here}" in said and "Nothing on Backup (F:) is touched." in said and "one photo of each set stays" in said
    assert page.locator(".copy-ask input").count() == 0 and page.is_visible("button:text-is('Check Backup first')")  # DELETE was typed one step before
    assert copies(env) == SETS - 1
    page.click("button:text-is('Delete without checking')")
    page.wait_for_selector(".dup-all-panel:has-text('Deleted')")
    assert copies(env) == 0 and not page.errors


def test_a_whole_page_takes_a_second_question(page, env):  # noqa: F811
    page.click("button:text-is('Select this page')")
    page.click(".sticky-bar button.danger:has-text('Archive or delete')")
    page.click(".modal button.danger:text-is('Delete for good…')")
    page.wait_for_selector(".modal:has-text('for good?')")
    assert copies(env) == SETS
    page.click(".modal:has-text('for good?') button.danger")
    page.wait_for_selector("#toast:has-text('Deleted')")
    assert copies(env) == 0 and not page.errors
