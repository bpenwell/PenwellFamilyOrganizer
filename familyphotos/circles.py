"""Who belongs together on the People map: homes, relatives and circles of friends, each a group of its own.

``groups`` puts everybody in exactly one group:

* ``family``: a couple (or one parent) and their children. A child with a partner or children has a home of their own,
  so a big family becomes several small groups instead of one crowd. Two parents of the same child count as a couple
  unless one of them has another partner. Brothers and sisters whose parents nobody added are a group too.
* ``relatives``: family without a home of their own here (an aunt, a cousin), beside the home they're closest to.
* ``circle``: people who are in the same photos much more than with anybody else (or linked as friends). A photo count
  says little by itself, so it's measured against how many photos the two are in at all.
* ``around``: the ones left, beside the group they're most often with.

``bonds`` says how close every two groups are, which is how far apart the map puts them.

It only reads what ``people.graph`` found and saves nothing.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from math import sqrt

FAMILY = {"parent", "child", "grandparent", "grandchild", "aunt/uncle", "niece/nephew", "sibling", "partner", "cousin", "in-law"}
# how many generations above <b> somebody is who is "<b>'s <kind>"
UP = {"parent": 1, "child": -1, "grandparent": 2, "grandchild": -2, "aunt/uncle": 1, "niece/nephew": -1}
CLOSE = ("parent", "child", "sibling", "partner", "grandparent", "grandchild", "aunt/uncle", "niece/nephew", "cousin", "in-law",
         "friend", "classmate", "coworker", "other")
BIG = 10  # a circle with more people than this is looked at once more by itself


def _key(name: str) -> str:
    return " ".join(name.split()).lower()


def _louvain(people: list[str], weight: dict[tuple[str, str], float]) -> list[list[str]]:
    """Communities by modularity (the Louvain method). The same people and photos always give the same groups."""
    near: list[dict[int, float]] = [{} for _ in people]
    at = {p: i for i, p in enumerate(people)}
    for (a, b), w in weight.items():
        i, j = at[a], at[b]
        near[i][j] = near[i].get(j, 0) + w
        near[j][i] = near[j].get(i, 0) + w
    members = [[p] for p in people]
    while True:
        n, degree = len(near), [sum(x.values()) for x in near]
        total = sum(degree)
        if not total:
            return members
        home, load = list(range(n)), degree[:]
        for _ in range(50):
            moved = False
            for i in range(n):
                to: dict[int, float] = defaultdict(float)
                for j, w in near[i].items():
                    if j != i:
                        to[home[j]] += w
                old = home[i]
                load[old] -= degree[i]
                best, gain = old, to.get(old, 0) - load[old] * degree[i] / total
                for c in sorted(to):
                    g = to[c] - load[c] * degree[i] / total
                    if g > gain + 1e-12:
                        best, gain = c, g
                load[best] += degree[i]
                if best != old:
                    home[i], moved = best, True
            if not moved:
                break
        ids = {c: k for k, c in enumerate(dict.fromkeys(home))}
        if len(ids) == n:
            return members
        joined: list[list[str]] = [[] for _ in ids]
        nxt: list[dict[int, float]] = [defaultdict(float) for _ in ids]
        for i in range(n):
            k = ids[home[i]]
            joined[k] += members[i]
            for j, w in near[i].items():
                nxt[k][ids[home[j]]] += w
        members, near = joined, [dict(x) for x in nxt]


def _circles(people: list[str], weight: dict[tuple[str, str], float]) -> list[list[str]]:
    out = []
    for g in _louvain(people, weight):
        if len(g) > BIG:
            inside = set(g)
            parts = _louvain(g, {k: w for k, w in weight.items() if k[0] in inside and k[1] in inside})
            if len(parts) > 1:
                out += parts
                continue
        out.append(g)
    return out


def _rows(out, level, rel, where, size) -> dict[int, float]:
    """Where each home goes in the row of its generation: under its parents, beside its brothers and sisters."""
    rows: dict[tuple[int, int], list[int]] = defaultdict(list)
    for i in sorted(level, key=lambda i: -size[i]):
        if out[i]["kind"] == "family":
            rows[level[i]].append(i)
    place = {i: (n + 0.5) / len(r) for r in rows.values() for n, i in enumerate(r)}
    near = {i: [where[b] for a in out[i]["people"] for b in sorted(rel[a]) if rel[a][b] in ("parent", "child", "sibling")
                and where.get(b, i) != i and where[b] in place] for i in place}
    for sweep in range(8):
        for key in sorted(rows, reverse=sweep % 2 == 0):
            r = rows[key]
            want = {i: sum(place[j] for j in near[i]) / len(near[i]) if near[i] else place[i] for i in r}
            r.sort(key=lambda i: want[i])
            place.update({i: (n + 0.5) / len(r) for n, i in enumerate(r)})
    return {i: place.get(i, 1.0) for i in range(len(out))}


def groups(nodes: list[dict], links: list[dict], together: list[dict]) -> list[dict]:
    """The groups of the map in the order to show them: ``{"kind", "people", "heads", "near", "tie"}``. ``heads`` are the
    couple or parent of a home, ``near`` who the others are beside, ``tie`` the link (or photos) to another
    group. ``tree`` is the same for homes related to each other and ``up`` their generation, the oldest the highest number.
    Nobody is left out: whoever has no link and shares no photo is in the last group."""
    node = {_key(n["name"]): n for n in nodes}
    photos = {k: n.get("photos") or 0 for k, n in node.items()}
    rel: dict[str, dict[str, str]] = defaultdict(dict)  # rel[a][b] = kind: a is b's <kind>
    back = {"parent": "child", "grandparent": "grandchild", "aunt/uncle": "niece/nephew"}
    back.update({v: k for k, v in back.items()})
    for ln in links:
        a, b, kind = _key(ln["a"]), _key(ln["b"]), ln["kind"]
        if a == b or a not in node or b not in node:
            continue
        for x, y, k in ((a, b, kind), (b, a, back.get(kind, kind))):
            if y not in rel[x] or CLOSE.index(k) < CLOSE.index(rel[x][y]):
                rel[x][y] = k
    shared: dict[str, dict[str, int]] = defaultdict(dict)
    for t in together:
        a, b = _key(t["a"]), _key(t["b"])
        if a != b and a in node and b in node:
            shared[a][b] = shared[b][a] = t["photos"]

    def most(ks):
        return sorted(ks, key=lambda k: (-photos[k], k))

    def alike(a, b):
        return shared[a].get(b, 0) / (sqrt(max(1, photos[a]) * max(1, photos[b])))

    kin = {k for k in rel if any(v in FAMILY for v in rel[k].values())}
    others = [k for k in most(node) if k not in kin]
    rank = {k: i for i, k in enumerate(others)}

    # ------------------------------------------------ homes
    def of(k, kind):  # the ones who are k's <kind>
        return [o for o in most(rel[k]) if rel[o].get(k) == kind]

    home: dict[str, str] = {k: k for k in kin}

    def top(k):
        while home[k] != k:
            k = home[k]
        return k

    def join(a, b):
        home[top(b)] = top(a)

    heads = {k for k in kin if of(k, "partner") or of(k, "child")}
    for k in most(heads):
        for p in of(k, "partner"):
            join(k, p)
    for k in most(kin):
        ps = of(k, "parent")
        for p in ps[1:]:
            if not of(p, "partner") and not of(ps[0], "partner"):
                join(ps[0], p)
        if k not in heads and ps:
            join(max(ps, key=lambda p: (alike(k, p), photos[p])), k)
    placed = {k for k in kin if k in heads or of(k, "parent")}
    for k in most(kin):  # a brother or sister without parents here goes where the others are
        if k in heads:
            continue
        for s in of(k, "sibling"):
            if s not in heads and top(s) != top(k) and not (k in placed and s in placed):
                join(s, k) if s in placed else join(k, s)
                placed.update({k, s} if k in placed or s in placed else ())
    homes = defaultdict(list)
    for k in most(kin):
        homes[top(k)].append(k)

    def age(k):  # the oldest child first; without birth dates the one in the most photos
        return (node[k].get("birth_date") or "9999", -photos[k], k)

    out: list[dict] = []
    alone: list[str] = []
    for ks in homes.values():
        if len(ks) < 2:
            alone += ks
            continue
        hs = [k for k in ks if k in heads]
        out.append({"kind": "family", "heads": hs, "people": hs + sorted((k for k in ks if k not in hs), key=age)})

    # ------------------------------------------------ circles of friends
    weight = {}
    for i, a in enumerate(others):
        for b in sorted({*shared[a], *rel[a]}):
            if rank.get(b, -1) > i:
                weight[a, b] = alike(a, b) + (0.5 if b in rel[a] else 0)
    left = []
    for g in _circles(others, weight):
        if len(g) < 2:
            left += g
        else:
            out.append({"kind": "circle", "heads": [], "people": most(g)})

    # ------------------------------------------------ the ones left, beside the group they're closest to
    where = {k: i for i, g in enumerate(out) for k in g["people"]}
    beside: dict[tuple, list[str]] = defaultdict(list)

    def closest(k):
        ls = [o for o in rel[k] if o in where]
        if ls:
            return min(ls, key=lambda o: (CLOSE.index(rel[o][k]), -shared[k].get(o, 0), -photos[o], o))
        ss = [o for o in shared[k] if o in where]
        return min(ss, key=lambda o: (-shared[k][o], -photos[o], o)) if ss else None

    for ks, kind in ((alone, "relatives"), (left, "around")):
        for k in ks:
            o = closest(k)
            beside[kind, None if o is None else where[o]].append(k)
        few = [key for key in beside if key[0] == kind and (len(beside[key]) < 2 or key[1] is None)]
        if len(few) > 1:  # no row of groups with one person each
            beside[kind, None] = [k for key in few for k in beside.pop(key)]
    base = len(out)
    for (kind, i), ks in beside.items():
        near = None
        if i is not None and i < base:
            to = Counter()
            for k in ks:
                to[closest(k)] += 1
            near = min(to, key=lambda o: (-to[o], -photos[o], o))
        out.append({"kind": kind, "heads": [], "people": most(ks), "near": near})

    # ------------------------------------------------ in which order: the oldest generation of a family first
    where = {k: i for i, g in enumerate(out) for k in g["people"]}
    size = [sum(photos[k] for k in g["people"]) for g in out]
    family = [i for i, g in enumerate(out) if g["kind"] in ("family", "relatives")]
    level: dict[int, tuple[int, int]] = {}
    for start in sorted(family, key=lambda i: (out[i]["kind"] != "family", -size[i])):
        if start in level:
            continue
        tree = len({t for t, _ in level.values()})
        level[start], queue = (tree, 0), [start]
        while queue:
            i = queue.pop(0)
            for b in out[i]["people"]:
                if out[i]["kind"] == "relatives":
                    break
                for a in most(rel[b]):
                    j = where.get(a)
                    if j is None or j in level or rel[a][b] not in FAMILY:
                        continue
                    down = 0 if b in out[i]["heads"] or not out[i]["heads"] else -1
                    lift = 0 if a in out[j]["heads"] or not out[j]["heads"] else 1
                    level[j] = (tree, level[i][1] + UP.get(rel[a][b], 0) + down + lift)
                    queue.append(j)
    place = _rows(out, level, rel, where, size)
    order = sorted(range(len(out)), key=lambda i: (
        i not in level, (level[i][0], out[i]["kind"] != "family", -level[i][1], place[i]) if i in level else (out[i]["kind"] != "circle", out[i].get("near") is None), -size[i]))

    # ------------------------------------------------ and how each home belongs to the biggest one near it
    name = {k: n["name"] for k, n in node.items()}
    main: dict[int, int] = {}
    for i in level:
        t = level[i][0]
        if out[i]["kind"] == "family" and (t not in main or size[i] > size[main[t]]):
            main[t] = i
    for i, g in enumerate(out):
        tie = None
        if g["kind"] == "family":
            found = [(a, b) for a in g["people"] for b in rel[a] if where.get(b, i) != i and rel[a][b] in FAMILY]
            if found and main[level[i][0]] != i:
                a, b = min(found, key=lambda x: (where[x[1]] != main[level[i][0]], CLOSE.index(rel[x[0]][x[1]]),
                                                 x[0] not in g["heads"], -photos[x[1]], x))
                tie = {"a": name[a], "b": name[b], "kind": rel[a][b]}
        elif g["kind"] == "circle":
            to = Counter()
            for a in g["people"]:
                for b, n in shared[a].items():
                    if b in where and where[b] != i:
                        to[b] += n
            if to:
                b = min(to, key=lambda k: (-to[k], k))
                tie = {"b": name[b], "photos": to[b]}
        g["tie"] = tie
        g["tree"], g["up"] = level.get(i, (None, None))
        g["near"] = name[g["near"]] if g.get("near") else None
        g["heads"] = [name[k] for k in g["heads"]]
        g["people"] = [name[k] for k in g["people"]]
    return [out[i] for i in order]


def bonds(gs: list[dict], nodes: list[dict], links: list[dict], together: list[dict]) -> list[dict]:
    """How close every two groups are: ``{"a", "b", "close", "kind", "x", "y", "photos"}``, the closest first. ``a`` and ``b``
    are places in ``gs``, ``close`` goes from 0 to 1, and ``x`` and ``y`` are the two people who say most about it: ``x`` is
    ``y``'s ``kind``, or they are in ``photos`` photos together. A relationship somebody entered always counts for more than
    a few photos. Two groups without any have no row, nor has the group of people who are close to nobody."""
    where = {_key(p): i for i, g in enumerate(gs) if g["kind"] in ("family", "circle") or g["near"] for p in g["people"]}
    size = [0] * len(gs)
    for n in nodes:
        if _key(n["name"]) in where:
            size[where[_key(n["name"])]] += n.get("photos") or 0

    def pair(row):
        i, j = where.get(_key(row["a"])), where.get(_key(row["b"]))
        return None if i is None or j is None or i == j else (min(i, j), max(i, j))

    shared, best = Counter(), {}
    for t in together:
        k = pair(t)
        if k:
            shared[k] += t["photos"]
            if k not in best or (-t["photos"], t["a"], t["b"]) < (-best[k]["photos"], best[k]["a"], best[k]["b"]):
                best[k] = t
    # measured against how many photos the two groups are in, like the circles themselves
    much = {k: n / sqrt(max(1, size[k[0]]) * max(1, size[k[1]])) for k, n in shared.items()}
    top = max(much.values(), default=0)
    said: dict[tuple[int, int], dict] = {}
    for ln in links:
        k = pair(ln)
        if k and (k not in said or CLOSE.index(ln["kind"]) < CLOSE.index(said[k]["kind"])):
            said[k] = ln
    out = []
    for k in sorted({*much, *said}):
        photos = 0.75 * sqrt(much[k] / top) if k in much else 0.0
        ln, t = said.get(k), best.get(k)
        kind = ln["kind"] if ln else None
        held = 0.0 if not ln else 0.8 if CLOSE.index(kind) < 4 else 0.65 if kind in FAMILY else 0.5
        # both together are closer than either alone
        out.append({"a": k[0], "b": k[1], "close": round(max(photos, held) + 0.2 * min(photos, held), 3), "kind": kind,
                    "x": (ln or t)["a"], "y": (ln or t)["b"], "photos": t["photos"] if t else 0})
    return sorted(out, key=lambda b: (-b["close"], b["a"], b["b"]))
