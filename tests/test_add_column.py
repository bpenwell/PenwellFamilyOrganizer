"""An older catalog gets its missing columns when it's opened, and several threads can be at that at the same moment."""
import importlib
import os
import re
import sqlite3
import threading

import pytest

from familyphotos.catalog import Library, add_column

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODULES = ["archive", "bestshot", "blur", "crop", "datefix", "dupes", "faces", "livephotos", "people", "pets", "printed", "screenshots"]


class JustBefore:
    """A connection that looked a moment too early: every table still seems to have its first column only."""

    def __init__(self, c):
        self.c, self.tried = c, 0

    def execute(self, sql, *a):
        if sql.startswith("PRAGMA table_info"):
            return self.c.execute(sql, *a).fetchall()[:1]
        self.tried += " ADD COLUMN " in sql
        return self.c.execute(sql, *a)

    def __getattr__(self, name):
        return getattr(self.c, name)


@pytest.mark.parametrize("name", MODULES)
def test_a_column_somebody_else_just_added_is_fine(tmp_path, name):
    m = importlib.import_module(f"familyphotos.{name}")
    c = Library(str(tmp_path), str(tmp_path)).conn()
    m.ensure_schema(c)
    late = JustBefore(c)
    m.ensure_schema(late)
    assert late.tried  # it did try to add what was there already


def test_two_threads_open_duplicates_at_the_same_moment(tmp_path):
    """The build of 2.80.0: "duplicate column name: v"."""
    from familyphotos import bestshot

    lib = Library(str(tmp_path), str(tmp_path))
    c = lib.conn()
    for _ in range(15):
        c.execute("DROP TABLE IF EXISTS people_hint")
        c.execute("CREATE TABLE people_hint (photo_id INTEGER PRIMARY KEY, faces INTEGER, checked_at TEXT)")
        c.commit()
        start, wrong = threading.Barrier(4), []

        def go():
            try:
                mine = lib.conn()
                start.wait(20)
                bestshot.ensure_schema(mine)
            except Exception as e:
                wrong.append(repr(e))

        threads = [threading.Thread(target=go) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert not wrong
        assert {"body", "face", "v"} <= {r[1] for r in c.execute("PRAGMA table_info(people_hint)")}


def test_other_errors_still_come_through():
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE t (a)")
    assert add_column(c, "t", "b INTEGER") and not add_column(c, "t", "b INTEGER")
    with pytest.raises(sqlite3.OperationalError):
        add_column(c, "nowhere", "b INTEGER")


def test_every_column_is_added_that_way():
    """rescue.py fills a new file nobody else has open; phonelogins.py holds a lock of its own around the look and the adding."""
    app = os.path.join(HERE, "familyphotos")
    raw = {f for f in os.listdir(app) if f.endswith(".py")
           and re.search(r"ALTER TABLE.*ADD COLUMN", open(os.path.join(app, f), encoding="utf-8").read())}
    assert raw == {"catalog.py", "rescue.py", "phonelogins.py"}
    assert len(re.findall("ADD COLUMN", open(os.path.join(app, "catalog.py"), encoding="utf-8").read())) == 1
