"""Turn a plain-English search into filters, and run filters against the catalog.

"Alex and Sam Christmas family reunion" -> person:Alex, person:Sam, event:Christmas, text:family reunion
"bonfire in Maine"                       -> thing:bonfire, place:Maine
"Alex when he was 10"                    -> person:Alex + age 10 (from Alex's birth date)
"Theo's birthday", "Theo's 2nd birthday" -> birthday:Theo (photos of Theo within three days of it, from the birth date)
"1990s beach"                            -> decade 1990s, setting:beach
A known name or tag never narrows a word down to itself: "email" finds photos tagged email and also a folder called
"Emailed pictures", an event, a story or a longer tag with it (`_said`). What the word turned out to be is worked out
afterwards, from the photos it found (`_found`).
Words inside double quotes are one exact phrase: whole words, in that order, no typos or look-alike words.
"""
from __future__ import annotations

import json
import re
import unicodedata
from datetime import date, timedelta

from .catalog import Library, says

STOPWORDS = {
    "a", "an", "and", "the", "of", "in", "on", "at", "to", "for", "with", "from", "during", "by",
    "find", "show", "me", "us", "we", "our", "my", "all", "any", "some", "photos", "photo", "pictures",
    "picture", "pics", "pic", "videos", "video", "images", "image", "of", "where", "is", "are", "was",
    "were", "when", "he", "she", "they", "them", "his", "her", "their", "playing", "doing", "having",
    "time", "times", "trip", "around", "near", "family's", "that", "this", "those", "these",
}
# Small words that still mean something when nothing else was typed ("trip" alone isn't every photo)
SMALL_BUT_SAID = {"playing", "doing", "having", "time", "times", "trip", "around", "near", "family's"}
AGE_RX = re.compile(
    r"\b(?:when\s+(?:he|she|they|i)\s+(?:was|were|turned)|at\s+age|aged?|at|turning|turned)\s+(\d{1,3})\b"
    r"(?:\s*(?:years?\s*old|yrs?|yo))?",
    re.I,
)
AGE_AFTER_RX = re.compile(r"\b(\d{1,3})\s*(?:years?\s*old|yrs?\s*old|yo)\b", re.I)
YEAR_RX = re.compile(r"\b(18[5-9]\d|19\d\d|20[0-4]\d)\b")
DECADE_RX = re.compile(r"\b(?:the\s+)?(?:(18|19|20)(\d)0'?s|'?(\d)0s)\b", re.I)
BLURRY_RX = re.compile(r"\b(?:blurry|blurred|blurriest|blury|out[ -]of[ -]focus|unfocused|fuzzy)\b", re.I)
# "videos of Alex", "home movies 1996": only videos (the Videos tab, or the Photos tab with the Videos chip)
VIDEO_RX = re.compile(r"\b(?:home\s+movies?|home\s+videos?|video\s+clips?|videos?|tapes?|vhs|camcorder)\b", re.I)
# "favorite photos of Alex": the photos the family starred (photos.priority = 1)
SHOTS_RX = re.compile(r"\b(?:screen ?shots?|screen captures?)\b", re.I)  # (screenshots.py)
LIVE_RX = re.compile(r"\blive (?:photos?|pictures?|pics?)\b", re.I)  # iPhone Live Photos (photos.live)
FAVORITE_RX = re.compile(r"\b(?:my\s+)?(?:favou?rites?|starred)\b", re.I)
PRIORITY = {"favorite": 1, "normal": 0, "low": -1}  # photos.priority; searches rank favorites first, low ones last
YEAR_RANGE_RX = re.compile(r"\b(18[5-9]\d|19\d\d|20[0-4]\d)\s*(?:-|to|through|until)\s*(18[5-9]\d|19\d\d|20[0-4]\d)\b")
# "2005-07-04", "2005-07", "7/4/2005"
DATE_RX = re.compile(r"(?<![\w/-])(?:\d{4}-\d{1,2}(?:-\d{1,2})?|\d{1,2}[/-]\d{1,2}[/-]\d{4}|\d{1,2}/\d{4})(?![\w/-])")
# "..." is an exact phrase. A quote that isn't closed (still being typed) is an ordinary search.
QUOTES = '"\u201c\u201d\u201e\u201f'
QUOTED_RX = re.compile(f"[{QUOTES}]([^{QUOTES}]*)[{QUOTES}]")
GROUP_LABEL = {
    "People": "person", "Pets": "pet", "Places": "place", "Events": "event",
    "Activities": "activity", "Things": "thing", "Setting": "setting", "Keywords": "keyword",
}


# "Theo's 2nd birthday", "Theo's second birthday"
ORDINALS = {w: i + 1 for i, w in enumerate(
    "first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth thirteenth fourteenth fifteenth"
    " sixteenth seventeenth eighteenth nineteenth twentieth".split())}
ORDINAL_RX = re.compile(r"(\d{1,3})(?:st|nd|rd|th)$")
BIRTHDAY_DAYS = 3  # the party is often a day or two from the day itself


def edit_distance(a: str, b: str) -> int:
    """Typos: letters added, dropped, changed or swapped ("alxe" -> "alex" is 1)."""
    d = [[i] + [0] * len(b) for i in range(len(a) + 1)]
    for j in range(len(b) + 1):
        d[0][j] = j
    for i in range(1, len(a) + 1):
        for j in range(1, len(b) + 1):
            d[i][j] = min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + (a[i - 1] != b[j - 1]))
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                d[i][j] = min(d[i][j], d[i - 2][j - 2] + 1)
    return d[len(a)][len(b)]


def closest(word: str, names) -> str | None:
    """A known word this one is probably a typo of. The first letter must match: people rarely get that
    wrong, and without it real names turn into other names ("rodney" -> "sydney")."""
    allowed = 1 if len(word) <= 5 else 2
    best, best_d = None, allowed + 1
    for n in names:
        if abs(len(n) - len(word)) > allowed or n[0] != word[0]:
            continue
        dist = edit_distance(word, n)
        if 0 < dist < best_d:
            best, best_d = n, dist
    return best


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFC", s).lower().replace("-", "").replace("\u2019", "'")
    # letters of any language stay ("Zoë", "été"); an apostrophe on its own is no word
    return " ".join(w for w in re.sub(r"[^\w' ]+|_", " ", s).split() if w.strip("'"))


def _fold(s: str) -> str:
    """Without accents, so "Jose" finds José and "Zoë" finds Zoe."""
    return "".join(ch for ch in unicodedata.normalize("NFD", s) if not unicodedata.combining(ch))


def _singular(w: str) -> str:
    if len(w) > 3 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 3 and w.endswith("es") and w[-3] in "sxz":
        return w[:-2]
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def _vocabulary(lib: Library) -> dict[str, list[dict]]:
    """phrase -> tags it can mean. Places match on any part of their path."""
    vocab: dict[str, list[dict]] = {}

    def add(phrase: str, tag: dict) -> None:
        p = _norm(phrase)
        if not p:
            return
        for key in {p, _fold(p), " ".join(_singular(w) for w in p.split())}:
            lst = vocab.setdefault(key, [])
            if tag not in lst:
                lst.append(tag)

    c = lib.conn()
    for r in c.execute("SELECT id, grp, name FROM tags"):
        tag = {"id": r["id"], "grp": r["grp"], "name": r["name"]}
        add(r["name"], tag)
        if "/" in r["name"]:
            for part in r["name"].split("/"):
                add(part, tag)
        if r["grp"] == "Events":  # "2005 Lake Tahoe Trip" also answers to "Lake Tahoe Trip"
            add(YEAR_RX.sub("", r["name"]), tag)
    for r in c.execute("SELECT name, aliases FROM people WHERE aliases IS NOT NULL AND aliases != ''"):
        tid = lib.tag_id("People", r["name"], create=False)
        if tid:
            for alias in r["aliases"].split(","):
                add(alias, {"id": tid, "grp": "People", "name": r["name"]})
    return vocab


