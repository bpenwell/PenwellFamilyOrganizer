"""Browser tests for People › Places: the number beside a place is what opens, and "Clear all" goes back to the list."""
from familyphotos import claude_tags, paths, search

from .test_app import env, lib  # noqa: F401  (fixtures)
from .test_ui import app_url, page, settle, total  # noqa: F401  (fixtures)

LAKE = "SELECT id FROM photos WHERE folder='Pictures/2005 Lake Trip'"


def _places(lib):  # noqa: F811
    """Two places as they are after coming from another drive: no photo is in the list the file keeps."""
    ids = [r[0] for r in lib.conn().execute(LAKE)]
    claude_tags.this_is(lib, ids, "Cabin", "USA/Maine")
    data = claude_tags.load_known_places(lib)
    data["places"][0]["confirmed_photos"] = []
    data["places"].append({"name": "Old Farm", "location": "", "tag": "Old Farm", "years": [], "confirmed_photos": []})
    paths.write_json(claude_tags.known_places_path(lib), data)
    return ids


def test_a_place_counts_the_photos_tagged_with_it(lib):  # noqa: F811
    ids = _places(lib)
    lib.set_tag(ids[0], "Places", "cabin", "user")  # tagged twice, still one photo
    lib.conn().commit()
    assert search.place_count(lib, "Cabin") == len(ids) == search.find_photos(lib, {"place": ["Cabin"]})["total"]
    assert search.place_count(lib, "Cab") == search.place_count(lib, "Old Farm") == search.place_count(lib, "") == 0
    lib.conn().execute("UPDATE photos SET status='archived' WHERE id=?", (ids[0],))
    assert search.place_count(lib, "Cabin") == len(ids) - 1


def test_the_count_opens_those_photos_and_clear_all_goes_back(page):  # noqa: F811
    from familyphotos import server as srv_mod

    n = len(_places(srv_mod.STATE.lib))
    page.goto(page.url.split("#")[0] + "#/people?sub=places")
    heading = page.locator("h2:has-text('Known places')")
    row = lambda name: page.locator(".panel", has_text=name).locator("button.link")  # noqa: E731
    heading.wait_for()
    assert row("Cabin").inner_text() == f"{n} photos" and row("Old Farm").inner_text() == "0 photos"

    row("Cabin").click()
    page.wait_for_selector("#chips .chip:has-text('Place: Cabin')")
    settle(page)
    assert total(page) == n
    page.reload()  # the address keeps the place
    page.wait_for_selector("#chips .chip:has-text('Place: Cabin')")
    page.click("#chips button:has-text('Clear all')")
    heading.wait_for()
    assert "sub=places" in page.url

    row("Old Farm").click()
    page.wait_for_selector("#grid .empty:has-text('No photos are tagged Old Farm yet')")
    page.click("#chips button[aria-label='Remove filter']")
    heading.wait_for()

    row("Old Farm").click()
    page.click("#grid button:has-text('Search all photos')")
    page.wait_for_function("document.querySelector('header.top input[type=search]').value === 'Old Farm'")
    page.click("#chips button:has-text('Clear all')")  # a search of its own: all photos, as before
    page.wait_for_selector(".cell")
    assert "#/photos" in page.url and "place=" not in page.url
    assert not page.errors
