"""Look after orders: what to ship, find a buyer, send a key again, move it to another address, tell people about parcels.

    python website/orders.py list                              paid orders, newest first
    python website/orders.py to-ship                           drives waiting to go, the most urgent first
    python website/orders.py find <email | order | payment>    everything about one buyer (pi_… from Stripe works)
    python website/orders.py backup <file outside the repo>    every order, key and sign-up in one private file

These change something or send an email. Each one shows what it will do and asks first:

    python website/orders.py resend <email | order>            sends the key or the drive email again
    python website/orders.py change-email <old> <new>          a new key for the new address; the old one stops working
    python website/orders.py revoke-key <key id>               stops one key (a refund in Stripe does this by itself)
    python website/orders.py shipped <order> <carrier> <tracking> [--serial …]    marks it sent, emails the tracking number
    python website/orders.py delay <order> <new date 2027-01-31>    a new shipping date, with a free way to cancel

Run it signed in to AWS as the owner (CloudShell works), like waitlist_export.py. The signing key and the other secrets
are read from AWS the way the site reads them, only by the commands that change something, and are never shown.
--local uses the local test site (website/.local; stop dev_server.py first, it keeps its own copy in memory).
"""
import argparse
import copy
import datetime as dt
import json
import os
import re
import sys
import textwrap
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "backend"))

from kinshelf_web import auth, emails, licence  # noqa: E402
from kinshelf_web.app import ApiError, App  # noqa: E402
from kinshelf_web.config import Settings, from_env  # noqa: E402
from kinshelf_web.store import DynamoStore, FileStore  # noqa: E402

SHIP_DAYS = 5   # business days: the "about a week" the site promises (tiers.json "ships_in", refunds.html)
CARRIERS = {    # lower case, letters only -> (name, tracking page)
    "usps": ("USPS", "https://tools.usps.com/go/TrackConfirmAction?tLabels={}"),
    "ups": ("UPS", "https://www.ups.com/track?tracknum={}"),
    "fedex": ("FedEx", "https://www.fedex.com/fedextrack/?trknbr={}"),
}


class Stop(Exception):
    """Said to the owner as it is; nothing was changed."""


# ---------------------------------------------------------------- reading

