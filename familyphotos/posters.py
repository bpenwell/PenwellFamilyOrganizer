"""Background job: give every video a preview picture (a frame from a few seconds in).

New videos get one during the scan. This catches the ones scanned before ffmpeg came with the app.
It writes only inside the library folder (thumbs/ and the tile pack) and updates photos.thumb.
A video ffmpeg can't read is remembered in poster_failed so it isn't retried on every start, with what is wrong with it (broken.py).
"""
from __future__ import annotations

import hashlib
import os
import threading

from . import broken, jobs
from .catalog import Library


class Posters:
    def __init__(self, lib: Library, busy=lambda: False):
        self.lib = Library(lib.drive_root, lib.lib_dir)
        self.busy = busy
        self.stop = threading.Event()
        self.total = 0
        self.done = 0
        self.failed = 0
        self.broken = 0  # damaged files it came across: they leave the duplicates
        self.state = "starting"
        self.ctl = jobs.Job("posters", "Making Video Thumbnails", stop=self.stop, threads=2, busy=busy)
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> "Posters":
        jobs.register(self.ctl)
        self.thread.start()
        return self

    def status(self) -> dict:
        return {"state": self.state, "total": self.total, "done": self.done, "failed": self.failed,
                "paused": self.ctl.paused, "eta_seconds": self.ctl.status()["eta_seconds"]}

    def _run(self) -> None:
        from .scanner import find_ffmpeg, video_thumbnail
        from .thumbcache import drive_store, make_tile

        try:
            ffmpeg = find_ffmpeg()
            if not ffmpeg:
                self.state = "no-ffmpeg"
                return
            c = self.lib.conn()
            c.execute("CREATE TABLE IF NOT EXISTS poster_failed (photo_id INTEGER PRIMARY KEY, at TEXT)")
            c.commit()
            rows = c.execute(
                "SELECT id, path, kind FROM photos WHERE (kind='video' AND (thumb IS NULL OR thumb='')"
                " AND (broken IS NULL OR broken='' AND id NOT IN (SELECT photo_id FROM poster_failed))"
                " OR kind='photo' AND status='damaged' AND broken IS NULL) AND status NOT IN ('missing','archived') ORDER BY taken_at DESC"
            ).fetchall()
            self.total = len(rows)
            self.state = "working" if rows else "done"
            tiles = drive_store(self.lib)

            def one(row):
                if not self.ctl.checkpoint():
                    return row, None, None, None
                rel = row["path"]
                key = hashlib.sha1(rel.encode("utf-8")).hexdigest()[:16]
                thumb_rel = f"thumbs/{key[:2]}/{key}.jpg"
                thumb_abs = os.path.join(self.lib.lib_dir, "thumbs", key[:2], key + ".jpg")
                src = os.path.join(self.lib.drive_root, *rel.split("/"))
                if row["kind"] != "video" or not os.path.isfile(src) or not video_thumbnail(ffmpeg, src, thumb_abs):
                    return row, None, None, broken.look(rel, src, row["kind"], ffmpeg)
                try:
                    with open(thumb_abs, "rb") as f:
                        tile = make_tile(f.read())
                except OSError:
                    tile = None
                return row, thumb_rel, tile, ""

            # at most a few videos ahead of saving (see jobs.prefetch)
            for row, thumb_rel, tile, wrong in jobs.prefetch(one, rows, self.ctl, workers=2):
                if self.stop.is_set():
                    break
                if thumb_rel:
                    if tile:
                        tiles.put_many([(thumb_rel, tile)])
                    c.execute("UPDATE photos SET thumb=?, broken='' WHERE id=?", (thumb_rel, row["id"]))
                    self.done += 1
                else:
                    c.execute("INSERT OR REPLACE INTO poster_failed VALUES (?, datetime('now'))", (row["id"],))
                    if wrong is not None:
                        c.execute("UPDATE photos SET broken=? WHERE id=?", (wrong, row["id"]))
                    self.failed += 1
                    self.broken += bool(wrong)
                c.commit()
                self.ctl.progress(self.done + self.failed, self.total)
            self.state = "stopped" if self.stop.is_set() else "done"
        except Exception:
            self.state = "failed"
        finally:
            self.ctl.finish(self.state if self.state in ("done", "stopped", "failed") else "done")
            self.lib.close()
