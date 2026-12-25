"""Browser tests for fixing faces (people.js): the face sorter, faces in the viewer, People details and map.
Skipped when Playwright or a Chromium build isn't installed."""
import time

from familyphotos import faces
from familyphotos.catalog import Library

from .test_faces import face_ids, run_faces
from .test_app import env  # noqa: F401  (fixture)
from .test_ui import app_url, page  # noqa: F401  (fixtures)

LAKE2 = "Pictures/2005 Lake Trip/DSC0002.jpg"


def _people_page(page):
    page.click("nav.tabs button:has-text('Manage')")
    page.click(".place-card[data-place=people]")
    page.wait_for_selector(".facegroup .face")


def _toast(page, text):
    page.wait_for_function(f"document.querySelector('#toast').textContent.includes({text!r})")


def test_sort_faces_pick_and_name_then_move(page):
    from familyphotos import server as srv_mod

    lib = srv_mod.STATE.lib
    run_faces(lib)
    _people_page(page)
    page.locator(".facegroup").first.locator("button:has-text('Sort')").click()
    dlg = page.locator(".modal.sorter-modal")
    dlg.wait_for()
    dlg.locator(".sorter-face").first.wait_for()
    n = dlg.locator(".sorter-face").count()
    assert n == 4
    # pick two, a click beside the dialog doesn't lose them, and they're listed on the right
    dlg.locator(".sorter-face").nth(0).click()
    dlg.locator(".sorter-face").nth(1).click()
    page.mouse.click(5, 5)
    assert dlg.is_visible()
    assert dlg.locator(".picked-strip .mini").count() == 2
    # bigger faces
    dlg.locator("input[type=range]").fill("152")
    assert dlg.locator(".sorter-face").first.bounding_box()["width"] > 140
    dlg.locator(".sorter-side input[type=text]").fill("Alex")
    dlg.locator("button:has-text('Name selected')").click()
    _toast(page, "Named 2 faces Alex")
    page.wait_for_function("document.querySelectorAll('.sorter-modal .sorter-face').length < 4")
    # it closes with an ✕ in the top right; there is no "Done" to mistake for saving the selection
    assert dlg.locator("button:has-text('Done')").count() == 0
    x, box = dlg.locator("button[aria-label=Close]").bounding_box(), dlg.bounding_box()
    assert x["y"] - box["y"] < 40 and box["x"] + box["width"] - (x["x"] + x["width"]) < 40
    dlg.locator("button[aria-label=Close]").click()
    dlg.wait_for(state="detached")
    page.wait_for_selector("tr[data-person='Alex']")
    # Alex's faces: move one to someone else; the photo's tag follows
    page.locator("tr[data-person='Alex'] td:nth-child(4) button").click()
    dlg = page.locator(".modal.sorter-modal")
    dlg.locator(".sorter-face").first.wait_for()
    dlg.locator(".sorter-face").first.click()
    dlg.locator(".sorter-side input[type=text]").fill("Robin")
    dlg.locator("button:has-text('Move selected')").click()
    _toast(page, "Named 1 face Robin")
    fresh = Library(lib.drive_root, lib.lib_dir)
    assert faces.person_faces(fresh, "Robin")["user"]
    assert not page.errors


def test_viewer_faces_and_photo_above_the_dialog(page):
    from familyphotos import server as srv_mod

    lib = srv_mod.STATE.lib
    run_faces(lib)
    _people_page(page)
    page.locator(".facegroup").first.locator("button:has-text('Sort')").click()
    dlg = page.locator(".modal.sorter-modal")
    dlg.locator(".sorter-face").first.wait_for()
    dlg.locator(".sorter-face").first.click()
    dlg.locator(".sorter-face").first.dblclick()  # the whole photo, on top of the dialog
    page.wait_for_selector(".viewer.over .viewer-faces .vface")
    z = page.evaluate("getComputedStyle(document.querySelector('.viewer')).zIndex")
    assert int(z) > int(page.evaluate("getComputedStyle(document.querySelector('.modal-bg')).zIndex"))
    v = page.locator(".viewer .vface").first
    v.hover()
    page.wait_for_selector(".viewer .face-box")
    v.locator("input").fill("Jamie")
    v.locator("input").press("Enter")
    _toast(page, "Named Jamie")
    page.wait_for_selector(".viewer .vface b:has-text('Jamie')")
    page.keyboard.press("Escape")
    page.wait_for_selector(".viewer", state="detached")
    assert dlg.is_visible()  # back in the dialog
    assert not page.errors


