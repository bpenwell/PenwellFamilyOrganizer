# Faces in photos lying on their side

Old cameras didn't write down how they were held, so their upright photos lie on their side. The face finder (YuNet) only knows faces the
right way up, and the app used to look at each photo one way. `faces.Engine.analyze` now looks again when a photo has no clear face (0.90):

1. A quick look at a 640 px copy, turned each of the three other ways, for anything that may be a face (0.50).
2. Only for the turns where there may be one, a look at full size. A face counts from 0.85, or 0.88 upside down, and only when its eyes are level.
3. Where two looks see the same face, the clearer one stays.

The file is never turned. `faces.x, y, w, h` is the place in the photo as it is, `faces.turns` how many quarters clockwise put the face the right way
up (its small picture and "in the background" go by that). `photo_faces` gives the places in the photo as it is shown (`view_turns`). When somebody
saves the turn to the file, `file_turned` turns the places with it, so names stay.

## Photos checked before

`face_scans.turned` is 0 for photos checked by an older version. The ones without a face are looked at once more, by themselves, after the drive
opens (`server._resume_faces`; not when somebody pressed Stop). Their preview is enough to rule most of them out, so few files are read again.
Photos that had a face already are left as they are.

## Measured

COCO val2017 at 1280 px. First 130 photos with a face, turned on purpose, then 260 photos without people:

| | One look (389 photos) | Now (130 photos) |
|---|---|---|
| Turned a quarter clockwise | 8% of the photos give a face | 94% |
| Turned a quarter the other way | 6% | 93% |
| Upside down | 28% | 85% |
| Preview says "look again", for photos turned that way | | 98% or more |
| Photos without people where turning adds a false face | | none of 260 |

A photo without a clear face takes about 0.05 s more on one core.
