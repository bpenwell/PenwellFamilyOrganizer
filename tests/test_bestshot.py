"""2.3: stricter look-alike sets, bursts, the best-shot keeper and fewer false "blurry" photos."""
import io
import random

from PIL import Image, ImageDraw

from familyphotos import bestshot, blur, dupes


def _look(seed: int, base: bytes | None = None, noise: int = 0) -> bytes:
    rnd = random.Random(seed)
    if base is None:
        px = [rnd.randrange(256) for _ in range(256)]
    else:
        px = [min(255, max(0, b + rnd.randint(-noise, noise))) for b in base]
    return bytes(px)


def _row(i, look, dhash="0f0f0f0f0f0f0f0f808080", w=4000, h=3000, when=None, sharp=500.0):
    return {"id": i, "kind": "photo", "dhash": dhash, "look": look, "width": w, "height": h,
            "taken_at": when, "date_source": "exif" if when else "file", "sharpness": sharp, "archived": 0,
            "thumb": None, "filename": f"IMG_{i}.JPG", "path": f"P/IMG_{i}.JPG", "folder": "P"}


def test_every_photo_in_a_set_looks_like_every_other_one():
    a = _look(1)
    by_id = {1: _row(1, a), 2: _row(2, _look(2, a, 20)), 3: _row(3, _look(3))}  # 3: same hash, other picture
    sets = dupes._look_alike_sets(None, by_id, [1, 2, 3])
    assert [sorted(ids) for _, _, ids, _ in sets] == [[1, 2]]
    assert sets[0][0] == "similar" and 80 <= sets[0][1] <= 98


def test_a_phone_screenshot_is_not_a_look_alike_of_a_camera_photo():
    a = _look(1)
    by_id = {1: _row(1, a, w=3024, h=4032), 2: _row(2, _look(2, a, 10), w=2208, h=1242)}
    assert dupes._look_alike_sets(None, by_id, [1, 2]) == []


def test_burst_shots_are_grouped_even_when_their_hashes_differ():
    a = _look(1)
    by_id = {1: _row(1, a, when="2013-07-18T20:47:58"),
             2: _row(2, _look(2, a, 25), dhash="0f0f0f0f0f0ff0f0808080", when="2013-07-18T20:47:59"),
             3: _row(3, _look(3, a, 25), dhash="f0f0f0f00f0ff0f0808080", when="2014-01-01T10:00:00")}
    sets = dupes._look_alike_sets(None, by_id, [1, 2, 3])
    assert [(sorted(ids), burst) for _, _, ids, burst in sets] == [([1, 2], True)]


def test_best_shot_is_the_sharpest_not_the_biggest():
    rows = [_row(1, None, w=4000, h=3000, sharp=60.0), _row(2, None, w=3900, h=3000, sharp=900.0)]
    keep, why = bestshot.choose(rows, {}, lambda r: (r["width"] * r["height"],))
    assert keep == 2 and "Sharpest" in why[2]
    # a much smaller resized copy never wins, however sharp its preview looks
    rows = [_row(1, None, w=4000, h=3000, sharp=200.0), _row(2, None, w=800, h=600, sharp=900.0)]
    assert bestshot.choose(rows, {}, lambda r: (r["width"] * r["height"],))[0] == 1
    # as good: the old order (resolution) decides
    rows = [_row(1, None, w=4000, h=3000, sharp=500.0), _row(2, None, w=3000, h=2000, sharp=505.0)]
    assert bestshot.choose(rows, {}, lambda r: (r["width"] * r["height"],))[0] == 1


def test_best_shot_prefers_open_eyes_and_counts_a_missing_face():
    rows = [_row(1, None, sharp=500.0), _row(2, None, sharp=520.0), _row(3, None, sharp=520.0)]
    faces = {1: {"q": [0.9, 0.85], "eyes": [0.9, 0.8]}, 2: {"q": [0.4, 0.85], "eyes": [0.05, 0.8]},
             3: {"q": [0.9], "eyes": [0.9]}}  # 3: someone turned away
    keep, why = bestshot.choose(rows, faces, lambda r: (0,))
    assert keep == 1 and "Eyes open" in why[1]


def test_rate_face_gives_scores_between_0_and_1():
    im = Image.new("RGB", (160, 160), (200, 170, 150))
    d = ImageDraw.Draw(im)
    for x in (60, 100):
        d.ellipse([x - 8, 70, x + 8, 80], fill=(250, 250, 250))
        d.ellipse([x - 4, 71, x + 4, 79], fill=(30, 20, 20))
    buf = io.BytesIO()
    im.save(buf, "JPEG")
    r = bestshot.rate_face(buf.getvalue(), None)
    assert 0 <= r["quality"] <= 1 and 0 <= r["sharp"] <= 1
    assert bestshot.rate_face(b"not a picture") is None


def _jpeg(im):
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=92)
    return buf.getvalue()


def test_plain_sky_is_not_blurry_and_a_dim_crisp_picture_beats_a_blurred_one():
    sky = Image.new("L", (512, 340))
    sky.putdata([120 + y // 8 for y in range(340) for _ in range(512)])  # a gentle gradient, nothing to focus on
    assert blur.sharpness(_jpeg(sky.convert("RGB"))) is None
    dusk = Image.new("RGB", (512, 340), (90, 70, 80))
    d = ImageDraw.Draw(dusk)
    rnd = random.Random(4)
    for _ in range(300):  # dim, crisp shapes everywhere: low contrast, sharp edges
        x, y = rnd.randrange(512), rnd.randrange(340)
        d.rectangle([x, y, x + rnd.randrange(4, 30), y + rnd.randrange(4, 30)], fill=(60, 45, 52))
    from PIL import ImageFilter

    crisp, soft = blur.sharpness(_jpeg(dusk)), blur.sharpness(_jpeg(dusk.filter(ImageFilter.GaussianBlur(3))))
    assert crisp > blur.BLURRY_BELOW * 0.5 and soft is not None and soft < crisp / 4 and blur.is_blurry(soft)


def test_two_threads_get_the_table_ready_at_once():
    """The app's own check and a page can both find a column missing; the second one to add it used to fail."""
    import sqlite3

    class LookedBefore:  # still sees the table as it was before the other thread added its columns
        def __init__(self, c):
            self.c = c

        def execute(self, sql):
            rows = self.c.execute(sql)
            return [r for r in rows if r[1] in ("photo_id", "faces", "checked_at")] if sql.startswith("PRAGMA") else rows

        def commit(self):
            self.c.commit()

    c = sqlite3.connect(":memory:")
    bestshot.ensure_schema(c)
    bestshot.ensure_schema(LookedBefore(c))
    assert {"body", "face", "v"} <= {r[1] for r in c.execute("PRAGMA table_info(people_hint)")}