def _look_up(vocab: dict[str, list[dict]], phrase: str) -> list[dict]:
    return (vocab.get(phrase) or vocab.get(" ".join(_singular(w) for w in phrase.split()))
            or vocab.get(_fold(phrase)) or [])


NAMES = ("People", "Pets")


def _tag_chip(cands: list[dict], phrase: str, spans: list) -> dict:
    """A word somebody uses as a tag. `whole`: a name, or a very short word, counts elsewhere only as a whole word
    ("Ann" isn't in "Anniversary"); anything else also where a word begins with it."""
    grps = sorted({t["grp"] for t in cands})
    return {"type": "tag", "tag_ids": [t["id"] for t in cands],
            "group": GROUP_LABEL.get(grps[0], "tag") if len(grps) == 1 else "tag",
            "label": cands[0]["name"].split("/")[-1] if len(cands) == 1 else phrase, "phrase": phrase,
            "name": any(g in NAMES for g in grps), "whole": any(g in NAMES for g in grps) or len(phrase) <= 3, "spans": spans}


def _birthday_at(words: list[str], i: int, vocab: dict[str, list[dict]]) -> dict | None:
    """Someone's birthday starting at this word: a name or nickname, perhaps a number, then "birthday"."""
    for end in range(i + 1, min(i + 8, len(words))):
        if words[end] not in ("birthday", "birthdays"):
            continue
        number, last = None, end
        m = ORDINAL_RX.match(words[end - 1])
        if end - 1 > i and (m or words[end - 1] in ORDINALS):
            number, last = int(m.group(1)) if m else ORDINALS[words[end - 1]], end - 1
        name = " ".join(words[i:last])
        # as typed first ("James birthday"), then without its ending ("Theo's", "James'")
        for typed in dict.fromkeys((name, name.removesuffix("'s"), name.removesuffix("'"))):
            people = [t for t in _look_up(vocab, typed) if t["grp"] == "People"]
            if people:
                return {"n": end + 1 - i, "people": people, "number": number, "typed": typed}
        return None
    return None


def _birthday_chip(lib: Library, found: dict, vocab: dict[str, list[dict]], phrase: str, number: int | None) -> dict:
    """The chip for "Theo's birthday". A birthday tag the family already uses counts too (not when a number was
    given: the tag doesn't say which birthday), and so does a tag called exactly what was typed."""
    c = lib.conn()
    people = found["people"]
    who = []
    for t in people:
        row = c.execute("SELECT birth_date FROM people WHERE name=? COLLATE NOCASE", (t["name"],)).fetchone()
        who.append({"tag_id": t["id"], "birth_date": row["birth_date"] if row and full_date(row["birth_date"]) else None})
    name = people[0]["name"] if len(people) == 1 else found["typed"]
    nth = f"{number}{_nth(number)} " if number is not None else ""
    chip = {"type": "birthday", "who": who, "number": number, "person": name, "phrase": found["typed"],
            "tag_ids": [t["id"] for t in vocab.get("birthday", [])] if number is None else [],
            "same_name_ids": [t["id"] for t in _look_up(vocab, phrase)], "label": f"{name}'s {nth}birthday"}
    if not any(w["birth_date"] for w in who):
        chip["missing_birth_date"] = True
        chip["label"] += " (add birth date)"
        if chip["tag_ids"]:  # photos of them already tagged birthday are the ones to show, as before
            where, args = _birthday_tagged(chip)
            chip["tagged_only"] = bool(c.execute(f"SELECT 1 FROM photos p WHERE {LIVE} AND {where} LIMIT 1", args).fetchone())
    return chip


def _nth(n: int) -> str:
    return "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")


# A word as _norm sees it, still in its place in the typed text (accents may be separate characters)
TYPED_WORD_RX = re.compile("(?:[^\\W_]|['\u2019\u0300-\u036f-])+")


def _typed_words(text: str) -> tuple[list[str], list[tuple[int, int]]]:
    """The words of _norm(text), and where each one stands in the text."""
    words, spans = [], []
    for m in TYPED_WORD_RX.finditer(text):
        for w in _norm(m.group(0)).split():
            words.append(w)
            spans.append(m.span())
    return words, spans


def _take(rx: re.Pattern, text: str) -> tuple[str, list[tuple[int, int]]]:
    """Blank out what matches, so every other word keeps its place. Returns the text and where the matches were."""
    spans = [m.span() for m in rx.finditer(text)]
    return rx.sub(lambda m: " " * len(m.group(0)), text), spans


def add_without(typed: str, chips: list[dict], stay=()) -> None:
    """Give each chip `without`: the typed search with that chip's words taken out, for the \u00d7 on it. The small words
    that led up to them go too: "Alex and Sam" without Sam is "Alex". Uses up the chips' `spans`.
    `stay`: where words stand that are no chip here but belong to the search."""
    spans = [ch.pop("spans") for ch in chips]
    needs = [ch.pop("needed_by", []) for ch in chips]  # an age goes with the person it is about
    for i, ch in enumerate(chips):
        cut = set(spans[i]) | set(needs[i])
        keep = sorted({s for k, own in enumerate(spans) if k != i for s in own} - cut | set(stay))
        out, at = "", None
        for start, end in keep:
            if at is not None:
                gone = max((e for b, e in cut if at <= b < start), default=None)
                out += typed[at:start] if gone is None else (typed[gone:start] or " ")
            out += typed[start:end]
            at = end
        ch["without"] = " ".join(out.split())


