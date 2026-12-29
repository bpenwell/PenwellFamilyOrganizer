"""Where places are: 240,000 countries, states, towns, parks and lakes, carried in the app (web/map/names.bin, made by
tools/make_map.py). Nothing here asks the internet: the names of the family's places never leave this computer.

  resolve   "USA/Maine/Bar Harbor" (a Places tag) → where that is, and how sure: the place itself, or only the state or country
  near      the nearest town to a spot, for the words on the map ("Near Portland, Maine")
  labels    the names to write on the part of the map that is on the screen

Spots are in the map's own units: the world is a square of WORLD by WORLD (Web Mercator), 0,0 at the top left.
"""
from __future__ import annotations

import json
import math
import os
import re
import struct
import threading
import unicodedata
import zlib
from functools import lru_cache
from typing import NamedTuple

import numpy as np

from . import paths

WORLD = 1 << 20  # about 38 m at the equator
COUNTRY, STATE, TOWN, NATURE = range(4)  # NATURE: parks, lakes, mountains, islands and counties
EXACT, WIDE = 0, 1   # the place itself (or the town it's in); only the state or country is known
FREE_TOWN = 100_000  # a place without a country ("Home", "Cabin") is only taken for a town of that name when it's a big one
LOOSE_TOWN = 5_000   # ... with a country but no state
FAR_FROM_TOWN = 120  # km: something said to be in a town isn't further away than this
FAR_FROM_STATE = 700
OWN_STATES = ("US", "CA", "AU")  # here a state's name is the state: New York, Washington, Quebec


