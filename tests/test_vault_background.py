"""Hiding goes on in the background: more can be hidden, deleted or archived meanwhile, the pages leave out what is on its way, the lists
that name the photos are emptied once for all of them, and nothing is forgotten when the app closes half way."""
import json
import os
import threading
import time

import pytest

from familyphotos import clone, dupes, jobs, safety, vault
from familyphotos import server as srv_mod

from .test_app import call, env  # noqa: F401
from .test_manage import base  # noqa: F401
from .test_vault import PASS, _drive_bytes, _ids, _post, _wait

LAKE = "Pictures/2005 Lake Trip/"


@pytest.fixture()
def held(base, monkeypatch):  # noqa: F811
    """Every hide waits until the event is set, like on a slow drive."""
    go, real = threading.Event(), vault.hide_one

    def slow(*a, **kw):
        assert go.wait(60)
        return real(*a, **kw)
    monkeypatch.setattr(vault, "hide_one", slow)
    assert _post(base, "/api/vault/setup", {"passcode": PASS})[0] == 200
    yield base, go
    go.set()


def _hide(base, ids):  # noqa: F811
    st, r = _post(base, "/api/vault/hide", {"ids": ids, "confirm": True})
    assert st == 200, r
    return r


def _until(what, seconds=30):
    end = time.monotonic() + seconds
    while not what():
        assert time.monotonic() < end, "it never happened"
        time.sleep(0.02)


def test_more_can_be_hidden_meanwhile_and_the_lists_leave_them_out(held):
    base, go = held  # noqa: F811
    ids = _ids(base)
    a, b, c = sorted(i for p, i in ids.items() if p.startswith(LAKE))[:3]
    first = _hide(base, [a, b])
    second = _hide(base, [c])
    assert second["batch"] != first["batch"] and [x["files"] for x in second["batches"]] == [2, 1]
    assert not {a, b, c} & set(_ids(base).values())  # gone from the page at once
    assert not set(json.loads(call(base, f"/api/vault/copies?ids={a}")[1])["copies"]) & {b, c}
    assert json.loads(call(base, "/api/vault/list")[1]) == {"items": [], "total": 0, "damaged": 0}
    assert json.loads(call(base, "/api/vault")[1])["unfinished"] == []  # they are at work
    go.set()
    st = _wait(base)
    assert st["state"] == "done" and st["done"] == 3 and [x["state"] for x in st["batches"]] == ["done", "done"]
    assert json.loads(call(base, "/api/vault/list")[1])["total"] == 3
    # putting back works the same way: off the Hidden photos page at once
    entries = [x["entry"] for x in json.loads(call(base, "/api/vault/list")[1])["items"]]
    assert _post(base, "/api/vault/unhide", {"entries": entries, "confirm": True})[0] == 200
    assert _wait(base)["done"] == 3 and _ids(base).keys() == ids.keys()


def test_a_delete_and_a_hide_take_turns(held, env):  # noqa: F811
    base, go = held  # noqa: F811
    ids = _ids(base)
    hidden, gone, last = sorted(p for p in ids if p.startswith(LAKE))[:3]
    _hide(base, [ids[hidden]])
    st, r = _post(base, "/api/delete", {"action": "archive", "sets": [{"ids": [ids[gone]], "keep_id": None}], "confirm": True})
    assert st == 200, r
    _until(lambda: jobs.get("delete").status()["state"] == "waiting")
    assert jobs.get("delete").status()["waiting_for"] == "Hiding photos"
    assert os.path.exists(os.path.join(env, *gone.split("/"))) and not {ids[hidden], ids[gone]} & set(_ids(base).values())
    _hide(base, [ids[last]])  # added to the hide that is at work: neither waits for the other for ever
    go.set()
    _until(lambda: not srv_mod.STATE.deleting.running)
    assert _wait(base)["done"] == 2 and srv_mod.STATE.deleting.result["archived"] == 1
    assert not any(os.path.exists(os.path.join(env, *p.split("/"))) for p in (hidden, gone, last))


def test_a_hide_waits_for_a_delete(base, monkeypatch):  # noqa: F811
    go, real = threading.Event(), dupes.delete_files

    def slow(*a, **kw):
        assert go.wait(60)
        return real(*a, **kw)
    monkeypatch.setattr(dupes, "delete_files", slow)
    assert _post(base, "/api/vault/setup", {"passcode": PASS})[0] == 200
    a, b = sorted(i for p, i in _ids(base).items() if p.startswith(LAKE))[:2]
    assert _post(base, "/api/delete", {"sets": [{"ids": [a], "keep_id": None}], "confirm": True, "last_ok": True})[0] == 200
    _hide(base, [b])
    _until(lambda: jobs.get("vault").status()["state"] == "waiting")
    go.set()
    assert _wait(base)["done"] == 1