def parse_query(lib: Library, q: str, correct: bool = False, typed: str | None = None,
                stay=()) -> list[dict]:
    """Split a search into chips. Each chip is one condition; all chips must match.

    Words are taken as typed. With correct=True, an unknown word that looks like a typo of a known
    name or tag is replaced (used only to build a "did you mean" suggestion, never applied silently).
    `typed` is the text in the search box when q is that text with something blanked out (videos.py), and `stay`
    says where that was."""
    chips: list[dict] = []
    if not q or not q.strip():
        return chips
    quoted_at: dict[str, list] = {}
    for m in QUOTED_RX.finditer(q):
        quoted_at.setdefault(" ".join(m.group(1).split()), []).append(m.span())
    quoted = list(quoted_at)
    for phrase in filter(None, quoted):
        chips.append({"type": "exact", "text": phrase, "label": f"\u201c{phrase}\u201d", "spans": quoted_at[phrase]})
    text, _ = _take(QUOTED_RX, q)
    vocab = _vocabulary(lib)
    people_names = {
        _norm(r["name"]): r["name"] for r in lib.conn().execute("SELECT name FROM tags WHERE grp='People'")
    }

    quoted_people = [people_names[_norm(p)] for p in quoted if _norm(p) in people_names]

    # a tag's whole name with a year or such a word in it ("Class of 1985", "Favorite cabin") is that name
    whole, whole_at = _typed_words(text)
    if len(whole) > 1 and not VIDEO_RX.search(text) and any(
            rx.search(text) for rx in (DATE_RX, YEAR_RX, DECADE_RX, AGE_RX, AGE_AFTER_RX, BLURRY_RX, FAVORITE_RX)):
        name = " ".join(whole)
        cands = [t for t in _look_up(vocab, name) if _fold(_norm(t["name"])) == _fold(name)]
        if cands:
            chips.append(_tag_chip(cands, name, whole_at))
            add_without(q if typed is None else typed, chips, stay)
            return chips

    # ages: "Alex when he was 10", "Alex at 10", "Alex age 10", "Alex 10 years old"
    age, age_at = None, []
    m = AGE_RX.search(text) or AGE_AFTER_RX.search(text)
    if m:
        before = _norm(text[: m.start()]).split()
        if quoted_people or any(w in people_names or " ".join(before[-2:]) in people_names or w in vocab for w in before[-3:]):
            age = int(m.group(1))
            age_at = [m.span()]
            text = text[: m.start()] + " " * len(m.group(0)) + text[m.end():]

    # whole dates and months, then year ranges, decades and single years
    def date_chip(m: re.Match) -> str:
        from .datefix import describe_typed, parse_typed_date

        try:
            day = parse_typed_date(m.group(0))
            if not 1850 <= int(day[:4]) < 2050:
                raise ValueError(day)
        except ValueError:
            return m.group(0)
        chips.append({"type": "date", "from_date": day, "to_date": _after(day), "typed": m.group(0),
                      "label": describe_typed(day), "spans": [m.span()]})
        return " " * len(m.group(0))

    text = DATE_RX.sub(date_chip, text)
    for m in list(YEAR_RANGE_RX.finditer(text)):
        chips.append({"type": "years", "from": int(m.group(1)), "to": int(m.group(2)),
                      "label": f"{m.group(1)}–{m.group(2)}", "spans": [m.span()]})
    text, _ = _take(YEAR_RANGE_RX, text)
    for m in list(DECADE_RX.finditer(text)):
        if m.group(1):
            start = int(m.group(1) + m.group(2) + "0")
        else:
            d = int(m.group(3))
            start = (1900 if d >= 3 else 2000) + d * 10
        chips.append({"type": "years", "from": start, "to": start + 9, "label": f"{start}s", "spans": [m.span()]})
    text, _ = _take(DECADE_RX, text)
    for m in list(YEAR_RX.finditer(text)):
        y = int(m.group(1))
        chips.append({"type": "years", "from": y, "to": y, "label": str(y), "spans": [m.span()]})
    text, _ = _take(YEAR_RX, text)

    # "blurry photos from 2005": the sharpness score, not a tag
    for rx, chip in ((BLURRY_RX, {"type": "blurry", "label": "Blurry"}),
                     (SHOTS_RX, {"type": "shots", "label": "Screenshots"}),
                     (LIVE_RX, {"type": "live", "label": "Live Photos"}),
                     (FAVORITE_RX, {"type": "priority", "level": 1, "label": "Favorites"}),
                     (VIDEO_RX, {"type": "kind", "kind": "video", "label": "Videos"})):
        if chip["type"] in ("blurry", "priority") and any(
                t["grp"] in NAMES for m in rx.finditer(text) for t in _look_up(vocab, _norm(m.group(0)))):
            continue  # a cat called Fuzzy
        text, at = _take(rx, text)
        if at:
            chips.append({**chip, "spans": at})

    words, word_at = _typed_words(text)
    i = 0
    leftovers: list[str] = []
    left_at: list[tuple[int, int]] = []
    while i < len(words):
        matched = False
        birthday = _birthday_at(words, i, vocab)
        for n in range(max(min(6, len(words) - i), birthday["n"] if birthday else 0), 0, -1):
            phrase = " ".join(words[i : i + n])
            if birthday and n == birthday["n"]:  # a longer tag ("Theo's birthday party") was tried first
                number, at = birthday["number"], word_at[i : i + n]
                if number is None and age is not None:  # "Theo birthday when he turned 2"
                    number, age = age, None
                    at = at + age_at
                chips.append({**_birthday_chip(lib, birthday, vocab, phrase, number), "spans": at})
                i += n
                matched = True
                break
            if n == 1 and phrase in STOPWORDS:
                break
            cands = _look_up(vocab, phrase)
            if cands:
                chips.append(_tag_chip(cands, phrase, word_at[i : i + n]))
                i += n
                matched = True
                break
        if not matched:
            w = words[i]
            if w not in STOPWORDS:
                close = None
                if correct and len(w) >= 4 and not w.isdigit():  # a likely typo of a known name or tag: "megna" -> "megan"
                    singles = [k for k in vocab if " " not in k and len(k) >= 4]
                    close = closest(w, singles)
                    # or of a word inside a longer name ("taheo" -> "tahoe" in "Lake Tahoe Trip")
                    part = None if close else closest(w, {x for k in vocab for x in k.split() if len(x) >= 4})
                    if part:
                        chips.append({"type": "text", "text": part, "label": part, "corrected_from": w, "spans": [word_at[i]]})
                        i += 1
                        continue
                if close:
                    cands = vocab[close]
                    grps = sorted({t["grp"] for t in cands})
                    chips.append({"type": "tag", "tag_ids": [t["id"] for t in cands],
                                  "group": GROUP_LABEL.get(grps[0], "tag") if len(grps) == 1 else "tag",
                                  "label": cands[0]["name"].split("/")[-1], "phrase": w, "corrected_from": w,
                                  "spans": [word_at[i]]})
                else:
                    leftovers.append(w)
                    left_at.append(word_at[i])
            i += 1

    if not chips and not leftovers and age is None:
        said = [(w, at) for w, at in zip(words, word_at) if w in SMALL_BUT_SAID]
        leftovers, left_at = [w for w, _ in said], [at for _, at in said]

    if age is not None:
        person_chips = [ch for ch in chips if ch["type"] == "tag" and ch["group"] == "person"]
        about = person_chips[:1]
        if not person_chips and quoted_people:  # "Alex" in quotes, when he was 10
            about = [ch for ch in chips if ch["type"] == "exact" and _norm(ch["text"]) == _norm(quoted_people[0])]
            person_chips = [{"tag_ids": [lib.tag_id("People", quoted_people[0], create=False)], "label": quoted_people[0]}]
        if person_chips:
            pc = person_chips[0]
            row = lib.conn().execute(
                "SELECT p.name, p.birth_date FROM people p JOIN tags t ON t.name = p.name COLLATE NOCASE"
                " WHERE t.id IN (%s)" % ",".join("?" * len(pc["tag_ids"])), pc["tag_ids"]
            ).fetchone()
            chip = {"type": "age", "age": age, "person": pc["label"], "label": f"{pc['label']} age {age}", "spans": age_at}
            for ch in about:
                ch["needed_by"] = age_at
            if row and row["birth_date"]:
                chip.update(_age_range(row["birth_date"], age))
            else:
                chip["missing_birth_date"] = True
                chip["label"] += " (add birth date)"
            chips.append(chip)

    if leftovers:
        chips.append({"type": "text", "text": " ".join(leftovers), "label": " ".join(leftovers), "spans": left_at})
    add_without(q if typed is None else typed, chips, stay)
    return chips


# "July 2005", "July 4 2005", "summer 2014": a month or season is also when the photo was taken, not only a word
# in its folder's name. Dates that are only a guess (a folder's year is stored as January 1) don't count.
MONTH_WORDS = {name: (i + 1,) for i, name in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november",
     "december"])}
MONTH_WORDS.update({"spring": (3, 4, 5), "summer": (6, 7, 8), "fall": (9, 10, 11), "autumn": (9, 10, 11),
                    "winter": (12, 1, 2)})
DAY_RX = re.compile(r"(\d{1,2})(?:st|nd|rd|th)?$")
SURE_DATE = "p.taken_at IS NOT NULL AND COALESCE(p.date_source, '') NOT IN ('folder','suspect','file')"


# "christmas" is a day as well as a word: photos taken then are found without a tag
HOLIDAYS = {"christmas": ("12-24", "12-25"), "xmas": ("12-24", "12-25"), "halloween": ("10-31",),
            "new year": ("12-31", "01-01"), "new years": ("12-31", "01-01"), "new years eve": ("12-31",), "new years day": ("01-01",),
            "july 4th": ("07-04",), "4th of july": ("07-04",), "fourth of july": ("07-04",)}
