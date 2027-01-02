"""The owner's numbers page (site/numbers.html): visits, sign-ups, orders, and what is left after costs.

  POST /api/hit             {event, ref}: one more visit, price list seen... for today. A count and nothing else
                            {page, steps, ref}: how far somebody got on one page, sent when they leave it (PAGE_STEPS)
  POST /api/numbers/link    {email} -> emails the owner a sign-in link (the same answer for anybody)
  POST /api/numbers/session {link} -> {token}
  GET  /api/numbers?days=30 the numbers  (owner session, the lasting link, or a read-only code); "experiments" in them is experiments.py
  POST /api/numbers/view    -> {view}: a new lasting link; the one before it stops working  (owner session)
  POST /api/numbers/reader  -> {token, days}: a read-only code for a helper, good for the line above and nothing else  (owner session)
  POST /api/numbers/note    {kind, cents} logs a question, an import that worked, ad money...  (owner session)
  POST /api/numbers/undo    {id} takes a logged line back  (owner session)
  POST /api/numbers/press   {id}: that press of a buy or waitlist button was the owner's own; `undo` counts it again  (owner session)
  POST /api/numbers/device  {mine}: a cookie that says this browser is ours, or takes it back (anybody may: it only leaves them out)
  POST /api/numbers/network {out} leaves the network the owner is on out of every count, or counts it again;
                            {others: true} counts all the other ones again  (owner session)

The lasting link (/numbers#view=...) never runs out and only shows the numbers. Only an owner session or the owner's email
gives it out, never a helper's code, and a new one ends the old one.

The owner's own visits, sign-ups and orders are left out: from a device that signed in here (analytics.js then sends
nothing, and the ref name "mine" with a sign-up or an order; a cookie says the same to us, because browsers forget what a
page keeps after a week away), and from a network the owner left out. So are our own
checks of the site, known by HandDownDrive-check in their User-Agent or by opening it with ?internal=1.

Counting keeps no cookies, addresses or ids: one database item per day holds plain totals, and one per hour for the last
24 hours, so the same person coming back is counted again (visits, not visitors). The answer holds totals only, never an email, a name, an address or a key.
`python3 infra/deploy.py numbers` prints a sign-in link too, which works before email is set up.
"""
import calendar
import copy
import hashlib
import hmac
import ipaddress
import json
import re
import threading
import time
import traceback
import uuid
from pathlib import Path

from . import auth, experiments
from .waitlist import ACCOUNT, LAUNCH, LINK, PLATFORMS, TIPS, RateLimit, client_ip

COSTS_FILE = Path(__file__).resolve().parent.parent / "costs.json"
DAY_OFFSET = -8 * 3600         # days start at midnight in Seattle (winter time all year; Lambda may have no time zone data)
FIRST_ORDER_BY = "2027-01-01"
LINK_HOURS, SESSION_DAYS = 1, 30
VIEW_DAYS = 100 * 365          # the lasting link: ended by making a new one, never by time
READER_DAYS = 90               # how long a helper's read-only code works
LINK_GAP = 10 * 60             # at most one emailed sign-in link per 10 minutes
CACHE_SECONDS = 60
RANGES = (1, 7, 30, 90)         # 1 is the last 24 hours, by the hour
HOUR_DAYS, PRESS_DAYS = 7, 200 # how long the counts by the hour are kept
PRESS = ("buy", "waitbox")     # what the owner can look up one by one, to tell their own from a visitor's
FEW = 100                      # fewer visits than this say nothing about a rate
SHIP_DAYS = 5                  # tiers.json "ships_in": about a week, counted in business days
REFS_A_DAY = 40                # different ?ref= names counted per day; the rest count without their name
PAGE_REFS_A_DAY = 20           # the same for each page, where a name takes more room

HITS = ("visit", "pricing", "buy", "waitbox", "download", "video", "sent")   # what the pages may send
# how each page did (analytics.js): only these names are counted, so nobody can fill the table with made-up ones
EXPERIMENTS = experiments.load()
PAGES = tuple(dict.fromkeys(("home", "phone-photos", "prices", "download", "blog", "guides",   # a blog post counts as blog, a guide as guides
                             *(experiments.page_name(v["page"]) for e in EXPERIMENTS for v in e["versions"]), "other")))
BUTTONS = ("hero-download", "price-download", "end-download", "hero-key", "end-key", "price-key", "nav-prices", "nav-questions", "price-prices", "download-prices",
           "price-gift", "to-phone", "to-home", "to-drive", "try-first", "try-first-order", "download", "send-link", "order", "pay", "page-download", "page-how",
           "gift-download", "keys-viewer", "thanks-viewer",
           "try-name", "try-own", "try-yes", "try-done", "try-found", "try-download", "letter-download", "letter-prices")
