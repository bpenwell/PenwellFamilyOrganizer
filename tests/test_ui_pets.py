"""Browser test for the Pets page (pets.js). Skipped when Playwright or a Chromium build isn't installed."""
from familyphotos.catalog import Library

from .test_app import env  # noqa: F401  (fixture)
from .test_pets import LAKE, crowd, having, paths_of, pet_id, row, run_pets
from .test_ui import app_url, page  # noqa: F401  (fixtures)


def _toast(page, text):  # noqa: F811
    page.wait_for_function(f"document.querySelector('#toast').textContent.includes({text!r})")


def test_name_a_pet_and_put_a_wrong_one_right(page):  # noqa: F811
    from familyphotos import server as srv_mod

    lib = Library(srv_mod.STATE.lib.drive_root, srv_mod.STATE.lib.lib_dir)
    run_pets(lib)
    page.evaluate("S.view = 'people'; S.sub = 'pets'; S.tool = null; renderView()")
    card = page.locator(".petgroup").first
    card.wait_for()
    assert card.locator(".face.pet").count() == 4 and "of a dog" in card.inner_text()
    # one that isn't the same pet is clicked away, the rest get the name
    wrong = pet_id(lib, LAKE % 4)
    card.locator(f"img[src='/pet/{wrong}']").click()
    card.locator("input[type=text]").fill("Rex")
    card.locator("input[type=text]").press("Enter")
    _toast(page, "Named 3 pictures Rex")
    page.wait_for_selector("tr[data-pet='Rex']")
    assert row(lib, wrong)["name"] is None and paths_of(lib, "Rex") == [p for p in having("rex") if p != LAKE % 4]
    # one of Rex's pictures goes to another pet
    page.locator("tr[data-pet='Rex'] td:nth-child(4) button").click()
    tile = page.locator(f".pet-sorter img[src='/pet/{pet_id(lib, LAKE % 2)}']")
    tile.click()
    page.locator(".pet-sorter input[type=text]").fill("Bella")
    page.locator(".pet-sorter button:has-text('Move selected')").click()
    _toast(page, "Named 1 picture Bella")
    page.locator(".modal button:has-text('Close')").click()
    page.wait_for_selector("tr[data-pet='Bella']")
    # the address keeps the page, and the name finds the photo
    assert "sub=pets" in page.url
    page.locator("tr[data-pet='Bella'] td:nth-child(3) button").click()
    page.wait_for_function("document.querySelectorAll('.cell').length === 2")  # and the look-alike that isn't Rex
    assert not page.errors


def test_name_a_pet_beside_an_open_photo(page):  # noqa: F811
    from familyphotos import server as srv_mod

    lib = Library(srv_mod.STATE.lib.drive_root, srv_mod.STATE.lib.lib_dir)
    run_pets(lib)
    rex, tom = pet_id(lib, LAKE % 1), pet_id(lib, LAKE % 1, 1)
    page.evaluate("id => openFacePhoto(id)", row(lib, rex)["photo_id"])
    pet = lambda i: page.locator(f".vpet[data-face='pet{i}']")  # noqa: E731
    pet(rex).wait_for()
    assert page.locator(".vpet").count() == 2 and "A dog without a name" in pet(rex).inner_text() and "A cat" in pet(tom).inner_text()
    pet(rex).hover()
    page.wait_for_selector(".stage .face-box")
    pet(rex).locator("input").fill("Rex")
    pet(rex).locator("input").press("Enter")
    _toast(page, "Named 1 picture Rex")
    page.wait_for_selector(".vpet:has-text('named by you')")
    assert paths_of(lib, "Rex") == having("rex")
    # not theirs: it leaves this list and the Pets page
    pet(tom).locator("button:has-text('Not our pet')").click()
    page.wait_for_function("document.querySelectorAll('.vpet').length === 1")
    assert row(lib, tom)["status"] == "ignored"
    # the name comes off again
    pet(rex).locator("button:has-text('Not Rex')").click()
    page.wait_for_selector(".vpet:has-text('without a name')")
    assert row(lib, rex)["name"] is None and LAKE % 1 not in paths_of(lib, "Rex")
    # a name half typed stays while the page is filled again
    pet(rex).locator("input").fill("Bel")
    page.evaluate("renderViewer()")
    page.wait_for_timeout(600)
    assert pet(rex).locator("input").input_value() == "Bel"
    assert not page.errors


def test_a_guess_beside_an_open_photo(page):  # noqa: F811
    from familyphotos import pets, server as srv_mod

    lib = Library(srv_mod.STATE.lib.drive_root, srv_mod.STATE.lib.lib_dir)
    run_pets(lib)
    pets.name_pets(lib, [pet_id(lib, LAKE % 2)], "Rex")
    like = pet_id(lib, "Pictures/Downloads 2016-03-02/scan0001.jpg")
    page.evaluate("id => openFacePhoto(id)", row(lib, like)["photo_id"])
    page.wait_for_selector(".vpet:has-text('Is this Rex?')")
    page.locator(".vpet button:text-is('Yes')").click()
    page.wait_for_selector(".vpet:has-text('named by you')")
    assert row(lib, like)["source"] == "user" and not page.errors


def test_pets_in_few_photos_are_left_out_but_never_lost(page):  # noqa: F811
    from familyphotos import server as srv_mod

    lib = Library(srv_mod.STATE.lib.drive_root, srv_mod.STATE.lib.lib_dir)
    crowd(lib, [("Rex", 6), ("Tiny", 1), (None, 5)] + [(None, 2)] * 20)
    row_, cards = page.locator(".pets-few"), page.locator(".petgroup")
    names = lambda: page.evaluate("[...document.querySelectorAll('tr[data-pet]')].map((r) => r.dataset.pet)")  # noqa: E731
    said = lambda text: page.wait_for_function(f"(document.querySelector('.pets-few') || {{innerText: ''}}).innerText.includes({text!r})")  # noqa: E731
    page.evaluate("S.view = 'people'; S.sub = 'pets'; S.tool = null; renderView()")
    said("1 pet and 20 groups not listed")
    assert "Automatic (5 or more photos)" in row_.inner_text() and cards.count() == 1 and names() == ["Rex"]
    row_.locator("button:has-text('Show every pet')").click()
    said("Show fewer")
    assert cards.count() == 21 and names() == ["Rex", "Tiny"]
    # a small group that was just named stays in the list
    cards.last.locator("input[type=text]").fill("Bella")
    cards.last.locator("input[type=text]").press("Enter")
    page.wait_for_selector("tr[data-pet='Bella']")
    row_.locator("button:has-text('Show fewer')").click()
    said("1 pet and 19 groups not listed")
    assert names() == ["Rex", "Bella"]
    # another number, remembered on this computer
    row_.locator("select").select_option("10")
    said("2 pets and 20 groups not listed")
    page.reload()
    said("3 pets and 20 groups not listed")
    assert row_.locator("select").input_value() == "10" and cards.count() == 0 and names() == []
    row_.locator("select").select_option("0")
    page.wait_for_function("document.querySelectorAll('.petgroup').length === 20")
    assert names() == ["Rex", "Bella", "Tiny"] and "not listed" not in row_.inner_text()
    assert not page.errors
