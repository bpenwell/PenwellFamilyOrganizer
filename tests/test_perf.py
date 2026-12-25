"""Speed safeguards: the indexes the busy queries rely on, the cached library summary, batched queries.

tools/bench_catalog.py times the same paths on a 100k-photo synthetic catalog.
"""
import os

from familyphotos import catalog, claude_tags, search
from familyphotos import server as srv_mod
from familyphotos.catalog import Library

from .test_app import env, lib, scan  # noqa: F401  (fixtures and helper)

NEW = {"ix_photos_hash_status", "ix_photos_event_taken", "ix_pt_tag_status", "ix_pt_photo_status", "ix_pt_review",
       "ix_people_nocase", "ix_enhanced_source", "ix_photos_documents"}


def _indexes(c) -> set:
    return {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='index'")}


def test_new_catalog_has_indexes(lib):
    have = _indexes(lib.conn())
    assert NEW <= have
    assert not {"ix_pt_tag", "ix_photos_event", "ix_photos_hash"} & have  # replaced by the wider ones


def test_old_catalog_gets_indexes_when_opened(lib):
    c = lib.conn()
    for name in NEW:
        c.execute(f"DROP INDEX IF EXISTS {name}")
    c.execute("CREATE INDEX ix_pt_tag ON photo_tags(tag_id)")
    c.commit()
    lib.close()
    catalog._indexed.discard(lib.db_path)
    again = Library(lib.drive_root, lib.lib_dir)
    have = _indexes(again.conn())
    assert NEW <= have and "ix_pt_tag" not in have
    plan = " ".join(r[3] for r in again.conn().execute(
        "EXPLAIN QUERY PLAN SELECT COUNT(*) FROM photo_tags WHERE status='review'"))
    assert "ix_pt_review" in plan


def test_status_summary_is_cached_until_the_catalog_changes(lib, monkeypatch):
    srv_mod._summary_last.clear()
    calls = []
    real = Library.describe

    def counting(self):
        calls.append(1)
        return real(self)

    monkeypatch.setattr(Library, "describe", counting)
    lib.close()  # as after a request
    first = srv_mod.library_summary(lib)
    lib.close()
    assert srv_mod.library_summary(lib) is first and len(calls) == 1
    pid = lib.conn().execute("SELECT id FROM photos WHERE kind='photo' LIMIT 1").fetchone()[0]
    before = first["stats"]["review"]
    lib.set_tag(pid, "Things", "kite", "claude", 0.4, "review")
    lib.conn().commit()
    after = srv_mod.library_summary(lib)
    assert len(calls) == 2 and after["stats"]["review"] == before + 1


def test_generation_sees_every_commit(lib):
    lib.hold()
    try:
        g0 = srv_mod._catalog_generation(lib)
        assert srv_mod._catalog_generation(lib) == g0
        for i in range(3):  # quick commits, even with a coarse file clock
            lib.meta_set("bench", i)
            g1 = srv_mod._catalog_generation(lib)
            assert g1 != g0
            g0 = g1
    finally:
        lib.release()


def test_hold_keeps_wal_between_requests(lib):
    lib.close()
    lib.hold()
    try:
        c = Library(lib.drive_root, lib.lib_dir)
        c.conn().execute("SELECT COUNT(*) FROM photos").fetchone()
        c.close()
        assert os.path.exists(lib.db_path + "-wal")  # not deleted and re-made for every request
    finally:
        lib.release()
    assert getattr(lib, "_anchor", None) is None


def test_review_groups_other_tags_match_photo_tags(lib):
    c = lib.conn()
    pids = [r[0] for r in c.execute("SELECT id FROM photos WHERE kind='photo' ORDER BY id LIMIT 4")]
    for pid in pids:
        lib.set_tag(pid, "Things", "kite", "claude", 0.5, "review")
        lib.set_tag(pid, "Setting", "beach", "claude", 0.9, "ok")
    lib.set_tag(pids[0], "Things", "boat", "claude", 0.3, "review")
    lib.set_tag(pids[1], "Things", "rock", "claude", 0.3, "rejected")
    c.commit()
    out = claude_tags.review_groups(lib)
    assert out["total"] >= 5
    seen = 0
    for g in out["groups"]:
        for item in g["items"]:
            want = [
                {k: t[k] for k in ("id", "grp", "name", "status", "source", "confidence")}
                for t in lib.photo_tags(item["photo_id"]) if t["id"] != g["tag_id"] and t["status"] != "rejected"
            ]
            assert item["other_tags"] == want
            seen += 1
    assert seen >= 5


def test_sidebar_tag_counts_fast_path_matches_join(lib):
    c = lib.conn()
    pid = c.execute("SELECT id FROM photos WHERE kind='photo' LIMIT 1").fetchone()[0]
    lib.set_tag(pid, "Things", "kite", "user")
    c.execute("UPDATE photos SET status='missing' WHERE id=?", (pid,))  # missing photos don't count
    c.commit()
    fast = search.facets(lib, {})["tags"]
    rows = c.execute(
        "SELECT t.id, t.grp, t.name, COUNT(*) n FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id"
        " JOIN photos p ON p.id=pt.photo_id WHERE pt.status!='rejected' AND p.status != 'missing'"
        " GROUP BY t.id ORDER BY t.grp, n DESC, t.id").fetchall()
    slow: dict = {}
    for r in rows:
        slow.setdefault(r["grp"], []).append({"id": r["id"], "name": r["name"], "n": r["n"]})
    assert fast == slow
    assert all(t["name"] != "kite" for t in fast.get("Things", []))


def test_events_cover_uses_index(lib):
    plan = " ".join(r[3] for r in lib.conn().execute(
        "EXPLAIN QUERY PLAN SELECT id FROM photos p WHERE p.event_id=? AND p.thumb IS NOT NULL"
        " ORDER BY p.taken_at LIMIT 1", (1,)))
    assert "ix_photos_event_taken" in plan and "TEMP B-TREE" not in plan


def test_word_search_is_worked_out_once(lib, monkeypatch):
    """A search with words is turned into a list of ids once; the count, page and sidebar all read that list."""
    c = lib.conn()
    pid = c.execute("SELECT id FROM photos WHERE path LIKE '%Lake Trip%' LIMIT 1").fetchone()[0]
    lib.set_tag(pid, "Things", "canoe", "user")
    c.commit()
    params = {"q": ["lake canoe"]}
    chips = search.parse_query(lib, "lake canoe")
    where, args = search.build_where(lib, params, chips)
    want = {r[0] for r in c.execute(f"SELECT p.id FROM photos p WHERE {where}", args)}
    got = search.find_photos(lib, params)
    assert {i["id"] for i in got["items"]} == want and got["total"] == len(want) >= 1
    facets = search.facets(lib, params)
    assert sum(y["n"] for y in facets["years"]) == len(want)
    assert not c.in_transaction, "searching never leaves the catalog locked"
    # plain filters don't need the list
    assert search._narrow(c, "p.status != 'missing'", []) == ("p.status != 'missing'", [])


def test_duplicate_sets_unchanged_by_shared_key_shortcut(lib):
    from familyphotos import dupes

    d = dupes.find_groups(lib, True)
    # the sample drive has a copy and a resized look-alike of DSC0001
    paths = {i["path"] for g in d["groups"] for i in g["items"]}
    assert "Pictures/Copies/DSC0001 (copy).jpg" in paths
    for g in d["groups"]:
        assert all("user_tags" in i for i in g["items"])


def test_previews_decode_small(tmp_path):
    """Previews decode the JPEG at a reduced size (draft) but still come out 512 px."""
    from PIL import Image

    from familyphotos import metadata

    src = tmp_path / "big.jpg"
    Image.new("RGB", (4000, 3000), (120, 90, 60)).save(src, quality=90)
    out = tmp_path / "t.jpg"
    assert metadata.make_thumbnail(str(src), str(out))
    with Image.open(out) as im:
        assert max(im.size) == 512 and im.size == (512, 384)


def test_slow_answers_kept_while_a_background_job_writes(lib, monkeypatch):
    """Duplicates/blurry take seconds on a big library. A job committing after every photo shouldn't make the
    Manage tab work them out again on every visit; the family's own change still shows at once."""
    calls = []

    def compute():
        calls.append(1)
        return {"n": len(calls)}

    monkeypatch.setattr(srv_mod, "_busy_writing", lambda: True)
    srv_mod._cache.clear()
    srv_mod._slow_last.clear()
    gen = [0]
    monkeypatch.setattr(srv_mod, "_catalog_generation", lambda _lib: gen[0])
    assert srv_mod._cached(lib, "dupes", "/x", compute) == {"n": 1}
    gen[0] += 1  # a background commit
    assert srv_mod._cached(lib, "dupes", "/x", compute) == {"n": 1}
    assert srv_mod._cached(lib, "photos", "/x", compute) == {"n": 2}  # quick answers are never kept stale
    srv_mod.USER_CHANGES[0] += 1  # the family saved something
    assert srv_mod._cached(lib, "dupes", "/x", compute) == {"n": 3}
    monkeypatch.setattr(srv_mod, "_busy_writing", lambda: False)
    gen[0] += 1
    assert srv_mod._cached(lib, "dupes", "/x", compute) == {"n": 4}  # no job running: always fresh


def test_no_photo_is_an_extra_in_two_piles(lib, monkeypatch):
    """The three numbers on Manage add up to the photos that could go: a re-saved copy that also has look-alikes was
    counted in both piles when the other copy was the one kept."""
    from familyphotos import dupes

    c = lib.conn()
    look = bytes(range(256))
    ids = [r[0] for r in c.execute("SELECT id FROM photos WHERE kind='photo' AND status='ok' ORDER BY id LIMIT 4")]
    c.execute("DELETE FROM photos WHERE id NOT IN (%s)" % ",".join(map(str, ids)))
    for n, i in enumerate(ids):  # one scene: the first two are the same picture (the second has the better name), then two shots
        c.execute("UPDATE photos SET dhash='0f0f33335555cc99808080', look=?, sha1=NULL, quick_hash=?, content_key=?, width=?, height=3000,"
                  " taken_at=?, date_source='exif', sharpness=500, filename=?, folder='A', path=? WHERE id=?",
                  (bytes((b + (n > 1) * n * 40 * (b % 3 == 0)) % 256 for b in look), f"q{n}", f"f{n}", 4000 if n < 2 else 4001,
                   f"2020-01-01T10:00:{n:02d}", ["IMG_1 copy.jpg", "Lake.jpg", "IMG_3.jpg", "IMG_4.jpg"][n], f"A/{n}.jpg", i))
    c.commit()
    monkeypatch.setattr(dupes, "LOOK_MATCH", 0.1)
    monkeypatch.setattr(dupes, "LOOK_KEEP", 0.1)
    monkeypatch.setattr(dupes, "same_picture", lambda lib, a, b, cache: {a["id"], b["id"]} == set(ids[:2]))
    d = dupes.find_groups(lib)
    assert {g["kind"] for g in d["groups"]} == {"same", "similar"}
    extras = [i["id"] for g in d["groups"] for i in g["items"][1:]]
    assert len(extras) == len(set(extras)) == 3 == sum(t["extra_files"] for t in d["tiers"].values())
