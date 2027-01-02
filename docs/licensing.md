# Hand-Down Drive product keys: design (website + app)

How Hand-Down Drive is sold and unlocked. The website half is built (`website/backend/kinshelf_web`, see
[website/README.md](../website/README.md) › Licence keys); the app half is `familyphotos/licensing.py`.
This page is the contract between the two.

## The model: signed keys checked offline, and a free account without a password

Paying emails the buyer a **product key**, a short text signed by the website. The app checks it with a
public key built into the exe, on the computer, with no login and no network. The website counts the computers a key is used on, when it can be reached.

Why this and not a login or online activation:

* **It works offline.** Hand-Down Drive is for a drive that gets handed down and opened anywhere. A key works
  with no internet. A login can't promise that.
* **Families hate passwords.** An account is only an email address they opened a link on: no password reset, nothing to forget. The keys page opens from an
  emailed link.
* **Least data held.** The site stores an email per key and nothing else about the family. No photo, name or
  device ever reaches it.
* **Cheap and simple to run.** Signing happens once per sale; the app never needs an answer from the site to work.
* **The cost:** an offline check can't stop someone sharing a key or patching the exe. For a $39–69
  family product that's an acceptable loss; the free Viewer and the 30-day refund already set an honest tone.

Rejected: accounts with login (password and session plumbing on both sides, the app breaks when the site
does); online activation per PC (a server dependency for every install, and support load when a PC dies).
If key sharing turns out to matter, the optional activation call below can be added without changing keys.

## What is free and what a key unlocks

| | Viewer (free, no key) | Personal / Family key |
| --- | --- | --- |
| Open and scan a drive, browse by year, person, place, event | ✓ | ✓ |
| Search, On this day, stories, play home videos, Similar photos | ✓ | ✓ |
| Turn a photo for viewing, look at hidden photos with the passcode | ✓ | ✓ |
| Find faces, name three people (`licensing.FREE_NAMES`), say yes or no to the faces found for them | ✓ | ✓ |
| Updates, activity, pause and stop jobs | ✓ | ✓ |
| Tag, name everyone, people details, fix dates, AI tagging | | ✓ |
| Duplicates, blurry, archive, delete, crop, sharpen | | ✓ |
| Import, sorting and moving photos into folders, hide photos, speech to text | | ✓ |

The app enforces this on the server: every `POST` not in `licensing.FREE_POSTS` (or under `/api/jobs/`)
answers **402** `{"error", "licence_needed": true}` when the computer isn't unlocked, and the page opens the
"This needs a product key" dialog (and no error note beside it). `GET`s are never locked. A new endpoint is locked
until it is added to `FREE_POSTS` on purpose, so a forgotten one fails closed. A `POST` that only looks unless asked
to apply (`/api/events/regroup`, `/api/claude/cleanup`) is in `LOOKS_ONLY`: free to look, locked
to change. Pages call some of those by themselves, and just opening a page must never ask for a key. Manage says once,
at the top, that this is the free Viewer, with "Get a key" and "Enter a key". Jobs already running carry on without a
key, and can always be paused or stopped.

Seats: Personal is 1 key, Family is 5 (buyer + 4 sent by email). Each key says `pcs: 2`, and the website counts
the computers it's used on ("Counting computers").

**Three free names.** Without a key anyone can find faces and name three people, so they see it recognize their own
family before paying. The names are remembered per library (`meta.free_names`); a corrected or removed name gives its
place back. Correcting a name on the People list and setting aside strangers are free too; birth dates, nicknames and
joining people need a key. The fourth name answers 402 with its own words (`licensing.needed`).

## The key

```
KS1.<payload>.<signature>                     base64url, no padding
payload  {"by":"","email":"ann@example.com","id":"k7m2q9xd4b","issued":"2026-12-20","pcs":2,
          "role":"owner","tier":"family","v":1}     compact JSON, sorted keys
signature  Ed25519 over b"kinshelf-licence-v1\n" + payload
```