# the fourth Thursday of November and the weekend after it
THANKSGIVING = ("(strftime('%m-%d', {d}, '-3 days', 'weekday 4') BETWEEN '11-22' AND '11-28'"
                " AND date({d}, '-3 days', 'weekday 4') <= {d})")


def _holiday(name: str) -> str | None:
    """SQL for "this day is that holiday", with {d} for the day, or None for any other word."""
    name = re.sub(r"['\u2019]", "", name).lower().strip()
    if name == "thanksgiving":
        return THANKSGIVING
    days = HOLIDAYS.get(name)
    return "substr({d},6,5) IN (%s)" % ",".join(f"'{d}'" for d in days) if days else None


def _holiday_at(words: list[str], i: int) -> tuple[int, str] | None:
    """The holiday that starts at this word and how many words it takes ("new years eve")."""
    for n in (3, 2, 1):
        sql = _holiday(" ".join(words[i:i + n])) if i + n <= len(words) else None
        if sql:
            return n, sql
    return None


def _also_on(cond: str, args: list) -> tuple[str, list]:
    """The same test on the other days of a photo that has more than one (`photo_dates`). `cond` is about `day`."""
    return f"p.id IN (SELECT photo_id FROM photo_dates WHERE {cond})", args


def _between(lib: Library, lo: str, hi: str) -> tuple[str, list]:
    """Taken from `lo` up to `hi`. The second half is only asked when there is something in it, so the date index keeps answering."""
    main = "p.taken_at >= ? AND p.taken_at < ?"
    if not lib.conn().execute("SELECT 1 FROM photo_dates WHERE day >= ? AND day < ? LIMIT 1", (lo, hi)).fetchone():
        return main, [lo, hi]
    more, margs = _also_on("day >= ? AND day < ?", [lo, hi])
    return f"(({main}) OR {more})", [lo, hi, *margs]


def years_picked(lib: Library, text: str) -> tuple[str, list]:
    """The Year list: "1996", several ("1996,1998") and "none" for photos without a date."""
    picked = [y.strip() for y in text.split(",")]
    years = sorted({int(y) for y in picked if re.fullmatch(r"\d{4}", y)})
    parts, args = ["p.taken_at IS NULL"] if "none" in picked else [], []
    first = 0
    for n, y in enumerate(years):
        if n + 1 == len(years) or years[n + 1] != y + 1:  # years in a row are one range, which the date index answers
            sql, more = _between(lib, f"{years[first]:04d}", f"{y + 1:04d}")
            parts.append(sql)
            args += more
            first = n + 1
    return "(" + (" OR ".join(parts) or "0") + ")", args


def _on(cut: str, values: list) -> tuple[str, list]:
    """A sure date, main or other, whose month ("6,2") or month and day ("6,5") is one of these."""
    qs = ",".join("?" * len(values))
    more, margs = _also_on(f"substr(day,{cut}) IN ({qs})", values)
    return f"(({SURE_DATE} AND substr(p.taken_at,{cut}) IN ({qs})) OR {more})", [*values, *margs]


def _text_parts(text: str) -> list[tuple[str, str | None, list]]:
    """The words of a text chip, each with the SQL for when it was taken if it names a month or season.
    A day next to its month ("july 4", "4th july") goes with it."""
    words = text.split()
    out, i = [], 0

    def day(k):
        m = DAY_RX.match(words[k]) if 0 <= k < len(words) else None
        return int(m.group(1)) if m and 1 <= int(m.group(1)) <= 31 else None

    while i < len(words):
        w = words[i]
        months = MONTH_WORDS.get(w)
        if months and len(months) == 1 and day(i + 1):
            out.append((f"{w} {words[i + 1]}", *_on("6,5", [f"{months[0]:02d}-{day(i + 1):02d}"])))
            i += 2
        elif day(i) and len(MONTH_WORDS.get(words[i + 1] if i + 1 < len(words) else "", ())) == 1:
            m = MONTH_WORDS[words[i + 1]][0]
            out.append((f"{w} {words[i + 1]}", *_on("6,5", [f"{m:02d}-{day(i):02d}"])))
            i += 2
        elif months:
            out.append((w, *_on("6,2", [f"{m:02d}" for m in months])))
            i += 1
        elif holiday := _holiday_at(words, i):
            n, sql = holiday
            more, _ = _also_on(sql.format(d="day"), [])
            out.append((" ".join(words[i:i + n]), f"(({SURE_DATE} AND {sql.format(d='substr(p.taken_at,1,10)')}) OR {more})", []))
            i += n
        else:
            out.append((w, None, []))
            i += 1
    return out


def _age_range(birth: str, age: int) -> dict:
    parts = [int(x) for x in re.findall(r"\d+", birth)[:3]]
    y = parts[0]
    mo = parts[1] if len(parts) > 1 else 1
    d = parts[2] if len(parts) > 2 else 1
    try:
        start = date(y + age, mo, d)
    except ValueError:
        start = date(y + age, mo, 28)
    try:
        end = date(y + age + 1, mo, d)
    except ValueError:
        end = date(y + age + 1, mo, 28)
    return {"from_date": start.isoformat(), "to_date": end.isoformat()}


def _after(day: str) -> str:
    """The first day after "2005", "2005-07" or "2005-07-04", to compare dates with."""
    parts = [int(x) for x in day.split("-")]
    if len(parts) == 3:
        return (date(*parts) + timedelta(days=1)).isoformat()
    if len(parts) == 2:
        return f"{parts[0] + parts[1] // 12:04d}-{parts[1] % 12 + 1:02d}"
    return f"{parts[0] + 1:04d}"


def full_date(d: str | None) -> bool:
    """A birth date with its month and day, not just a year."""
    try:
        return bool(re.fullmatch(r"\d{4}-\d\d-\d\d", d or "") and date.fromisoformat(d))
    except ValueError:
        return False


def _tagged(ids: list[int]) -> str:
    return f"p.id IN (SELECT photo_id FROM photo_tags WHERE status!='rejected' AND tag_id IN ({','.join('?' * len(ids))}))"


def place_tag_ids(lib: Library, name: str) -> list[int]:
    """The Places tags that mean this place: its name anywhere in the tag, so "USA/Maine/Cabin" is the Cabin too."""
    want = f"/{name.strip().strip('/')}/".casefold()
    if want == "//":
        return []
    return [r["id"] for r in lib.conn().execute("SELECT id, name FROM tags WHERE grp='Places'")
            if want in f"/{r['name']}/".casefold()]


def place_count(lib: Library, name: str) -> int:
    """How many photos and videos the place's link opens (never the list in known-places.json: that only has the ones
    named by hand on this drive)."""
    where, args = build_where(lib, {"place": [name]}, [])
    return lib.conn().execute(f"SELECT COUNT(*) FROM photos p WHERE {where}" + without(("document",)), args).fetchone()[0]


def _birthday_tagged(ch: dict) -> tuple[str, list]:
    who = [w["tag_id"] for w in ch["who"]]
    return f"({_tagged(who)} AND {_tagged(ch['tag_ids'])})", who + ch["tag_ids"]


