"""GET /api/manage: the counts on the Manage tab's cards, and that they follow changes to the catalog."""
import json
import os
import shutil
import threading

import pytest

from familyphotos import drives
from familyphotos.catalog import Library

from .test_app import _textured, call, env, scan  # noqa: F401  (fixture and helpers)


def _start(srv_mod):
    srv = srv_mod.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def _stop(srv_mod, srv):
    srv.shutdown()
    srv.server_close()
    for job in (srv_mod.STATE.warmer, srv_mod.STATE.posters, srv_mod.STATE.looks):
        if job:
            job.stop.set()


@pytest.fixture()
def base(env, monkeypatch):  # noqa: F811
    """A library with one exact copy and two blurry photos, opened in a running server."""
    from familyphotos import server as srv_mod

    monkeypatch.setenv("FAMILYPHOTOS_NO_UPDATE_CHECK", "1")
    os.makedirs(os.path.join(env, "Copies"), exist_ok=True)
    shutil.copy(os.path.join(env, "Pictures", "Maine", "IMG_1001.jpg"), os.path.join(env, "Copies", "IMG_1001 copy.jpg"))
    _textured(os.path.join(env, "Pictures", "Focus", "sharp.jpg"))
    _textured(os.path.join(env, "Pictures", "Focus", "soft.jpg"), blur_radius=10)
    _textured(os.path.join(env, "Pictures", "Focus", "shaky.jpg"), blur_radius=6)
    d = drives.list_drives()[0]
    lib = Library.create(d["root"], os.path.join(d["root"], drives.LIB_DIR), "Test", d["volume_id"], "drive")
    scan(lib)
    srv_mod.STATE.__init__()
    srv_mod.open_library(d["volume_id"])
    srv, url = _start(srv_mod)
    yield url
    _stop(srv_mod, srv)


def manage(base):
    st, body, _ = call(base, "/api/manage")
    assert st == 200
    return json.loads(body)


def test_manage_needs_an_open_library(env):  # noqa: F811
    from familyphotos import server as srv_mod

    srv_mod.STATE.__init__()
    srv, url = _start(srv_mod)
    try:
        st, body, _ = call(url, "/api/manage")
        assert st == 409 and "No library" in json.loads(body)["error"]
    finally:
        _stop(srv_mod, srv)


def test_manage_counts(base):
    m = manage(base)
    assert set(m) >= {"dupes", "blurry", "deleted", "dates"}
    assert m["dupes"] >= 1
    blurry = json.loads(call(base, "/api/blurry")[1])["total"]
    assert m["blurry"] == blurry >= 2
    assert m["deleted"] == 0 and m["dates"] == 0
    # the same numbers as the tools themselves show
    d = json.loads(call(base, "/api/duplicates?similar=1")[1])
    assert m["dupes"] == sum(t["extra_files"] for t in d["tiers"].values())
    assert manage(base) == m  # asking again (from the cache) gives the same answer


def test_manage_follows_changes(base):
    before = manage(base)
    items = json.loads(call(base, "/api/photos?limit=500")[1])["items"]
    ids = {i["path"]: i["id"] for i in items}
    keep, copy = ids["Pictures/Maine/IMG_1001.jpg"], ids["Copies/IMG_1001 copy.jpg"]
    st, body, _ = call(base, "/api/duplicates/delete", {"ids": [copy], "keep_id": keep})
    assert st == 200 and json.loads(body)["moved"] == 1
    after = manage(base)
    assert after["deleted"] == 1
    assert after["dupes"] < before["dupes"]
    # marking a blurry photo as fine takes it off the count
    soft = ids["Pictures/Focus/soft.jpg"]
    assert call(base, "/api/blurry/ok", {"ids": [soft]})[0] == 200
    assert manage(base)["blurry"] == after["blurry"] - 1
    # a fixed date waits to be written into the file
    st, body, _ = call(base, "/api/tags", {"ids": [keep], "date": "1987-07-04"})
    assert st == 200, body
    assert manage(base)["dates"] == 1
    # putting the file back empties the Deleted count
    deleted = json.loads(call(base, "/api/deleted")[1])
    assert call(base, "/api/deleted/restore", {"ids": [deleted["files"][0]["id"]]})[0] == 200
    assert manage(base)["deleted"] == 0