PARTS = ("top", "how", "what", "safe", "price", "questions", "keys", "drives", "steps", "trouble", "end")   # data-part on a page, in the order of the page there
QUESTIONS = ("why", "change", "warning", "upload", "phone", "family", "space", "auto", "icloud", "tried", "see", "account", "family-keys", "gift", "mac", "offline", "drive", "blocked", "ntfs")
PAGE_STEPS = frozenset(["open", "did", "s25", "s50", "s75", "s100", "t10", "t30", "t60", "t180", "video",
                        *("at-" + p for p in PARTS), *("b-" + b for b in BUTTONS), *("q-" + q for q in QUESTIONS)])
DEVICES = ("windows", "phone", "mac", "other")   # what a visit was on, told from the browser's User-Agent and counted as on-<device>
TABLET = "on-tablet"           # counted beside on-phone: can't run the app, but an iPad's browser says it is a Mac, so an ad for computers may reach it
NOTES = ("question", "import_ok", "import_failed", "windows_blocked", "refund_ask", "other", "ads", "aws")
MONEY_NOTES = ("ads", "aws")
BOTS = re.compile(r"bot|facebookexternalhit|meta-external|crawl|spider|slurp|preview|headless|lighthouse|monitor|curl|wget|python|^$", re.I)
REF = re.compile(r"[a-z0-9-]{1,20}")
OWN = "mine"                   # the ref name of the owner's own sign-ups and orders: kept, never counted
CHECK = re.compile(r"HandDownDrive-\S*check", re.I)   # in the User-Agent of every check we run on the live site
NETWORK = "network"            # the kind of note that holds a network left out: a keyed hash, never the address
OWN_PRESS = "own_press"        # the kind of note that takes one press of the owner's out of the counts: {press: its id}
COOKIE = "handdowndrive_mine"  # on the owner's own devices and nobody else's
VIEW = "view-link"             # the kind and id of the note that says which lasting link is the one that works


def load_costs():
    return json.loads(COSTS_FILE.read_text("utf-8"))


def left_after_costs(costs, paid, drive=None, tax=0):
    """Cents left from one sale of `paid` cents (without tax). Stripe's fee is on the total, tax included."""
    left = paid - (paid + tax) * costs["stripe_share"] - costs["stripe_fixed_cents"]
    if drive:
        left -= (costs["drive_cost_cents"][drive] * (1 + costs["returns_share"])
                 + costs["shipping_cents"] + costs["packaging_cents"] + costs["setup_cents"])
    return left


def clean_ref(ref):
    """The ?ref= name of the link someone came from, or '' when it isn't one of ours in form."""
    ref = ref.strip().lower() if isinstance(ref, str) else ""
    return ref if REF.fullmatch(ref) else ""


def page_of(name):
    name = name if isinstance(name, str) else ""
    return name if name in PAGES else "blog" if name.startswith("blog-") else "guides" if name.startswith("guide-") else "other"


def device_of(agent, touch=False):
    """The app needs a computer, so that is what matters. An iPad says it's a Mac; the page tells us it has a touch screen."""
    if (touch is True and "Macintosh" in agent) or re.search(r"iphone|ipad|ipod|android|mobile", agent, re.I):
        return "phone"
    return "windows" if "Windows NT" in agent else "mac" if "Macintosh" in agent else "other"


def is_tablet(agent, touch=False):
    return bool((touch is True and "Macintosh" in agent) or "iPad" in agent or ("Android" in agent and "Mobile" not in agent))


def day_of(t):
    return time.strftime("%Y-%m-%d", time.gmtime(t + DAY_OFFSET))


def hour_of(t):
    """In UTC, which the page shows in the time of whoever looks. A day has its own hours: Seattle's offset is whole."""
    return time.strftime("%Y-%m-%dT%H", time.gmtime(t))


def day_of_hour(hour):
    return day_of(calendar.timegm(time.strptime(hour, "%Y-%m-%dT%H")))


def business_days(since, now):
    """Whole business days from one moment to another (weekends don't count; holidays do)."""
    n, t = 0, since + 86400
    while t <= now:
        n += time.gmtime(t + DAY_OFFSET).tm_wday < 5
        t += 86400
    return n


def no_tracking(headers):
    return headers.get("dnt") == "1" or headers.get("sec-gpc") == "1"


# ---- the owner's sign-in: signed with a key of its own, so it can never pass for a buyer's link, or theirs for it ----
def _owner_key(session_key):
    return hmac.new(session_key.encode(), b"owner's numbers page", hashlib.sha256).hexdigest()


def network_id(session_key, ip):
    """A network as a keyed hash, so the address itself is never stored; '' when it isn't known. A home has one IPv4
    address, but each device on it has IPv6 addresses of its own that keep changing: only their first half is the home's."""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return ""
    a = getattr(a, "ipv4_mapped", None) or a
    net = ipaddress.ip_network((a, 32 if a.version == 4 else 64), strict=False)
    return "net-" + hmac.new(_owner_key(session_key).encode(), str(net).encode(), hashlib.sha256).hexdigest()[:32]


