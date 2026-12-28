"""GET /api/manage: the counts on the Manage tab's cards, and that they follow changes to the catalog."""
import json
import os
import shutil
import threading
import time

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


def manage(base, follow=True):
    """Manage's answer once the photos are compared: on a slow computer it answers without the duplicates first, and the page asks again."""
    until = time.monotonic() + 60
    while True:
        st, body, _ = call(base, "/api/manage")
        assert st == 200
        m = json.loads(body)
        if not follow or not any(s["what"] == "compare" for s in m["still"]):
            return m
        assert time.monotonic() < until, "still comparing after a minute"
        time.sleep(0.05)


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
    from familyphotos import server as srv_mod

    for job in (srv_mod.STATE.looks, srv_mod.STATE.sharp, srv_mod.STATE.shots):  # one that ends between two answers makes them differ
        job.thread.join(60)
        assert not job.thread.is_alive(), f"still working after a minute: {job.status()}"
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
    assert after["deleted"] == 0  # deleted for good, nothing waits in a Deleted folder
    assert after["dupes"] < before["dupes"]
    # marking a blurry photo as fine takes it off the count
    soft = ids["Pictures/Focus/soft.jpg"]
    assert call(base, "/api/blurry/ok", {"ids": [soft]})[0] == 200
    assert manage(base)["blurry"] == after["blurry"] - 1
    # a fixed date waits to be written into the file
    st, body, _ = call(base, "/api/tags", {"ids": [keep], "date": "1987-07-04"})
    assert st == 200, body
    assert manage(base)["dates"] == 1


def _wait_delete(base):
    import time

    for _ in range(100):
        st = json.loads(call(base, "/api/delete")[1])
        if st["state"] not in ("working", "paused", "waiting", "stopping"):
            return st
        time.sleep(0.05)
    raise AssertionError("delete did not finish")


def test_delete_runs_as_a_job_with_progress(base, env):  # noqa: F811
    items = json.loads(call(base, "/api/photos?limit=500")[1])["items"]
    ids = {i["path"]: i["id"] for i in items}
    keep, copy = ids["Pictures/Maine/IMG_1001.jpg"], ids["Copies/IMG_1001 copy.jpg"]
    sets = [{"ids": [copy], "keep_id": keep}, {"ids": [ids["Pictures/Focus/soft.jpg"]], "keep_id": None}]
    # nothing happens without the confirmation
    assert call(base, "/api/delete", {"sets": sets})[0] == 400
    st, body, _ = call(base, "/api/delete", {"sets": sets, "confirm": True, "last_ok": True})
    assert st == 200, body
    assert json.loads(body)["total"] == 2
    done = _wait_delete(base)
    assert done["state"] == "done" and done["deleted"] == 2 and done["done"] == 2 and not done["errors"]
    assert not os.path.exists(os.path.join(env, "Copies", "IMG_1001 copy.jpg"))
    assert not os.path.exists(os.path.join(env, "Pictures", "Focus", "soft.jpg"))
    assert os.path.exists(os.path.join(env, "Pictures", "Maine", "IMG_1001.jpg"))


def test_not_duplicates_hides_a_set(base):
    d = json.loads(call(base, "/api/duplicates?similar=1")[1])
    g = d["groups"][0]
    assert g["key"] and "people" in g and "safe" in g
    assert call(base, "/api/duplicates/keep-all", {"keys": [g["key"]]})[0] == 200
    d2 = json.loads(call(base, "/api/duplicates?similar=1")[1])
    assert g["key"] not in {x["key"] for x in d2["groups"]} and d2["kept_all"] == 1


def test_blurry_list_shows_how_blurry_and_filters(base):
    r = json.loads(call(base, "/api/blurry?limit=16")[1])
    assert r["total"] >= 2
    assert all(0 <= x["blur_pct"] <= 100 for x in r["items"])
    assert {s["key"] for s in r["shows"]} >= {"all", "sharper", "nopeople", "maybe", "people", "small"}
    nop = json.loads(call(base, "/api/blurry?show=nopeople")[1])
    ppl = json.loads(call(base, "/api/blurry?show=people")[1])
    may = json.loads(call(base, "/api/blurry?show=maybe")[1])
    assert nop["total"] + ppl["total"] + may["total"] == r["total"]
    assert all(x["people"] for x in ppl["items"]) and not any(x["people"] for x in nop["items"])
    ids = json.loads(call(base, "/api/blurry?ids=1")[1])["ids"]
    assert sorted(ids) == sorted(x["id"] for x in r["items"])