def test_the_copy_that_is_being_hidden_is_no_copy_to_count_on(held, env):  # noqa: F811
    base, _ = held  # noqa: F811
    ids = _ids(base)
    twins = [ids[p] for p in ids if p.endswith(("Maine/IMG_1001.jpg", "IMG_1001 copy.jpg"))]
    if len(twins) < 2:
        pytest.skip("no exact copy in this library")
    _hide(base, [twins[0]])
    st, r = _post(base, "/api/delete", {"sets": [{"ids": [twins[1]], "keep_id": None}], "confirm": True})
    assert st == 400 and "last copy" in r["error"]


def test_lists_are_emptied_once_and_name_nothing(base, env, monkeypatch):  # noqa: F811
    lib = srv_mod.STATE.lib
    ids = _ids(base)
    paths = sorted(p for p in ids if p.startswith(LAKE))[:3]
    stay = next(p for p in ids if p not in paths)
    for folder, name in (("plans", "reorganize-1.json"), ("claude-work", "work.json")):
        os.makedirs(os.path.join(lib.lib_dir, folder), exist_ok=True)
        with open(os.path.join(lib.lib_dir, folder, name), "w", encoding="utf-8") as f:
            json.dump({"moves": [{"from": p, "path": p} for p in [*paths, stay]]}, f)
    times, real = [], safety.forget
    monkeypatch.setattr(safety, "forget", lambda plans, gone: (times.append(set(gone)), real(plans, gone)))
    assert _post(base, "/api/vault/setup", {"passcode": PASS})[0] == 200
    _hide(base, [ids[p] for p in paths])
    assert _wait(base)["done"] == 3
    assert len(times) == 1 and set(paths) <= times[0]
    for folder, name in (("plans", "reorganize-1.json"), ("claude-work", "work.json")):
        with open(os.path.join(lib.lib_dir, folder, name), encoding="utf-8") as f:
            assert [m["path"] for m in json.load(f)["moves"]] == [stay]
    left = _drive_bytes(lib.lib_dir)
    assert not any(p.encode() in left for p in paths)


def test_cut_off_before_the_lists_were_emptied(base):  # noqa: F811
    """The app was gone right after the photo was hidden: opening the library does the rest."""
    lib = srv_mod.STATE.lib
    ids = _ids(base)
    path = sorted(p for p in ids if p.startswith(LAKE))[0]
    plan = os.path.join(lib.lib_dir, "plans", "undo-1.jsonl")
    os.makedirs(os.path.dirname(plan), exist_ok=True)
    with open(plan, "w", encoding="utf-8") as f:
        f.write(json.dumps({"from": path}) + "\n" + json.dumps({"from": "Pictures/other.jpg"}) + "\n")
    key, _ = vault.set_up(lib, PASS)
    vault.hide_one(lib, key, ids[path], tidy=False)
    assert path in open(plan, encoding="utf-8").read()
    vault.finish_wipes(lib)
    assert open(plan, encoding="utf-8").read() == json.dumps({"from": "Pictures/other.jpg"}) + "\n"
    assert not lib.conn().execute("SELECT 1 FROM vault_scrub").fetchone()
    assert path.encode() not in _drive_bytes(lib.lib_dir)


@pytest.mark.parametrize("by_hand", [True, False])
def test_what_wasnt_hidden_when_it_ended(held, by_hand):
    """Stop means leave the rest. The app closing doesn't: it offers them the next time."""
    base, go = held  # noqa: F811
    a, b, c = sorted(i for p, i in _ids(base).items() if p.startswith(LAKE))[:3]
    _hide(base, [a, b])
    _hide(base, [c])
    if by_hand:
        assert _post(base, "/api/jobs/vault/stop", {})[0] == 200
    else:
        srv_mod.STATE.vault_job.stop.set()
    go.set()
    st = _wait(base)
    assert st["state"] == "stopped" and st["done"] < 3
    there = {a, b, c} & set(_ids(base).values())
    assert len(there) == 3 - st["done"] and c in there
    assert set(json.loads(call(base, "/api/vault")[1])["unfinished"]) == (set() if by_hand else there)
    if not by_hand:
        assert _post(base, "/api/vault/leave", {})[1]["unfinished"] == []


def test_a_photo_that_cant_be_saved_as_hidden_stays_only_in_the_library(base, monkeypatch):  # noqa: F811
    from familyphotos import snapshots

    lib = srv_mod.STATE.lib
    path, pid = next((p, i) for p, i in _ids(base).items() if p.startswith(LAKE))
    key, _ = vault.set_up(lib, PASS)

    def broken(c):
        raise OSError("the drive was pulled")
    monkeypatch.setattr(snapshots, "new_mark", broken)
    with pytest.raises(OSError):
        vault.hide_one(lib, key, pid)
    assert vault.entry_count(lib) == 0 and os.path.exists(lib.abs_path(path)) and pid in _ids(base).values()


def test_a_copy_takes_none_of_the_notes_along():
    import inspect

    assert all(t in inspect.getsource(clone) for t in ('"vault_wipe"', '"vault_scrub"', '"vault_todo"'))
