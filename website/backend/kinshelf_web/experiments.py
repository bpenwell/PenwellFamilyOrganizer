"""Experiments on the website: visitors from an ad are split between versions of a page, and each version is counted apart.

../experiments.json lists them (website/README.md, "Experiments", says how to start, read and end one). Who reads that file:
  * the address function at the edge (PAGE_ADDRESS_JS in infra/handdowndrive_infra/site_stack.py), which does the splitting, and dev_server.py, which does the same here
  * numbers.py: results() puts each experiment, version by version, in the answer of GET /api/numbers

Nothing is kept about who got which version. It is worked out from the visitor's address and browser each time, so the same browser on the same
network gets the same one. From then on the name of the link says it: ?ref=ad-story-3 goes on as ad-story-3-x1b (experiment 1, version b), which our
pages carry along to the download and the order, like any link name.
"""
import json
import re
from math import exp, lgamma, log, sqrt
from pathlib import Path

FILE = Path(__file__).resolve().parent.parent / "experiments.json"
MARK = re.compile(r"-x(\d+)([a-z])$")
ROBOTS = re.compile(r"bot|facebookexternalhit|meta-external|crawl|spider|preview", re.I)   # they get the page itself
LONGEST = 20           # a link's name (numbers.py REF)
WIN = 0.975            # this sure that a version beats today's page: it won. Looking every day from `enough` to `stop`, with two versions beside today's page that are really all the same, calls a winner about 9 times in 100
UNEVEN = {1: 10.83, 2: 13.82, 3: 16.27}   # chi-square: a split this uneven is chance once in 1,000 times, so something is broken


def load():
    return json.loads(FILE.read_text("utf-8"))["experiments"]


def bucket(text):
    """0 to 99, always the same for the same text. The edge works out the same number (site_stack.py)."""
    h = 7
    for c in text:
        h = (h * 1000003 + ord(c)) % 2147483647
    return h % 100


def joins(experiment, path, ref):
    """Is this visit one to split? An ad's own link, not one that has a version already."""
    return (experiment["running"] and path == experiment["page"] and not MARK.search(ref) and len(f"{ref}-x{experiment['id']}a") <= LONGEST
            and any(ref == name or ref.startswith(name + "-") for name in experiment["refs"]))


def send_to(experiments, path, ref, ip, agent):
    """(the page, the link's new name) for a visit, or None when it isn't in an experiment."""
    ref = ref.strip().lower()
    for e in experiments if ref and not ROBOTS.search(agent) else ():
        if joins(e, path, ref):
            n = bucket(f"{ip}|{agent}|{e['id']}")
            for v in e["versions"]:
                n -= v["share"]
                if n < 0:
                    return v["page"], f"{ref}-x{e['id']}{v['id']}"
    return None


def page_name(path):
    """A version's page by the name it is counted under (analytics.js)."""
    return path.strip("/") or "home"


# ---- the results ----
def chance_better(x1, n1, x2, n2):
    """How likely is it that the second page is really better than the first, when x of n did it? (Both could be anything beforehand.)"""
    a1, b1, a2, b2 = x1 + 1, n1 - x1 + 1, x2 + 1, n2 - x2 + 1

    def beta(a, b):
        return lgamma(a) + lgamma(b) - lgamma(a + b)
    return min(1.0, sum(exp(beta(a1 + i, b1 + b2) - log(b2 + i) - beta(1 + i, b2) - beta(a1, b1)) for i in range(a2)))


def between(x, n):
    """The share, and where it really lies 95 times in 100 (Wilson)."""
    if not n:
        return None, None, None
    p, z = x / n, 1.96
    mid, off, all_ = p + z * z / (2 * n), z * sqrt(p * (1 - p) / n + z * z / (4 * n * n)), 1 + z * z / n
    return round(p, 4), round(max(0, (mid - off) / all_), 4), round(min(1, (mid + off) / all_), 4)


COUNTS = ("visits", "computer", "phone", "stayed", "stayed_computer", "downloads", "downloads_computer", "sent", "pricing", "pressed_buy", "checkouts", "orders", "revenue")
STEPS = {"": ("visits",), "on-windows": ("computer",), "on-mac": ("computer",), "on-other": ("computer",), "on-phone": ("phone",), "download": ("downloads",),
         "download-pc": ("downloads_computer",), "sent": ("sent",), "pricing": ("pricing",), "buy": ("pressed_buy",)}


