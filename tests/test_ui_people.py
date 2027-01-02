"""Browser tests for fixing faces (people.js): the face sorter, faces in the viewer, People details and map.
Skipped when Playwright or a Chromium build isn't installed."""
import time

from familyphotos import faces
from familyphotos.catalog import Library

from .test_faces import face_ids, run_faces
from .test_app import env  # noqa: F401  (fixture)
from .test_ui import app_url, page  # noqa: F401  (fixtures)
from .manage_boxes import open_tool

LAKE2 = "Pictures/2005 Lake Trip/DSC0002.jpg"


def _people_page(page):
    page.click("nav.tabs button:has-text('Manage')")
    open_tool(page, "people")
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
    _toast(page, "Named 2 pictures Alex")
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
    _toast(page, "Named 1 picture Robin")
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
    page.click(".seg.sub button:has-text('Family map')")
    card = page.locator(".kin-group.family:has([data-who='Alex'])")
    card.locator("[data-who='Alex']").wait_for()
    assert card.locator(".kin").count() == 2 and card.locator("[data-who='Sam']").count() == 1  # one home
    # who somebody is to the one pointed at, and a search that lights up only them
    card.locator("[data-who='Alex'] .kin-open").hover()
    assert card.locator("[data-who='Sam'] .kin-said").inner_text() == "brother or sister"
    page.locator(".kin-bar input[type=search]").fill("ale")
    page.mouse.move(2, 2)
    page.wait_for_function("[...document.querySelectorAll('.kin.on')].map((x) => x.dataset.who).join() === 'Alex'")
    page.locator(".kin-bar input[type=search]").fill("")
    page.wait_for_timeout(500)  # the map glides back to everybody
    card.locator("[data-who='Alex'] .kin-open").click()
    page.wait_for_selector(".modal:has(.person-details)")
    assert not page.errors


def _made_up_map(page, more=0):
    """A family with links and friends of theirs, as /api/people/graph answers it."""
    from familyphotos.circles import bonds, groups

    crowds = [["Sam", "Alex", "Mia"], ["Jo", "Walt"], ["Ana", "Ben", "Cy", "Di", "Eve"], ["Kim", "Lee", "Max"]] + [[f"P{i} {j}" for j in range(5)] for i in range(more)]
    nodes = [{"name": n, "photos": 900 if i < 2 else 60, "face_id": None} for i, c in enumerate(crowds) for n in c] + [{"name": "Once", "photos": 1, "face_id": None}]
    links = [{"a": a, "b": b, "kind": k} for a, b, k in (("Sam", "Alex", "partner"), ("Sam", "Mia", "parent"), ("Jo", "Walt", "partner"), ("Jo", "Sam", "parent"))]
    pairs = [(a, b, 40) for c in crowds for i, a in enumerate(c) for b in c[i + 1:]] + [("Mia", n, 50) for n in crowds[2]] + [("Walt", "Kim", 2)]
    pairs += [(crowds[i][0], crowds[(i * 7) % 4 if i % 3 else i - 1][1], 3 + i % 20) for i in range(4, len(crowds))]
    together = [{"a": a, "b": b, "photos": n} for a, b, n in pairs]
    gs = groups(nodes, links, together)
    answer = {"nodes": nodes, "links": links, "together": together, "groups": gs, "bonds": bonds(gs, nodes, links, together)}
    page.route("**/api/people/graph", lambda route: route.fulfill(json=answer))
    page.evaluate("location.hash = '#/people'")
    page.click(".seg.sub button:has-text('Family map')")
    page.wait_for_selector(".kin")
    return answer


# the island of everybody on the screen
LANDS = """() => Object.fromEntries([...document.querySelectorAll('.kin-group')].flatMap((g, i) => {
    const r = document.querySelector(`.kin-lines .land[data-group="${i}"]`).getBoundingClientRect();
    return [...g.querySelectorAll('.kin')].map((k) => [k.dataset.who, { x: r.left, y: r.top, r: r.right, b: r.bottom, i }]); }))"""


def _gap(a, b):
    return max(0, max(a["x"], b["x"]) - min(a["r"], b["r"])) + max(0, max(a["y"], b["y"]) - min(a["b"], b["b"]))