def _pages(table):
    kw = {}
    while True:
        page = table.scan(**kw)
        yield from page.get("Items", [])
        if "LastEvaluatedKey" not in page:
            return
        kw["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def snapshot(store):
    """Everything, in the shape of the local test site's store.json, so FileStore can open it."""
    if isinstance(store, DynamoStore):
        out = {"users": {}, "orders": {}, "revoked": [], "counters": {}, "seats": {}, "other": []}
        for item in _pages(store.table):
            pk, sk, row = item["pk"], item["sk"], DynamoStore._plain(item)
            kind, _, name = pk.partition("#")
            if kind == "USER":
                out["users"][name] = row
            elif kind == "ORDER":
                out["orders"][name] = row
            elif kind == "LICENCES":
                out["revoked"] = row.get("ids", [])
            elif kind in ("AIUSE", "AICLOUD"):
                out["counters"][f"{pk} {sk}"] = row
            elif kind == "SEATS":
                out["seats"][name] = row
            else:
                out["other"].append({"pk": pk, "sk": sk, **row})
        if store.waitlist_table is not None:
            out["waitlist"] = store.waitlist()
        return out
    return {"users": copy.deepcopy(store.users), "orders": copy.deepcopy(store.orders), "revoked": store.revoked(),
            "waitlist": store.waitlist(), "counters": copy.deepcopy(store._counters),
            "seats": copy.deepcopy(store.seats)}


def all_orders(data):
    """Newest first, without the payment -> order links."""
    return sorted((o for o in data["orders"].values() if o.get("status") != "link"),
                  key=lambda o: o.get("created_at", 0), reverse=True)


def day(t):
    return time.strftime("%Y-%m-%d", time.gmtime(t)) if t else "?"


def promised_day(order):
    """The day the order was first promised to leave: 5 business days after it was paid (holidays aren't known here)."""
    d, left = dt.date.fromisoformat(day(order.get("paid_at") or order.get("created_at") or 0)), SHIP_DAYS
    while left:
        d += dt.timedelta(days=1)
        left -= d.weekday() < 5
    return d


def ship_by(order):
    return dt.date.fromisoformat(order["ship_by"]) if order.get("ship_by") else promised_day(order)


def waiting(order):
    return bool(order.get("drive")) and order.get("status") == "fulfilled" and order.get("ship_status") == "to_set_up"


def order_line(o):
    what = f"{o['upgrade']} to {o['tier']}" if o.get("upgrade") else " + ".join(x for x in (o.get("drive"), o.get("tier")) if x) + (" gift" if o.get("gift") else "")
    cents = o.get("amount_paid") if o.get("amount_paid") is not None else o.get("amount") or 0
    status = o.get("status", "?") + (f", drive {o['ship_status']}" if o.get("ship_status") else "")
    missing = f"  EMAIL NOT SENT: {', '.join(o['emails_left'])}" if o.get("emails_left") else ""
    return f"{day(o.get('created_at'))}  {o['id']}  {what:<20} ${cents / 100:>7.2f}  {o['email']}  {status}{missing}"


def address(order):
    phone = (order.get("ship_to") or {}).get("phone")
    return emails._address(order) + (f"\n  phone {phone}" if phone else "")


def opened_by(data, order):
    """Who opened a gift: "" while nobody has."""
    return (data["orders"].get("gift_" + str(order.get("gift_code"))) or {}).get("to", "")


def print_order(o, data=None):
    print(order_line(o))
    if o.get("gift") and data:
        to = opened_by(data, o)
        print(f"  a gift, {f'opened by {to}' if '@' in to else 'stopped before anyone opened it' if to else 'not opened yet'}")
    if o.get("payment_intent"):
        print(f"  payment {o['payment_intent']}")
    if o.get("drive"):
        print(textwrap.indent(address(o), "  "))
        if o.get("tracking"):
            print(f"  sent {day(o.get('shipped_at'))} with {o.get('carrier')}, tracking {o['tracking']}"
                  + (f", drive serial {o['drive_serial']}" if o.get("drive_serial") else ""))
        elif waiting(o):
            print("  DON'T SEND IT YET: the buyer disputes the payment. Look at it in Stripe first." if o.get("held")
                  else f"  leave by {ship_by(o)}")


def print_user(u):
    who = "free account, no key" if u["role"] == "free" else f"gets a family key from {u.get('owner')}" if u["role"] == "member" else f"plan {u.get('tier') or 'none (refunded)'}"
    print(f"{u['email']}: {who}")
    for lic in u.get("licences", []):   # the id, never the key itself: the screen may be shared or saved
        print(f"  key {lic['id']}  {lic['tier']}, made {lic['issued']}" + ("  TAKEN BACK" if lic.get("revoked") else ""))
    if u["role"] == "owner" and u.get("invites_allowed"):
        print(f"  family keys: {len(u.get('members', []))} of {u['invites_allowed']} used"
              + "".join(f"\n    {m}" for m in u.get("members", [])))


def find(data, what):
    """(people, orders) for an email, an order id, a Stripe payment or checkout id, or a key id."""
    what = what.strip()
    if "@" in what:
        email = what.lower()
        users = [data["users"][email]] if email in data["users"] else []
        return users, [o for o in all_orders(data) if email in (o.get("email"), opened_by(data, o))]
    link = (data["orders"].get("pi_" + what)   # payments are kept as pi_<payment id>, pointing at their order
            or data["orders"].get("gift_" + re.sub(r"[^A-Z0-9]", "", what.upper())))   # and gifts as gift_<the code on the card>
    oid = link["order"] if link and link.get("status") == "link" else what
    orders = [o for o in all_orders(data) if what in (o.get("payment_intent"), o.get("stripe_session")) or o["id"] == oid]
    users = [data["users"][e] for o in orders for e in (o["email"], opened_by(data, o)) if e in data["users"]]
    if not orders:
        users = [u for u in data["users"].values() if any(lic["id"] == what for lic in u.get("licences", []))]
    return users, orders


# ---------------------------------------------------------------- changing

def ask(steps, mails=()):
    print("This will:")
    for s in steps:
        print(f"  - {s}")
    for to, subject, text in mails:
        print(f"\n  Email to {to}\n  Subject: {subject}\n" + textwrap.indent(text.strip(), "  | ", lambda line: True))
    try:
        return input("\nGo ahead? Type yes: ").strip().lower() == "yes"
    except EOFError:
        return False


def hide_keys(text):
    """An email as it's shown before sending: the key itself stays off the screen."""
    return re.sub(r"KS1\.\S+", "KS1.(the key)", text)


def send(app, to, subject, text, html=None):
    try:
        app.mail.send(to, subject, text, html)
    except Exception as e:   # noqa: BLE001 what was saved stays saved, so say how to go on
        raise Stop(f"Saved, but the email to {to} wasn't sent ({type(e).__name__}: {e}).\n"
                   "Run the same command again, or `resend`, to send it.") from None
    print(f"Emailed {to}.")


def get_order(app, order_id, drive=False):
    o = app.store.get_order(order_id)
    if not o or o.get("status") == "link":
        raise Stop(f"No order {order_id}. `find <email>` shows a buyer's order ids.")
    if drive and not o.get("drive"):
        raise Stop("That order has no drive in it: nothing to ship.")
    if o["status"] != "fulfilled":
        raise Stop(f"That order is {o['status']}, not paid and open" + (". DON'T SHIP it." if drive else "."))
    return o


def key_mails(app, user):
    out = []
    for lic in user.get("licences", []):
        if lic.get("revoked"):
            continue
        if user["role"] == "member":
            out.append((user["email"], *emails.invite(app.s, user["owner"], lic["key"], app._link(user))))
        else:
            gift = bool((app.store.get_order(lic.get("order") or "") or {}).get("gift"))
            text = emails.given(app.s, app._tier(lic["tier"]), lic["key"], app._link(user), gift=True) if gift else \
                emails.welcome(app.s, app._tier(lic["tier"]), lic["key"], app._link(user))
            out.append((user["email"], *text))
    return out


def shown(mails):
    return [(to, subject, hide_keys(re.sub(r"#link=\S+", "#link=(private link)", text))) for to, subject, text, *_ in mails]


def resend(app, what):
    if "@" in what:
        user = app.store.get_user(auth.normalize_email(what))
        mails = key_mails(app, user) if user else []
        if not mails:
            raise Stop("No working key for that address. `find` shows its orders; a drive email or a gift card goes by order id.")
        if ask([f"send {len(mails)} email(s) with the same key as before"], shown(mails)):
            for m in mails:
                send(app, *m)
        return
    order = get_order(app, what)
    user = app.store.get_user(order["email"]) or {}
    works = any(order["id"] in (lic.get("order"), *lic.get("upgrades", [])) and not lic.get("revoked") for lic in user.get("licences", []))
    if order.get("ship_status") == "shipped" and not works:
        raise Stop("That drive has left already: `shipped` with the same tracking number emails it again.")
    to = app._key_email(order) if order.get("gift") else ""
    names = (["drive"] if waiting(order) else []) + (["upgraded" if order.get("upgrade") else "key"] if works and not order.get("gift") and not order.get("unused") else []) \
        + (["gift"] if order.get("gift") and not to else [])
    if to and not names:
        raise Stop(f"That gift was opened by {to}. `resend {to}` sends them their key again.")
    if not names and not order.get("emails_left"):
        raise Stop("The key from that order was taken back, so there is nothing to send.")
    left = sorted({*names, *(order.get("emails_left") or [])})
    say = {"drive": f"send {order['email']} the drive confirmation again", "key": f"send {order['email']} the key again",
           "gift": f"send {order['email']} the gift card again",
           "upgraded": f"tell {order['email']} again that their key is a Family key now",
           "upgrade_unused": f"tell {order['email']} that this payment is going back (that email never went out)",
           "refund_due": "tell whoever handles orders to refund this payment (that email never went out)",
           "ship": "tell whoever ships drives about this order (that email never went out)"}
    if ask([say[n] for n in left]):
        order["emails_left"] = left
        try:
            app._send_order_emails(order)   # the site's own: takes each one off the list as it goes out
        except Exception as e:   # noqa: BLE001
            raise Stop(f"Not everything went out ({type(e).__name__}: {e}). Run this again.") from None
        print("Sent.")


def moved_email(app, user):
    keys = "\n".join(emails._key_block(lic["key"]) for lic in user.get("licences", []) if not lic.get("revoked"))
    family = "\nThe keys you gave your family keep working; they have nothing to do.\n" if user.get("members") else ""
    return ("Your Hand-Down Drive key, at your new address", f"""Your Hand-Down Drive purchase now belongs to this email address, and here is a new key for it.
The key sent to the old address no longer unlocks organizing. Nothing on your drive changes.

{keys}
On each of your computers:
  1. Open Hand-Down Drive and click Manage, open Settings and help, and choose Product key.
  2. Paste the new key and click Save key.
{family}
Your keys page, if you need the key again (this link works for 7 days and is only for you):
{app.s.site_url}/account#link={app._link(user)}

Didn't ask for this? Please {emails._contact(app.s)}.
""")


def change_email(app, old, new):
    old, new = auth.normalize_email(old), auth.normalize_email(new)
    store = app.store
    if old == new:
        raise Stop("Those are the same address.")
    user, there = store.get_user(old), store.get_user(new)
    # stopped halfway last time: the new address is there already, with its keys, and the old one still too
    resuming = bool(user and there and there.get("moved_from") == old)
    if there and there["role"] == "free" and not resuming:   # they signed in with the new address before asking: nothing on it to lose
        store.delete_user(new)
        there = None
    if there and not resuming:
        raise Stop(f"{new} already has its own Hand-Down Drive records (`find {new}`). Nothing was changed.")
    orders = [o for o in all_orders(snapshot(store)) if o.get("email") == old and o["status"] != "pending"]
    if not user and not orders:
        raise Stop(f"Nothing is known about {old}. `find` looks by order or payment id too.")

    live = [lic for lic in (user or {}).get("licences", []) if not lic.get("revoked")]
    moved = there if resuming else None
    if user and not resuming:
        moved = copy.deepcopy(user)
        moved.update(email=new, link_version=1, link_sent=0, moved_from=old)
        for lic in moved["licences"]:
            lic["revoked"] = True
        for lic in live:   # same plan, same order, new address inside the key
            app._issue(moved, app._tier(lic["tier"]), lic["role"], by=lic.get("by", ""), order=lic.get("order", ""))
            old_one = next(x for x in moved["licences"] if x["id"] == lic["id"])   # a refund must find the new one
            moved["licences"][-1].update({k: old_one.pop(k) for k in ("was", "upgrades") if k in old_one})
    gifts = [o for o in orders if o.get("gift_code") and o["status"] == "fulfilled" and not app._key_email(o)]
    opened = [o for o in ((store.get_order(lic["order"]) for lic in live if lic.get("order"))) if o and o.get("gift_code")]
    drives = [o for o in orders if waiting(o) and not o.get("tier")]   # a drive with a key: the key's email says it all
    members = (user or {}).get("members", [])
    steps = ([f"make {len(live)} new key(s) for {new} and stop the old ones"] if live else []) \
        + ([f"keep {len(members)} family key(s) working, now under {new}"] if members else []) \
        + ([f"tell the family plan of {user['owner']} about the new address"] if user and user["role"] == "member" else []) \
        + ([f"move {len(orders)} order(s) to {new}"] if orders else []) \
        + ([f"send {len(gifts)} gift card(s) that nobody opened yet to {new}"] if gifts else []) \
        + ([f"email {new}"] if live or drives else [])
    print(f"{old} -> {new}. Only do this when you're sure who is asking (SUPPORT.md, Wrong email).")
    if not ask(steps):
        return
    # the new address first and the old one last, so a stop in between loses nothing and can be run again
    if moved and not resuming and not store.create_user(moved):
        raise Stop(f"{new} was just used by somebody else. Nothing was changed.")
    for o in orders:
        store.put_order({**o, "email": new})
    for o in opened:   # a refund looks here for who has the key
        store.put_order({**store.get_order("gift_" + o["gift_code"]), "to": new})
    for m in members:
        mu = store.get_user(m)
        if mu and mu.get("owner") == old:
            mu["owner"] = new
            for lic in mu.get("licences", []):
                if lic.get("by") == old:
                    lic["by"] = new   # taking a family key back looks for who gave it
            store.put_user(mu)
    if user and user["role"] == "member":
        owner = store.get_user(user.get("owner", ""))
        if owner and old in owner.get("members", []):
            owner["members"] = [new if m == old else m for m in owner["members"]]
            store.put_user(owner)
    if user:
        for lic in live:
            store.add_revoked(lic["id"])
        store.delete_user(old)
        moved.pop("moved_from", None)
        store.put_user(moved)
        print("Moved.")
        if live:
            send(app, new, *moved_email(app, moved))
    for o in gifts:
        tier, drive = app._order_parts(o)
        send(app, new, *emails.gift_card(app.s, tier, drive, o))
    for o in drives:
        tier, drive = app._order_parts(o)
        send(app, new, *emails.drive_ordered(app.s, drive, tier, {**o, "email": new}))


def revoke_key(app, key_id):
    store = app.store
    if key_id.startswith(licence.PREFIX + "."):
        claims = licence.read_key(app.public_key, key_id)
        if not claims:
            raise Stop("That isn't a genuine key from this site (or part of it is missing).")
        key_id = claims["id"]
    if not re.fullmatch(r"[a-z2-9]{10}", key_id):
        raise Stop("A key id is 10 small letters and digits; `find <email>` shows them.")
    if key_id in store.revoked():
        raise Stop("That key was already taken back.")
    holder = next((u for u in snapshot(store)["users"].values()
                   if any(lic["id"] == key_id for lic in u.get("licences", []))), None)
    if not holder:
        if ask([f"stop key {key_id}. It isn't in the site's records, so it was signed by hand (issue_key.py)",
                "nobody is emailed, and it can't be undone"]):
            store.add_revoked(key_id)
            print("Stopped.")
        return
    owner = holder["role"] == "owner"
    others = [lic for lic in holder["licences"] if not lic.get("revoked") and lic["id"] != key_id]
    ends_plan = owner and not others
    family = holder.get("members", []) if ends_plan else []
    if not ask([f"stop key {key_id} of {holder['email']}: organizing locks the next time their app checks, looking stays free"]
               + ([f"stop the {len(family)} family key(s) that came with it"] if family else [])
               + ["nobody is emailed, and it can't be undone (issue_key.py can sign a new key by hand)"]):
        return
    if holder["role"] == "member":   # the seat is free again, as on the keys page
        app._detach(holder)
    for m in family:
        mu = store.get_user(m)
        if mu and mu.get("owner") == holder["email"]:
            app._revoke_all(mu, by=holder["email"])
            app.accounts.drop_key(mu)
    for lic in holder["licences"]:
        if lic["id"] == key_id:
            lic["revoked"] = True
    if ends_plan:
        holder.update(tier=None, invites_allowed=0, members=[])
    elif owner:   # another plan is left: its seats count now, as after a refund
        best = max((app._tier(lic["tier"]) for lic in others), key=lambda t: t["invites"])
        holder.update(tier=best["id"], invites_allowed=best["invites"])
    store.add_revoked(key_id)
    if holder["role"] == "member" and not others:
        app.accounts.drop_key(holder)
    else:
        store.put_user(holder)
    print("Stopped.")


def reset_computers(app, key_id):
    """A new start for a key: no computers counted, and none taken off this year."""
    row = app.store.get_seats(key_id)
    if not row["v"]:
        raise Stop("No computer has used that key. `find <email>` shows the key ids.")
    if not app.store.put_seats(key_id, {"v": row["v"], "computers": [], "swaps": []}):
        raise Stop("A computer used the key at this moment. Run it again.")
    print(f"{len(row['computers'])} computers taken off key {key_id}. The next ones to use it are counted again.")


def shipped(app, order_id, carrier, tracking, serial=""):
    order = get_order(app, order_id, drive=True)
    tracking = "".join(tracking.split())
    if not re.fullmatch(r"[A-Za-z0-9-]{6,40}", tracking):
        raise Stop("That doesn't look like a tracking number (letters and digits only).")
    name, page = CARRIERS.get(re.sub(r"[^a-z]", "", carrier.lower()), (carrier.strip(), ""))
    if order.get("ship_status") == "shipped":
        print(f"Already marked as sent on {day(order.get('shipped_at'))} with {order.get('carrier')} "
              f"{order.get('tracking')}. This replaces that and emails again.")
    drive = app._drive(order["drive"])
    where = f"\nFollow it here:\n{page.format(tracking)}\n" if page else ""
    mail = (order["email"], "Your Hand-Down Drive is on its way", f"""Your {drive['name']} left today with {name}.

Tracking number: {tracking}
{where}
It can take a day before the first scan shows up. It's going to:
{emails._address(order)}

When it arrives:
  1. Plug it into your computer.
  2. On Windows, open the drive and double-click HandDownDrive. On a Mac or Linux, get the app free at
     {app.s.site_url}/download and select the drive in it. START HERE on the drive says the same.
  3. Copy your photos onto it, and keep your originals until you've looked through the copy.

Not there within 10 business days, or something wrong with it? Please {emails._contact(app.s)}: we send another
one or refund you, whichever you prefer.

Order {order['id']}
""")
    if order.get("held"):
        print("Careful: the buyer disputes this payment. Only go on if you've settled it in Stripe or it has already left.")
    if not ask([f"mark order {order['id']} as sent" + (f", drive serial {serial}" if serial else "")], [mail]):
        return
    order.update(ship_status="shipped", carrier=name, tracking=tracking, shipped_at=int(time.time()),
                 **({"drive_serial": serial} if serial else {}))
    app.store.put_order(order)
    send(app, *mail)


def long_day(d):
    return f"{d:%A, %B} {d.day}, {d.year}"


def delay(app, order_id, new_date, today=None):
    """The notice the FTC's Mail, Internet or Telephone Order Merchandise Rule asks for (16 CFR 435.2): the new date, and
    a free way to cancel. Silence means yes only the first time and for at most 30 days; after that they have to say so."""
    today = today or dt.date.today()
    order = get_order(app, order_id, drive=True)
    if order.get("ship_status") != "to_set_up":
        raise Stop(f"That drive is {order.get('ship_status')}: there is nothing to delay.")
    try:
        new = dt.date.fromisoformat(new_date)
    except ValueError:
        raise Stop("Write the date as 2027-01-31.") from None
    before, first = ship_by(order), not order.get("delays")
    if new <= max(before, today):
        raise Stop(f"The new date has to be after {max(before, today)}.")
    silence_is_yes = first and (new - promised_day(order)).days <= 30
    if silence_is_yes:
        choice = ("You can wait, or cancel for a full refund. To wait, you don't need to do anything: if we don't hear\n"
                  "from you before it ships, we take that as a yes. To cancel, reply CANCEL to this email.")
    else:
        # first notice: they have until 30 days after the first date; later ones: until the date we last promised
        answer_by = max(before + dt.timedelta(days=30 if first else 0), today + dt.timedelta(days=1))
        choice = (f"Would you like to wait? Then reply WAIT to this email by {long_day(answer_by)}.\n"
                  "If we don't hear from you by then, we cancel the order and refund you in full.\n"
                  "You can also reply CANCEL at any time before it ships.")
    drive = app._drive(order["drive"])
    mail = (order["email"], "Your Hand-Down Drive will leave later than we said", f"""We're sorry: your {drive['name']} can't leave by {long_day(before)}, as we promised.

The new date is {long_day(new)}.

{choice}
Cancelling is free. We refund everything you paid within 7 working days.

Order {order['id']}. Questions? Please {emails._contact(app.s)}.
""")
    if before < today:
        print(f"NOTE: the last promised date, {before}, has passed. The rule asks for this email BEFORE that day; now they\n"
              "should be refunded unless they've told you they want to wait. If in doubt, refund.")
    if not silence_is_yes:
        print("NOTE: they have to answer this one. No WAIT by the date in the email: refund the order in Stripe.")
    if not ask([f"move the shipping date of order {order['id']} from {before} to {new}"], [mail]):
        return
    order.setdefault("delays", []).append({"from": str(before), "to": str(new), "told": str(today),
                                           "must_answer": not silence_is_yes})
    order["ship_by"] = str(new)
    app.store.put_order(order)
    send(app, *mail)


# ---------------------------------------------------------------- backup

def backup(store, path):
    path = Path(path).expanduser().resolve()
    if any((p / ".git").exists() for p in path.parents) or path.is_relative_to(HERE.parent):
        raise Stop("That is inside a code folder, and this repo is public. Save it somewhere private.")
    data = snapshot(store)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise Stop("That file exists already. Select a new name: a backup never replaces another.") from None
    except OSError as e:
        raise Stop(f"Couldn't write there: {e.strerror}.") from None
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"saved": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()), **data}, f, indent=1)
    again = FileStore(path)   # opens like the real thing
    print(f"Saved {len(all_orders(data))} orders, {len(again.users)} people with keys, {len(again.waitlist())} waitlist "
          f"sign-ups to {path}\nIt has names, addresses and working keys: keep it somewhere encrypted, never in email.")


