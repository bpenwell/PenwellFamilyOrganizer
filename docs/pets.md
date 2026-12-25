# Pets

People › Pets finds the dogs and cats in the photos, groups the ones that look alike and lets the family name them. It is off until
somebody presses **Look for pets**; after that new photos are looked at by themselves, behind every other task. Code: `familyphotos/pets.py`,
`familyphotos/web/pets.js`.

## Why not the face finder

YuNet and SFace were made for people. On 800 close-up pet photos (Oxford-IIIT Pets) YuNet called something a face in 11% of the dog
photos and 4% of the cat photos, so dogs show up among the faces now and then, never reliably.

## The three models

They are downloaded once (129 MB, checked by fingerprint) to this computer, never bundled in the exe. All run in OpenCV (5.1 or later:
older ones can't read the third) and all are Apache 2.0, so they may be used in an app that is sold.

| | Model | Size | What it does |
|---|---|---|---|
| quick look | NanoDet-Plus | 4 MB | throws out about 9 in 10 photos without a pet |
| careful look | YOLOX-S | 36 MB | where the dog or cat is |
| telling apart | open-noodle/pet-recognition-small (DINOv2-small and a trained last layer) | 89 MB | 512 numbers per pet |

Models trained on PetFace, MegaDescriptor and most other animal sets are for research only: don't swap one in without reading its licence.
YOLOv5, v8 and later from Ultralytics are AGPL: never use them here.

## What was measured (December 2026)

* **Finding, everyday photos** (COCO val2017, 349 photos with a pet, 1,000 without): a pet found in 80% of the photos that have one, 87% when
  it takes up a third of the picture or more, 36% when it is tiny. 2 in 1,000 photos without a pet get one. COCO is what the finders were
  trained for, so other photos can do a little worse. Close-ups (Oxford): 92% of dogs, 94% of cats.
* **Telling apart** (DogFaceNet, 84 dogs, 443 whole photos, three dogs to a family, two named pictures each): of the other pictures 40% get the
  right name, about a third more become guesses, and none got a wrong name at `AUTO_SIM` 0.50. Many of a dog's photos there come from one
  day, so years of family photos will be harder. More named pictures help.
* **Same breed**: about 1 in 5 pictures of *another* animal of the same breed would get the name. That is the limit of these models. "Not
  <name>" is remembered.
* **Speed**: 42 ms a photo on 4 cores without a graphics card, about 1.6 hours for 140,000 photos plus reading the previews.

Changing a model means looking at every photo again and measuring the numbers in `pets.py` again.