def test_close_groups_stand_close_and_the_others_far_apart(page):
    _made_up_map(page)
    at = page.evaluate(LANDS)
    home, parents, team, work, once = (at[n] for n in ("Sam", "Jo", "Ana", "Kim", "Once"))
    assert _gap(home, parents) < _gap(parents, work)  # family, and somebody in two photos
    assert _gap(home, team) < _gap(home, work)
    assert parents["y"] + parents["b"] < home["y"] + home["b"]  # the older ones on top
    assert min(_gap(once, o) for n, o in at.items() if n != "Once") > _gap(home, parents)
    # everybody is on the screen at first, and who belongs together is named when a group is pointed at
    box = page.locator(".people-map").bounding_box()
    assert all(box["x"] <= a["x"] and a["r"] <= box["x"] + box["width"] + 1 and box["y"] <= a["y"] and a["b"] <= box["y"] + box["height"] + 1 for a in at.values())
    page.locator(".kin-title:has-text('Alex and Sam')").hover()
    page.wait_for_function("[...document.querySelectorAll('.kin-title span')].some((x) => x.textContent === \"Jo is Sam's parent\")")
    assert not page.errors


def test_the_map_moves_and_zooms_and_a_drag_opens_nobody(page):
    _made_up_map(page)
    before = page.evaluate(LANDS)["Sam"]
    for _ in range(3):
        page.click(".kin-zoom [aria-label='Zoom in']")
    page.wait_for_timeout(500)
    near = page.evaluate(LANDS)["Sam"]
    assert near["r"] - near["x"] > (before["r"] - before["x"]) * 1.2
    page.click(".kin-zoom button:has-text('Show everyone')")
    page.wait_for_timeout(500)
    page.locator(".kin-bar input").fill("ana")
    page.wait_for_timeout(500)
    face, box = page.locator("[data-who='Ana'] .kin-open").bounding_box(), page.locator(".people-map").bounding_box()
    assert box["x"] < face["x"] < box["x"] + box["width"] - 60 and box["y"] < face["y"] < box["y"] + box["height"] - 60  # brought into view
    x, y = face["x"] + face["width"] / 2, face["y"] + 20
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x - 60, y - 20, steps=4)
    page.mouse.up()
    page.wait_for_timeout(200)
    assert page.locator(".modal").count() == 0
    assert page.locator("[data-who='Ana'] .kin-open").bounding_box()["x"] < face["x"] - 30
    page.locator("[data-who='Ana'] .kin-open").click()
    page.wait_for_selector(".modal")
    assert not page.errors


def test_no_two_groups_touch_with_hundreds_of_people(page):
    answer = _made_up_map(page, more=70)
    at = list({a["i"]: a for a in page.evaluate(LANDS).values()}.values())
    assert page.locator(".kin").count() == len(answer["nodes"]) == 364
    assert all(_gap(a, b) > 0 for i, a in enumerate(at) for b in at[i + 1:])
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
    assert "Selected (1)" in dlg.locator(".sorter-side").inner_text()
    assert "Name all except selected (3)" in dlg.locator(".sorter-side").inner_text()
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
    assert "Check everyone again" in pile.inner_text()  # the tip: name above first, then re-match
    pile.locator(".sorter-face").first.click()
    pile.locator("button:has-text(\"Don't know them\")").click()
    _toast(page, "set aside")
    page.wait_for_timeout(800)
    assert page.evaluate("document.querySelector('details.pile').open && document.querySelector('details.pile')._mark === 1")
    assert not page.errors


