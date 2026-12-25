"""TEMPORARY (taken out again before the merge): where the time of judge_all goes on Windows."""
import sqlite3
import time
import warnings

from familyphotos import lineage, screenshots

from .test_app import env, lib  # noqa: F401


def test_measure(lib):  # noqa: F811
    c = lib.conn()
    screenshots.ensure_schema(c)
    lineage.ensure_schema(c)
    c.executemany("INSERT INTO photos(path, folder, filename, ext, kind, width, height, camera_make, status) VALUES (?,?,?,?,?,?,?,?,'ok')", (
        (f"Big/{i // 500}/IMG_{i}.jpg", f"Big/{i // 500}", f"IMG_{i}.jpg", ".jpg", "photo", 4000, 3000, None) for i in range(140_000)))
    c.commit()
    out = [f"sqlite {sqlite3.sqlite_version} mmap {c.execute('PRAGMA mmap_size').fetchone()[0]} sync {c.execute('PRAGMA synchronous').fetchone()[0]}"
           f" journal {c.execute('PRAGMA journal_mode').fetchone()[0]}"]
    sql = ("SELECT p.id, p.path, p.width, p.height, p.camera_make, p.camera_model, p.lat, p.shot_note, o.orig_path FROM photos p"
           " LEFT JOIN origins o ON o.photo_id=p.id WHERE p.kind='photo' AND (p.shot_v IS NULL OR p.shot_v!=?) AND p.id>? ORDER BY p.id LIMIT 5000")
    out.append("plan " + " | ".join(r[3] for r in c.execute("EXPLAIN QUERY PLAN " + sql, (1, 0))))

    def round_(name, v, start):
        last, t = start, dict(select=0.0, judge=0.0, update=0.0, commit=0.0)
        for _ in range(4):
            a = time.perf_counter()
            rows = c.execute(sql, (v, last)).fetchall()
            b = time.perf_counter()
            vals = [(*screenshots.judge(r["path"], r["orig_path"], r["width"], r["height"], False, False, None), v, r["id"]) for r in rows]
            d = time.perf_counter()
            c.executemany("UPDATE photos SET shot=?, shot_why=?, shot_v=? WHERE id=?", vals)
            e = time.perf_counter()
            c.commit()
            f = time.perf_counter()
            last = rows[-1]["id"]
            for k, x in zip(t, (b - a, d - b, e - d, f - e)):
                t[k] += x
        out.append(name + " " + " ".join(f"{k} {x:.2f}" for k, x in t.items()))
    round_("as it is", 90, 0)
    round_("same again", 91, 0)
    c.set_trace_callback(None)
    round_("no trace", 92, 0)
    c.execute("PRAGMA mmap_size = 0")
    round_("no mmap", 93, 0)
    c.execute("PRAGMA secure_delete = OFF")
    round_("no secure_delete", 94, 0)
    c.execute("PRAGMA synchronous = OFF")
    round_("no sync", 95, 0)
    warnings.warn("MEASURED\n" + "\n".join(out))