def make_link(session_key, site_url, now=None):
    return f"{site_url}/numbers#link=" + auth.make_token(_owner_key(session_key), "owner", 1, "owner-link",
                                                              now=now, seconds=LINK_HOURS * 3600)


def make_session(session_key, now=None):
    return auth.make_token(_owner_key(session_key), "owner", 1, "owner", now=now, seconds=SESSION_DAYS * 86400)


def make_reader(session_key, now=None):
    return auth.make_token(_owner_key(session_key), "reader", 1, "numbers-reader", now=now, seconds=READER_DAYS * 86400)


def make_view(session_key, version, now=None):
    return auth.make_token(_owner_key(session_key), "viewer", version, "numbers-view", now=now, seconds=VIEW_DAYS * 86400)


def is_owner(session_key, token, kind="owner"):
    return auth.read_token(_owner_key(session_key), token, kind=kind) is not None


# ---- the sums ----
def _blank_day(day):
    return {"day": day, **{h: 0 for h in HITS}, **{"on-" + d: 0 for d in DEVICES}, TABLET: 0, "app": 0, "accounts": 0, "waitlist": 0, "checkouts": 0, "orders": 0}


def _kinds(tiers, costs):
    """Everything we sell: each key, and each drive with a key (or alone, if tiers.json allows it), at today's price."""
    shop = tiers.get("drives") or {}
    out = []
    for d in [None] + shop.get("options", []):
        for t in [None] + tiers["tiers"]:
            if not t and (not d or shop.get("needs_key")):
                continue
            price = (t["price_cents"] if t else 0) + (d["price_cents"] + shop.get("shipping_cents", 0) if d else 0)
            price -= shop.get("bundle_discount_cents", 0) if d and t else 0
            known = not d or d["id"] in costs["drive_cost_cents"]
            left = round(left_after_costs(costs, price, d["id"] if d else None)) if known else None
            out.append({"tier": t["id"] if t else None, "drive": d["id"] if d else None,
                        "name": " + ".join(([d["name"]] if d else []) + ([t["name"] + " key"] if t else [])),
                        "price": price, "left": left, "sold": 0, "revenue": 0, "sold_left": 0})
    for t, up in zip(tiers["tiers"], tiers["tiers"][1:]):   # a key that moves to the next plan for the difference (upgrades.py)
        price = up["price_cents"] - t["price_cents"]
        if price > 0:
            out.append({"tier": up["id"], "drive": None, "upgrade": True, "name": f"{t['name']} to {up['name']}", "price": price,
                        "left": round(left_after_costs(costs, price)), "sold": 0, "revenue": 0, "sold_left": 0})
    return out


def presses(raw):
    """Each press of a buy or waitlist button: {id: {...}}, newest first. Before they were counted by the hour only the day is known."""
    out, known = {}, {}
    def put(at, day, event, page, device, ref, n):
        if n > 0:
            out["|".join((at, event, page, device, ref))] = {"at": at if "T" in at else None, "day": day, "event": event, "page": page, "device": device, "ref": ref, "count": n}
    for hour, counts in (raw.get("presses") or {}).items():
        day = day_of_hour(hour)
        for k, n in counts.items():
            if k.startswith("ref:"):
                _, ref, what = k.split(":")
            else:   # all of them, less the ones with a name
                ref, what, n = "", k, n - sum(m for r, m in counts.items() if r.startswith("ref:") and r.split(":")[2] == k)
            event, page, device = what.split("|")
            put(hour, day, event, page, device, ref, n)
            known[day, event, ref] = known.get((day, event, ref), 0) + n
    for day, counts in raw["stats"].items():
        for event in PRESS:
            named = {k.split(":")[1]: n for k, n in counts.items() if k.startswith("ref:") and k.endswith(":" + event)}
            for ref, n in {**named, "": counts.get(event, 0) - sum(named.values())}.items():
                put(day, day, event, "", "", ref, n - known.get((day, event, ref), 0))
    return dict(sorted(out.items(), key=lambda x: (x[1]["at"] or hour_of(calendar.timegm(time.strptime(x[1]["day"], "%Y-%m-%d")) - DAY_OFFSET), x[0]), reverse=True))


