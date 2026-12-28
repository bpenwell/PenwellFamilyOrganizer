# Is there somebody in the photo?

The "With people", "Maybe people" and "No people" filters of Duplicates and Blurry are used to clear whole pages at once, so they have to be
right, and say so when they aren't sure. `bestshot.py` decides, for every photo in a duplicate set and every blurry one:

| Answer | When |
|---|---|
| Yes | A name on the photo, a face that was named, a very clear face (0.90 or more), the person model is sure (0.50 or more), or a less clear face (0.82 or more) that the person model backs (0.20 or more) |
| Maybe | The person model isn't sure (0.30 to 0.50), or there is a face nothing backs, also on its side (0.80 or more) |
| No | None of these |
| Not checked yet | Nobody looked. Shown under "Maybe people" until it is |

A face that was called a stranger (`faces.set_stranger`) doesn't count as somebody. In a photo with no other face, the person model's "sure"
becomes a maybe, because it can't say whom it saw: a grandfather from behind may stand beside the stranger. Anything less sure is a no. A stranger the app set aside
by itself, by look, leaves the photo a maybe.

One photo with people makes it a set with people. The app never ticks a "maybe" by itself.

The person model is NanoDet (4 MB, bundled with the app, the one that also takes the quick look for pets). It knows people from behind and from far
off. The face detector is YuNet. Both look at the 512 px preview, on this computer. The numbers they gave are kept (`people_hint`), so changing
a limit needs no new look; raise `HINT_VERSION` when the look itself changes.

## Measured

On the 5,000 photos of COCO val2017, labelled by hand (2,307 without people, 2,693 with, 1,835 of those with somebody who takes up 3% of the photo or more):

| | Nobody in it, but "With people" | Somebody easy to see, but "No people" | Anybody at all, but "No people" |
|---|---|---|---|
| Up to 2.59 (a face at 0.82, or at 0.60 on the preview) | 10.1% | 24.1% | 39.2% |
| Now | 1.5% | 1.9% | 6.1% |

"Maybe people" gets 10.7% of the photos without people and 6.8% of the ones with somebody easy to see. The old check looked for faces only: a face at
0.60 is often a pattern, and people who look away have none. In "Nearly identical" and "Exact copies" it didn't even look a second time.

`python tools/measure_people.py COCO_FOLDER` measures it again (without the face finder's part, so a little under these).