`role` is `owner` (bought it) or `family` (sent by an owner, `by` = owner's email). `v` must be 1; a
future format gets a new prefix (`KS2`), and the app keeps reading `KS1`.

## Website endpoints

All exist today and deploy with the `HandDownDriveSite` stack (CloudFront `/api/*` → Lambda). No new
infra is needed for the app.

| Endpoint | Who calls it | What |
| --- | --- | --- |
| `GET /api/tiers` | site | prices and seats from `tiers.json` |
| `POST /api/checkout` → Stripe → `POST /api/stripe/webhook` | site, Stripe | pay; webhook signs and emails the key |
| `POST /api/link`, `POST /api/session`, `GET /api/account`, `POST /api/signout` | keys page | emailed sign-in link, 30-day page session |
| `POST /api/invites`, `/api/invites/resend`, `/api/invites/remove` | keys page (Family owner) | send, resend, take back a family key |
| `POST /api/unlock/ask`, `/api/unlock/check` | **the app** | ask the buyer to unlock a drive, and fetch the key once they approve |
| `POST /api/unlock/answer` | keys page | the buyer approves or refuses |
| `GET /api/licences/public-key` | support, build check | `{algorithm, public_key, format}` |
| `GET /api/licences/revoked` | **the app**, weekly | `{"revoked": [key ids]}`: refunds, lost disputes, taken-back family keys |
| `GET /api/ready` | launch check | may sales open: Stripe live, email to everyone (`website/open_sales_check.py`) |
| `POST /api/licences/use {key, computer}` | **the app** | count this computer: `{ok}`, false when the key is on all its computers |
| `POST /api/computers/remove {key, computer}` | keys page | take a computer off a key |
| `POST /api/licences/check {key}` | support | `{valid, revoked, claims}` |

Data (DynamoDB, `store.py`): a user item per email (`role`, `licences[]` with id, key, tier, order, revoked;
owners also `members[]`, `invites_allowed`, `tier`); an order item per checkout; a revoked-ids item. Secrets
in SSM: `/handdowndrive/licence-signing-key`, `/handdowndrive/session-key`, the Stripe pair.

## Signing in (`familyphotos/account.py`, `web/account.js`, `website/backend/kinshelf_web/accounts.py`)

Since January 2027 the app opens with an email address, once on each computer, for everybody (the owner decided this). It's free.

1. The page sends the address, the answer about tips and news, the system and the app's version to `POST <site>/api/signin/ask`.
2. The person opens the link in the email, on any device, and presses "Yes, sign me in" on `/signin`. Opening the link isn't enough, because mail programs do that.
3. The app asks `/api/signin/check` every 3 seconds, saves `account` in `settings.json`, and takes the key that belongs to the address, if there is one.

* **A key that works counts as signed in**, also one that is only on the open drive.
* **Nobody is kept from their photos by us.** When the website can't be reached or can't send emails, or nothing was opened in 10 minutes, the page offers
  "Open my photos" and asks again next time. `"sign_in": false` in `tiers.json` offers that to everybody in about 5 minutes: use it when sign-in is broken.
* Only the page waits. No request is refused, so a phone that sends photos and tasks under way carry on.
* From source nothing asks, unless `KINSHELF_SIGN_IN=1`. Try it with `website/dev_server.py` and `KINSHELF_SITE_URL`.
* **What is kept:** the person's item in the main table (role `free` until there is a key) and a row in the waitlist table, platform `account`:
  `python website/waitlist_export.py --platform account`. An empty `consent` means: don't write to them. A new use of the address goes on the privacy page first.

## The app side (`familyphotos/licensing.py`)

* **Where the key lives:** `settings.json` in the app data folder (`%LOCALAPPDATA%\FamilyPhotos`) and
  `_PhotoLibrary/product-key.json` on the open drive, so it's entered once and known wherever the drive goes. The
  computer's key counts first, the drive's when that one is missing or no longer works. Copy drive leaves the
  file out: a copy carries the photos, not the buyer's key; each family member enters their own (Family plan) or
  uses the free Viewer.
* **When the app opens** (`ask` in the status, `askForKey` in `web/licence.js`): a drive without a working key asks
  each time the app opens. Once keys are required it's a choice, enter a key or use the free version, with what each does,
  and no "Don't ask again"; the top bar then says "Unlock everything" until there's a key. Before that it's "Not now". If only this computer has a key, it
  offers to keep it on the drive too. A copy someone was given is never asked.
* **More than one drive:** a key isn't tied to a drive or to what's on it. A new drive opened on a computer that has the key is
  unlocked straight away (and offered the key to keep). On another computer the same email unlocks it again: a relative with a key types
  their own email, approves it themselves, and gets the key they already have, so no family key is used. That computer is counted.
* **The key isn't shown** unless asked for: `status` never carries it, only `GET /api/licence/key`, which Show my key and Copy my key
  call. The keys page keeps it off the page the same way.
* **Check:** `read_key` verifies the signature with `PUBLIC_KEY_HEX` (the `cryptography` package, already a
  dependency for hidden photos). `clean_key` finds the key in whatever was pasted: line breaks, `> ` quote marks,
  invisible characters and the rest of the email don't matter. A bad or taken-back key never replaces a saved one.
* **Revoked keys:** when `SITE_URL` is set and a key is saved, the app fetches `/api/licences/revoked` in the
  background at most once a week, and right after a key is entered, and keeps the list in `settings.json`. Offline or site down: the last list
  stays and nothing else changes. With `SITE_URL` empty the app never goes online for keys.
* **Levels** (`GET /api/licence`): `admin` (override), `licensed` (genuine, not revoked key), `viewer`.
* **Page:** Manage › Settings and help › Product key (`web/licence.js`): the level, the key's plan and email,
  show/copy/replace/remove, links to buy and to the keys page once `SITE_URL` is set, and, until keys are on sale, the admin override.
* **Unlock everything:** without a key that page is instead what the free version does next to what a key adds, what's waiting on
  this drive (faces to name, extra copies, blurry photos), and the prices, asked from `GET <site>/api/tiers` when the page is
  opened (`GET /api/licence/shop`; offline it shows none). While sales are closed it leads to the waitlist. The top bar, Manage
  and the dialog on every locked feature, which names that feature, all lead there.
* **Unlocking with the buyer's email** (`unlockWays` in `web/licence.js`, `licensing.ask_buyer`): the app sends the buyer's email,
  and the relative's own if they're asking, to `POST /api/unlock/ask`. The buyer gets an email saying who
  asks, and presses Approve on the keys page (`/api/unlock/answer`); opening the link is not enough. The app polls
  `/api/unlock/check` and saves the key it gets, checked offline like a pasted one. A relative gets one of the Family plan's
  keys; a Personal plan has none to give. One request a minute per buyer, gone after 30 minutes, and the site answers the
  same for an email nobody bought with. The key itself can always be pasted, with no internet.
* **App endpoints:** `GET /api/licence`, `/api/licence/key`, `/api/licence/ask`, `/api/licence/shop`; `POST /api/licence/key {key}`, `/api/licence/drive` (keep it on the drive too),
  `/api/licence/remove`,
  `/api/licence/override {mode: auto|off}`, `/api/licence/refresh`.

* **Work the app starts by itself:** the lock on requests can't see it, so it asks `licensing.unlocked_for(lib)`: picking up
  AI tag files (when a drive opens and every few minutes) and carrying on with speech to text. Without a key both wait.

## What gets around it, and what doesn't

| Tried | What happens |
| --- | --- |
| Closing the question, or never answering | the free version: every change is refused by the server, not by the page |
| A made-up or altered key, a key put into the settings or onto the drive by hand | the signature fails: free version |
| Deleting the settings, or the drive's key file | no key: free version |
| Editing the saved list of taken-back keys | a time in the future or a broken list counts as never asked, so it's fetched again |
| Staying offline | a good key keeps working (on purpose); a refunded one is found out at the next connection |
| The admin override, or a stand-in public key | ignored by the released exe |
| Sharing a key | works on 2 computers; a third has to replace one, 3 times a year. A computer that never goes online isn't counted |
| An older version, the source code, a patched exe, or editing the library's database | works: nothing on a person's own computer can stop this |

## Counting computers

A key covers `pcs` computers, with any drives and any photos (the owner's choice: a relative has another computer, while one person
with many drives keeps the same two).

* The app makes a random id (`settings.json` `computer_id`) and sends it with the key when a key is entered, the first time
  something is changed here with a key (also one kept on the drive; only looking never counts), and once a week after that.
* The website keeps `{computers: [{id, since, seen}], swaps}` for each key id, in its own row (`store.get_seats`).
* Not on the list and no room: `ok: false`. The app then treats the key as not working on this computer and says so
  (`licensing._full`). Typing the email leads to the approve page, which offers to replace one of the computers.
* A replaced computer finds out at its next weekly check. No answer from the website never locks anything.
* `SWAPS_A_YEAR` (3) computers can be taken off a key in a year; `orders.py reset-computers <key id>` starts again.
* Apps up to 2.29 send no id and aren't counted. Keys made with `issue_key.py` aren't on record and aren't either.

## Admin override

For development, and for builds from before keys were needed. In a released app that needs keys it unlocks nothing.

| Mode | Where it's set | Effect |
| --- | --- | --- |
| `auto` (default) | nothing set, or Manage › Product key, or `settings.json` `licence_override` | unlocks nothing, because `KEYS_REQUIRED` is `True`; everything was unlocked while it was `False` |
| `off` | the same places, or `KINSHELF_LICENCE_OVERRIDE=off` | the real thing: Viewer unless there's a key. Use it to see what a family without a key sees |
| `on` | `KINSHELF_LICENCE_OVERRIDE=on`, **from source only** | everything unlocked always; ignored by the released exe |

Why it's safe to leave in: `auto` turns itself off when keys go on sale, the page can only choose `auto` or
`off`, and nothing in a released exe can force `on` or swap the public key (`KINSHELF_LICENCE_PUBLIC_KEY`
and `KINSHELF_SITE_URL` are also honoured from source only, for tests and the local test site).

After launch, Ben unlocks his own copies with a real key: buy one, or use "Give a free key" on
the numbers page (on the site's records, so the keys page and unlocking by email work). `website/issue_key.py` signs one offline that the site
knows nothing about.

## Going live (app)

1. `python website/make_licence_key.py` once; store the private key in SSM (see `infra/README.md`) and offline.
2. `PUBLIC_KEY_HEX` and `SITE_URL` in `familyphotos/licensing.py` are filled in. Check the public key matches `GET <site>/api/licences/public-key`.
3. Give yourself a key ("Give a free key" on the numbers page) or buy one, and enter it in the new build before release.
4. `KEYS_REQUIRED = True` is set, ahead of opening sales. From that release on, computers without a key are in the Viewer.
   Until keys are on sale, the buy button leads to the waitlist, and testers need a key given to them (step 3).

To try the whole loop before then, run from source against the local test site:
`KINSHELF_LICENCE_PUBLIC_KEY=<public key printed for website/.local/licence-signing-key.txt>`
`KINSHELF_SITE_URL=http://localhost:8080 python run_app.py`.

## Possible later (not built)

* Short-lived signed "revoked list" so a cached list can't be edited (today a person can delete it from
  `settings.json`, the same as never going online).