def test_details_and_map(page):
    from familyphotos import server as srv_mod

    lib = srv_mod.STATE.lib
    run_faces(lib)
    faces.name_faces(lib, [face_ids(lib, LAKE2, 0)], "Alex")
    _people_page(page)
    page.locator("tr[data-person='Alex'] button:has-text('Details')").click()
    m = page.locator(".modal:has(.person-details)")
    m.locator("[data-field=relation]").fill("Brother")
    m.locator("[data-field=location]").fill("Maine")
    m.locator("button:has-text('+ Add someone')").click()
    m.locator(".link-row input").fill("Sam")
    m.locator(".link-row select").select_option("sibling")
    m.locator("button:has-text('Save')").click()
    _toast(page, "Saved Alex")
    page.wait_for_selector("tr[data-person='Alex'] .small:has-text('Brother')")
    page.click(".seg.sub button:has-text('People map')")
    page.wait_for_selector(".map-svg .map-node")
    assert page.locator(".map-svg .map-node").count() >= 2
    assert not page.errors


def test_sorter_buttons_wait_for_a_selection(page):
    from familyphotos import server as srv_mod

    run_faces(srv_mod.STATE.lib)
    _people_page(page)
    page.locator(".facegroup").first.locator("button:has-text('Sort')").click()
    dlg = page.locator(".modal.sorter-modal")
    dlg.locator(".sorter-face").first.wait_for()
    name_btn = dlg.locator(".sorter-side button:has-text('Name selected')")
    out_btn = dlg.locator(".sorter-side button:has-text('Remove from group')")
    assert name_btn.is_disabled() and out_btn.is_disabled()
    assert dlg.locator(".sorter-side button:has-text('Name all 4')").is_enabled()
    dlg.locator(".sorter-face").first.click()
    assert name_btn.is_enabled() and out_btn.is_enabled()
    assert "(1)" in name_btn.inner_text()
    assert "Name all but selected (3)" in dlg.locator(".sorter-side").inner_text()
    assert not page.errors


def test_unsorted_faces_stay_open_after_a_change(page):
    from familyphotos import server as srv_mod

    run_faces(srv_mod.STATE.lib)
    _people_page(page)
    page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    pile = page.locator("details.pile").first
    pile.locator("summary").click()
    pile.locator(".sorter-face").first.wait_for()
    page.evaluate("document.querySelector('details.pile')._mark = 1")
    assert "Re-match using my corrections" in pile.inner_text()  # the tip: name above first, then re-match
    pile.locator(".sorter-face").first.click()
    pile.locator("button:has-text(\"Don't know them\")").click()
    _toast(page, "set aside")
    page.wait_for_timeout(800)
    assert page.evaluate("document.querySelector('details.pile').open && document.querySelector('details.pile')._mark === 1")
    assert not page.errors


def test_find_faces_page_updates_in_place(page, monkeypatch):
    from familyphotos import server as srv_mod

    monkeypatch.setattr(faces, "support", lambda: {"ok": True, "models_ready": True, "reason": ""})
    run_faces(srv_mod.STATE.lib)
    page.click("nav.tabs button:has-text('Manage')")
    page.click(".tool-card[data-tool=faces]")
    page.wait_for_selector(".face-status h3:has-text('Re-match using your corrections')")
    assert "Every photo has been checked" in page.locator(".face-status").inner_text()
    page.evaluate("document.querySelector('.face-status')._mark = 1")
    page.click(".face-status button:has-text('Re-match using my corrections')")
    page.wait_for_selector(".face-status :text('Re-matched with your corrections')")
    assert page.evaluate("document.querySelector('.face-status')._mark === 1")  # never redrawn from scratch
    assert not page.errors