def test_looking_for_faces_updates_in_place(page, monkeypatch):
    from familyphotos import server as srv_mod

    monkeypatch.setattr(faces, "support", lambda: {"ok": True, "models_ready": True, "reason": ""})
    run_faces(srv_mod.STATE.lib)
    page.click("nav.tabs button:has-text('Manage')")
    open_tool(page, "people")
    page.wait_for_selector(".face-status button:has-text('Check everyone again')")
    page.click(".face-options > summary")  # what the page of its own offered is all here
    assert page.locator(".face-options button:has-text('Look again in every photo')").is_visible() and page.locator(".face-options .show-background").is_visible()
    assert "Every photo has been checked" in page.locator(".face-status").inner_text()
    page.evaluate("document.querySelector('.face-status')._mark = 1")
    page.click(".face-status button:has-text('Check everyone again')")
    page.wait_for_selector(".face-status :text('Checked everyone again')")
    assert page.evaluate("document.querySelector('.face-status')._mark === 1")  # never redrawn from scratch
    page.wait_for_timeout(500)  # the page around it is drawn again with the new groups: it stays the same panel, options still open
    assert page.evaluate("document.querySelector('.face-status')._mark === 1 && document.querySelector('.face-options').open")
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
    page.goto(page.url.split("#")[0] + "#/manage?tool=faces")  # the address it had when it was a page of its own
    page.wait_for_function("location.hash === '#/people'")
    page.click(".face-status button:has-text('Check everyone again')")
    page.wait_for_selector(".face-status :text('Checked everyone again')")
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
    page.wait_for_selector("#workbar.on .wb-text:text-is('Naming 1 picture Alex')")
    assert page.locator("#workbar .wb-verb").inner_text().endswith("…")
    # the face is out of the selection, so the next change doesn't take it along
    assert dlg.locator(".sorter-face.saving").count() == 1
    assert dlg.locator(".sorter-face.picked").count() == 0
    dlg.locator(".sorter-face").nth(1).click()
    dlg.locator("button:has-text(\"Don't know them\")").click()
    page.wait_for_selector("#workbar .wb-text:has-text('1/2 · Naming 1 picture Alex')")
    first = wait_held()
    assert not held  # saved in turn, not at once
    first.continue_()
    page.wait_for_selector("#workbar .wb-text:has-text('2/2 · Setting 1 picture aside')")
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
    open_tool(page, "people")
    page.wait_for_selector(".people-few")
    assert _listed(page) == ["Alex", "Robin", "Guest 03"]
    assert "19 names not listed" in page.locator(".people-few").inner_text()
    page.click(".people-few button:has-text('Show everyone')")
    assert len(_listed(page)) == 22
    page.click(".people-few button:has-text('Show fewer')")
    assert len(_listed(page)) == 3
    # someone just added is listed, though they are in no photos yet
    page.fill(".add-person input[aria-label='Name to add']", "Newcomer")
    page.click(".add-person button:has-text('Add')")
    page.wait_for_selector("tr[data-person='Newcomer']:not([hidden])")
    # the family's own number, remembered on this computer
    page.select_option(".people-few select", "0")
    page.wait_for_function("[...document.querySelectorAll('tr[data-person]')].every((r) => !r.hidden)")
    page.reload()
    page.wait_for_selector(".people-few")
    assert len(_listed(page)) == 23
    page.select_option(".people-few select", "20")
    page.wait_for_function("document.querySelector('.people-few').innerText.includes('22 names not listed')")
    assert _listed(page) == ["Guest 03"]
    assert not page.errors


def test_short_people_list_shows_everyone(page):
    from familyphotos import server as srv_mod

    _crowd(srv_mod.STATE.lib, {"Alex": 6, "Guest": 1})
    page.click("nav.tabs button:has-text('Manage')")
    open_tool(page, "people")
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
    _toast(page, "Named 4 pictures Alex")
    page.wait_for_function("!SAVES.total")
    assert page.locator(".facegroup input").nth(0).input_value() == "Rob"
    page.keyboard.type("in")
    assert page.locator(".facegroup input").nth(0).input_value() == "Robin"
    assert not page.errors


