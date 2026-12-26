"""How often does the app get it right that there is somebody in a photo? (docs/people-in-photos.md)

    python tools/measure_people.py COCO_FOLDER [--photos 1000]

COCO_FOLDER holds `val2017/` and `annotations/instances_val2017.json` of the COCO data set (cocodataset.org), whose photos were
labelled by hand. Only what `bestshot.Looker` says of the 512 px preview is measured, without the face finder's part.
"""
import argparse
import io
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from threading import local

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PIL import Image  # noqa: E402

from familyphotos import bestshot as b  # noqa: E402

PROMINENT = 0.03  # somebody who takes up this much of the photo


def main() -> None:
    import cv2

    ap = argparse.ArgumentParser()
    ap.add_argument("folder")
    ap.add_argument("--photos", type=int, default=1000)
    a = ap.parse_args()
    cv2.setNumThreads(1)
    with open(os.path.join(a.folder, "annotations", "instances_val2017.json"), encoding="utf-8") as f:
        d = json.load(f)
    photos = d["images"][:a.photos]
    size = {p["id"]: p["width"] * p["height"] for p in photos}
    biggest: dict = {}
    for x in d["annotations"]:
        if x["category_id"] == 1 and x["image_id"] in size:
            biggest[x["image_id"]] = max(biggest.get(x["image_id"], 0), x["area"] / size[x["image_id"]])
    tl = local()

    def one(p):
        if not hasattr(tl, "looker"):
            tl.looker = b.Looker()
        buf = io.BytesIO()
        with Image.open(os.path.join(a.folder, "val2017", p["file_name"])) as im:
            im.thumbnail((512, 512))
            im.convert("RGB").save(buf, "JPEG", quality=82)
        r = tl.looker.look(buf.getvalue())
        return p["id"], "yes" if r["body"] >= b.BODY_SURE else "maybe" if r["body"] >= b.BODY_MAYBE or r["face"] >= b.FACE_MAYBE else "no"

    t = time.monotonic()
    with ThreadPoolExecutor(os.cpu_count()) as pool:
        said = dict(pool.map(one, photos))
    print(f"{len(photos)} photos in {time.monotonic() - t:.0f} s")
    for name, ids in (("nobody in it", [i for i in said if i not in biggest]), ("somebody in it", list(biggest)),
                      ("somebody easy to see", [i for i in biggest if biggest[i] >= PROMINENT])):
        print(f"{name:22} {len(ids):5} photos: " + ", ".join(f"{w} {100 * sum(said[i] == w for i in ids) / max(1, len(ids)):.1f}%" for w in ("yes", "maybe", "no")))


if __name__ == "__main__":
    main()