def test_manage_counts_the_guided_steps(base):
    """The checklist on Manage also counts events Claude wants checked and faces still to name."""
    from familyphotos import server as srv_mod

    m = manage(base)
    assert m["events_review"] == 0
    assert m["faces_groups"] is None  # faces never turned on: no People step
    lib = srv_mod.STATE.require_lib()
    with lib.conn() as c:
        c.execute("UPDATE events SET status='review' WHERE id=(SELECT MIN(id) FROM events)")
    assert manage(base)["events_review"] == 1
    lib.meta_set("faces_enabled", "1")
    m = manage(base)
    assert m["faces_groups"] == 0 and m["faces_guesses"] == 0


def test_find_the_faces_is_offered_until_its_on(base, monkeypatch):
    from familyphotos import faces
    from familyphotos import server as srv_mod

    monkeypatch.setattr(faces, "support", lambda: {"ok": False, "reason": "not here"})
    assert manage(base)["faces_off"] is False  # this copy can't find faces
    monkeypatch.setattr(faces, "support", lambda: {"ok": True, "models_ready": False})
    assert manage(base)["faces_off"] is True
    lib = srv_mod.STATE.require_lib()
    lib.meta_set("faces_enabled", "1")
    assert manage(base)["faces_off"] is False
    lib.meta_set("faces_enabled", "0")
    with lib.conn() as c:
        c.execute("UPDATE photos SET status='archived'")
    assert manage(base)["faces_off"] is False  # no photos to look at


def test_manage_answers_while_the_photos_are_still_compared(base, monkeypatch):
    """Comparing 140,000 photos takes a while: Manage answers at once and says how far it is, and two pages asking
    don't start it twice."""
    import time

    from familyphotos import server as srv_mod

    go, runs, real = threading.Event(), [], srv_mod.dupes.find_groups

    def slow(lib, similar=True, progress=lambda done, total: None):
        runs.append(1)
        while not go.wait(0.1):
            progress(63000, 140000)
        return real(lib, similar, progress)
    # bestshot asks for the same sets when the library opens, and whatever the others still save makes the app compare again
    for job in (srv_mod.STATE.bestshot, srv_mod.STATE.warmer, srv_mod.STATE.posters, srv_mod.STATE.looks, srv_mod.STATE.sharp, srv_mod.STATE.shots):
        if job:
            job.thread.join(30)
    srv_mod._cache.clear()
    srv_mod._slow_last.clear()
    monkeypatch.setattr(srv_mod.dupes, "find_groups", slow)
    lib = srv_mod.STATE.lib
    before = srv_mod._catalog_generation(lib)
    try:
        began = time.monotonic()
        m = manage(base, follow=False)
        assert time.monotonic() - began < 5
        assert m["dupes"] is None and m["blurry"] >= 2
        assert [(s["what"], s["steps"], s["done"], s["total"]) for s in m["still"]] == [("compare", ["dupes"], 63000, 140000)]
        manage(base, follow=False)
        assert len(runs) == 1
        time.sleep(0.3)
        assert "compare" in [j["key"] for j in json.loads(call(base, "/api/jobs")[1])["jobs"]]  # the bottom bar shows it
    finally:
        go.set()
    until = time.monotonic() + 20
    while (m := manage(base))["still"] and time.monotonic() < until:
        time.sleep(0.1)
    assert m["dupes"] >= 1 and not m["still"] and not m["failed"]
    # compared again only when something was saved meanwhile
    assert len(runs) == 1 or srv_mod._catalog_generation(lib) != before


def test_manage_says_what_the_counts_still_wait_for(base, monkeypatch):
    from familyphotos import server as srv_mod

    class Scan:
        def running(self):
            return self.state in ("starting", "finding", "reading", "grouping")

        state = "reading"

        def status(self):
            return {"state": "reading", "done": 40, "found": 100, "eta_seconds": 90, "paused": False}

        def cancel(self):
            pass
    before = manage(base)
    monkeypatch.setattr(srv_mod.STATE, "scan", Scan())
    m = manage(base)
    assert m["dupes"] == before["dupes"]  # the last answer, marked as not final
    s = m["still"][0]
    assert s["what"] == "scan" and "dupes" in s["steps"] and (s["done"], s["total"], s["eta_seconds"]) == (40, 100, 90)


def test_find_groups_says_how_far_it_is(base):
    from familyphotos import dupes, jobs
    from familyphotos import server as srv_mod

    lib, seen = srv_mod.STATE.require_lib(), []
    d = dupes.find_groups(lib, True, lambda done, total: seen.append((done, total)))
    assert [x[0] for x in seen] == sorted(x[0] for x in seen) and all(0 <= a <= b for a, b in seen) and len(seen) > 5
    assert d["tiers"] == dupes.find_groups(lib)["tiers"]

    def stop(done, total):
        raise jobs.Stopped()
    with pytest.raises(jobs.Stopped):
        dupes.find_groups(lib, True, stop)
