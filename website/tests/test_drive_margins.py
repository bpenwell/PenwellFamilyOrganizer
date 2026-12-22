"""Every drive we ship keeps at least 20% of what the buyer pays (the numbers are explained in PRODUCTION.md, Drives)."""

import json
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

from kinshelf_web import numbers  # noqa: E402

TIERS = json.loads((BACKEND / "tiers.json").read_text(encoding="utf-8"))
SHOP = TIERS["drives"]
COSTS = numbers.load_costs()   # backend/costs.json: update it when store prices change


@pytest.mark.parametrize("key", [None] + TIERS["tiers"], ids=lambda k: k["id"] if k else "viewer")
@pytest.mark.parametrize("drive", SHOP["options"], ids=lambda d: d["id"])
def test_every_drive_keeps_its_margin(drive, key):
    paid = drive["price_cents"] + SHOP["shipping_cents"]
    if key:
        paid += key["price_cents"] - SHOP["bundle_discount_cents"]
    left = numbers.left_after_costs(COSTS, paid, drive["id"])
    print(f"{drive['id']} + {key['id'] if key else 'viewer'}: paid {paid / 100:.2f}, "
          f"left {left / 100:.2f}, {left / paid:.1%}")
    assert left / paid >= COSTS["min_drive_margin"] >= 0.20


def test_the_sums_match_the_table_in_production_md():
    assert round(numbers.left_after_costs(COSTS, 20900, "drive-2tb")) == 4224
    assert round(numbers.left_after_costs(COSTS, 27900, "drive-4tb")) == 5821
    assert round(numbers.left_after_costs(COSTS, 3900)) == 3757
