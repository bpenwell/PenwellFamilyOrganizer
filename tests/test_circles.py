"""The groups on the People map (circles.py): homes from the links somebody entered, circles from the photos."""
from familyphotos import people
from familyphotos.circles import bonds, groups

from .test_faces import env, lib  # noqa: F401  (fixtures)


def N(**photos):
    return [{"name": k.replace("_", " "), "photos": v} for k, v in photos.items()]


def L(*rows):
    return [dict(zip(("a", "b", "kind"), r)) for r in rows]


def T(*rows):
    return [dict(zip(("a", "b", "photos"), r)) for r in rows]


def by(gs, name):
    return next(g for g in gs if name in g["people"])


FRANK = L(("Frank", "Jo", "partner"), ("Frank", "Ellen", "parent"), ("Ellen", "Bobby", "partner"), ("Maria", "Ellen", "child"),
          ("Bobby", "Maria", "parent"), ("Frank", "Theo", "parent"))


def test_a_child_with_a_family_has_a_home_of_its_own_under_the_parents():
    gs = groups(N(Frank=50, Jo=40, Ellen=90, Bobby=60, Maria=80, Theo=10), FRANK, [])
    assert [g["people"] for g in gs] == [["Frank", "Jo", "Theo"], ["Ellen", "Bobby", "Maria"]]
    assert gs[0]["heads"] == ["Frank", "Jo"] and gs[1]["heads"] == ["Ellen", "Bobby"]
    assert gs[0]["tree"] == gs[1]["tree"] and gs[0]["up"] == gs[1]["up"] + 1
    assert gs[0]["tie"] == {"a": "Frank", "b": "Ellen", "kind": "parent"}


def test_a_link_holds_tighter_than_any_number_of_photos():
    # Ellen is in far more photos with Zoe than with her husband
    gs = groups(N(Frank=50, Jo=40, Ellen=900, Bobby=60, Maria=80, Theo=10, Zoe=800), FRANK, T(("Ellen", "Zoe", 790), ("Bobby", "Ellen", 3)))
    assert by(gs, "Ellen")["people"] == ["Ellen", "Bobby", "Maria"]
    assert by(gs, "Zoe")["kind"] == "around" and by(gs, "Zoe")["near"] == "Ellen"


def test_two_parents_of_one_child_are_a_couple_unless_they_have_another_partner():
    nodes = N(Sam=9, Alex=8, Kim=7, Robin=5)
    assert len(groups(nodes[:3], L(("Sam", "Kim", "parent"), ("Alex", "Kim", "parent")), [])) == 1
    gs = groups(nodes, L(("Sam", "Kim", "parent"), ("Alex", "Kim", "parent"), ("Alex", "Robin", "partner")), T(("Sam", "Kim", 5)))
    assert by(gs, "Kim")["people"] == ["Sam", "Kim"] and by(gs, "Robin")["people"] == ["Alex", "Robin"]


def test_brothers_and_sisters_stay_together():
    assert groups(N(Sam=9, Theo=4, Mia=5), L(("Sam", "Theo", "sibling"), ("Theo", "Mia", "sibling")), [])[0]["people"] == ["Sam", "Mia", "Theo"]
    gs = groups(N(Jo=9, Theo=4, Mia=5), L(("Jo", "Theo", "parent"), ("Theo", "Mia", "sibling")), [])  # only one has the parent
    assert [g["people"] for g in gs] == [["Jo", "Mia", "Theo"]]


def test_circles_come_from_the_photos_alone():
    home, team = ["Sam", "Alex", "Kim"], ["Ana", "Ben", "Cy", "Di"]
    nodes = [{"name": n, "photos": 2000} for n in home] + [{"name": n, "photos": 20} for n in team]
    ts = [(a, b, 900) for i, a in enumerate(home) for b in home[i + 1:]] + [(a, b, 15) for i, a in enumerate(team) for b in team[i + 1:]]
    ts += [("Sam", n, 18) for n in team]  # one of the family took them all along: still a circle of their own
    gs = groups(nodes, [], T(*ts))
    assert [sorted(g["people"]) for g in gs] == [sorted(home), team]
    assert gs[1]["tie"]["b"] == "Sam"
    assert groups(nodes, [], T(*ts)) == gs


