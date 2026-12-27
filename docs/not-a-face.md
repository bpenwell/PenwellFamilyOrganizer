# Is it really a face?

The face finder (YuNet) gives every spot a score for how much it looks like the upright faces it learned from. That isn't how sure it is
that there is a face: a hand with knuckles where eyes would be scores 0.84, as much as a real face lying on its side. No line through the
score alone keeps one and drops the other.

So a face that scores below 0.90 (`SURE_FACE`) gets a second look, `faces.Engine.clearness`: only the part around it, in four sizes and
mirrored. A real face is found again each time and its faceprint is strong (long, before it's made unit length). `faces.clear` is the mean
of the four scores plus a twentieth of that length:

* below 1.00 (`NOT_A_FACE`): left out, unless somebody named it.
* below 1.10 (`CLEAR`): kept, but only ever a question ("Is this ...?"), unless it's a very close match (0.62). It teaches the matching nothing
  once a person has five better faces. Things that aren't faces look like each other (up to 0.56) and like poor pictures of anybody (0.53), and
  names are given from 0.52; compared with clear faces they stay below 0.50.

## Faces found before

`faces.clear` is empty for them. Those below 0.90 are looked at once more after the drive opens (`FaceJob._look_again`; not when somebody pressed
Stop). A name given by hand always stays, and a face the family added with "Find face" is left alone (`faces.by_hand`). A face seen now and not then is added, and one that was seen lying on its
side (docs/sideways-faces.md) gets the faceprint of the better look.

"Not a face" beside a photo does the same by hand, with Undo.

## Measured

COCO val2017 (5,000 photos at 1280 px), faces from 0.82, sorted by hand where the notes of the set had no face. The limits were chosen on these photos.

| | Before | Now left out |
|---|---|---|
| Things and body parts (tires, food, arms, mirrors) | 13 | 10 |
| Animals | 12 | 3 |
| Pictures, dolls and statues with a face | 62 | 1 |
| Real faces | 2,416 | 21 (0.9%), mostly blurred, covered or seen from the side |

A second look takes about 8 ms, for 4 in 10 faces.
