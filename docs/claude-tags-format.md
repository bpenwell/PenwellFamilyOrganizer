# AI tag files: work list in, tag files out

The format for **any AI agent** that tags a Hand-Down Drive library on a schedule (Claude Code, Cowork or any
other agent). Most people never need this page: Manage › Family, events and tags › AI tags › "Your own AI agent" copies a prompt that says all of it. The app's built-in ways (Hand-Down Drive cloud and your own
API key, [ai-tags.md](ai-tags.md)) write the same tag files, so everything below applies to them too. The folder
names (`claude-work`, `claude-tags`) are kept from the first version so older drives keep working.

The agent never edits `catalog.sqlite`. The exchange happens through plain files in the
drive's `_PhotoLibrary` folder, so it is easy to inspect and undo.

```
_PhotoLibrary/
  claude-work/next-events.json   written by the app ("Copy the prompt")
  thumbs/ab/<key>.jpg            512px previews the agent looks at
  known-places.json              places the family has taught ("This is…")
  claude-tags/<date>-<batch>.json  written by the agent, imported by the app
```

## 1. The work list (`claude-work/next-events.json`)

Who writes it:

* **The app**, when someone clicks **Copy the prompt** (Manage › AI tags › Your own AI agent), or when the
  file doesn't exist yet. It lists *every* untagged event, skipping any event already named in a
  `claude-tags/*.json` file (imported or not), with `"mode": "full"` and `"written_by": "app"`.
  This overwrites the file.