def test_the_result_of_a_rematch_shows_when_saving_it_takes_a_while(page, monkeypatch):
    """The page asks how far it is just before the end: it must not hear "done" before there is a result to show."""
    from familyphotos import server as srv_mod

    monkeypatch.setattr(faces, "support", lambda: {"ok": True, "models_ready": True, "reason": ""})
    run_faces(srv_mod.STATE.lib)
    real = Library.meta_set

    def slow(self, key, value):
        if key == faces.EDITS_KEY:
            time.sleep(2.5)  # longer than the page waits between two questions
        return real(self, key, value)
    monkeypatch.setattr(Library, "meta_set", slow)
    page.goto(page.url.split("#")[0] + "#/manage?tool=faces")
    page.click(".face-status button:has-text('Re-match using my corrections')")
    page.wait_for_selector(".face-status :text('Re-matched with your corrections')")
    assert not page.errors


def test_quick_changes_are_counted_in_the_bottom_bar(page):
    from familyphotos import server as srv_mod

    lib = srv_mod.STATE.lib
    run_faces(lib)
    _people_page(page)
    page.locator(".facegroup").first.locator("button:has-text('Sort')").click()
    dlg = page.locator(".modal.sorter-modal")
    dlg.locator(".sorter-face").first.wait_for()
    # hold each save until the test lets it go
    held = []
    page.route("**/api/faces/name", lambda r: held.append(r))
    page.route("**/api/faces/unknown", lambda r: held.append(r))

    def wait_held():
        for _ in range(100):
            if held:
                return held.pop(0)
            page.wait_for_timeout(50)
        raise AssertionError("nothing was sent")

    dlg.locator(".sorter-face").nth(0).click()
    dlg.locator(".sorter-side input[type=text]").fill("Alex")
    dlg.locator("button:has-text('Name selected')").click()
    # one change: what it is, with a working word, no count
    page.wait_for_selector("#workbar.on .wb-text:text-is('Naming 1 face Alex')")
    assert page.locator("#workbar .wb-verb").inner_text().endswith("…")
    # the face is out of the selection, so the next change doesn't take it along
    assert dlg.locator(".sorter-face.saving").count() == 1
    assert dlg.locator(".sorter-face.picked").count() == 0
    dlg.locator(".sorter-face").nth(1).click()
    dlg.locator("button:has-text(\"Don't know them\")").click()
    page.wait_for_selector("#workbar .wb-text:has-text('1/2 · Naming 1 face Alex')")
    first = wait_held()
    assert not held  # saved in turn, not at once
    first.continue_()
    page.wait_for_selector("#workbar .wb-text:has-text('2/2 · Setting 1 face aside')")
    wait_held().continue_()
    page.wait_for_function("() => !document.querySelector('#workbar.on')")
    page.wait_for_function("document.querySelectorAll('.sorter-modal .sorter-face').length < 4")
    assert dlg.locator(".sorter-face.saving").count() == 0
    # only the first face was named by hand (the look-alike beside it may be recognized from it)
    c = Library(lib.drive_root, lib.lib_dir).conn()
    assert c.execute("SELECT COUNT(*) FROM faces WHERE person='Alex' AND person_source='user'").fetchone()[0] == 1
    assert not page.errors


def test_a_change_that_did_not_save_stays_selected(page):
    from familyphotos import server as srv_mod

    run_faces(srv_mod.STATE.lib)
    _people_page(page)
    page.locator(".facegroup").first.locator("button:has-text('Sort')").click()
    dlg = page.locator(".modal.sorter-modal")
    dlg.locator(".sorter-face").first.wait_for()
    page.route("**/api/faces/unknown", lambda r: r.fulfill(status=500, json={"error": "The drive is busy."}))
    dlg.locator(".sorter-face").nth(0).click()
    dlg.locator("button:has-text(\"Don't know them\")").click()
    _toast(page, "The drive is busy.")
    page.wait_for_function("document.querySelectorAll('.sorter-face.saving').length === 0")
    assert dlg.locator(".sorter-face.picked").count() == 1
    assert not page.errors


