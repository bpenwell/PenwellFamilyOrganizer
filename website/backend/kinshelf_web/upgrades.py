"""Moving a Personal key to Family for the difference between today's two prices (POST /api/upgrade, from the keys page).

The key isn't replaced. It is signed again under the same id with the bigger plan in it, so the old text and the new one both keep
working, on the same computers, and there is no moment without a key. The key's record remembers what it `was` and which orders
paid for its `upgrades`; it is a Family key for as long as one of those isn't refunded, whatever order the news arrives in.
An upgrade order has `upgrade` (the plan it came from) and only the difference as its amount, and is never counted as another customer.
"""
import time

from . import licence, numbers


class Upgrades:
    def __init__(self, app):
        self.app = app

    # ---- the offer ----
    def _offer(self, user):
        """(key record, its plan, the next plan, cents to pay), or None when there is nothing to move to."""
        a = self.app
        if user.get("role") != "owner" or not a.s.sales_open or user.get("invites_allowed"):
            return None   # with family keys already, there is nothing this would add
        lic = self._open_key(user)
        if not lic:
            return None
        was = a._tier(lic["tier"])
        bigger = sorted((t for t in a.s.tiers["tiers"] if t["invites"] > was["invites"]), key=lambda t: t["price_cents"])
        cents = bigger[0]["price_cents"] - was["price_cents"] if bigger else 0
        return (lic, was, bigger[0], cents) if cents > 0 else None

    def offer(self, user):
        """The same for the keys page."""
        got = self._offer(user)
        return got and {"name": got[2]["name"], "price_cents": got[3], "keys": got[2]["invites"]}

    def start(self, req):
        a, user = self.app, self.app._signed_in(req)
        got = self._offer(user)
        if not got:
            from .app import ApiError
            raise ApiError(409, "There's no Personal key on this email to move to Family. Refresh this page.")
        lic, was, tier, cents = got
        bought = a.store.get_order(lic["order"]) if lic.get("order") else None
        ref = a.numbers.ref_of(req, (bought or {}).get("ref"))   # the link that brought this customer
        if (bought or {}).get("ref") == numbers.OWN:
            ref = numbers.OWN
        return a.start_checkout(tier, None, user["email"], ref, upgrade={"from": was["id"], "name": was["name"], "cents": cents})

    # ---- the key ----
    @staticmethod
    def _open_key(user, tier_id=None):
        """The oldest working key they own that hasn't been moved up yet (of this plan, if given)."""
        return next((x for x in user.get("licences", []) if not x.get("revoked") and x.get("role") == "owner" and not x.get("upgrades")
                     and tier_id in (None, x["tier"])), None)

    def _set_plan(self, lic, tier_id):
        """The same key (id, person, computers) with another plan written in it."""
        a = self.app
        claims = licence.read_key(a.public_key, lic["key"])
        if not claims:
            raise RuntimeError(f"key {lic['id']} can't be read, so its plan can't be changed")
        claims.pop("v")
        lic.update(tier=tier_id, key=licence.make_key(a.s.licence_key, {**claims, "tier": tier_id}))

    def _add(self, user, order):
        """Move one of their keys up for this order. False: no key was left to move, so the money has to go back."""
        lic = self._open_key(user, order["upgrade"])
        if not lic:
            return False
        lic.update(was=lic["tier"], upgrades=[order["id"]])
        self._set_plan(lic, order["tier"])
        return True

    @staticmethod
    def of(user, order_id):
        """The key this order moved up."""
        return next((x for x in (user or {}).get("licences", []) if order_id in x.get("upgrades", [])), None)

    # ---- paid ----
    def grant(self, order):
        a = self.app
        user = a.store.get_user(order["email"])
        if user and user["role"] == "owner" and not self.of(user, order["id"]):
            if not self._add(user, order):
                # paid twice, from two open pages: kept with the first, so either payment can go back and Family stays
                moved = next((x for x in user["licences"] if x.get("upgrades") and not x.get("revoked")), None)
                if moved:
                    moved["upgrades"].append(order["id"])
                order["unused"] = True
            a._fit_plan(user)
            a.store.put_user(user)
        elif not self.of(user, order["id"]):
            order["unused"] = True
        order["emails_left"] = ["upgrade_unused", "refund_due"] if order.get("unused") else ["upgraded"]
        if order.get("unused"):
            order["owed"] = [order["id"]]
        order.setdefault("paid_at", int(time.time()))
        a.store.put_order(order)
        a._track_sale(order, a._tier(order["tier"]), None, repeat=True)

    # ---- refunded ----
    def take_back(self, user, order):
        """This upgrade was refunded: the key is what it was before, unless another payment for it still stands."""
        lic = self.of(user, order["id"])
        if not lic:
            return
        lic["upgrades"] = [x for x in lic["upgrades"] if x != order["id"]]
        if not lic["upgrades"]:
            self._set_plan(lic, lic.pop("was"))
            lic.pop("upgrades")

    def orphans(self, user, order):
        """The key of `order` was stopped. The upgrades paid for it go to another key of theirs that can use them; the ids of the
        ones that can't are returned: that money has to go back too."""
        owed = []
        for lic in user.get("licences", []):
            if lic.get("order") != order["id"]:
                continue
            for oid in list(lic.get("upgrades", [])):
                up = self.app.store.get_order(oid)
                if up and self._add(user, up):
                    self.take_back({"licences": [lic]}, up)
                else:
                    owed.append(oid)
        return owed

    def cents(self, order_ids):
        rows = [self.app.store.get_order(x) or {} for x in order_ids]
        return sum(o["amount_paid"] if o.get("amount_paid") is not None else o.get("amount") or 0 for o in rows)
