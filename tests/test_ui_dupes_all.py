"""Browser tests for deleting on the Duplicates page: a set leaves at once, and "Archive or delete all" asks twice."""
import os
import shutil
import threading

import pytest

from familyphotos import archive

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
    go, real = threading.Event(), archive.archive_files

    def slow(*a, **kw):
        assert go.wait(60)
        return real(*a, **kw)
    monkeypatch.setattr(archive, "archive_files", slow)
    asked = []
    page.on("request", lambda r: asked.append(r.url) if "/api/duplicates?" in r.url else None)
    n = page.locator(".dup").count()
    for k in (1, 2):
        page.locator(".dup", has_text="Old phone").first.locator(".dup-remove").click()
        page.click(".modal button.primary:has-text('Remove 1 photo')")  # the only question
        page.wait_for_function(f"document.querySelectorAll('.dup').length === {n - k}")
        page.wait_for_selector(".modal", state="detached")
    assert copies(env) == SETS and not asked  # gone from the page only, and the list wasn't asked for again
    go.set()
    page.wait_for_selector("#toast:has-text('Archived 2 files')")
    assert copies(env) == SETS - 2 and page.locator(".dup").count() == n - 2 and not asked
    assert not page.errors


def test_all_of_a_tab_asks_twice_and_needs_the_word(page, env):  # noqa: F811
    all_n = int(page.evaluate("DUP.data.tiers.exact.extra_files"))
    page.click(".dup-all")
    box = page.locator(".modal")
    assert f"all {all_n} " in box.inner_text() and "The photos marked Keep stay." in box.inner_text()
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
    card.locator(".dup-tile", has_text="IMG_0 copy.jpg").locator(".dup-keep").click()
    card.locator(".dup-tile", has_text="Lake 0.jpg").locator(".dup-out").click()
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
    before = page.evaluate("allPlan(dupLeft(DUP.data).groups.filter((g) => g.tier === 'exact'), false).n")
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
    page.locator(".dup", has_text="Old phone").first.locator(".dup-remove").click()
    page.click(".modal button.primary:has-text('Remove 1 photo')")
    page.wait_for_selector("#toast:has-text('Archived 1 file')")  # one set: one question, and nothing about Backup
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


def test_a_whole_page_goes_with_one_button_that_counts(page, env):  # noqa: F811
    page.click("button:text-is('Select this page')")
    n = page.evaluate("DUP.data.groups.filter((g) => g.tier === 'exact').reduce((a, g) => a + dupExtras(g).length, 0)")
    page.click(f".sticky-bar button.danger:text-is('Remove {n} photos')")
    page.click(f".modal button.primary:text-is('Remove {n} photos')")
    page.wait_for_selector(f"#toast:has-text('Archived {n} files')")
    assert copies(env) == 0 and not page.errors


# ---- look-alikes: every photo has a Keep and a Remove of its own
def alike(page, n=4, worse=()):
    """A set of look-alikes on the page, made of photos that are really there."""
    page.evaluate("""([n, worse]) => { const seen = new Set();
      const items = DUP.data.groups.flatMap((g) => g.items).filter((x) => !x.part_of && !seen.has(x.id) && seen.add(x.id)).slice(0, n)
        .map((x, i) => ({ ...x, worse: worse[i] || '' }));
      DUP.data = { ...DUP.data, groups: [{ kind: 'similar', tier: 'similar', similarity: 97, keep: items[0].id, dates_differ: false, key: keyOf(items),
        people: true, maybe: '', all_blurry: false, burst: true, resized: false, disc_pairs: [], stays: '', safe: false, items }] };
      DUP.tier = 'similar'; DUP.reload(); }""", [n, list(worse)])
    page.wait_for_selector(".dup:has-text('97% alike')")
    return page.locator(".dup")


def test_several_look_alikes_can_stay(page, env):  # noqa: F811
    card = alike(page, 4, ["", "", "Blurry", ""])
    tiles = card.locator(".dup-tile")
    assert card.locator(".dup-out.on").count() == 1 and "Blurry" in tiles.nth(2).inner_text()  # the rest start as Keep
    assert "Suggested" in tiles.nth(0).inner_text() and card.locator(".dup-remove").inner_text() == "Remove 1 photo"
    tiles.nth(3).locator(".dup-out").click()
    assert card.locator(".dup-remove").inner_text() == "Remove 2 photos"
    assert page.locator(".dup-go").inner_text() == "Remove 2 photos" and card.locator("input.pick").is_checked()  # the button on top follows
    ids = page.evaluate("DUP.data.groups[0].items.map((x) => x.id)")
    sent = []
    page.on("request", lambda r: sent.append((r.url.split("/api/")[1], r.post_data_json)) if r.method == "POST" else None)
    card.locator(".dup-remove").click()
    assert "won't be shown as look-alikes again" in page.inner_text(".modal")
    page.click(".modal button.primary")
    page.wait_for_selector("#toast:has-text('Archived 2 files')")
    said = dict(sent)
    assert said["delete"]["action"] == "archive" and said["delete"]["sets"] == [{"ids": ids[2:], "keep_id": ids[0]}]
    assert said["duplicates/keep-all"]["keys"] == [",".join(map(str, sorted(ids[:2])))]
    assert not page.locator(".dup").count() and not page.errors  # looked at: the two that stay aren't asked about again


def test_keep_all_and_remove_all_of_a_set(page):
    card = alike(page, 3, ["", "Eyes closed", "Blurry"])
    assert card.locator(".dup-remove").inner_text() == "Remove 2 photos"
    card.locator("button:text-is('Keep all in this set')").click()
    assert card.locator(".dup-out.on").count() == 0 and card.locator(".dup-remove").is_disabled()
    card.locator("button:text-is('Remove all')").click()
    assert "No photo in this set stays." in card.inner_text()
    card.locator(".dup-remove").click()
    assert "No photo in this set stays." in page.inner_text(".modal") and "put them back any time" in page.inner_text(".modal")
    page.click(".modal button:text-is('Cancel')")
    card.locator(".dup-tile").nth(1).locator(".dup-keep").click()
    assert page.evaluate("dupKeep(DUP.data.groups[0]) === DUP.data.groups[0].items[1].id")
    assert not page.errors