def test_everybody_is_in_one_group_and_no_row_of_groups_with_one_person():
    nodes = N(Frank=50, Jo=40, Ellen=90, Bobby=60, Maria=80, Theo=10, Ann=5, Ray=4, Pal=6)
    links = FRANK + L(("Ann", "Maria", "aunt/uncle"), ("Ray", "Frank", "cousin"), ("Pal", "Theo", "friend"), ("Gone", "Theo", "friend"))
    gs = groups(nodes, links, [])
    names = [n for g in gs for n in g["people"]]
    assert sorted(names) == sorted(n["name"] for n in nodes)
    assert next(g for g in gs if g["kind"] == "relatives")["people"] == ["Ann", "Ray"]
    assert groups([], [], []) == []


def test_everybody_with_a_name_is_there_however_few_photos():
    many = [{"name": f"P{i}", "photos": 100} for i in range(400)] + N(Once=1, Never=0)
    ts = [{"a": f"P{i}", "b": f"P{i + 1}", "photos": 50} for i in range(0, 400, 2)]
    gs = groups(N(Frank=1, Jo=1, Ellen=1, Bobby=1, Maria=1, Theo=1) + many, FRANK, ts)
    assert sum(len(g["people"]) for g in gs) == 408
    assert gs[-1]["people"] == ["Once", "Never"] and gs[-1]["near"] is None


def test_the_map_asks_for_no_least_number_of_photos(lib):  # noqa: F811
    a, b = [r[0] for r in lib.conn().execute("SELECT id FROM photos WHERE kind='photo' ORDER BY id LIMIT 2")]
    for pid, who in ((a, "Sam"), (a, "Alex"), (b, "Theo")):
        lib.set_tag(pid, "People", who, "user")
    lib.conn().commit()
    g = people.graph(lib)
    assert {n for x in g["groups"] for n in x["people"]} >= {"Sam", "Alex", "Theo"}
    assert by(g["groups"], "Sam") is by(g["groups"], "Alex")  # one photo together is enough


def test_how_close_two_groups_are():
    home, team, club = ["Frank", "Jo", "Theo"], ["Ana", "Ben", "Cy"], ["Kim", "Lee"]
    nodes = [{"name": n, "photos": 200} for n in home + ["Ellen", "Bobby", "Maria"] + team + club] + N(Once=1)
    ts = [(a, b, 100) for g in (team, club) for i, a in enumerate(g) for b in g[i + 1:]] + [("Theo", n, 40) for n in team] + [("Theo", "Kim", 2)]
    gs = groups(nodes, FRANK, T(*ts))
    bs = bonds(gs, nodes, FRANK, T(*ts))
    at = {n: i for i, g in enumerate(gs) for n in g["people"]}
    close = {frozenset((b["a"], b["b"])): b for b in bs}

    def of(a, b):
        return close.get(frozenset((at[a], at[b])))

    # a parent before many photos, many photos before a few, and nothing at all has no row
    assert 1.2 > of("Frank", "Ellen")["close"] > of("Theo", "Ana")["close"] > of("Theo", "Kim")["close"] > 0
    assert (of("Frank", "Ellen")["x"], of("Frank", "Ellen")["kind"], of("Frank", "Ellen")["y"]) == ("Frank", "parent", "Ellen")
    assert of("Theo", "Ana")["photos"] == 40 and of("Theo", "Ana")["kind"] is None
    assert of("Ana", "Kim") is None and not any(at["Once"] in (b["a"], b["b"]) for b in bs)
    assert [b["close"] for b in bs] == sorted((b["close"] for b in bs), reverse=True)
    assert bonds([], [], [], []) == []
