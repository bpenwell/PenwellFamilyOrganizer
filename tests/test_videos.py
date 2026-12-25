"""The Videos tab and the video search tag."""
import json
import os
import shutil
import time

import pytest

from familyphotos import search, transcribe, videos
from familyphotos.metadata import mp4_duration_ms

from .test_app import call, env, lib, paths_of, scan, server  # noqa: F401  (fixtures and helpers)

needs_video = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="the sample drive has a video only when ffmpeg is on PATH")


def _add_tape(lib, number=12, said=("Happy birthday to you", "Blow out the candles")):  # noqa: F811
    """A second video named like a digitized tape, with a transcript."""
    src = os.path.join(lib.drive_root, "Videos", "1996 Birthday.mp4")
    dst = os.path.join(lib.drive_root, "Videos", f"Home movies {number} of 42.mp4")
    shutil.copy2(src, dst)
    scan(lib)
    c = lib.conn()
    transcribe.ensure_schema(c)
    pid = c.execute("SELECT id FROM photos WHERE filename=?", (os.path.basename(dst),)).fetchone()[0]
    for i, text in enumerate(said):
        c.execute("INSERT INTO transcript_segments(photo_id, start_ms, end_ms, text) VALUES (?,?,?,?)",
                  (pid, 60000 * (i + 1), 60000 * (i + 1) + 2000, text))
    c.execute("INSERT INTO transcript_progress(photo_id, done_ms, duration_ms, state) VALUES (?,?,?, 'done')",
              (pid, 4000, 4000))
    c.commit()
    return pid


def test_video_word_is_a_search_tag(lib):  # noqa: F811
    chips = search.parse_query(lib, "videos from 1996")
    assert {"type": "kind", "kind": "video", "label": "Videos", "without": "1996"} in chips
    assert not any(ch["type"] == "text" for ch in chips)
    assert any(ch["type"] == "kind" for ch in search.parse_query(lib, "home movies"))
    assert not any(ch["type"] == "kind" for ch in search.parse_query(lib, "beach"))


@needs_video
def test_photos_leave_videos_out_unless_asked(lib):  # noqa: F811
    assert paths_of(lib, "video") == ["Videos/1996 Birthday.mp4"]
    everything = paths_of(lib, "")
    assert "Videos/1996 Birthday.mp4" in everything  # the API on its own still lists everything
    photos_tab = paths_of(lib, "", novideo="1")
    assert "Videos/1996 Birthday.mp4" not in photos_tab and len(photos_tab) == len(everything) - 1
    assert paths_of(lib, "videos", novideo="1") == ["Videos/1996 Birthday.mp4"]  # the chip lifts it
    assert paths_of(lib, "", novideo="1", kind="video") == ["Videos/1996 Birthday.mp4"]
    f = search.facets(lib, {"novideo": ["1"]})
    assert f["videos_hidden"] is True
    assert {"kind": "video", "n": 1} in f["kinds"]  # the sidebar still says how many there are
    assert "1996" not in [y["y"] for y in f["years"]]  # but the years only count photos


@needs_video
def test_video_length_from_header(env):  # noqa: F811
    assert mp4_duration_ms(os.path.join(env, "Videos", "1996 Birthday.mp4")) == 4000
    assert mp4_duration_ms(os.path.join(env, "Pictures", "Maine", "IMG_1001.jpg")) is None


@needs_video
def test_videos_list_tapes_lengths_and_said(lib):  # noqa: F811
    pid = _add_tape(lib)
    r = videos.find_videos(lib, {})
    assert r["total"] == 2
    tape = next(i for i in r["items"] if i["id"] == pid)
    assert tape["tape"] == 12 and tape["duration_ms"] == 4000 and tape["transcript"] == "done"
    other = next(i for i in r["items"] if i["id"] != pid)
    assert other["duration_ms"] == 4000  # read from the file header, then kept
    assert lib.conn().execute("SELECT duration_ms FROM video_info WHERE photo_id=?", (other["id"],)).fetchone()[0] == 4000
    assert r["facets"]["tapes"] == [{"tape": 12, "n": 1}]
    assert r["facets"]["years"][0]["y"] == "1996"

    # what was said: matching lines come back with their time
    r = videos.find_videos(lib, {"q": ["candles"]})
    assert [i["id"] for i in r["items"]] == [pid]
    assert r["items"][0]["hits"]["lines"] == [{"start_ms": 120000, "text": "Blow out the candles"}]

    # a word that is also a tag still finds a tape where it was said
    lib.tag_id("Occasions", "Birthday")
    lib.conn().commit()
    r = videos.find_videos(lib, {"q": ["birthday"]})
    assert pid in [i["id"] for i in r["items"]]
    assert next(i for i in r["items"] if i["id"] == pid)["hits"]["n"] == 1

    # "tape 12" and the tape filter
    assert [i["id"] for i in videos.find_videos(lib, {"q": ["tape 12"]})["items"]] == [pid]
    assert [i["id"] for i in videos.find_videos(lib, {"tape": ["12"]})["items"]] == [pid]
    assert videos.find_videos(lib, {"q": ["videos of 1996"]})["total"] == 2
    assert [i["tape"] for i in videos.find_videos(lib, {"order": ["tape"]})["items"]] == [12, None]


@needs_video
def test_videos_api_over_http(server):  # noqa: F811
    st, body, _ = call(server, "/api/drives")
    d = json.loads(body)["drives"][0]
    assert call(server, "/api/scan", {"volume_id": d["volume_id"], "store": "drive", "name": "Fam"})[0] == 200
    for _ in range(120):
        s = json.loads(call(server, "/api/scan")[1])
        if s["state"] in ("done", "error"):
            break
        time.sleep(0.25)
    r = json.loads(call(server, "/api/videos?q=video")[1])
    assert r["total"] == 1 and r["items"][0]["filename"] == "1996 Birthday.mp4"
    assert r["items"][0]["duration_ms"] == 4000
    r = json.loads(call(server, "/api/photos?novideo=1")[1])
    assert all(i["kind"] != "video" for i in r["items"])