* **A tagging job of your own**, if it likes (the prompt doesn't ask for it), after each batch: it writes its batch file to `claude-tags/` first, then
  rewrites this list without those events and with `"written_by": "claude"`.

The app imports new `claude-tags/*.json` files on its own (at start, when a drive opens, after a
scan, and every 5 minutes while open). Nobody has to click anything for tags to arrive.

Empty fields (no GPS, no tags, no stories) are left out of photo entries to keep a full list small.

```json
{
  "generated": "2026-12-19T01:00:00",
  "mode": "full",
  "written_by": "app",
  "library_id": "…",
  "event_count": 1840,
  "photo_count": 42813,
  "people": {"Alex": "2002-05-01"},
  "events": [
    {
      "event_id": 12,
      "folder": "Pictures/2005 Lake Trip",
      "start": "2005-07-04T10:00:00",
      "end": "2005-07-04T14:30:00",
      "photo_count": 2,
      "photos": [
        {"path": "Pictures/2005 Lake Trip/DSC0001.jpg", "thumb": "thumbs/3f/3f9c….jpg",
         "taken_at": "2005-07-04T10:00:00", "date_source": "exif", "gps": null,
         "tags": ["People/Alex"]}
      ]
    }
  ]
}
```

Events and photos also carry `stories`: the family's own words ("we flew there and stayed a week").
Use them as strong evidence for places, events and dates.

`date_source` of `folder`, `suspect` (a camera clock-reset date or a scan date) or `file` means the date is a guess (often the day the photos were
downloaded), so the agent may propose a better one.

## 2. The agent's answer (`claude-tags/2026-12-19-batch01.json`)

```json
{
  "version": 1,
  "generated": "2026-12-19T01:20:00",
  "events": [
    {
      "event_id": 12,
      "name": "2005 Lake Tahoe Trip",
      "name_confidence": 0.85,
      "place": "USA/California/Lake Tahoe",
      "place_confidence": 0.9,
      "general_place": "lake",
      "occasions": ["vacation", {"name": "Fourth of July", "confidence": 0.7}],
      "date_estimate": {"year": 1988, "month": 7, "confidence": 0.6},
      "evidence": "Emerald Bay visible in 4 photos; folder says Lake Trip"
    }
  ],
  "photos": [
    {
      "path": "Pictures/2005 Lake Trip/DSC0001.jpg",
      "tags": [
        {"group": "Activities", "name": "swimming", "confidence": 0.95},
        {"group": "Things", "name": "boat", "confidence": 0.9},
        {"group": "Setting", "name": "lake", "confidence": 0.95},
        {"group": "Things", "name": "bonfire", "confidence": 0.55, "note": "small fire in background"}
      ],
      "date_estimate": {"year": 1985, "confidence": 0.5}
    }
  ]
}
```

Rules the importer applies:

* **`general_place`** may list several settings separated by `;` or `,` ("home; school"). Each becomes its
  own Setting tag. Because it is a guess for the whole event, it goes to Review rather than being applied.
* **Keywords are for things a family member would search for.** Don't put notes like "near-duplicate of…"
  or "low value" in tags; use the `note` field instead.
* **How the app treats an event name**: at `name_confidence` 0.8 or more it goes on every photo in the event.
  Below that it stays on the event only (Events tab, "Needs a check") and doesn't add one Review item per photo.
* **Remark-style Keywords are dropped on import** ("low value", "blurry", "dark", "rotated", "near-duplicate of…").
  "private document" and "private medical record" are kept. The tidy-up tool for older tags (Manage › Settings and help › More settings) applies the
  same rules to files imported before v0.8.0.
* **Groups**: `People`, `Pets`, `Places`, `Events`, `Activities`, `Things`, `Setting`, `Keywords`.
  `Events` is what was going on (birthday, Christmas, a trip, a game): if it would go on a calendar, it's an event.
  `Activities` is what people are doing in the photo (swimming, opening presents). Don't give both for the same thing.
  `Pets` is a pet's own name, only when it's known; "dog" or "cat" is a `Things` tag.
* **`Occasions` is an old group** that became part of `Events`. Files that still use it are imported as `Events`.
* **`occasions` on an event** are the general words for it ("birthday" next to the name "Emma's 6th birthday"). Each becomes
  an `Events` tag on the event's photos. If a photo has that tag already, a less sure one doesn't send it back to Review.
* **Places** are a path from general to specific: `Country/State/Town/Spot`. Searching any part
  ("Maine", "Bar Harbor") finds it.
* **Confidence ≥ 0.8** is applied directly. Anything lower goes to the Review screen.
* **Specific places need strong evidence**: a landmark, a readable sign, GPS, or a known place from
  `known-places.json`. Otherwise use `general_place` (beach, lake, mountains, snow, backyard).
* **Date estimates** only replace dates the catalog already marks as guesses (`folder`/`file`),
  never camera dates, and only with confidence ≥ 0.5.
* Anything a family member set or confirmed (`source = user`) is never overwritten.
* Events the family marked **confirmed** are skipped.
* An event with `"complete": false` keeps its photo tags but stays untagged, so it comes back in
  the next full list. (The job normally just leaves unfinished events out entirely.)
* Each file is imported once (tracked by file name), so never rewrite an imported file: write a new one.
  A file the app couldn't read (not valid JSON, a word where a number goes) isn't imported: correct it under the same name.

## 3. Known places (`known-places.json`)

Written by the app when someone selects photos and presses **This is…**. The agent reads it on every run
and may add `visual_cues` it noticed. Format:

```json
{
  "version": 1,
  "places": [
    {
      "name": "Grandma's lake cabin",
      "location": "USA/California/Lake Tahoe",
      "tag": "USA/California/Lake Tahoe/Grandma's lake cabin",
      "years": [1998, 2006],
      "confirmed_photos": ["Pictures/2005 Lake Trip/DSC0001.jpg"],
      "visual_cues": "dock with a red canoe; stone fireplace",
      "notes": [{"at": "2026-12-19T09:00:00", "by": "app", "photos": 12}]
    }
  ]
}
```

When a photo looks like a known place (cues, date range, neighbouring photos), tag it with that
place's `tag` path. Strong matches get confidence ≥ 0.8; possible matches lower, so they are reviewed.
