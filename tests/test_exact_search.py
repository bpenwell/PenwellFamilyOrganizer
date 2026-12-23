"""Words in "double quotes": an exact phrase, alone or with ordinary search words."""
import pytest

from familyphotos import search, transcribe, videos
from familyphotos.catalog import has_phrase
from familyphotos.server import suggest_terms

from .test_app import env, lib, paths_of, scan  # noqa: F401  (fixtures and helpers)

LAKE = [f"Pictures/2005 Lake Trip/DSC000{i}.jpg" for i in range(1, 5)]
MAINE = "Pictures/Maine/IMG_1001.jpg"


def _story(lib, path, body):  # noqa: F811
    c = lib.conn()
    c.execute("INSERT INTO stories(target, target_key, body) VALUES ('photo', ?, ?)", (path, body))
    c.commit()


@pytest.mark.parametrize("text, phrase, yes", [
    ("At the Lake House, 1994", "lake house", True),
    ("the lake  house", "Lake House", True),
    ("house by the lake", "lake house", False),
    ("the lake houses", "lake house", False),
    ("a birthday party", "art", False),
    ("Pictures/Maine/IMG_1001.jpg", "1001", True),
    ("Grandma\u2019s kitchen", "grandma's kitchen", True),
    ("ZOË and Sam", "zoë", True),
    ("Zoe\u0308 and Sam", "Zoë", True),
    ("100% wool", "100% wool", True),
    ("1000 wool", "100% wool", False),
    (None, "x", False),
])
def test_has_phrase(text, phrase, yes):
    assert has_phrase(text, phrase) is yes


def test_quotes_make_one_exact_chip():
    assert search.QUOTED_RX.findall('a "b c" \u201cd\u201d "e') == ["b c", "d"]


def test_exact_phrase_in_names_tags_and_stories(lib):  # noqa: F811
    assert set(LAKE) <= set(paths_of(lib, '"lake trip"'))
    assert paths_of(lib, '"LAKE TRIP"') == paths_of(lib, "\u201clake trip\u201d") == paths_of(lib, '"lake trip"')
    assert paths_of(lib, '"trip lake"') == []
    assert paths_of(lib, '"lake tri"') == []
    assert paths_of(lib, '"bar harbor"') == [MAINE]  # a tag
    _story(lib, MAINE, "Dad\u2019s canoe tipped over. ÉTÉ 2012")
    assert paths_of(lib, '"dad\'s canoe"') == [MAINE]
    assert paths_of(lib, '"été 2012"') == [MAINE]
    assert paths_of(lib, '"canoe over"') == []
    assert paths_of(lib, "canoe over") == [MAINE]  # without quotes, any order


def test_quoted_words_are_not_read_as_anything_else(lib):  # noqa: F811
    assert [c["type"] for c in search.parse_query(lib, '"blurry videos 1996"')] == ["exact"]
    assert search.parse_query(lib, '"" " "') == []
    assert not any(c["type"] == "exact" for c in search.parse_query(lib, '"lake tr'))  # still typing
    assert paths_of(lib, '"lake tr') == paths_of(lib, "lake tr")


def test_quotes_combine_with_ordinary_words(lib):  # noqa: F811
    assert [c["type"] for c in search.parse_query(lib, 'Alex "bar harbor" 2012')] == ["exact", "years", "tag"]
    assert paths_of(lib, 'Alex "bar harbor" 2012') == [MAINE]
    assert paths_of(lib, 'Alex "bar harbor" 2005') == []
    assert paths_of(lib, '"bar harbor" "lake trip"') == []
    assert search.facets(lib, {"q": ['"bar harbor"']})["years"] == [{"y": "2012", "n": 1, "unsure": 0}]


def test_quoted_name_with_age_and_nickname(lib):  # noqa: F811
    lib.set_person("Alex", "2002-01-01", "Lexi")
    assert paths_of(lib, '"Lexi"') == [MAINE]
    assert paths_of(lib, '"Lex"') == []
    assert paths_of(lib, '"Alex" when he was 10') == [MAINE]
    assert paths_of(lib, '"Alex" when he was 11') == []


def test_did_you_mean_keeps_the_quoted_words(lib):  # noqa: F811
    dym = search.find_photos(lib, {"q": ['"bar harbor" beahc']})["did_you_mean"]
    assert dym["query"] == '"bar harbor" beach'


def test_suggestions_leave_the_quoted_words_alone(lib):  # noqa: F811
    assert suggest_terms(lib, '"bar har') == []
    assert suggest_terms(lib, '"bar har"') == []
    assert suggest_terms(lib, '"bar harbor" bea')[0]["query"] == '"bar harbor" beach'


def test_exact_words_said_in_a_video(lib):  # noqa: F811
    c = lib.conn()
    transcribe.ensure_schema(c)
    pid = c.execute("SELECT id FROM photos WHERE path=?", (LAKE[0],)).fetchone()[0]
    c.execute("UPDATE photos SET kind='video' WHERE id=?", (pid,))
    c.executemany("INSERT INTO transcript_segments(photo_id, start_ms, end_ms, text) VALUES (?,?,?,?)",
                  [(pid, 0, 1, "Happy birthday to you"), (pid, 5, 6, "A happy little birthday"), (pid, 7, 8, "This is tape 12")])
    c.commit()
    r = videos.find_videos(lib, {"q": ['"happy birthday"']})
    assert r["total"] == 1 and r["items"][0]["hits"] == {"n": 1, "lines": [{"start_ms": 0, "text": "Happy birthday to you"}]}
    assert videos.find_videos(lib, {"q": ['"birthday happy"']})["total"] == 0
    r = videos.find_videos(lib, {"q": ['"tape 12"']})  # words to find, not a tape to pick
    assert r["total"] == 1 and [ch["type"] for ch in r["chips"]] == ["exact"]