def to_world(lat: float, lon: float) -> tuple[float, float]:
    s = math.sin(math.radians(max(-85.05, min(85.05, lat))))
    return (lon + 180) / 360 * WORLD, (0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * WORLD


def km(ax: float, ay: float, bx, by):
    """Between two spots (near enough for "is that the same town?")."""
    lat = np.arctan(np.sinh(math.pi * (1 - 2 * ay / WORLD)))
    return np.hypot(np.asarray(bx, float) - ax, np.asarray(by, float) - ay) * 40075 / WORLD * math.cos(float(lat))


def fold(name: str) -> str:
    """The way names are compared and sorted: no accents, capitals or signs, and St. is Saint."""
    s = "".join(ch for ch in unicodedata.normalize("NFKD", name) if not unicodedata.combining(ch)).casefold()
    s = re.sub(r"[^\w]+", " ", s.replace("'", "").replace("’", "")).strip()
    return re.sub(r"\b(st|mt|ft)\b", lambda m: {"st": "saint", "mt": "mount", "ft": "fort"}[m[1]], s)


class Spot(NamedTuple):
    x: int
    y: int
    how: int   # EXACT | WIDE
    name: str  # what was found: "Bar Harbor", or "Maine" when the rest isn't known


class _Names:
    def __init__(self):
        with open(os.path.join(paths.web_dir(), "map", "names.bin"), "rb") as f:
            raw = zlib.decompress(f.read())
        n = struct.unpack_from("<I", raw)[0]
        head = json.loads(raw[4:4 + n])
        self.rows, at = head["rows"], 4 + n
        for column, kind in (("start", "<u4"), ("x", "<u4"), ("y", "<u4"), ("people", "<u4"), ("state", "<u2"), ("country", "u1"), ("kind", "u1"), ("zoom", "u1")):
            got = np.frombuffer(raw, kind, self.rows, at)
            at += got.nbytes
            setattr(self, column, got.copy())  # not a view: the rest of the file can go
        self.text = raw[at:]
        self.countries, self.states = head["countries"], head["states"]
        shown = self.zoom < 255
        rows = np.flatnonzero(shown & (self.kind == COUNTRY))
        self.country_name = {int(self.country[r]): self.name(r) for r in rows}
        rows = np.flatnonzero(shown & (self.kind == STATE) & (self.state > 0))
        self.state_name = {int(self.state[r]): self.name(r) for r in rows}
        self.towns = np.flatnonzero((self.kind == TOWN) & shown)

    def name(self, row: int) -> str:
        a = int(self.start[row])
        return self.text[a:self.text.index(b"\n", a)].decode("utf-8")

    def called(self, name: str) -> np.ndarray:
        """The rows with that name. They are sorted by it, so this looks at about 18 of them."""
        want = fold(name).encode()
        if not want:
            return np.empty(0, int)

        def first(after: bool) -> int:
            low, high = 0, self.rows
            while low < high:
                mid = (low + high) // 2
                have = fold(self.name(mid)).encode()
                if have < want or (after and have == want):
                    low = mid + 1
                else:
                    high = mid
            return low
        return np.arange(first(False), first(True))


_lock = threading.Lock()
_names: _Names | None = None


def names() -> _Names:
    global _names
    with _lock:
        if _names is None:
            _names = _Names()
        return _names


@lru_cache(20000)
def resolve(tag: str) -> Spot | None:
    """Where a Places tag is. The last part that is known counts: "USA/Maine/Bar Harbor/The old school" is in Bar Harbor."""
    n = names()
    parts = [p.strip() for p in tag.split("/") if p.strip()]
    country = state = 0
    wide = None  # the row of the state or country
    for i, part in enumerate(parts[:2]):
        rows = n.called(part)
        if not country:
            hit = rows[n.kind[rows] == COUNTRY]
            if len(hit) and i == 0:
                # Georgia with a town of the American state after it is the state
                if len(parts) > 1 and _state(n, rows) is not None and not _inside(n, parts[1], int(n.country[hit[0]])):
                    hit = hit[:0]
                else:
                    wide = int(hit[0])
                    country = int(n.country[wide])
                    continue
        hit = _state(n, rows, country)
        if hit is not None and (country or len(part) > 2) and not state:
            wide, country, state = hit, int(n.country[hit]), int(n.state[hit])
            in_state = i
            break
    else:
        in_state = -1
    known = {0} if country and in_state != 0 else set()
    if in_state >= 0:
        known |= {in_state} | ({0} if in_state == 1 and wide is not None and _is_country(n, parts[0]) else set())
    rest = [p for i, p in enumerate(parts) if i not in known]
    if not rest and wide is not None and n.kind[wide] == STATE and n.countries[country] not in OWN_STATES:
        city = _city(n, parts[-1], wide if len(known) > 1 else None)  # Paris, Rome, Kyoto and Dublin are the city, not the province
        if city is not None:
            return Spot(int(n.x[city]), int(n.y[city]), EXACT, n.name(city))
    if not rest and len(known) == 2 and fold(parts[0]) == fold(parts[-1]):
        rest = [parts[-1]]  # Singapore/Singapore
    best = None
    for part in rest:
        rows = n.called(part)
        rows = rows[(n.kind[rows] == TOWN) | (n.kind[rows] == NATURE)]
        if country:
            rows = rows[(n.country[rows] == country) | (n.country[rows] == 0)]
        town = n.kind[rows] == TOWN
        if state:
            same = (n.state[rows] == state) | ((n.state[rows] == 0) & (km(n.x[wide], n.y[wide], n.x[rows], n.y[rows]) < FAR_FROM_STATE))
        elif wide is not None and n.kind[wide] == STATE:
            same = km(n.x[wide], n.y[wide], n.x[rows], n.y[rows]) < FAR_FROM_STATE / 2
        elif country:
            same = ~town | (n.people[rows] >= LOOSE_TOWN) | (len(rows) == 1)
            if len(rows):
                same &= (n.country[rows] > 0) | (km(n.x[wide], n.y[wide], n.x[rows], n.y[rows]) < 3000)
        else:
            same = ~town & (n.zoom[rows] < 90) | (n.people[rows] >= FREE_TOWN)
        if best is not None:
            same &= km(n.x[best], n.y[best], n.x[rows], n.y[rows]) < FAR_FROM_TOWN
        rows = rows[same]
        if len(rows):
            exact = n.state[rows] == state if state else np.zeros(len(rows), bool)
            best = int(rows[np.lexsort((n.people[rows], exact))[-1]])
    row = best if best is not None else wide
    if row is None:
        return None
    small = best is None and n.kind[row] == COUNTRY and _tiny(n, row)
    return Spot(int(n.x[row]), int(n.y[row]), EXACT if best is not None or small else WIDE, n.name(row))


def _city(n: _Names, part: str, state: int | None) -> int | None:
    """The big town a state is named after: in that country, or anywhere when no country was given."""
    rows = n.called(part)
    rows = rows[(n.kind[rows] == TOWN) & (n.people[rows] >= FREE_TOWN)]
    if state is not None:
        rows = rows[(n.country[rows] == n.country[state]) & (km(n.x[state], n.y[state], n.x[rows], n.y[rows]) < 250)]
    return int(rows[np.argmax(n.people[rows])]) if len(rows) else None


def _is_country(n: _Names, part: str) -> bool:
    return bool((n.kind[n.called(part)] == COUNTRY).any())


def _state(n: _Names, rows, country: int = 0) -> int | None:
    rows = rows[(n.kind[rows] == STATE) & ((n.country[rows] == country) if country else True)]
    if not len(rows):
        return None
    if not country:  # Victoria, La Paz ...: the one whose name is on the map first
        rows = rows[np.argsort(n.zoom[rows], kind="stable")]
    else:
        rows = rows[np.argsort(n.state[rows] == 0, kind="stable")]
    return int(rows[0])


def _inside(n: _Names, part: str, country: int) -> bool:
    rows = n.called(part)
    return bool((n.country[rows] == country).any())


def _tiny(n: _Names, row: int) -> bool:
    """A country that is a city or a small island: Singapore, Monaco. Somewhere in it is as good as there."""
    return n.countries[int(n.country[row])] in {"SG", "MC", "VA", "SM", "LI", "MT", "HK", "MO", "GI", "BM", "BB", "AW", "NR", "GG", "JE", "KY", "MV", "SX", "MF", "BL"}


def near(x: float, y: float) -> str:
    """Words for a spot: "Portland, Maine", or "Florence, Italy". A town of some size goes before a village that is closer."""
    n = names()
    t = n.towns
    box = WORLD // 300  # about 130 km at the equator
    hit = t[(np.abs(n.x[t].astype(np.int64) - int(x)) < box) & (np.abs(n.y[t].astype(np.int64) - int(y)) < box)]
    if not len(hit):
        return ""
    far = km(x, y, n.x[hit], n.y[hit])
    row = int(hit[np.argmin((far + 3) / (1 + np.log10(np.maximum(n.people[hit], 100)) ** 2 / 6))])
    code = n.countries[int(n.country[row])]
    wider = n.state_name.get(int(n.state[row])) if code in OWN_STATES else None
    return ", ".join(dict.fromkeys(filter(None, (n.name(row), wider or n.country_name.get(int(n.country[row]))))))


def labels(x0: float, y0: float, x1: float, y1: float, zoom: float, most: int = 120) -> list[list]:
    """The names for a part of the map: [x, y, name, kind], the most important ones first."""
    n = names()
    here = np.flatnonzero((n.zoom <= min(zoom * 10, 254)) & (n.x >= x0) & (n.x <= x1) & (n.y >= y0) & (n.y <= y1))
    if zoom >= 6.5:  # from here on the country and the state are known
        here = here[n.kind[here] != COUNTRY]
    here = here[np.lexsort((-n.people[here].astype(np.int64), n.zoom[here]))][:most]
    return [[int(n.x[r]), int(n.y[r]), n.name(r), int(n.kind[r])] for r in here]