def without_own(raw):
    """The stored rows less each press the owner said was their own. What is stored stays as it was, so it can be undone."""
    mine = [n.get("press", "") for n in raw["notes"] if n["kind"] == OWN_PRESS]
    if not mine:
        return raw
    raw, there = {**raw, **{k: copy.deepcopy(raw.get(k) or {}) for k in ("stats", "hours", "presses")}}, presses(raw)

    def less(row, *names):
        for k in names:
            if row.get(k):
                row[k] -= 1
    for one in mine:
        p = there.get(one)
        if not p or not p["count"]:
            continue
        p["count"] -= 1
        for row, event in ((raw["stats"].get(p["day"], {}), p["event"]), (raw["hours"].get(p["at"], {}), p["event"]),
                           (raw["presses"].get(p["at"], {}), "|".join((p["event"], p["page"], p["device"])))):
            less(row, event, *([f"ref:{p['ref']}:{event}"] if p["ref"] else []))
    return raw


def summarize(raw, settings, costs, days, now):
    """The whole page's numbers from the stored rows, and the few that are compared with the same number of days before."""
    raw = without_own(raw)
    out, rows = _sums(raw, settings, costs, days, now), raw.get("hours") if days == 1 else raw["stats"]
    before, since = _sums(raw, settings, costs, days, now - days * 86400), min(rows or {}, default=None)
    counted = since is not None and since <= before["from"]   # else there is nothing fair to compare with
    out["before"] = {**{k: before["totals"][k] for k in ("visit", "pricing", "download", "waitlist")},
                     **{k: before["sales"][k] for k in ("orders", "revenue")}} if counted else None
    out["hours_since"] = since if days == 1 and since is not None and since > out["from"] else None   # not a whole day of them yet
    out["presses"] = [{"id": k, **p} for k, p in presses(raw).items() if p["day"] >= day_of(now - max(days, 7) * 86400)][:20]
    return out


