"""The tests run with sales open, whatever tiers.json says today, so flipping the launch switch breaks nothing.
Tests of the waitlist-only site set tiers["sales_open"] = False themselves. A deal in tiers.json is left out: it ends on a date."""
import json
from pathlib import Path

import pytest

TIERS = Path(__file__).resolve().parents[1] / "backend" / "tiers.json"


@pytest.fixture(autouse=True)
def on_sale(tmp_path_factory, monkeypatch):
    f = tmp_path_factory.mktemp("tiers") / "tiers.json"
    f.write_text(json.dumps({**json.loads(TIERS.read_text("utf-8")), "sales_open": True, "deal": None}), "utf-8")
    monkeypatch.setenv("KINSHELF_TIERS_FILE", str(f))