def _birthday_sql(ch: dict) -> tuple[str, list]:
    """Photos of the person with a sure date within three days of their birthday, in any year or the one asked for."""
    parts, args = [], []
    for w in ch["who"]:
        if w["birth_date"]:
            born = int(w["birth_date"][:4])
            ages = [ch["number"]] if ch["number"] is not None else range(max(0, date.today().year - born) + 2)
            days = []
            args.append(w["tag_id"])
            for age in ages:
                day = date.fromisoformat(_age_range(w["birth_date"], age)["from_date"])
                days.append("(p.taken_at >= ? AND p.taken_at < ?)")
                args += [(day - timedelta(days=BIRTHDAY_DAYS)).isoformat(), (day + timedelta(days=BIRTHDAY_DAYS + 1)).isoformat()]
            parts.append(f"({_tagged([w['tag_id']])} AND {SURE_DATE} AND ({' OR '.join(days)}))")
    if ch.get("missing_birth_date") and not ch.get("tagged_only"):  # nothing to go by yet: all of their photos
        who = [w["tag_id"] for w in ch["who"]]
        parts.append(_tagged(who))
        args += who
    elif ch["tag_ids"]:
        sql, targs = _birthday_tagged(ch)
        parts.append(sql)
        args += targs
    if ch["same_name_ids"]:
        parts.append(_tagged(ch["same_name_ids"]))
        args += ch["same_name_ids"]
    return "(" + " OR ".join(parts) + ")", args