def _sums(raw, settings, costs, days, now):
    """Only real, live orders count as sales. `days` of 1 is the last 24 hours: everything by the hour instead of by the day."""
    slot_of = hour_of if days == 1 else day_of
    slots = [slot_of(now - i * 3600) for i in range(23, -1, -1)] if days == 1 else [day_of(now - i * 86400) for i in range(days - 1, -1, -1)]
    first, series = slots[0], {d: _blank_day(d) for d in slots}
    refs, wants, lists = {}, {}, {k: 0 for k in PLATFORMS}

    def ref_row(name):
        return refs.setdefault(clean_ref(name), {"visits": 0, "computer": 0, "phone": 0, "tablet": 0, "sent": 0, "video": 0, "pricing": 0, "opened": 0, "download": 0,
                                                 "checkouts": 0, "waitlist": 0, "waitlist_windows": 0, "orders": 0, "revenue": 0})

    steps = {"": "visits", "on-windows": "computer", "on-mac": "computer", "on-other": "computer", "on-phone": "phone", TABLET: "tablet", "sent": "sent", "video": "video", "pricing": "pricing",
             "waitbox": "opened", "buy": "opened", "download": "download"}

    for day, counts in ((raw.get("hours") or {}) if days == 1 else raw["stats"]).items():
        if day not in series:
            continue
        for k, n in counts.items():
            if k.startswith("ref:"):
                name, _, step = k[4:].partition(":")
                if step in steps:
                    ref_row(name)[steps[step]] += n
            elif k in series[day]:
                series[day][k] += n
    # what came without a name is the day's total less the named; days before a step was counted by link land here too
    totals = {"visits": ("visit",), "computer": ("on-windows", "on-mac", "on-other"), "phone": ("on-phone",), "tablet": (TABLET,), "sent": ("sent",), "video": ("video",), "pricing": ("pricing",),
              "opened": ("waitbox", "buy"), "download": ("download",)}
    unnamed = {k: sum(d[e] for d in series.values() for e in events) - sum(r[k] for r in refs.values()) for k, events in totals.items()}
    ref_row("").update({k: max(0, n) for k, n in unnamed.items()})

    own, accounts = {"waitlist": 0, "orders": 0}, 0
    for w in raw["waitlist"] or []:
        if w["platform"] in (TIPS, LINK):   # asked for the download, and waits for nothing
            continue
        if w["platform"] == ACCOUNT:   # signed in to the app, or on the website
            if w.get("ref") != OWN:
                accounts += 1
                day = slot_of(w.get("joined_at", 0))
                if day in series:
                    series[day]["accounts"] += 1
            continue
        if w.get("ref") == OWN:
            own["waitlist"] += 1
            continue
        lists[w["platform"]] = lists.get(w["platform"], 0) + 1
        for want in w.get("wants", []):
            wants[want] = wants.get(want, 0) + 1
        day = slot_of(w.get("joined_at", 0))
        if day in series:
            series[day]["waitlist"] += 1
            row = ref_row(w.get("ref"))
            row["waitlist"] += 1
            row["waitlist_windows"] += w["platform"] == LAUNCH

    kinds = _kinds(settings.tiers, costs)
    names = {(k["tier"], k["drive"], bool(k.get("upgrade"))): k for k in kinds}
    sold = {"orders": 0, "revenue": 0, "left": 0, "with_key": 0, "with_drive": 0, "refunded": 0, "disputed": 0, "upgrades": 0, "upgrades_back": 0,
            "test_orders": 0, "cost_unknown": 0}
    live = [o for o in raw["orders"] if o.get("live") is True and o.get("ref") != OWN]
    to_ship = []
    for o in raw["orders"]:
        if o.get("live") is True and o.get("ref") == OWN and o.get("status") == "fulfilled":
            own["orders"] += not o.get("upgrade")
            if o.get("drive") and o.get("ship_status", "to_set_up") == "to_set_up":   # paid for, so it still has to go out
                to_ship.append(o.get("paid_at") or o.get("created_at", 0))
    for o in raw["orders"]:
        if o.get("live") is not True and o.get("status") not in ("pending", "link"):
            sold["test_orders"] += 1
    for o in live:
        made, paid_at = slot_of(o.get("created_at", 0)), o.get("paid_at") or o.get("created_at", 0)
        more = bool(o.get("upgrade"))   # the same customer paying the difference: money, but not another order
        if made in series and not more:
            series[made]["checkouts"] += 1
            ref_row(o.get("ref"))["checkouts"] += 1
        status, drive = o.get("status"), o.get("drive")
        if status == "fulfilled" and drive and o.get("ship_status", "to_set_up") == "to_set_up":
            to_ship.append(paid_at)
        if slot_of(paid_at) not in series or status not in ("fulfilled", "refunded", "dispute_lost"):
            continue
        tax = int(o.get("tax") or 0)
        paid = int(o["amount_paid"]) - tax if o.get("amount_paid") is not None else int(o.get("amount") or 0)
        if status != "fulfilled":      # the price went back; Stripe keeps its fee, and a sent parcel was paid for
            sold["upgrades_back" if more else "refunded" if status == "refunded" else "disputed"] += 1
            sold["left"] -= (paid + tax) * costs["stripe_share"] + costs["stripe_fixed_cents"]
            if drive and o.get("ship_status") == "shipped":
                sold["left"] -= costs["shipping_cents"] + costs["packaging_cents"] + costs["setup_cents"]
            continue
        sold["upgrades" if more else "orders"] += 1
        sold["revenue"] += paid
        sold["with_key"] += bool(o.get("tier")) and not more
        sold["with_drive"] += bool(drive)
        if not more:
            series[slot_of(paid_at)]["orders"] += 1
        row = ref_row(o.get("ref"))
        row["orders"] += not more
        row["revenue"] += paid
        if drive and drive not in costs["drive_cost_cents"]:
            sold["cost_unknown"] += 1   # a drive with no cost in costs.json: better said than guessed
            continue
        left = left_after_costs(costs, paid, drive, tax) if paid or not more else 0   # a free move never went through Stripe
        sold["left"] += left
        kind = names.get((o.get("tier"), drive, more))
        if kind:
            kind["sold"] += 1
            kind["revenue"] += paid
            kind["sold_left"] += left
    sold["left"] = round(sold["left"])
    for k in kinds:
        k["sold_left"] = round(k["sold_left"])

    recent = [n for n in raw["notes"] if slot_of(n["at"]) in series]
    log = {k: sum(n["kind"] == k for n in recent) for k in NOTES if k not in MONEY_NOTES}
    ads = sum(n.get("cents", 0) for n in recent if n["kind"] == "ads")
    month = day_of(now)[:7]
    aws = next((n["cents"] for n in raw["notes"] if n["kind"] == "aws" and day_of(n["at"])[:7] == month), None)
    totals = {k: sum(d[k] for d in series.values()) for k in _blank_day("") if k != "day"}
    first_order = min((o.get("paid_at") or o.get("created_at", 0) for o in live if o.get("status") == "fulfilled"), default=0)
    today, goal = (time.mktime(time.strptime(d, "%Y-%m-%d")) for d in (day_of(now), FIRST_ORDER_BY))
    return {
        "days": days, "from": first, "to": day_of(now), "made_at": int(now), "currency": settings.tiers["currency"],
        "goal": {"by": FIRST_ORDER_BY, "days_left": round((goal - today) / 86400),
                 "first_order": day_of(first_order) if first_order else None},
        "sales_open": settings.sales_open, "payments": "live" if settings.stripe_live else "test",
        "pages": page_rows(raw.get("hour_pages" if days == 1 else "pages") or {}, first),
        "series": list(series.values()), "totals": totals, "few": FEW,
        "refs": sorted(({"ref": k, **v} for k, v in refs.items() if any(v.values())),
                       key=lambda r: (-r["orders"], -r["waitlist"], -r["visits"], r["ref"])),
        "waitlist": {"readable": raw["waitlist"] is not None, "total": sum(lists.values()),
                     "lists": [{"name": PLATFORMS.get(k, k), "count": n} for k, n in lists.items()],
                     "wants": [{"name": _want_name(settings.tiers, k), "count": n}
                               for k, n in sorted(wants.items(), key=lambda x: (-x[1], x[0]))]},
        "accounts": {"readable": raw["waitlist"] is not None, "total": accounts},
        "own": own, "sales": sold, "kinds": kinds, "ads": ads,
        "rules": {"drive": costs["min_drive_margin"], "after_ads": costs["min_margin_after_ads"]},
        "to_ship": {"count": len(to_ship), "promise": SHIP_DAYS,
                    "oldest": business_days(min(to_ship), now) if to_ship else None},
        "family_keys": raw["family_keys"],
        "aws": {"cents": aws, "limit": costs["aws_limit_cents"], "month": month},
        "log": log,
        "notes": [{"id": n["id"], "kind": n["kind"], "day": day_of(n["at"]), "cents": n.get("cents"),
                   **({"press": n["press"].split("|")[0]} if n.get("press") else {})} for n in raw["notes"][:30]],
        "download_url": (settings.tiers.get("viewer") or {}).get("download_url", ""),
        "experiments": experiments.results(EXPERIMENTS, raw, day_of, OWN),
    }