def test_look_through_a_big_group_leave_one_out_and_name_the_rest(page):
    """The other faces of a group a page at a time; a click leaves one out, also on a page turned past; one button names all."""
    from familyphotos import server as srv_mod

    from .test_name_group import _group, _like

    lib = srv_mod.STATE.lib
    c = lib.conn()
    pids = [r[0] for r in c.execute("SELECT id FROM photos WHERE kind='photo' AND status='ok'")]
    ids = []
    for n in range(40):  # a photo of a collage, more or less: what counts here is the page
        ids.append(c.execute("INSERT INTO faces(photo_id, x, y, w, h, score, embedding) VALUES (?,.3,.2,.3,.4,.9,?)",
                             (pids[n % len(pids)], _like(1, n).tobytes())).lastrowid)
    _group(lib, ids)
    _people_page(page)
    card = page.locator(".facegroup").first
    btn = card.locator("button.primary")
    assert btn.inner_text() == "Name all 40"
    page.wait_for_function("document.querySelector('.group-pages').innerText.includes('Pictures 1 to 12 of 40')")
    card.locator("button[aria-label='More pictures']").click()
    page.wait_for_function("document.querySelector('.group-pages').innerText.includes('Pictures 13 to 24 of 40')")
    wrong = int(card.locator(".face img").first.get_attribute("src").split("/")[-1])
    card.locator(".face").first.click()
    card.locator("button[aria-label='Pictures before these']").click()
    page.wait_for_function("document.querySelector('.group-pages').innerText.includes('Pictures 1 to 12 of 40')")
    assert btn.inner_text() == "Name the other 39" and "1 left out" in card.inner_text()
    card.locator("input").fill("Alex")
    btn.click()
    _toast(page, "Alex")
    page.wait_for_function("!savesOn() && !SAVES.match")
    row = c.execute("SELECT person, rejected FROM faces WHERE id=?", (wrong,)).fetchone()
    assert row["person"] is None and row["rejected"] == "Alex"
    named = c.execute("SELECT COUNT(*) FROM faces WHERE person='Alex' AND person_source='user'").fetchone()[0]
    assert named >= 27  # everything that was on screen, at least
    assert not page.errors


def test_a_guess_at_a_group_takes_one_click(page):
    from familyphotos import server as srv_mod

    from .test_background_faces import BIG, _add, _vec
    from .test_name_group import _group

    lib = srv_mod.STATE.lib
    _add(lib, 0, BIG, _vec((1, 1)), "Alex", "user")
    lib.tag_id("People", "Alex")
    ids = [_add(lib, n, BIG, _vec((0.47, 1), (0.88, 3), (0.1, 30 + n))) for n in (1, 2, 3)]
    _group(lib, ids)
    _people_page(page)
    card = page.locator(".facegroup").first
    assert "Is this Alex?" in card.inner_text()
    card.locator("button:text-is('Yes, name all 3 Alex')").click()
    _toast(page, "Named 3 pictures Alex")
    assert not page.errors


def test_a_named_face_in_the_viewer_can_be_changed(page):
    from familyphotos import server as srv_mod

    lib = srv_mod.STATE.lib
    run_faces(lib)
    fid = face_ids(lib, LAKE2, 0)
    faces.name_faces(lib, [fid], "Alex")
    page.evaluate("id => openFacePhoto(id)", lib.conn().execute("SELECT photo_id FROM faces WHERE id=?", (fid,)).fetchone()[0])
    page.wait_for_selector(".vface b:has-text('Alex')")
    assert page.locator(".vface input").count() == 0  # nothing to fill in on a face that has its name
    page.click(".vface button:has-text('Someone else')")
    page.keyboard.type("Robin")
    page.keyboard.press("Enter")
    page.wait_for_selector(".vface b:has-text('Robin')")
    assert not page.errors


def test_a_press_isnt_lost_when_the_counts_come_in(page):
    """Manage › a box: the rows are drawn again when the counts arrive, also while somebody is pressing one."""
    held = []
    page.click("nav.tabs button:has-text('Manage')")
    page.wait_for_selector(".box-card[data-box=people]")
    page.wait_for_load_state("networkidle")
    page.route("**/api/manage*", lambda r: held.append(r))
    page.click(".box-card[data-box=people]")
    row = page.locator(".box-row[data-place=people]")
    box = row.bounding_box()
    page.mouse.move(box["x"] + 60, box["y"] + box["height"] / 2)
    page.mouse.down()
    page.wait_for_timeout(100)
    assert held
    answer = held[0].fetch()
    held[0].fulfill(response=answer, json={**answer.json(), "faces_groups": 77})
    page.wait_for_function("manageSummary && manageSummary.faces_groups === 77")
    page.wait_for_timeout(300)  # drawn again
    page.mouse.up()
    page.wait_for_function("S.view === 'people'")
    assert not page.errors


