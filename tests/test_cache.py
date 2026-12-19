"""In-memory and on-computer caches for grid tiles and 512 px previews."""
import io
import os
import threading
import time

import pytest
from PIL import Image

from familyphotos import thumbcache
from familyphotos.thumbcache import MemCache, PreviewStore

from .test_app import call, lib, env, server  # noqa: F401  (fixtures)


def test_lru_evicts_by_bytes_least_recent_first():
    m = MemCache(1000)
    m.put("a", b"x" * 200)
    m.put("b", b"x" * 200)
    m.put("c", b"x" * 200)
    m.put("d", b"x" * 200)
    assert m.get("a") is not None  # a is now the most recent
    m.put("e", b"x" * 240)  # 1040 bytes: the oldest (b) goes
    assert m.bytes <= 1000
    assert m.get("b") is None
    assert all(m.get(k) is not None for k in "acde")
    m.put("a", b"y" * 100)  # replacing counts the new size only
    assert m.bytes == 100 + 200 + 200 + 240
    m.put("huge", b"z" * 600)  # bigger than a quarter of the cap: not kept
    assert m.get("huge") is None and len(m) == 4


def test_lru_thread_safe():
    m = MemCache(50_000)

    def work(n):
        for i in range(2000):
            m.put((n, i % 300), b"x" * (i % 97 + 1))
            m.get((n, (i * 7) % 300))

    ts = [threading.Thread(target=work, args=(n,)) for n in range(6)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert 0 < m.bytes <= 50_000
    assert m.bytes == sum(len(v) for v in m._d.values())


def test_zero_disables(monkeypatch):
    monkeypatch.setenv("FAMILYPHOTOS_MEM_CACHE_MB", "0")
    m = MemCache(thumbcache._mem_cap_from_env())
    m.put("a", b"abc")
    assert m.get("a") is None and len(m) == 0 and m.bytes == 0
    monkeypatch.setenv("FAMILYPHOTOS_MEM_CACHE_MB", "2")
    assert thumbcache._mem_cap_from_env() == 2 * 1024 * 1024
    monkeypatch.delenv("FAMILYPHOTOS_MEM_CACHE_MB")
    assert thumbcache._mem_cap_from_env() == 64 * 1024 * 1024


def test_preview_store_cap(tmp_path):
    s = PreviewStore(str(tmp_path / "p.sqlite"), max_bytes=10_000)
    for i in range(30):
        s.put(f"k{i}", bytes([i]) * 1000)
        time.sleep(0.001)
        assert s.total() <= 10_000
    assert s.get("k29") == bytes([29]) * 1000  # the newest stays
    assert s.get("k0") is None  # the oldest went
    assert s.total() == sum(len(s.get(k)) for k in s.keys())
    s.put("big", b"x" * 20_000)  # bigger than the whole cap: ignored
    assert s.get("big") is None
    s.close_thread()
    # the running total survives a reopen
    s2 = PreviewStore(str(tmp_path / "p.sqlite"), max_bytes=10_000)
    assert s2.total() == s.total()
    s2.close_thread()


@pytest.fixture()
def fresh_mem(monkeypatch):
    monkeypatch.setattr(thumbcache, "MIN_FREE_BYTES", 0)
    m = thumbcache.configure_memory(8 * 1024 * 1024)
    yield m
    thumbcache.configure_memory(thumbcache._mem_cap_from_env())


def _rewrite_preview(lib, rel, color):
    p = os.path.join(lib.lib_dir, *rel.split("/"))
    Image.new("RGB", (512, 384), color).save(p, "JPEG")


def test_previews_cached_and_invalidated(lib, fresh_mem):
    r = lib.conn().execute("SELECT id, thumb, mtime FROM photos WHERE kind='photo' AND thumb IS NOT NULL").fetchone()
    rel, mtime = r["thumb"], r["mtime"]
    first = thumbcache.cached_preview(lib, rel, mtime)
    assert first and len(fresh_mem) == 1
    local = thumbcache.preview_store(lib)
    assert local is not None and local.get(f"{rel}|{mtime}") == first
    # served from memory/computer even if the drive's file changes underneath...
    _rewrite_preview(lib, rel, (250, 0, 0))
    assert thumbcache.cached_preview(lib, rel, mtime) == first
    fresh_mem.clear()
    assert thumbcache.cached_preview(lib, rel, mtime) == first  # ...and from this computer's copy
    # ...but a rewritten photo (new mtime) reads the new preview
    newer = thumbcache.cached_preview(lib, rel, mtime + 5)
    assert newer != first
    assert Image.open(io.BytesIO(newer)).getpixel((10, 10))[0] > 200
    # tiles go through the same memory cache; forget() drops one photo's entries
    assert thumbcache.cached_tile(lib, rel, mtime)
    thumbcache.forget(lib, rel)
    assert len(fresh_mem) == 0


def test_thumb_etag_304(server, env, fresh_mem):
    import json

    d = json.loads(call(server, "/api/drives")[1])["drives"][0]
    call(server, "/api/scan", {"volume_id": d["volume_id"], "store": "drive"})
    for _ in range(120):
        if json.loads(call(server, "/api/scan")[1])["state"] == "done":
            break
        time.sleep(0.25)
    pid = json.loads(call(server, "/api/photos?q=Maine")[1])["items"][0]["id"]
    for q in ("", "?s=l"):
        st, body, h = call(server, f"/thumb/{pid}{q}")
        assert st == 200 and body and h.get("ETag")
        st2, body2, h2 = call(server, f"/thumb/{pid}{q}", headers={"If-None-Match": h["ETag"]})
        assert st2 == 304 and body2 == b""
        st3, body3, _ = call(server, f"/thumb/{pid}{q}", headers={"If-None-Match": '"other"'})
        assert st3 == 200 and body3 == body
    assert call(server, f"/thumb/{pid}")[2]["ETag"] != call(server, f"/thumb/{pid}?s=l")[2]["ETag"]