def _crowd(lib, sizes):
    """People tagged on the given number of photos each (repeating the sample photos' ids is enough)."""
    c = lib.conn()
    ids = [r["id"] for r in c.execute("SELECT id FROM photos WHERE status NOT IN ('missing','archived') ORDER BY id")]
    for name, n in sizes.items():
        assert n <= len(ids)
        tag = lib.tag_id("People", name)
        c.executemany("INSERT OR REPLACE INTO photo_tags(photo_id, tag_id, source, confidence, status) VALUES (?,?,'user',1,'ok')",
                      [(i, tag) for i in ids[:n]])
    c.commit()


def _listed(page):
    return page.evaluate("[...document.querySelectorAll('tr[data-person]')].filter((r) => !r.hidden).map((r) => r.dataset.person)")


def test_people_with_few_photos_are_hidden_but_never_lost(page):
    from familyphotos import server as srv_mod

    lib = srv_mod.STATE.lib
    _crowd(lib, {"Alex": 12, "Robin": 10, **{f"Guest {i:02d}": 1 for i in range(20)}})
    lib.set_person("Guest 03", "1931", "")  # the family wrote something about them: always listed
    page.click("nav.tabs button:has-text('Manage')")
    page.click(".place-card[data-place=people]")
    page.wait_for_selector(".people-few")
    assert _listed(page) == ["Alex", "Robin", "Guest 03"]
    assert "19 people with fewer than 10 photos are hidden" in page.locator(".people-few").inner_text()
    page.click(".people-few button:has-text('Show all 22 people')")
    assert len(_listed(page)) == 22
    page.click(".people-few button:has-text('Hide the 19')")
    assert len(_listed(page)) == 3
    # someone just added is listed, though they are in no photos yet
    page.fill(".add-person input[aria-label='Name of the person to add']", "Newcomer")
    page.click(".add-person button:has-text('Add')")
    page.wait_for_selector("tr[data-person='Newcomer']:not([hidden])")
    # the family's own number, remembered on this computer
    page.select_option(".people-few select", "0")
    page.wait_for_function("[...document.querySelectorAll('tr[data-person]')].every((r) => !r.hidden)")
    page.reload()
    page.wait_for_selector(".people-few")
    assert len(_listed(page)) == 23
    page.select_option(".people-few select", "20")
    page.wait_for_function("document.querySelector('.people-few').innerText.includes('fewer than 20 photos')")
    assert _listed(page) == ["Guest 03"]
    assert not page.errors


def test_short_people_list_shows_everyone(page):
    from familyphotos import server as srv_mod

    _crowd(srv_mod.STATE.lib, {"Alex": 6, "Guest": 1})
    page.click("nav.tabs button:has-text('Manage')")
    page.click(".place-card[data-place=people]")
    page.wait_for_selector(".people-few")
    assert _listed(page) == ["Alex", "Guest"]
    assert page.locator(".people-few button").count() == 0
    assert not page.errors


def test_a_name_half_typed_survives_the_group_before_it(page):
    """Naming one group redraws the page: what's being typed on the next one, and the place in it, stay."""
    from familyphotos import server as srv_mod

    run_faces(srv_mod.STATE.lib)
    _people_page(page)
    first, second = page.locator(".facegroup input").nth(0), page.locator(".facegroup input").nth(1)
    first.fill("Alex")
    first.press("Enter")
    second.fill("Rob")
    _toast(page, "Named 4 faces Alex")
    page.wait_for_function("!SAVES.total")
    assert page.locator(".facegroup input").nth(0).input_value() == "Rob"
    page.keyboard.type("in")
    assert page.locator(".facegroup input").nth(0).input_value() == "Robin"
    assert not page.errors