# ---------------------------------------------------------------- opening the store or the site

def _aws(a):
    import boto3
    session = boto3.Session(region_name=a.region)
    boto3.setup_default_session(region_name=a.region)   # the store, the mailer and the settings make their own clients
    st = session.client("cloudformation").describe_stacks(StackName=a.stack)["Stacks"][0]
    return session, {o["OutputKey"]: o["OutputValue"] for o in st.get("Outputs", [])}


def open_store(a):
    if a.local:
        return FileStore(HERE / ".local" / "store.json")
    _, out = _aws(a)
    return DynamoStore(out["TableName"], out["WaitlistTableName"])


def open_app(a):
    """The site's own App with the site's own settings: its environment, then its secrets from SSM (from_env)."""
    if a.local:
        from dev_server import LOCAL, dev_licence_key
        return App(Settings(site_url="http://localhost:8080", store="file", store_path=str(LOCAL / "store.json"),
                            outbox_dir=str(LOCAL / "outbox"), licence_key=dev_licence_key()))
    session, out = _aws(a)
    env = session.client("lambda").get_function_configuration(FunctionName=out["ApiFunctionName"])["Environment"]["Variables"]
    return App(from_env(env))


def main(argv=None):
    where = argparse.ArgumentParser(add_help=False)
    where.add_argument("--local", action="store_true", default=argparse.SUPPRESS, help="the local test site (website/.local)")
    where.add_argument("--stack", default=argparse.SUPPRESS, help="CloudFormation stack name (default HandDownDriveSite)")
    where.add_argument("--region", default=argparse.SUPPRESS, help="AWS region (default us-east-2)")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter, parents=[where])
    sub = p.add_subparsers(dest="cmd", required=True)

    def command(name, *args):
        c = sub.add_parser(name, parents=[where])   # --local works before or after the command
        for arg in args:
            c.add_argument(arg)
        return c
    command("list").add_argument("--all", action="store_true", help="also checkouts nobody paid")
    command("to-ship")
    command("find", "what")
    command("backup", "file")
    command("resend", "what")
    command("change-email", "old", "new")
    command("revoke-key", "key")
    command("reset-computers", "key")
    command("shipped", "order", "carrier", "tracking").add_argument("--serial", default="", help="the drive's serial number")
    command("delay", "order", "date")
    # not set_defaults: parser and subcommands share these options, and a subcommand's default would undo --local before it
    a = p.parse_args(argv, argparse.Namespace(local=False, stack="HandDownDriveSite", region="us-east-2"))
    try:
        return run(a) or 0
    except Stop as e:
        print(e)
    except ApiError as e:
        print(e.message)
    except ValueError as e:   # a mistyped email address
        print(e)
    except ImportError as e:
        print(f"{e.name} is missing: pip install boto3 (AWS CloudShell has it)")
    except KeyboardInterrupt:
        print("\nStopped.")
    except Exception as e:   # noqa: BLE001 AWS sign-in, network, a missing permission: no stack trace, no settings on screen
        print(f"That didn't work ({type(e).__name__}: {e}).\nSigned in to AWS? Use CloudShell, or `aws login` on your computer.")
    return 1


