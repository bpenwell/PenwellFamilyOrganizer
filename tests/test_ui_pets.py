"""Browser test for the Pets page (pets.js). Skipped when Playwright or a Chromium build isn't installed."""
from familyphotos.catalog import Library

from .test_app import env  # noqa: F401  (fixture)
from .test_pets import LAKE, having, paths_of, pet_id, row, run_pets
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
    page.locator(".pet-sorter button:has-text('Move picked')").click()
    _toast(page, "Named 1 picture Bella")
    page.locator(".modal button:has-text('Close')").click()
    page.wait_for_selector("tr[data-pet='Bella']")
    # the address keeps the page, and the name finds the photo
    assert "sub=pets" in page.url
    page.locator("tr[data-pet='Bella'] td:nth-child(3) button").click()
    page.wait_for_function("document.querySelectorAll('.cell').length === 2")  # and the look-alike that isn't Rex
    assert not page.errors