def results(experiments, raw, day_of, own=""):
    """Each experiment since it started, whichever days the page shows: every version, and each link within it."""
    return [_result(e, raw, day_of, own) for e in experiments]


def _result(e, raw, day_of, own):
    versions = {v["id"]: {**dict.fromkeys(COUNTS, 0), "links": {}} for v in e["versions"]}

    def add(ref, what, n):
        mark = MARK.search(ref)
        if mark and int(mark[1]) == e["id"] and mark[2] in versions:
            v = versions[mark[2]]
            v[what] += n
            v["links"].setdefault(ref[:mark.start()], dict.fromkeys(COUNTS, 0))[what] += n

    def named(rows, keep):
        for row, counts in (rows or {}).items():
            if row[:10] >= e["started"] and keep(row):
                for k, n in counts.items():
                    if k.startswith("ref:"):
                        ref, _, step = k[4:].partition(":")
                        yield row, ref, step, n
    for _, ref, step, n in named(raw["stats"], lambda row: True):
        for what in STEPS.get(step, ()):
            add(ref, what, n)
    firsts = {page_name(v["page"]): v["id"] for v in e["versions"]}   # the page each version opens with
    for row, ref, step, n in named(raw.get("pages"), lambda row: True):
        page, device = row.split("#")[1].split(".")
        mark = MARK.search(ref)
        if step == "t10" and mark and firsts.get(page) == mark[2]:
            add(ref, "stayed", n)
            if device == "pc":
                add(ref, "stayed_computer", n)
    for o in raw["orders"]:
        if o.get("live") is not True or o.get("upgrade") or (own and o.get("ref") == own) or day_of(o.get("created_at", 0)) < e["started"]:
            continue
        add(o.get("ref") or "", "checkouts", 1)
        if o.get("status") == "fulfilled":
            add(o.get("ref") or "", "orders", 1)
            add(o.get("ref") or "", "revenue", int(o["amount_paid"]) - int(o.get("tax") or 0) if o.get("amount_paid") is not None else int(o.get("amount") or 0))

    def did(v):   # somebody can press twice on two visits; a share is never more than all
        return min(v["downloads_computer"], v["computer"]), v["computer"]
    first, out = versions[e["versions"][0]["id"]], []
    for i, v in enumerate(e["versions"]):
        c = versions[v["id"]]
        rate, low, high = between(*did(c))
        out.append({"id": v["id"], "name": v["name"], "page": v["page"], "share": v["share"], **{k: c[k] for k in COUNTS}, "rate": rate, "low": low, "high": high,
                    "chance": round(chance_better(*did(first), *did(c)), 3) if i else None,
                    "links": [{"link": k, **c["links"][k]} for k in sorted(c["links"])]})
    return {"id": e["id"], "name": e["name"], "started": e["started"], "running": e["running"], "issue": e["issue"], "links": e["refs"],
            "measure": "downloads_computer of computer", "enough": e["enough"], "stop": e["stop"], "win": WIN, "versions": out, "uneven": _uneven(out), **_verdict(e, out)}


def _uneven(rows):
    seen = sum(v["visits"] for v in rows)
    if seen < 50:
        return False
    return sum((v["visits"] - seen * v["share"] / 100) ** 2 / (seen * v["share"] / 100) for v in rows) > UNEVEN[len(rows) - 1]


def _verdict(e, rows):
    """What the rule says, decided before the experiment began: wait until every version has `enough` visits on a computer, then
    a version that is WIN sure to beat today's page won, and at `stop` without one, today's page stays."""
    least, rest = min(v["computer"] for v in rows), rows[1:]
    best = max(rest, key=lambda v: (v["chance"], v["rate"] or 0))
    if least < e["enough"]:
        return {"verdict": "waiting", "winner": None, "to_go": e["enough"] - least}
    if best["chance"] >= WIN:
        return {"verdict": "won", "winner": best["id"], "to_go": 0}
    if all(v["chance"] <= 1 - WIN for v in rest):
        return {"verdict": "today_won", "winner": rows[0]["id"], "to_go": 0}
    if least >= e["stop"]:
        return {"verdict": "no_winner", "winner": None, "to_go": 0}
    return {"verdict": "close", "winner": None, "to_go": e["stop"] - least}
