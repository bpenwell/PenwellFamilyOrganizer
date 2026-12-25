"""A drive that looks like a copy: each hint, what isn't one, and that going on then takes more than a click."""
import json
import os
import shutil

import pytest

from familyphotos import copycheck, drives, relatives, secondcheck

from .test_app import call
from .test_copycheck import copy_to_gift, post, preview, some, whole_tab
from .test_labels import lib  # noqa: F401  (fixture)
from .test_secondcheck import copy_by_hand


@pytest.fixture(autouse=True)
def _ask(monkeypatch, _no_question_about_a_copy):
    monkeypatch.setattr(copycheck, "ASK", True)
    monkeypatch.setattr(relatives, "KEEP", 0.0)


def here(lib):  # noqa: F811
    return lib.state.drive["volume_id"]


def found(lib):  # noqa: F811
    return [(d["how"], d["folder"]) for d in relatives.related(lib.state.lib, here(lib))]


def by_hand(lib, into="", app=True):  # noqa: F811
    dest = os.path.join(lib.gift, into)
    if app:
        copy_by_hand(lib, dest)
    else:
        shutil.copytree(lib.drive_root, dest, dirs_exist_ok=True, ignore=shutil.ignore_patterns(drives.LIB_DIR))


# ------------------------------------------------------------------ the hints
def test_the_whole_drive_copied_by_hand(lib):  # noqa: F811
    by_hand(lib)
    assert found(lib) == [("same library", "")]


def test_photos_at_the_same_places_also_inside_a_folder(lib):  # noqa: F811
    by_hand(lib, "Old PC", app=False)
    assert found(lib) == [("same places", "Old PC")]


def test_a_copy_that_was_handed_down(lib):  # noqa: F811
    copy_to_gift(lib)
    assert found(lib) == [("handed down", "")]


def test_a_library_with_the_same_photos_in_other_places(lib):  # noqa: F811
    by_hand(lib)
    lib_dir = os.path.join(lib.gift, drives.LIB_DIR)
    for name in os.listdir(lib.gift):
        if name != drives.LIB_DIR:
            shutil.move(os.path.join(lib.gift, name), os.path.join(lib.gift, "Sorted", name))
    info = json.load(open(os.path.join(lib_dir, drives.MARKER)))
    json.dump({**info, "id": "another"}, open(os.path.join(lib_dir, drives.MARKER), "w"))
    relatives_before = sorted(os.listdir(lib_dir))
    how = found(lib)
    assert how and how[0][0] in ("same places", "same photos")
    shutil.rmtree(os.path.join(lib.gift, "Sorted"))
    assert found(lib) == [("same photos", "")]
    assert sorted(os.listdir(lib_dir)) == relatives_before  # nothing was written beside it


def test_a_drive_that_isnt_related(lib):  # noqa: F811
    with open(os.path.join(lib.gift, "song.mp3"), "wb") as f:
        f.write(b"la")
    assert found(lib) == []


# ------------------------------------------------------------------ what a hint does
def test_an_unchecked_copy_takes_a_tick_and_not_just_a_click(lib):  # noqa: F811
    by_hand(lib, app=False)
    p = preview(lib)
    ask = {"run": p["run"], "confirm": True}
    st, r = post(lib, "/api/reorganize/apply", ask)
    assert st == 409 and r["second_copy"]["stop"]["why"] == "unchecked"
    assert post(lib, "/api/reorganize/apply", {**ask, "without_copy": True})[0] == 409
    assert post(lib, "/api/reorganize/apply", {**ask, "without_copy": True, "understood": True})[0] == 200
    lib.state.reorganizing.thread.join(60)


def test_deleting_a_tab_beside_an_unchecked_copy_asks_every_time_and_the_word_is_typed_once(lib):  # noqa: F811
    by_hand(lib, app=False)
    ids = some(lib, 1)
    for _ in range(2):
        st, r = post(lib, "/api/duplicates/all", whole_tab(ids))
        assert st == 409 and r["second_copy"]["stop"]["why"] == "unchecked"
    assert post(lib, "/api/duplicates/all", whole_tab(ids, without_copy=True, typed=""))[0] == 400
    assert post(lib, "/api/duplicates/all", whole_tab(ids, without_copy=True))[0] == 200
    lib.state.deleting.thread.join(60)


def test_an_answer_holds_until_there_is_something_new(lib):  # noqa: F811
    p = preview(lib)
    ids = some(lib, 3)
    copycheck.guard(lib.state.lib, "sort", ids, go_on=True)
    copycheck.guard(lib.state.lib, "sort", ids)  # remembered
    assert p
    by_hand(lib, app=False)  # the copy is plugged in for the first time
    with pytest.raises(copycheck.NoSecondCopy):
        copycheck.guard(lib.state.lib, "sort", ids)
    assert not copycheck._said(lib.state.lib)  # what moves by itself waits again too
    copycheck.guard(lib.state.lib, "sort", ids, go_on=True, sure=True)
    copycheck.guard(lib.state.lib, "sort", ids)


def test_a_check_that_found_files_missing_stops_and_one_that_passed_is_quiet(lib):  # noqa: F811
    by_hand(lib, app=False)
    ids = some(lib, 3)
    gone = lib.conn().execute("SELECT path FROM photos WHERE id=?", (ids[0],)).fetchone()[0]
    os.remove(os.path.join(lib.gift, gone))
    t = next(t for t in secondcheck.targets(lib.state.lib) if t["root"] == lib.gift)
    secondcheck.Check(lib.state.lib, t)._run()
    with pytest.raises(copycheck.NoSecondCopy) as e:
        copycheck.guard(lib.state.lib, "delete", ids)
    assert e.value.question["stop"]["why"] == "problems" and e.value.question["uncovered"] == 1
    copycheck.guard(lib.state.lib, "delete", ids[1:])  # these are on it
    secondcheck.Check(lib.state.lib, t, how="fill")._run()
    copycheck.guard(lib.state.lib, "delete", ids)


def test_the_copy_itself_is_known_while_the_first_drive_is_away(lib):  # noqa: F811
    by_hand(lib, app=False)
    t = next(t for t in secondcheck.targets(lib.state.lib) if t["root"] == lib.gift)
    secondcheck.Check(lib.state.lib, t)._run()
    assert relatives.copy_of(t["volume_id"])["name"] == "Test"
    assert relatives.copy_of(here(lib)) is None


def test_two_drives_copied_bit_by_bit_are_never_mixed_up(lib, monkeypatch):  # noqa: F811
    real = drives.list_drives
    monkeypatch.setattr(drives, "list_drives", lambda: [{**d, "volume_id": here(lib)} for d in real()])
    st, raw, _ = call(lib.url, "/api/open", {"volume_id": here(lib)})
    assert st == 409 and b"exact copies" in raw
