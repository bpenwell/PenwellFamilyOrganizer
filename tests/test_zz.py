import os
from familyphotos import clone, drives
from tests.test_app import env, lib, scan  # noqa
from tests.test_clone import _a_photo, _damage, _run, _two_drives


def look(t, root):
    for d, _, fs in os.walk(root):
        for f in fs:
            p = os.path.join(d, f)
            if "thumbs" not in p:
                s = os.stat(p)
                print("  ", t, os.path.relpath(p, root), s.st_size, s.st_mtime_ns)


def test_x(lib, env, tmp_path, monkeypatch):
    g = _two_drives(env, tmp_path, monkeypatch)
    rel = _a_photo(env)
    look("src before", lib.lib_dir)
    with monkeypatch.context() as m:
        _damage(m, rel, 99)
        _run(lib, g)
    look("src after 1", lib.lib_dir)
    look("dst after 1", os.path.join(g, drives.LIB_DIR))
    real = clone.Cloner._copy

    def copy(self, src, dst, done, r, **k):
        print("COPY2", r, os.path.exists(dst), self._ours(r), self._already(src, r, os.path.getsize(src)), flush=True)
        return real(self, src, dst, done, r, **k)

    monkeypatch.setattr(clone.Cloner, "_copy", copy)
    st = _run(lib, g)
    look("src after 2", lib.lib_dir)
    print(st.result)
