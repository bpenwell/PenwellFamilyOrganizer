"""Every drive we ship, always with a key, keeps at least 20% of what the buyer pays (the numbers are explained in PRODUCTION.md, Drives)."""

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


@pytest.mark.parametrize("key", TIERS["tiers"], ids=lambda k: k["id"])
@pytest.mark.parametrize("drive", SHOP["options"], ids=lambda d: d["id"])
def test_every_drive_keeps_its_margin(drive, key):
    deal = TIERS.get("deal") or {}
    for cents in [key["price_cents"]] + ([deal["price_cents"]] if deal.get("tier") == key["id"] else []):
        paid = drive["price_cents"] + SHOP["shipping_cents"] + cents - SHOP["bundle_discount_cents"]
        left = numbers.left_after_costs(COSTS, paid, drive["id"])
        print(f"{drive['id']} + {key['id']}: paid {paid / 100:.2f}, "
              f"left {left / 100:.2f}, {left / paid:.1%}")
        assert left / paid >= COSTS["min_drive_margin"] >= 0.20


def test_the_sums_match_the_table_in_production_md():
    assert round(numbers.left_after_costs(COSTS, 20900, "drive-2tb")) == 4744
    assert round(numbers.left_after_costs(COSTS, 23900, "drive-2tb")) == 7657
    assert round(numbers.left_after_costs(COSTS, 3900)) == 3757