def test_asked_before_looking_for_faces_and_all_of_it_can_be_deleted(page, monkeypatch):
    from familyphotos import server as srv_mod

    lib = srv_mod.STATE.lib
    started = []
    monkeypatch.setattr(srv_mod, "FACES_BY_ITSELF", True)
    monkeypatch.setattr(srv_mod.faces, "support", lambda: {"ok": True, "models_ready": True})
    monkeypatch.setattr(srv_mod, "start_faces", lambda *a, **k: started.append(1) or {"started": True})
    monkeypatch.setattr(srv_mod, "_after_photos", lambda lib: started.append(2))
    page.click(".logo-btn")
    card = page.locator(".home-hello.face-ask")
    card.wait_for()
    assert "face code" in card.inner_text() and "Nothing is uploaded" in card.inner_text()
    card.locator("button.face-no").click()
    page.wait_for_selector("text=You can start it later on the Family and friends page")
    page.click("nav.tabs button:has-text('Videos')")
    with page.expect_response("**/api/faces/question"):
        page.click(".logo-btn")
    page.wait_for_load_state("networkidle")
    assert card.count() == 0 and not started  # asked once
    # on the People page it's a button, with the same question first
    page.click("nav.tabs button:has-text('Manage')")
    open_tool(page, "people")
    page.click(".face-status button:text-is('Find family and friends')")
    why, dialog = page.locator(".modal .face-ask").bounding_box(), page.locator(".modal").bounding_box()
    assert dialog["y"] < why["y"] and why["y"] + why["height"] < dialog["y"] + dialog["height"]  # the words are in the dialog
    page.click(".modal button.face-yes")
    page.locator(".modal").wait_for(state="detached")
    assert started == [1] and faces.agreed(lib)

    run_faces(lib)
    faces.name_faces(lib, [face_ids(lib, LAKE2, 0)], "Alex")
    page.reload()
    page.wait_for_selector(".facegroup .face, tr[data-person='Alex']")
    page.click(".face-options summary")
    page.click("button.face-delete-all")
    go = page.locator(".modal button.face-delete-go")
    assert go.is_disabled() and "Names you gave stay" in page.inner_text(".modal") and "can't be undone" in page.inner_text(".modal")
    page.check(".modal .face-sure")
    go.click()
    _toast(page, "All face data is deleted")
    page.wait_for_function("!document.querySelector('.facegroup')")
    page.wait_for_selector(".face-status button:text-is('Find family and friends')")
    assert not faces.has_data(lib) and page.locator("button.face-delete-all").count() == 0
    page.wait_for_selector("tr[data-person='Alex']")  # named by hand: still on the photo
    assert not page.errors


def test_a_name_under_family_and_friends_can_be_read(page):
    """The name has a line of its own, however long the names are; Enter still saves."""
    from familyphotos import server as srv_mod

    lib = srv_mod.STATE.lib
    run_faces(lib)
    who = "Alexandra Montgomery-Featherstone"
    faces.name_faces(lib, [face_ids(lib, LAKE2, 0)], who)
    _people_page(page)
    page.locator(f"tr[data-person='{who}'] button:has-text('Details')").click()
    m = page.locator(".modal:has(.person-details)")
    m.locator("button:has-text('+ Add someone')").click()
    m.locator("button:has-text('+ Add someone')").click()
    row, name = m.locator(".link-row").first, m.locator(".link-row input").first
    name.fill("Samantha Johnson")
    row.locator("select").select_option("sibling")
    for width in (1280, 390):
        page.set_viewport_size({"width": width, "height": 900})
        whole, n, kind = (x.bounding_box() for x in (row, name, row.locator("select")))
        assert n["width"] > whole["width"] * .85
        assert name.evaluate("(e) => e.scrollWidth <= e.clientWidth")
        assert kind["y"] >= n["y"] + n["height"] and kind["width"] > 120
        assert abs(kind["x"] + kind["width"] - n["x"] - n["width"]) < 1  # both boxes end at the same place
        assert m.evaluate("(e) => e.scrollWidth <= e.clientWidth")
    m.locator(".link-row button").nth(1).click()
    assert m.locator(".link-row").count() == 1
    name.press("Enter")
    _toast(page, f"Saved {who}")
    assert not page.errors
