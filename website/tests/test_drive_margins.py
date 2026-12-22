"""Every drive we ship keeps at least 20% of what the buyer pays (the numbers are explained in PRODUCTION.md, Drives)."""

import json
from pathlib import Path

import pytest

TIERS = json.loads((Path(__file__).resolve().parents[1] / "backend" / "tiers.json").read_text(encoding="utf-8"))
SHOP = TIERS["drives"]

# What one drive costs us, in cents. Update when store prices change.
DRIVE_COST = {"drive-2tb": 13500, "drive-4tb": 18500}
SHIPPING, PACKAGING, SETUP = 1300, 400, 300
RETURNS = 0.04                       # share of the drive's cost kept aside for dead drives and returns
STRIPE_SHARE, STRIPE_FIXED = 0.029, 30
MIN_MARGIN = 0.20


@pytest.mark.parametrize("key", [None] + TIERS["tiers"], ids=lambda k: k["id"] if k else "viewer")
@pytest.mark.parametrize("drive", SHOP["options"], ids=lambda d: d["id"])
def test_every_drive_keeps_its_margin(drive, key):
    paid = drive["price_cents"] + SHOP["shipping_cents"]
    if key:
        paid += key["price_cents"] - SHOP["bundle_discount_cents"]
    cost = (DRIVE_COST[drive["id"]] * (1 + RETURNS) + SHIPPING + PACKAGING + SETUP
            + paid * STRIPE_SHARE + STRIPE_FIXED)
    margin = (paid - cost) / paid
    print(f"{drive['id']} + {key['id'] if key else 'viewer'}: paid {paid / 100:.2f}, "
          f"left {(paid - cost) / 100:.2f}, {margin:.1%}")
    assert margin >= MIN_MARGIN
