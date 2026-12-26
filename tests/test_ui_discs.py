"""Browser test for a DVD that is on the drive twice, on the Duplicates page."""
import os

import pytest

from .test_app import env  # noqa: F401  (fixture)
from .test_discs import A, B, burn
from .test_ui_manage import page as manage_page  # noqa: F401  (fixture)


@pytest.fixture()
def page(env, request):  # noqa: F811
    burn(env, A)
    burn(env, B)
    pg = request.getfixturevalue("manage_page")
    pg.click(".tool-card[data-tool=dupes]")
    pg.wait_for_selector(".dup")
    return pg


def test_the_whole_extra_dvd_goes_and_never_one_file(page, env):  # noqa: F811
    card = page.locator(".dup", has_text="VTS_01_1.VOB")
    assert "Size unknown" not in card.inner_text() and "Video" in card.locator(".dup-tile").first.inner_text()
    assert card.locator("button.danger").all_inner_texts() == ["Archive or delete the other DVD…"]  # nothing that would be refused
    assert not card.locator("input.pick").count()
    folder = card.locator(".dup-tile.keep .dup-path").inner_text()
    stays, goes = (A, B) if folder.startswith(A + "/") else (B, A)
    card.locator(".disc-go").click()
    page.wait_for_selector(".disc-ask:has-text('5 files')")
    text = page.locator(".disc-ask").inner_text()
    assert text.index("Stays: " + stays.replace("/", " › ")) < text.index("Goes: " + goes.replace("/", " › "))
    page.click(".modal button.primary:has-text('Archive it')")
    page.wait_for_function("![...document.querySelectorAll('.dup-name')].some((x) => x.textContent.startsWith('VTS_'))")  # both parts at once
    page.wait_for_selector("#toast:has-text('Archived 2 files')")
    assert not os.path.exists(os.path.join(env, goes)) and len(os.listdir(os.path.join(env, stays, "VIDEO_TS"))) == 4
    assert not page.errors


def test_a_gigabyte_is_not_1024_mb(page):
    assert page.evaluate("[fmtBytes(1073565696), fmtBytes(1023 * 1048576), fmtBytes(500), fmtBytes(1048576)]") == ["1.0 GB", "1023 MB", "500 B", "1.0 MB"]


def test_a_video_that_two_different_dvds_share_is_nothing_to_do(env, request):  # noqa: F811
    from .test_discs import write

    burn(env, A)
    burn(env, B)
    write(env, f"{A}/VIDEO_TS/VTS_01_2.VOB", b"another dance" * 9000)
    pg = request.getfixturevalue("manage_page")
    pg.click(".tool-card[data-tool=dupes]")
    pg.wait_for_selector(".dup-stuck")
    assert not pg.locator(".dup", has_text="VTS_").count()
    assert "nothing for you to do" in pg.locator(".dup-stuck summary").inner_text()
    pg.click(".dup-stuck summary")
    assert "2010 Dance and 2010 Dance Part 2" in pg.locator(".dup-stuck li").first.inner_text()
    pid = pg.evaluate("(async () => (await api('/api/duplicates?similar=1')).stuck[0].ids[0])()")
    assert pg.evaluate(f"(async () => (await api('/api/photo/{pid}')).part_of)()") == "a DVD"
    assert not pg.errors


def test_a_set_hidden_with_not_duplicates_can_come_back(page):
    card = page.locator(".dup", has_text="VTS_01_1.VOB")
    card.locator("button:has-text('Not duplicates')").click()
    page.wait_for_function("![...document.querySelectorAll('.dup-name')].some((x) => x.textContent === 'VTS_01_1.VOB')")
    page.click(".tier-tabs .tier >> nth=0")
    page.click(".dup-hidden button")
    page.wait_for_selector(".dup:has-text('VTS_01_1.VOB') .disc-go")
    assert not page.locator(".dup-hidden").count() and not page.errors
