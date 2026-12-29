"""The same 12 public photos and our real instructions for every AI in open_models.py, asked once during a deploy (infra: AiCompare).

The photos are from COCO, a public research set (cocodataset.org, Creative Commons), and look like a family's: a first birthday, a wedding, a little
league team. They are fetched when it runs and never kept. The answer ends up in the deploy's log, which is public: nothing of a customer comes near it.
"""
import base64
import re
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from functools import partial

from . import ai_prompt
from .open_models import OpenModel

PHOTOS = [117425, 249129, 81988, 192670, 247917, 222317, 263969, 210299, 511760, 293300, 207844, 78565]
WHERE = "https://s3.amazonaws.com/images.cocodataset.org/val2017/%012d.jpg"
PATIENCE = 240   # seconds: far longer than the website could wait, to see the tags of a slow one too
ROOM = 3000   # letters: CloudFormation takes 4 KB from one resource


def _photo(number):
    with urllib.request.urlopen(WHERE % number, timeout=30) as r:
        return base64.b64encode(r.read()).decode()


def clean(text):
    """Without account numbers and addresses inside AWS: the log is public."""
    return re.sub(r"\d{12}", "…", re.sub(r"arn:aws\S*?:([\w-]+/)", r"\1", " ".join(str(text).split())))


def question(photo, mode="event"):
    with ThreadPoolExecutor(6) as pool:
        images = [{"n": n, "media_type": "image/jpeg", "data": d} for n, d in enumerate(pool.map(photo, PHOTOS), 1)]
    photos = [{"n": im["n"], "path": f"Pictures/{im['n']}.jpg", "date_source": "file"} for im in images]
    if mode == "several":   # every photo an event of its own, the most there can be
        return {"mode": mode, "events": [{"event_id": p["n"], "folder": "Pictures", "photo_count": 1} for p in photos],
                "photos": [{**p, "event_id": p["n"]} for p in photos]}, images
    return {"event_id": 1, "mode": mode, "folder": "Pictures", "photo_count": len(images), "photos": photos}, images


def compare(model, ask=None, photo=_photo, clock=time.monotonic):
    ctx, images = question(photo)
    began = clock()
    try:
        answer, spent = (ask or partial(OpenModel(model).once, timeout=PATIENCE))(ctx, images)
        took, used = clock() - began, answer["usage"]
        head = f"{took:.0f} s, {used['input_tokens']} in, {used['output_tokens']} out, ${spent / 1e6:.4f}"
    except Exception as e:   # noqa: BLE001  a test never breaks the deploy
        return clean(f"NO ANSWER after {clock() - began:.0f} s: {e}")[:600]
    try:
        tags = ai_prompt.to_tag_file(ai_prompt.read_reply(answer), ctx)
    except Exception as e:   # noqa: BLE001
        return clean(f"{head}, NOT READABLE ({e}): {answer['content'][0]['text'][:400]}")
    said = [f"{p['path'][9:-4]}: " + ", ".join(f"{t['name']} {t['confidence']:.2g}" for t in p["tags"])
            + (f" [{p['date_estimate']['year']}]" if "date_estimate" in p else "") for p in tags["photos"]]
    return clean(f"{head} | " + " | ".join(said))[:ROOM]


def steady(model, times, ask=None, photo=_photo, clock=time.monotonic):
    """Each of the app's three questions `times` times at once: how many first answers can be used, and how long they take."""
    def once(q):
        began = clock()
        try:
            answer, _ = (ask or partial(OpenModel(model).once, timeout=PATIENCE))(*q)
            tags = ai_prompt.to_tag_file(ai_prompt.read_reply(answer), q[0])
            n, named = len(tags["photos"]), sum("name" in e or "general_place" in e or "place" in e for e in tags["events"])
            return clock() - began, "" if n == len(q[1]) else f"{n} photos", answer["usage"]["output_tokens"], named
        except Exception as e:   # noqa: BLE001
            return clock() - began, clean(e)[:120], 0, 0
    said = []
    for mode in ("event", "photos", "several"):
        q = question(photo, mode)
        with ThreadPoolExecutor(times) as pool:
            got = list(pool.map(once, [q] * times))
        took = sorted(g[0] for g in got)
        said.append(f"{mode}: {sum(not g[1] for g in got)} of {times} good, {took[0]:.0f} to {took[-1]:.0f} s, {max(g[2] for g in got)} out at most, "
                    f"{min(g[3] for g in got)} events with a name or place at least" + "".join("; " + w for w in sorted({g[1] for g in got if g[1]})[:3]))
    return " | ".join(said)


def handler(event, context):
    if event["RequestType"] == "Delete":
        return {"PhysicalResourceId": event["PhysicalResourceId"]}
    model, times = event["ResourceProperties"]["Model"], int(event["ResourceProperties"].get("Times") or 0)
    said = steady(model, times) if times else compare(model)
    print("AI COMPARE", model, said, flush=True)
    name = re.sub(r"\W", "-", model)
    return {"PhysicalResourceId": f"compare-{name}-{times}", "Data": {"Says": said or "-"}}