def run(a):
    if a.cmd == "resend":
        return resend(open_app(a), a.what)
    if a.cmd == "change-email":
        return change_email(open_app(a), a.old, a.new)
    if a.cmd == "revoke-key":
        return revoke_key(open_app(a), a.key.strip())
    if a.cmd == "reset-computers":
        return reset_computers(open_app(a), a.key.strip())
    if a.cmd == "shipped":
        return shipped(open_app(a), a.order, a.carrier, a.tracking, a.serial)
    if a.cmd == "delay":
        return delay(open_app(a), a.order, a.date)
    store = open_store(a)
    if a.cmd == "backup":
        return backup(store, a.file)
    data = snapshot(store)
    if a.cmd == "list":
        orders = all_orders(data)
        paid = [o for o in orders if o["status"] != "pending"]
        for o in orders if a.all else paid:
            print(order_line(o))
        print(f"{len(paid)} orders, {sum(waiting(o) for o in paid)} drives to ship, "
              f"{len(orders) - len(paid)} checkouts nobody paid")
    elif a.cmd == "to-ship":
        todo = sorted((o for o in all_orders(data) if waiting(o)), key=ship_by)
        for o in todo:
            late = " LATE: send the delay notice or refund" if ship_by(o) < dt.date.today() else ""
            print("On hold" if o.get("held") else f"Leave by {ship_by(o)}{late}")
            print_order(o)
            print()
        print(f"{len(todo)} to ship" if todo else "Nothing to ship.")
    elif a.cmd == "find":
        users, orders = find(data, a.what)
        for u in users:
            print_user(u)
        for o in orders:
            print_order(o, data)
        if not users and not orders:
            raise Stop("Nothing found. The exact email address, order id (ord_…), Stripe payment id (pi_…), key id or gift code works.")


if __name__ == "__main__":
    sys.exit(main())