def page_rows(stats, first):
    """How each page did: one row for each page and device (pc or phone), all links together (ref None) and each link apart."""
    rows = {}
    for row, counts in stats.items():
        day, _, where = row.partition("#")
        page, device = where.split(".")
        for k, n in counts.items() if day >= first else ():
            ref, _, step = k[4:].partition(":") if k.startswith("ref:") else (None, "", k)
            steps = rows.setdefault((page, device, ref), {})
            steps[step] = steps.get(step, 0) + n
    return [{"page": p, "device": d, "ref": r, "steps": s} for (p, d, r), s in
            sorted(rows.items(), key=lambda x: (PAGES.index(x[0][0]), x[0][1] != "pc", x[0][2] is not None, -x[1].get("open", 0), x[0][2] or ""))]


def _want_name(tiers, want):
    rows = tiers["tiers"] + (tiers.get("drives") or {}).get("options", [])
    return "Free version" if want == "viewer" else next((r["name"] for r in rows if r["id"] == want), want)


class Numbers:
    def __init__(self, app):
        self.app = app
        self.costs = load_costs()
        self.per_visitor, self.everyone = RateLimit(120), RateLimit(6000)   # per running copy, per 10 minutes
        self._cache, self._lock = None, threading.Lock()
        self._left_out = (0, frozenset())   # when they were read, and the networks left out

    def routes(self):
        return {("POST", "/api/hit"): self.hit,
                ("POST", "/api/numbers/link"): self.send_link,
                ("POST", "/api/numbers/session"): self.open_session,
                ("GET", "/api/numbers"): self.show,
                ("POST", "/api/numbers/view"): self.new_view,
                ("POST", "/api/numbers/reader"): self.reader,
                ("POST", "/api/numbers/note"): self.note,
                ("POST", "/api/numbers/undo"): self.undo,
                ("POST", "/api/numbers/network"): self.network,
                ("POST", "/api/numbers/press"): self.press,
                ("POST", "/api/numbers/device"): self.device,
                ("POST", "/api/numbers/give"): self.give,
                ("POST", "/api/numbers/buy"): self.buy}

    # ---- the owner's own visits ----
    def _networks(self):
        at, nets = self._left_out
        if time.time() - at > CACHE_SECONDS:
            nets = frozenset(n["id"] for n in self.app.store.notes() if n["kind"] == NETWORK)
            self._left_out = (time.time(), nets)
        return nets

    def ours(self, req):
        """One of our own checks, a browser of the owner's, or from a network the owner left out? If that can't be read, no: it must never stop anybody."""
        if CHECK.search(req.headers.get("user-agent", "")) or f"{COOKIE}=1" in re.split(r"[;,]\s*", req.headers.get("cookie", "")):
            return True
        try:
            return network_id(self.app.s.session_key, client_ip(req.headers)) in self._networks()
        except Exception:
            traceback.print_exc()
            return False

    def ref_of(self, req, ref):
        """The ref name to keep with a sign-up or an order."""
        return OWN if self.ours(req) else clean_ref(ref)

    def device(self, req):
        """Kept by the browser for as long as browsers allow. The page can read it too, so PostHog is left out as well."""
        mine = req.json().get("mine") is True
        req.set_cookie = f"{COOKIE}={'1' if mine else ''}; Path=/; Max-Age={400 * 86400 if mine else 0}; SameSite=Lax" + ("; Secure" if self.app.s.site_url.startswith("https") else "")
        return {"ok": True}

    def press(self, req):
        self._owner(req)
        which, now = req.json().get("id"), time.time()
        found = presses(without_own(self._raw(now))).get(which if isinstance(which, str) else "")
        if not found:
            self._refuse(400, "That one isn't in the count any more.")
        self.app.store.add_note({"id": f"{int(now * 1000):013d}-{uuid.uuid4().hex[:6]}", "at": int(now), "kind": OWN_PRESS, "press": which})
        self._cache = None
        return {"ok": True}

    def network(self, req):
        self._owner(req)
        here, body = network_id(self.app.s.session_key, client_ip(req.headers)), req.json()
        if body.get("others") is True:
            for n in self._networks() - {here}:
                self.app.store.delete_note(n)
        elif not here:
            self._refuse(400, "We can't tell which network you're on.")
        elif body.get("out") is True:
            self.app.store.add_note({"id": here, "at": int(time.time()), "kind": NETWORK})
        else:
            self.app.store.delete_note(here)
        self._left_out = (0, frozenset())
        return {"ok": True}

    # ---- counting ----
    def count(self, *events, ref="", page=""):
        """One more for today. A count that can't be saved must never stop what somebody came to do."""
        try:
            add, now = self.app.store.add_stats, time.time()
            day, hour, gone = day_of(now), hour_of(now), int(now) + HOUR_DAYS * 86400
            if page:   # a row of its own for each page, so no page's row can grow large: a write costs by the size of its row
                add(f"{day}#{page}", events, ref, PAGE_REFS_A_DAY, "PAGES")
                add(f"{hour}#{page}", events, ref, PAGE_REFS_A_DAY, "HPAGES", gone)
            else:
                add(day, events, ref, REFS_A_DAY)
                add(hour, events, ref, REFS_A_DAY, "HOURS", gone)
        except Exception:
            traceback.print_exc()

    def hit(self, req):
        body = req.json()
        event, steps, agent = body.get("event"), body.get("steps"), req.headers.get("user-agent", "")
        steps = sorted({s for s in steps if isinstance(s, str)} & PAGE_STEPS) if isinstance(steps, list) else []
        if ((steps or isinstance(event, str) and event in HITS) and clean_ref(body.get("ref")) != OWN and not self.ours(req) and not no_tracking(req.headers) and not BOTS.search(agent)
                and self.per_visitor.allow(client_ip(req.headers)) and self.everyone.allow("all")):
            device = device_of(agent, body.get("touch"))
            if steps:
                self.count(*steps, ref=clean_ref(body.get("ref")), page=f"{page_of(body.get('page'))}.{'phone' if device == 'phone' else 'pc'}")
            else:
                self.count(event, *(["on-" + device, *([TABLET] if is_tablet(agent, body.get("touch")) else [])] if event == "visit" else ["download-pc"] if event == "download" and device != "phone" else []), ref=clean_ref(body.get("ref")))
                if event in PRESS:   # rare, and worth knowing one by one
                    self.pressed(event, page_of(body.get("page")), device, clean_ref(body.get("ref")))
        return {"ok": True}

    def pressed(self, event, page, device, ref):
        try:
            now = time.time()
            self.app.store.add_stats(hour_of(now), [f"{event}|{page}|{device}"], ref, REFS_A_DAY, "PRESSES", int(now) + PRESS_DAYS * 86400)
        except Exception:
            traceback.print_exc()

    def app_checked_in(self, req):
        """The desktop app fetched the list of taken-back keys, which a computer with a key does once a week."""
        if req.headers.get("user-agent", "").startswith("HandDownDrive") and not self.ours(req):
            self.count("app")

    # ---- the owner ----
    def _refuse(self, status, message):
        from .app import ApiError
        raise ApiError(status, message)

    def _owner(self, req, kinds=("owner",)):
        h = req.headers.get("authorization", "")
        if not (h.lower().startswith("bearer ") and any(is_owner(self.app.s.session_key, h[7:].strip(), k) for k in kinds)):
            self._refuse(401, "This page needs a fresh link.")

    def _view_version(self):
        """Read anew each time: another running copy may have made a new link a moment ago."""
        return next((int(n["at"]) for n in self.app.store.notes() if n["kind"] == VIEW), 1)

    def _may_view(self, req):
        h = req.headers.get("authorization", "")
        got = h.lower().startswith("bearer ") and auth.read_token(_owner_key(self.app.s.session_key), h[7:].strip(), kind="numbers-view")
        return bool(got) and got[1] == self._view_version()

    def new_view(self, req):
        self._owner(req)
        version = max(int(time.time()), self._view_version() + 1)
        self.app.store.add_note({"id": VIEW, "at": version, "kind": VIEW})
        return {"view": make_view(self.app.s.session_key, version)}

    def reader(self, req):
        self._owner(req)
        return {"token": make_reader(self.app.s.session_key), "days": READER_DAYS}

    def send_link(self, req):
        s, email = self.app.s, str(req.json().get("email") or "").strip().lower()
        try:
            if email and email == s.numbers_email.strip().lower() and self.app.store.once_every("numbers-link", LINK_GAP):
                self.app.mail.send(email, "Your Hand-Down Drive numbers",
                                   f"See your numbers:\n\n{s.site_url}/numbers#view={make_view(s.session_key, self._view_version())}"
                                   "\n\nThis link doesn't run out, so you can bookmark it. Anyone who has it can see your numbers, but can't change anything."
                                   "\n\nSign in, to give keys or change something:\n\n" + make_link(s.session_key, s.site_url)
                                   + "\n\nThat one works for an hour. Didn't ask for this? Nothing to do: only you get it.\n")
        except Exception:
            traceback.print_exc()   # the same answer whatever happened, so nobody can test addresses here
        return {"ok": True}

    def open_session(self, req):
        if not is_owner(self.app.s.session_key, str(req.json().get("link") or ""), "owner-link"):
            self._refuse(401, "That link has run out. Ask for a new one below.")
        return {"token": make_session(self.app.s.session_key)}

    def _raw(self, now):
        with self._lock:
            if self._cache and now - self._cache[0] < CACHE_SECONDS:
                return self._cache[1]
        store = self.app.store
        orders, family_keys = store.order_facts()
        try:
            waitlist = store.waitlist_facts()
        except Exception:
            traceback.print_exc()
            waitlist = None   # the page says so, and shows the rest
        since, hour = day_of(now - 2 * max(RANGES) * 86400), hour_of(now - HOUR_DAYS * 86400)   # twice as far, to compare with
        raw = {"stats": store.stats(since), "pages": store.stats(day_of(now - max(RANGES) * 86400), "PAGES"), "orders": orders,
               "hours": store.stats(hour, "HOURS"), "hour_pages": store.stats(hour_of(now - 86400), "HPAGES"), "presses": store.stats(since, "PRESSES"),
               "family_keys": family_keys, "waitlist": waitlist,
               "notes": [n for n in store.notes() if n["kind"] not in (NETWORK, VIEW)]}
        with self._lock:
            self._cache = (now, raw)
        return raw

    def show(self, req):
        viewing = self._may_view(req)
        if not viewing:
            self._owner(req, ("owner", "numbers-reader"))
        key = self.app.s.session_key
        owner = not viewing and is_owner(key, req.headers.get("authorization", "")[7:].strip())
        days = int(req.query.get("days") or 30) if str(req.query.get("days") or 30).isdigit() else 30
        now = time.time()
        here = network_id(self.app.s.session_key, client_ip(req.headers))
        nets = self._networks()
        return {**summarize(self._raw(now), self.app.s, self.costs, days if days in RANGES else 30, now),
                "network": {"known": bool(here), "out": here in nets, "others": len(nets - {here})},
                **({"view": make_view(key, self._view_version())} if owner else {})}   # never to a helper: their code runs out

    def note(self, req):
        self._owner(req)
        body = req.json()
        kind, cents = body.get("kind"), body.get("cents")
        if kind not in NOTES:
            self._refuse(400, "Select one of the buttons")
        note = {"id": f"{int(time.time() * 1000):013d}-{uuid.uuid4().hex[:6]}", "at": int(time.time()), "kind": kind}
        if kind in MONEY_NOTES:
            if type(cents) is not int or not 0 <= cents <= 10_000_000:
                self._refuse(400, "Type an amount in dollars, like 12.50")
            note["cents"] = cents
        self.app.store.add_note(note)
        self._cache = None
        return {"ok": True, "id": note["id"]}

    def give(self, req):
        """A free key, kept on the site's records like a bought one."""
        self._owner(req)
        body = req.json()
        tier, pcs = body.get("tier"), body.get("pcs")
        if tier not in [t["id"] for t in self.app.s.tiers["tiers"]]:
            self._refuse(400, "Select a plan")
        if type(pcs) is not int or not 1 <= pcs <= 100:
            self._refuse(400, "Type how many computers, from 1 to 100")
        email = auth.careful_email(body.get("email"), "The key goes to this address.")
        return {"ok": True, "email": email, "sent": self.app.give_key(email, tier, pcs)}

    def buy(self, req):
        """The owner tries a real purchase: the same payment page, webhook and emails as a buyer, also before sales open."""
        self._owner(req)
        body = req.json()
        if body.get("tier") not in [t["id"] for t in self.app.s.tiers["tiers"]]:
            self._refuse(400, "Select a plan")
        return self.app.start_checkout(self.app._tier(body["tier"]), None, auth.careful_email(body.get("email")), OWN, owner=True)

    def undo(self, req):
        self._owner(req)
        note = str(req.json().get("id") or "")[:40]
        if note != VIEW:   # without it, a lasting link that was ended would work again
            self.app.store.delete_note(note)
        self._cache = None
        return {"ok": True}