def _exact_sql(phrase: str) -> tuple[str, list]:
    """Photos where a name, place, event, story or spoken line has exactly this phrase. LIKE rules out most rows
    quickly (loosely: it only knows a-z, so anything else is a wildcard); has_phrase decides."""
    like = "%" + re.sub(r"[^A-Za-z0-9.,()&+-]+", "%", phrase) + "%"

    def has(*columns: str) -> str:
        return "(" + " OR ".join(f"({col} LIKE ? AND has_phrase({col}, ?))" for col in columns) + ")"

    sql = (
        f"({has('p.path')}"
        " OR p.id IN (SELECT pt.photo_id FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id"
        " LEFT JOIN people pe ON t.grp='People' AND pe.name=t.name COLLATE NOCASE"
        f" WHERE pt.status!='rejected' AND {has('t.name', 'pe.aliases')})"
        f" OR p.event_id IN (SELECT id FROM events WHERE {has('name', 'place')})"
        f" OR p.path IN (SELECT target_key FROM stories WHERE target='photo' AND {has('body', 'title')})"
        f" OR CAST(p.event_id AS TEXT) IN (SELECT target_key FROM stories WHERE target='event' AND {has('body', 'title')})"
        f" OR p.id IN (SELECT photo_id FROM transcript_segments WHERE {has('text')}))"
    )
    return sql, [like, phrase] * (sql.count("?") // 2)


def _ways(words: str, how: str) -> list[tuple[str, str]]:
    """What to look for: the words as typed, and the singular as a whole word ("canoes" finds "canoe trip")."""
    one = " ".join(w if "'" in w else _singular(w) for w in words.split())
    if how == "part" and not words.isascii() and _fold(words).isascii():
        how = "start"  # somebody who types accents means that word: "été" isn't in "letter"
    return [(words, how)] + ([(one, "word")] if one != words else [])


def _col_says(col: str, ways: list[tuple[str, str]]) -> tuple[str, list]:
    """SQL for says() on a long list. LIKE rules out most rows quickly; it only knows a-z, so a text with other letters
    always gets the real look."""
    out, args = [], []
    for words, how in ways:
        like = "%" + "%".join(re.sub(r"[^a-z0-9%]", "_", w.replace("'", "")) for w in words.split()) + "%"
        plain = f"replace(replace({col},'-',''),'''','') LIKE ?"
        other = f"{col} GLOB '*[^ -~]*'"
        if not _fold(words).isascii():
            out.append(f"says({col}, ?, ?)")
            args += [words, how]
        elif how == "part" and " " not in words:
            out.append(f"({plain} OR ({other} AND says({col}, ?, ?)))")
            args += [_fold(like), words, how]
        else:
            out.append(f"(({plain} OR {other}) AND says({col}, ?, ?))")
            args += [_fold(like), words, how]
    return "(" + " OR ".join(out) + ")", args


def _said(lib: Library, words: str, how: str, tag_ids=(), spoken: bool = True) -> dict[str, tuple[str, list]]:
    """Every place where a photo can say these words, each with its SQL: tags (nicknames and how somebody is related
    too), folder and file name, event, story, camera, and what is said in a video. `tag_ids` count as well."""
    c = lib.conn()
    ways = _ways(words, how)

    def has(*texts) -> bool:
        return any(says(t, w, h) for t in texts for w, h in ways)

    ids = set(tag_ids) | {r["id"] for r in c.execute("SELECT id, name FROM tags") if has(r["name"])}
    ids |= {r["id"] for r in c.execute(
        "SELECT t.id, pe.aliases, pe.relation, pe.known_from FROM people pe JOIN tags t ON t.grp='People' AND t.name=pe.name COLLATE NOCASE")
        if has(r["aliases"], r["relation"], r["known_from"])}
    out: dict[str, tuple[str, list]] = {}
    if ids:
        out["tags"] = ("p.id IN (SELECT photo_id FROM photo_tags WHERE status!='rejected' AND tag_id IN"
                       " (SELECT value FROM json_each(?)))", [json.dumps(sorted(ids))])
    out["names"] = _col_says("p.path", ways)
    name, nargs = _col_says("name", ways)
    place, pargs = _col_says("place", ways)
    out["events"] = (f"p.event_id IN (SELECT id FROM events WHERE {name} OR {place})", nargs + pargs)
    body, bargs = _col_says("body", ways)
    title, targs = _col_says("title", ways)
    out["stories"] = (f"(p.path IN (SELECT target_key FROM stories WHERE target='photo' AND ({body} OR {title}))"
                      f" OR CAST(p.event_id AS TEXT) IN (SELECT target_key FROM stories WHERE target='event' AND ({body} OR {title})))",
                      (bargs + targs) * 2)
    make, margs = _col_says("COALESCE(p.camera_make,'') || ' ' || COALESCE(p.camera_model,'')", ways)
    out["camera"] = (make, margs)
    if spoken:
        text, sargs = _col_says("text", ways)
        out["said"] = (f"p.id IN (SELECT photo_id FROM transcript_segments WHERE {text})", sargs)
    return out


def _any_of(parts) -> tuple[str, list]:
    parts = list(parts)
    return "(" + " OR ".join(sql for sql, _ in parts) + ")", [a for _, args in parts for a in args]


def _chip_said(lib: Library, ch: dict) -> dict[str, tuple[str, list]]:
    """Where the word of a tag chip counts. Names aren't looked for in speech ("Will", "May" are said all the time)."""
    return _said(lib, ch.get("phrase") or ch["label"], "word" if ch.get("whole") else "start", ch["tag_ids"], spoken=not ch.get("name"))


def _tag_sql(lib: Library, ch: dict) -> tuple[str, list]:
    """Photos with the tag, or with its word anywhere else, unless somebody said the tag is wrong for the photo."""
    more, args = _any_of(_chip_said(lib, ch).values())
    ids = ch["tag_ids"]
    no = f"p.id IN (SELECT photo_id FROM photo_tags WHERE status='rejected' AND tag_id IN ({','.join('?' * len(ids))}))"
    return f"({_tagged(ids)} OR ({more} AND NOT {no}))", [*ids, *args, *ids]


def _years_sql(lib: Library, ch: dict) -> tuple[str, list]:
    """Taken in these years; or the year (or "1990s") is in a tag or the event's name, or in the folder of a photo without a sure date."""
    sql, args = _between(lib, f"{ch['from']:04d}", f"{ch['to'] + 1:04d}")
    said = str(ch["from"]) if ch["from"] == ch["to"] else ch["label"] if ch["label"].endswith("0s") else None
    if not said:
        return sql, args
    c = lib.conn()
    parts = [(sql, args)]
    ids = [r["id"] for r in c.execute("SELECT id, name FROM tags WHERE name LIKE ?", (f"%{said}%",)) if says(r["name"], said, "word")]
    if ids:
        parts.append((_tagged(ids), ids))
    ids = [r["id"] for r in c.execute("SELECT id, name FROM events WHERE name LIKE ?", (f"%{said}%",)) if says(r["name"], said, "word")]
    if ids:
        parts.append((f"p.event_id IN ({','.join('?' * len(ids))})", ids))
    unsure = f"(NOT ({SURE_DATE}) AND p.folder LIKE ? AND says(p.folder, ?, 'word'))"
    if c.execute(f"SELECT 1 FROM photos p WHERE {unsure} LIMIT 1", (f"%{said}%", said)).fetchone():
        parts.append((unsure, [f"%{said}%", said]))
    return _any_of(parts) if len(parts) > 1 else (sql, args)  # only the date: its index answers


LIVE = "p.status NOT IN ('missing','archived')"  # archived photos only show on the Archive page


def build_where(lib: Library, params: dict, chips: list[dict]) -> tuple[str, list]:
    where = [LIVE]
    args: list = []
    for ch in chips:
        if ch["type"] == "tag":
            tagged, targs = _tag_sql(lib, ch)
            args.extend(targs)
            holiday = _holiday(ch.get("phrase") or "") or _holiday(ch.get("label") or "")
            if holiday:  # an album page with December 25 among its days belongs to Christmas, whatever its main date is
                more, _ = _also_on(holiday.format(d="day"), [])
                main = f"({SURE_DATE} AND {holiday.format(d='substr(p.taken_at,1,10)')} AND p.id IN (SELECT photo_id FROM photo_dates))"
                tagged = f"({tagged} OR {more} OR {main})"
            where.append(tagged)
        elif ch["type"] == "years":
            sql, dargs = _years_sql(lib, ch)
            where.append(sql)
            args.extend(dargs)
        elif ch["type"] == "date":  # or written in the folder's or file's name
            sql, dargs = _between(lib, ch["from_date"], ch["to_date"])
            where.append(f"({sql} OR p.path LIKE ?)")
            args.extend([*dargs, f"%{ch['typed']}%"])
        elif ch["type"] == "age" and ch.get("from_date"):
            where.append("p.taken_at >= ? AND p.taken_at < ?")
            args.extend([ch["from_date"], ch["to_date"]])
        elif ch["type"] == "birthday":
            sql, bargs = _birthday_sql(ch)
            where.append(sql)
            args.extend(bargs)
        elif ch["type"] == "blurry":
            from .blur import blurry_sql

            where.append(blurry_sql())
        elif ch["type"] == "shots":
            from .screenshots import sure_sql

            where.append(sure_sql())
        elif ch["type"] == "kind":
            where.append("p.kind = ?")
            args.append(ch["kind"])
        elif ch["type"] == "live":
            where.append("p.live = 1")
        elif ch["type"] == "priority":
            where.append("p.priority = ?")
            args.append(int(ch["level"]))
        elif ch["type"] == "exact":
            sql, eargs = _exact_sql(ch["text"])
            where.append(sql)
            args.extend(eargs)
        elif ch["type"] == "text":
            for w, taken, targs in _text_parts(ch["text"]):
                sql, wargs = _any_of(_said(lib, w, "part").values())
                where.append(f"({sql} OR {taken})" if taken else sql)
                args.extend(wargs + targs)

    # sidebar filters
    for tid in params.get("tag", []):
        where.append("p.id IN (SELECT photo_id FROM photo_tags WHERE status!='rejected' AND tag_id=?)")
        args.append(int(tid))
    if params.get("place"):  # one of the family's places, opened from People › Places
        ids = place_tag_ids(lib, params["place"][0])
        where.append(_tagged(ids) if ids else "0")
        args.extend(ids)
    if params.get("spot"):  # a picture on the map of People › Places, or "none": the photos without a place
        from . import photomap

        where.append("p.id IN (SELECT value FROM json_each(?))")
        args.append(json.dumps(photomap.members(lib, params["spot"][0])))
    if params.get("person"):  # one person's or pet's photos, opened from the People page
        where.append("p.id IN (SELECT pt.photo_id FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id WHERE pt.status!='rejected'"
                     " AND t.grp IN ('People','Pets') AND t.name=? COLLATE NOCASE)")
        args.append(params["person"][0])
    if params.get("year"):
        sql, dargs = years_picked(lib, params["year"][0])
        where.append(sql)
        args.extend(dargs)
    if params.get("kind"):
        where.append("p.kind = ?")
        args.append(params["kind"][0])
    if params.get("camera"):
        where.append("COALESCE(p.camera_model, '') = ?")
        args.append(params["camera"][0])
    if params.get("infolder"):  # one folder of the drive, without the ones inside it (Manage › Folders)
        where.append("p.folder IN (SELECT DISTINCT folder FROM photos WHERE folder = ? COLLATE NOCASE)")
        args.append(params["infolder"][0].strip("/"))
    if params.get("label"):  # what the folder it's in is for
        from . import ownfolders

        sql, largs = ownfolders.where(lib, params["label"][0])
        where.append(sql)
        args.extend(largs)
    if params.get("somebody"):  # is there somebody in it? Photos nobody looked at yet are in neither (the page says how many)
        from . import bestshot

        c = lib.conn()
        bestshot.ensure_schema(c)
        want = {"no": bestshot.NO, "yes": bestshot.YES, "maybe": bestshot.MAYBE}.get(params["somebody"][0], bestshot.NOT_YET)
        seen = " AND p.id IN (SELECT photo_id FROM people_hint)" if want == bestshot.NO else ""  # never a guess of an app that can't look
        where.append(f"p.kind='photo' AND {bestshot.level_sql(c)} = {want}{seen}")
    if params.get("folder"):
        f = params["folder"][0]
        where.append("(p.folder = ? OR substr(p.folder, 1, ?) = ?)")
        args.extend([f, len(f) + 1, f + "/"])
    if params.get("since"):  # what the last import added (its finish screen)
        where.append("p.added_at >= ?")
        args.append(params["since"][0])
    if params.get("event"):
        where.append("p.event_id = ?")
        args.append(int(params["event"][0]))
    if params.get("uncertain"):
        where.append("p.date_source IN ('folder','suspect','file')")
    if params.get("untagged"):
        where.append("p.id NOT IN (SELECT photo_id FROM photo_tags WHERE status!='rejected')")
    if params.get("blurry"):
        from .blur import blurry_sql

        where.append(blurry_sql())
    if params.get("shots"):
        from .screenshots import sure_sql

        where.append(sure_sql())
    if params.get("gps"):
        where.append("p.lat IS NOT NULL")
    if (params.get("priority") or [""])[0] in PRIORITY:
        where.append("p.priority = ?")
        args.append(PRIORITY[params["priority"][0]])
    if params.get("dupes"):
        where.append("p.quick_hash IN (SELECT quick_hash FROM photos WHERE status NOT IN ('missing','archived')"
                     " GROUP BY quick_hash HAVING COUNT(*) > 1)")
    if params.get("status"):
        where[0] = "p.status = ?"
        args.insert(0, params["status"][0])
    if params.get("leaving"):
        sql, ids = not_leaving(params["leaving"])
        where.append(sql)
        args += ids
    return " AND ".join(where), args


def not_leaving(ids) -> tuple[str, list]:
    """Leaves out photos that are being deleted or archived right now (`server._leaving`), so a page is filled with the ones after them."""
    return ("p.id NOT IN (SELECT value FROM json_each(?))", [json.dumps(sorted(ids))]) if ids else ("1", [])


def hide_kinds(params: dict, chips: list[dict]) -> tuple[str, ...]:
    """The Photos tab leaves videos and documents out (they have their own tabs) unless they are asked for. Videos: any search
    words (the page leaves `novideo` out), a Videos chip ("videos of Alex"), the Videos type in the sidebar, or the family
    turned "Show videos here too" on. Documents (`nodocs`): only the type, and the page says how many match."""
    if params.get("kind") or any(ch["type"] == "kind" for ch in chips):
        return ()
    return tuple(k for flag, k in (("novideo", "video"), ("nodocs", "document")) if params.get(flag))


def without(kinds: tuple[str, ...]) -> str:
    return "".join(f" AND p.kind != '{k}'" for k in kinds)


def _with_other_years(c, where: str, args: list, years: list[dict]) -> list[dict]:
    """A photo with days in two years counts in both, as picking the year finds it in both."""
    if not c.execute("SELECT 1 FROM photo_dates LIMIT 1").fetchone():
        return years
    by = {y["y"]: y for y in years}
    for r in c.execute("SELECT substr(d.day,1,4) y, COUNT(DISTINCT d.photo_id) n FROM photo_dates d JOIN photos p ON p.id=d.photo_id"
                       f" WHERE {where} AND substr(COALESCE(p.taken_at,''),1,4)!=substr(d.day,1,4) GROUP BY 1", args):
        by.setdefault(r["y"], {"y": r["y"], "n": 0, "unsure": 0})["n"] += r["n"]
    return sorted(by.values(), key=lambda y: y["y"], reverse=True)


def _years(c, where: str, args: list) -> tuple[list[dict], int]:
    """How many photos each year has, the newest first, and how many have no date."""
    years = c.execute(
        f"SELECT substr(p.taken_at,1,4) y, COUNT(*) n, SUM(p.date_source IN ('folder','suspect','file')) unsure"
        f" FROM photos p WHERE {where} AND p.taken_at IS NOT NULL GROUP BY y ORDER BY y DESC", args).fetchall()
    undated = c.execute(f"SELECT COUNT(*) FROM photos p WHERE {where} AND p.taken_at IS NULL", args).fetchone()[0]
    return _with_other_years(c, where, args, [dict(r) for r in years]), undated


def _narrow(c, where: str, args: list) -> tuple[str, list]:
    """A search with sub-queries (words, tags) is worked out once into a temporary list of photo ids, so the
    count, the page and every sidebar count don't each search the whole catalog again."""
    if "SELECT" not in where:
        return where, args  # plain column tests: the indexes answer these directly
    was_open = c.in_transaction
    c.execute("CREATE TEMP TABLE IF NOT EXISTS search_hits(id INTEGER PRIMARY KEY)")
    c.execute("DELETE FROM temp.search_hits")
    c.execute(f"INSERT INTO temp.search_hits SELECT p.id FROM photos p WHERE {where}", args)
    if not was_open and c.in_transaction:
        c.commit()  # only the temporary table changed; don't hold a read lock on the catalog
    return "p.id IN (SELECT id FROM temp.search_hits)", []


def find_photos(lib: Library, params: dict) -> dict:
    q = (params.get("q") or [""])[0]
    chips = parse_query(lib, q)
    where, args = build_where(lib, params, chips)
    order = "ASC" if (params.get("order") or ["desc"])[0] == "asc" else "DESC"
    if params.get("dupes"):
        order_sql = f"p.quick_hash, p.taken_at {order}"
    else:
        order_sql = sort_sql(params, q)
    limit = max(1, min(int((params.get("limit") or ["300"])[0]), 1000))  # -1 would mean no limit to SQLite
    offset = max(0, int((params.get("offset") or ["0"])[0]))
    c = lib.conn()
    where, args = _narrow(c, where, args)
    where += without(hide_kinds(params, chips))
    if params.get("ids"):  # "Select all": every photo of this list, also the ones the page hasn't loaded
        return {"ids": [r[0] for r in c.execute(f"SELECT p.id FROM photos p WHERE {where}", args)]}
    total = c.execute(f"SELECT COUNT(*) FROM photos p WHERE {where}", args).fetchone()[0]
    rows = c.execute(
        f"SELECT p.id, p.path, p.filename, p.kind, p.taken_at, p.date_source, p.width, p.height, p.thumb,"
        f" p.status, p.view_turns, p.priority, p.live FROM photos p WHERE {where} ORDER BY {order_sql} LIMIT ? OFFSET ?",
        args + [limit, offset],
    ).fetchall()
    out = {"total": total, "offset": offset, "items": [dict(r) for r in rows], "chips": chips}
    if total and offset == 0 and len(chips) == 1:
        out["found"] = _found(lib, chips[0], where, args)
    persons = [ch for ch in chips if ch["type"] == "tag" and ch.get("group") == "person"]
    if len(persons) >= 2:
        some = _people_some(lib, params, chips, persons)
        rest = some.pop("_rest")
        some["all"] = total
        out["people"] = some
        # nobody's in a photo with all of them (or the family asked): photos with the most of them first
        if (total == 0 or (params.get("people") or [""])[0] == "any") and some["total"]:
            out.update(_people_ranked(lib, params, rest, persons, some, limit, offset, order))
            out["people"]["mode"] = "some"
            return out
    if total == 0 and q.strip() and offset == 0:
        out["did_you_mean"] = suggest(lib, params, q)
    return out


FOUND_TAGS = 6


def _found(lib: Library, ch: dict, where: str, args: list) -> dict | None:
    """Where the one word that was searched turned up: the tags, each to narrow the search down to, and how many photos
    have it in a name, event, story ... None when there is nothing to tell apart. A photo can count in several."""
    if ch["type"] == "tag":
        parts = _chip_said(lib, ch)
    elif ch["type"] == "text" and len(ch["text"].split()) == 1:
        parts = _said(lib, ch["text"], "part")
    else:
        return None
    c = lib.conn()
    out: dict = {"tags": []}
    tagged = parts.pop("tags", None)
    if tagged:
        out["tags"] = [dict(r) for r in c.execute(
            "SELECT t.id, t.grp, t.name, COUNT(*) n FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id JOIN photos p ON p.id=pt.photo_id"
            f" WHERE pt.status!='rejected' AND pt.tag_id IN (SELECT value FROM json_each(?)) AND {where}"
            " GROUP BY t.id ORDER BY n DESC, t.name LIMIT ?", [*tagged[1], *args, FOUND_TAGS])]
    for key, (sql, sargs) in parts.items():
        n = c.execute(f"SELECT COUNT(*) FROM photos p WHERE {where} AND {sql}", args + sargs).fetchone()[0]
        if n:
            out[key] = n
    return out if len(out["tags"]) + len(out) - 1 > 1 else None


# The Photos tab's sort menu. desc and asc are by date; the rest are for wandering through the library.
SORTS = ("desc", "asc", "shuffle", "favorites", "season", "people", "small")
_P = 2147483647  # a prime; the shuffle key stays under 2**31 so squaring it fits SQLite's 64-bit integers


def shuffle_key(seed: int) -> str:
    """SQL giving every photo a number that looks random but is the same for the same seed, so the next page
    of a shuffled list carries on without repeats, and "Shuffle again" (a new seed) deals a new order."""
    seed = int(seed) % _P
    k = f"((p.id * 2654435761 + {seed}) % {_P})"
    k = f"(({k} * {k} + {seed}) % {_P})"
    return f"(({k} * {k} + {seed * 7 % _P}) % {_P})"


def season_key(today: date | None = None) -> str:
    """SQL for how many days of the year a photo's day is from today's (Dec 30 is 2 days from Jan 1)."""
    t = (today or date.today()).timetuple().tm_yday
    d = f"ABS(CAST(strftime('%j', p.taken_at) AS INTEGER) - {t})"
    return f"MIN({d}, 365 - {d})"


def sort_sql(params: dict, q: str = "") -> str:
    """ORDER BY for the Photos tab. Searches by date put favorites first (low priority last); the other
    sorts are their own order and only fall back to the date to break ties."""
    sort = (params.get("order") or ["desc"])[0]
    if sort not in SORTS:
        sort = "desc"
    by_date = f"p.taken_at IS NULL, p.taken_at {'ASC' if sort == 'asc' else 'DESC'}, p.path"
    if sort == "shuffle":
        try:
            seed = int((params.get("seed") or ["1"])[0])
        except ValueError:
            seed = 1
        return f"{shuffle_key(seed)}, p.id"
    if sort == "favorites":
        return "p.priority DESC, " + by_date
    if sort == "season":
        return f"p.taken_at IS NULL, {season_key()}, " + by_date
    if sort == "people":
        return ("(SELECT COUNT(*) FROM photo_tags pt JOIN tags t ON t.id = pt.tag_id WHERE pt.photo_id = p.id"
                " AND t.grp = 'People' AND pt.status != 'rejected') DESC, " + by_date)
    if sort == "small":
        return "COALESCE(p.width * p.height, 0) = 0, p.width * p.height, p.size, " + by_date
    if ranked(q):  # a search: favorites first, low priority last, by date within each
        return "p.priority DESC, " + by_date
    return by_date


def ranked(q: str) -> bool:
    """Searches (words typed in the box) rank by priority; browsing by date or folder stays in date order."""
    return bool((q or "").strip())


def _person_hits(lib: Library, persons: list[dict]) -> tuple[str, list]:
    """SQL counting how many of the searched people are in photo p."""
    parts, args = [], []
    for ch in persons:
        sql, targs = _tag_sql(lib, ch)
        parts.append(sql)
        args.extend(targs)
    return "(" + " + ".join(parts) + ")", args


def _people_some(lib: Library, params: dict, chips: list[dict], persons: list[dict]) -> dict:
    """For a search with several people: how many photos have all, or only some, of them.

    Words that match nobody ("teach" in "teach todd, ...") would rule out every photo here, so they are
    left out and reported, instead of silently finding nothing."""
    c = lib.conn()
    rest = [ch for ch in chips if ch not in persons]
    where, args = build_where(lib, params, rest)
    where += without(hide_kinds(params, rest))
    ignored: list[str] = []
    if any(ch["type"] == "text" for ch in rest) and \
            not c.execute(f"SELECT 1 FROM photos p WHERE {where} LIMIT 1", args).fetchone():
        ignored = [ch["text"] for ch in rest if ch["type"] == "text"]
        rest = [ch for ch in rest if ch["type"] != "text"]
        where, args = build_where(lib, params, rest)
        where += without(hide_kinds(params, rest))
    hits, hargs = _person_hits(lib, persons)
    counts = {int(k): n for k, n in c.execute(
        f"SELECT {hits} k, COUNT(*) FROM photos p WHERE {where} AND {hits} > 0 GROUP BY k",
        hargs + args + hargs)}
    return {"people": len(persons), "names": [ch["label"] for ch in persons],
            "by_count": {str(k): counts[k] for k in sorted(counts, reverse=True)},
            "total": sum(counts.values()), "ignored": ignored, "_rest": rest}


def _people_ranked(lib, params, rest, persons, some, limit, offset, order) -> dict:
    c = lib.conn()
    where, args = build_where(lib, params, rest)
    where += without(hide_kinds(params, rest))
    hits, hargs = _person_hits(lib, persons)
    rows = c.execute(
        f"SELECT p.id, p.path, p.filename, p.kind, p.taken_at, p.date_source, p.width, p.height, p.thumb, p.status,"
        f" p.view_turns, p.priority, p.live, {hits} AS people_found FROM photos p WHERE {where} AND {hits} > 0"
        f" ORDER BY people_found DESC, {sort_sql(params, 'ranked')} LIMIT ? OFFSET ?",
        hargs + args + hargs + [limit, offset],
    ).fetchall()
    return {"total": some["total"], "items": [dict(r) for r in rows]}


def suggest(lib: Library, params: dict, q: str) -> dict | None:
    """When a search finds nothing, a corrected search that does find something, if there is one."""
    fixed = parse_query(lib, q, correct=True)
    swaps = {ch["corrected_from"]: ch["label"] for ch in fixed if ch.get("corrected_from")}
    if not swaps:
        return None
    where, args = build_where(lib, params, fixed)
    where += without(hide_kinds(params, fixed))
    n = lib.conn().execute(f"SELECT COUNT(*) FROM photos p WHERE {where}", args).fetchone()[0]
    if not n:
        return None
    words = []
    for w in re.findall(f"[{QUOTES}][^{QUOTES}]*[{QUOTES}]|\\S+", q):  # a quoted phrase stays as typed
        words.append(w if w[0] in QUOTES else swaps.get(_norm(w), w))
    return {"query": " ".join(words), "total": n, "changes": [{"from": a, "to": b} for a, b in swaps.items()]}


def facets(lib: Library, params: dict) -> dict:
    """Counts for the sidebar, narrowed by the current search."""
    q = (params.get("q") or [""])[0]
    chips = parse_query(lib, q)
    c = lib.conn()
    # the list of years has every year the other filters leave, so more can be ticked beside the ones that are
    if params.get("year"):
        any_year = {k: v for k, v in params.items() if k != "year"}
        where, args = _narrow(c, *build_where(lib, any_year, chips))
        years, undated = _years(c, where + without(hide_kinds(params, chips)), args)
    where, args = build_where(lib, params, chips)
    where, args = _narrow(c, where, args)
    # the Type counts are worked out before videos and documents are left out, so the page can say how many there are
    kinds = c.execute(f"SELECT p.kind, COUNT(*) n FROM photos p WHERE {where} GROUP BY p.kind", args).fetchall()
    hidden = hide_kinds(params, chips)
    where += without(hidden)
    if not params.get("year"):
        years, undated = _years(c, where, args)
    if where == LIVE + without(hidden) and not args:
        # nothing picked (the usual sidebar): count each tag straight from its index, leaving out the
        # few missing files, instead of looking up every tagged photo (about 2.5x faster on 100k photos)
        tags = c.execute(
            "SELECT t.id, t.grp, t.name, COUNT(*) n FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id"
            " WHERE pt.status!='rejected' AND pt.photo_id NOT IN (SELECT id FROM photos WHERE status IN ('missing','archived')"
            + "".join(f" OR kind='{k}'" for k in hidden) + ")"
            " GROUP BY t.id ORDER BY t.grp, n DESC, t.id"
        ).fetchall()
    else:
        tags = c.execute(
            f"SELECT t.id, t.grp, t.name, COUNT(*) n FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id"
            f" JOIN photos p ON p.id=pt.photo_id WHERE pt.status!='rejected' AND {where}"
            f" GROUP BY t.id ORDER BY t.grp, n DESC, t.id",
            args,
        ).fetchall()
    cameras = c.execute(
        f"SELECT COALESCE(p.camera_model,'') cam, COUNT(*) n FROM photos p WHERE {where}"
        f" GROUP BY cam ORDER BY n DESC LIMIT 30",
        args,
    ).fetchall()
    prio = {int(r[0]): r[1] for r in c.execute(f"SELECT p.priority, COUNT(*) FROM photos p WHERE {where} GROUP BY p.priority", args)}
    groups: dict[str, list] = {}
    for r in tags:
        groups.setdefault(r["grp"], []).append({"id": r["id"], "name": r["name"], "n": r["n"]})
    return {
        "years": years,
        "undated": undated,
        "tags": groups,
        "cameras": [dict(r) for r in cameras],
        "kinds": [dict(r) for r in kinds],
        "priority": {"favorite": prio.get(1, 0), "low": prio.get(-1, 0)},
        "videos_hidden": "video" in hidden,
        "documents_hidden": "document" in hidden,
        "chips": chips,
    }
