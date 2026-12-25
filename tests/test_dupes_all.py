"""Duplicates: archive or delete everything on one tab, and deletes that go on in the background while the list isn't compared again."""
import json
import os
import shutil
import threading

import pytest

from familyphotos import archive, dupes, licensing

from .test_app import call, env  # noqa: F401  (fixture)
from .test_manage import _wait_delete, base  # noqa: F401  (fixture and helper)


@pytest.fixture()
def tabs(env, request):  # noqa: F811
    """A library with two sets of exact copies more, and a set of look-alikes (a smaller copy)."""
    from PIL import Image

    src = os.path.join(env, "Pictures", "Maine", "IMG_1002.jpg")
    if not os.path.exists(src):
        src = os.path.join(env, "Pictures", "2005 Lake Trip", "DSC0001.jpg")
    os.makedirs(os.path.join(env, "Backup"), exist_ok=True)
    shutil.copy(src, os.path.join(env, "Backup", "again.jpg"))
    with Image.open(os.path.join(env, "Pictures", "Maine", "IMG_1001.jpg")) as im:
        im.resize((im.width // 2, im.height // 2)).save(os.path.join(env, "Backup", "small.jpg"), quality=70)
    url = request.getfixturevalue("base")
    from familyphotos import server

    server.STATE.looks.thread.join(60)  # photos it hasn't looked at yet are a reason to compare again, and a slow computer is still at it
    assert server.STATE.looks.state == "done"
    server.STATE.bestshot.thread.join(60)  # it compares the photos once by itself, which isn't the page asking again
    assert not server.STATE.bestshot.thread.is_alive()
    return url


def get(url, path):
    return json.loads(call(url, path)[1])


def groups(url, tier=None):
    return [g for g in get(url, "/api/duplicates?similar=1")["groups"] if tier in (None, g["tier"])]


def all_of(url, tier):
    return [{"ids": [i["id"] for i in g["items"] if i["id"] != g["keep"]], "keep_id": g["keep"]} for g in groups(url, tier)]


def files(root):
    return {os.path.join(b, f) for b, _, fs in os.walk(root) for f in fs if "_PhotoLibrary" not in b}


@pytest.fixture()
def held(monkeypatch):
    """Deletes and archiving wait at the first photo until it is set."""
    from familyphotos import archive

    go = threading.Event()

    def after_go(real):
        def slow(*a, **kw):
            assert go.wait(60)
            return real(*a, **kw)
        return slow
    monkeypatch.setattr(dupes, "delete_files", after_go(dupes.delete_files))
    monkeypatch.setattr(archive, "archive_files", after_go(archive.archive_files))
    yield go
    go.set()


def test_a_whole_tab_needs_the_typed_word_and_leaves_the_other_tabs(tabs, env):  # noqa: F811
    sets, before = all_of(tabs, "exact"), files(env)
    alike = {g["key"] for g in groups(tabs) if g["tier"] != "exact"}
    assert len(sets) >= 2 and alike
    body = {"tier": "exact", "action": "delete", "sets": sets}
    assert call(tabs, "/api/duplicates/all", {**body, "typed": "DELETE"})[0] == 400  # not confirmed
    assert call(tabs, "/api/duplicates/all", {**body, "confirm": True})[0] == 400  # confirmed once, the word is missing
    assert call(tabs, "/api/duplicates/all", {**body, "confirm": True, "typed": "DELETE", "tier": "all"})[0] == 400
    assert files(env) == before
    assert call(tabs, "/api/duplicates/all", {**body, "confirm": True, "typed": "DELETE"})[0] == 200
    done = _wait_delete(tabs)
    n = sum(len(s["ids"]) for s in sets)
    assert done["deleted"] == n and not done["errors"] and len(before - files(env)) == n
    assert not groups(tabs, "exact") and {g["key"] for g in groups(tabs)} == alike
    there = {i["id"] for i in get(tabs, "/api/photos?limit=500")["items"]}
    assert all(s["keep_id"] in there for s in sets)


def test_archiving_a_tab_can_be_put_back(tabs, env):  # noqa: F811
    sets, before = all_of(tabs, "exact"), files(env)
    st, raw, _ = call(tabs, "/api/duplicates/all", {"tier": "exact", "action": "archive", "sets": sets, "confirm": True})
    assert st == 200 and json.loads(raw)["batches"][-1]["tier"] == "exact"
    assert _wait_delete(tabs)["archived"] == sum(len(s["ids"]) for s in sets)
    assert not groups(tabs, "exact")
    assert call(tabs, "/api/delete", {"action": "restore", "confirm": True, "sets": sets})[0] == 200
    _wait_delete(tabs)
    assert files(env) == before and len(groups(tabs, "exact")) == len(sets)


def test_a_set_of_another_tab_or_without_its_kept_photo_is_left_alone(tabs, env):  # noqa: F811
    exact, other = all_of(tabs, "exact"), [s for t in ("same", "similar") for s in all_of(tabs, t)]
    swapped = {"ids": exact[0]["ids"], "keep_id": exact[1]["keep_id"]}
    nobody = {"ids": exact[1]["ids"] + [exact[1]["keep_id"]], "keep_id": None}
    before = files(env)
    assert call(tabs, "/api/duplicates/all", {"tier": "exact", "action": "delete", "typed": "DELETE", "confirm": True, "sets": [*other, swapped, nobody]})[0] == 200
    done = _wait_delete(tabs)
    assert done["deleted"] == 0 and files(env) == before
    assert done["batches"][-1]["reasons"] == [[done["failed"], dupes.CHANGED]] and done["failed"] == sum(len(s["ids"]) for s in [*other, swapped, nobody])


def test_what_stays_is_never_gone_first():
    """2 is kept in one set and an extra in another; 5 and 6 are each kept for the other."""
    g = lambda *ids: {"tier": "same", "items": [{"id": i, "archived": False} for i in ids]}  # noqa: E731
    found = {"groups": [g(1, 2), g(2, 3), g(5, 6), {"tier": "exact", "items": g(8, 9)["items"]}]}
    plan, left = dupes.still_so(found, "same", [([2], 1), ([3], 2), ([5], 6), ([6], 5), ([9], 8)])
    assert plan.index(([3], 2)) < plan.index(([2], 1))
    assert len(plan) == 4 and left == [9]


def test_a_kept_photo_that_was_archived_meanwhile_saves_its_copy(tabs, held):
    s = all_of(tabs, "exact")[0]
    assert call(tabs, "/api/delete", {"action": "archive", "confirm": True, "sets": [{"ids": [s["keep_id"]]}]})[0] == 200
    assert call(tabs, "/api/duplicates/all", {"tier": "exact", "action": "archive", "confirm": True, "sets": [s]})[0] == 200
    held.set()  # both in one job, whose numbers are added up: the first can't be over before the second comes
    done = _wait_delete(tabs)
    assert done["archived"] == 1 and done["failed"] == len(s["ids"])


def test_more_can_be_deleted_while_it_works_and_nothing_is_compared_again(tabs, env, held, monkeypatch):  # noqa: F811
    from familyphotos import server

    first, second = all_of(tabs, "exact")[:2]
    total = len(groups(tabs))

    def again(*a, **kw):
        raise AssertionError("the photos were compared again")
    monkeypatch.setattr(server.dupes, "find_groups", again)
    a = json.loads(call(tabs, "/api/delete", {"sets": [first], "confirm": True})[1])
    assert len(groups(tabs)) == total - 1  # off the page before its file is gone
    b = json.loads(call(tabs, "/api/delete", {"sets": [second], "confirm": True})[1])
    assert b["batch"] > a["batch"] and [x["state"] for x in b["batches"]][-1] == "waiting"
    assert len(groups(tabs)) == total - 2
    held.set()
    done = _wait_delete(tabs)
    assert done["deleted"] == len(first["ids"]) + len(second["ids"]) and [x["state"] for x in done["batches"]] == ["done", "done"]
    assert len(groups(tabs)) == total - 2
    key = groups(tabs)[0]["key"]
    assert call(tabs, "/api/duplicates/keep-all", {"keys": [key]})[0] == 200
    assert key not in {g["key"] for g in groups(tabs)}


def test_a_new_date_or_a_new_photo_has_everything_compared(tabs, monkeypatch):
    from familyphotos import server

    first = all_of(tabs, "exact")[0]
    ran, real = [], server.dupes.find_groups
    monkeypatch.setattr(server.dupes, "find_groups", lambda own, *a, **kw: (own.db_path == server.STATE.lib.db_path and ran.append(1)) or real(own, *a, **kw))
    assert call(tabs, "/api/delete", {"sets": [first], "confirm": True})[0] == 200
    ran.clear()  # the checks the app does by itself may have compared before the delete, because one of them had saved something
    done = _wait_delete(tabs)
    groups(tabs)
    assert not ran and done["deleted"] == len(first["ids"]), (ran, done)
    call(tabs, "/api/tags", {"ids": [first["keep_id"]], "date": "1987-07-04"})
    groups(tabs)
    assert ran
    call(tabs, "/api/delete", {"sets": [all_of(tabs, "exact")[0]], "confirm": True})
    _wait_delete(tabs)
    ran.clear()
    c = server.STATE.lib.conn()  # photos that came in without anybody pressing something
    for n in (1, 2):
        c.execute("INSERT INTO photos (path, folder, filename, ext, kind, size, quick_hash, status) VALUES (?,'New',?,'jpg','photo',9,'same','ok')", (f"New/{n}.jpg", f"{n}.jpg"))
    c.commit()
    assert any(i["path"] == "New/1.jpg" for g in groups(tabs) for i in g["items"]) and ran


def test_asking_in_the_middle_of_a_delete_compares_nothing_again(tabs, monkeypatch):
    from familyphotos import server

    first = all_of(tabs, "exact")[0]
    gone, go, real = threading.Event(), threading.Event(), dupes.delete_files

    def slow(*a, **kw):
        r = real(*a, **kw)
        gone.set()  # out of the library, and the set isn't counted as done yet
        assert go.wait(60)
        return r

    def again(*a, **kw):
        raise AssertionError("the photos were compared again")
    monkeypatch.setattr(dupes, "delete_files", slow)
    monkeypatch.setattr(server.dupes, "find_groups", again)
    try:
        call(tabs, "/api/delete", {"sets": [first], "confirm": True})
        assert gone.wait(60)
        assert first["keep_id"] not in {g["keep"] for g in groups(tabs, "exact")}
    finally:
        go.set()
    _wait_delete(tabs)


def test_a_check_that_waited_while_a_delete_began_compares_nothing_again(tabs, held, monkeypatch):
    """The app's own checks ask too: one that saw no delete yet, and gets its turn when the first photo is gone."""
    from familyphotos import server

    first, lib = all_of(tabs, "exact")[0], server.STATE.lib
    real = server._cached

    def late(own, kind, url, compute):
        assert call(tabs, "/api/delete", {"sets": [first], "confirm": True})[0] == 200
        held.set()
        _wait_delete(tabs)
        return real(own, kind, url, compute)

    def again(*a, **kw):
        raise AssertionError("the photos were compared again")
    with monkeypatch.context() as m:
        m.setattr(server, "_cached", late)
        m.setattr(server.dupes, "find_groups", again)
        assert first["keep_id"] not in {g["keep"] for g in server._dupes(lib)["groups"] if g["tier"] == "exact"}


def test_a_copy_on_its_way_out_is_no_copy_to_count_on(tabs, held):
    from familyphotos import server

    s = next(s for s in all_of(tabs, "exact") if len(s["ids"]) == 1)
    rest = {"sets": [{"ids": [s["keep_id"]], "keep_id": None}]}
    assert json.loads(call(tabs, "/api/delete/look", rest)[1])["last"] == 0
    assert call(tabs, "/api/delete", {"sets": [s], "confirm": True})[0] == 200  # waits
    assert json.loads(call(tabs, "/api/delete/look", rest)[1])["last"] == 1
    st, raw, _ = call(tabs, "/api/delete", {**rest, "confirm": True})
    assert st == 400 and json.loads(raw)["error"] == server.LAST_COPY


def test_stop_leaves_what_was_waiting(tabs, env, held):  # noqa: F811
    first, second = all_of(tabs, "exact")[:2]
    before = files(env)
    call(tabs, "/api/delete", {"sets": [first], "confirm": True})
    call(tabs, "/api/delete", {"sets": [second], "confirm": True})
    call(tabs, "/api/jobs/delete/stop", {})
    held.set()
    done = _wait_delete(tabs)
    assert [b["state"] for b in done["batches"]] == ["stopped", "stopped"] and files(env) == before
    assert call(tabs, "/api/delete", {"sets": [second], "confirm": True})[0] == 200  # and a new one starts
    assert _wait_delete(tabs)["deleted"] == len(second["ids"])


def test_photos_beside_documents_and_in_untouched_folders_are_marked(tabs):
    from familyphotos import server

    lib = server.STATE.lib
    g = groups(tabs, "exact")[0]
    x = next(i for i in g["items"] if i["id"] != g["keep"])
    assert not x["held"]
    c = lib.conn()
    c.execute("INSERT INTO photos (path, folder, filename, ext, kind, status) VALUES (?,?,'will.pdf','pdf','document','ok')", (x["folder"] + "/will.pdf", x["folder"]))
    c.commit()
    held = {i["id"]: i["held"] for y in dupes.find_groups(lib)["groups"] for i in y["items"]}
    assert held[x["id"]] == "documents"


def test_the_free_version_cant(tabs, monkeypatch):
    assert "/api/duplicates/all" not in licensing.FREE_POSTS
