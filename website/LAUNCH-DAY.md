# Launch day: from waitlist to a real sale

Do the steps in order. The site must be able to sell **before** the app starts asking for keys: from the release
in step 5 on, every computer without a key becomes the free Viewer, including your own and your family's.

Commands run from the repository folder, signed in to AWS as an administrator (CloudShell works; the region is us-east-2). `SITE` is
`https://handdowndrive.com`, or the `*.cloudfront.net` address until the domain is on.

Code changes marked (now) can be merged ahead of time; the ones marked (day) flip the switch.

## The days before

### 1. Things that take someone else's time

| What | How | Check |
| --- | --- | --- |
| Email to strangers | AWS › SES › Account dashboard › Request production access (about a day) | `python3 infra/deploy.py check` has no SES line |
| Domain and certificate | `hostedZoneId` in `infra/cdk.json` (`python3 infra/deploy.py setup`), merge | `https://handdowndrive.com` and `https://www.handdowndrive.com` open with a padlock |
| Legal pages | the highlighted blanks, and the privacy and terms wording about AI tags, delivery address and analytics | `python website/preflight.py` has no `site/…` lines; no yellow text on the pages |
| Stripe account | rename it from KinShelf, statement name, support email, receipts on (`PRODUCTION.md`) | the test checkout page says Hand-Down Drive |
| Sales tax | decide with an accountant, register in Stripe Tax, then `stripeAutomaticTax: true` in `infra/cdk.json` | a test checkout with a home-state address adds tax |

### 2. Where replies and drive orders go

Every email says "just reply". The sending address (`hello@…`) has no mailbox, so without this replies
bounce, and a paid drive order tells nobody. These are private, so they live in AWS, not in this public repo:

```
aws ssm put-parameter --region us-east-2 --type String --overwrite --name /handdowndrive/support-email --value "SUPPORT-ADDRESS"
aws ssm put-parameter --region us-east-2 --type String --overwrite --name /handdowndrive/orders-email --value "WHO-SHIPS-ADDRESS"
```

`orders-email` is optional: drive orders go to the support address without it. The site reads these when it
starts, so restart it (a deploy with no changes doesn't):

```
FN=$(aws cloudformation describe-stacks --region us-east-2 --stack-name HandDownDriveSite --query "Stacks[0].Outputs[?OutputKey=='ApiFunctionName'].OutputValue" --output text)
aws lambda update-function-configuration --region us-east-2 --function-name "$FN" --description "restarted $(date -u +%FT%TZ)"
```

*Check:* ask for a link on `SITE/account.html`, reply to the email, and see the reply arrive.
*Undo:* `aws ssm delete-parameter --region us-east-2 --name …`, restart again.

### 3. The key pair matches

The private half was made by `deploy.py secrets`. The public half goes into the app in step 5. Ask the site which one it uses:

```
curl -s SITE/api/licences/public-key
```

*Check:* it equals the public key saved in the password manager. **If they differ, stop**: every key sold would be
refused by the app. (Do not run `make_licence_key.py` again; a new pair makes every sold key useless.)

### 4. A full rehearsal in Stripe test mode

With selling switched on for the rehearsal (step 6 on a branch, `python website/dev_server.py --stripe`, see `README.md`),
card `4242 4242 4242 4242`:

1. Buy Personal, Family, a drive, and a drive with a key. Each email arrives, once.
2. Paste a key into a build with the public key (step 5, built from the branch): it says the plan's name.
3. Send a family key, take it back.
4. Refund the drive with a key: the key is listed at `/api/licences/revoked`, and whoever ships gets a DON'T SHIP email.

## Launch day

### 5. Prepare the app release, don't merge it yet (day)

One pull request:

* `familyphotos/licensing.py`: `PUBLIC_KEY_HEX = "<64 characters from step 3>"` and
  `SITE_URL = "https://handdowndrive.com"` (no `/` at the end).
* `changes/keys-on-sale.md`: `minor` on the first line, then in everyday words: looking, searching and playing stay
  free; organizing now needs a product key; nothing on the drive changes; where to paste it (Manage › More tools ›
  Product key). People who organized for free until now read this first, so say it plainly.

*Check:* the pull request's tests are green. Install its build on a computer and see: without a key, browsing works and
naming a face asks for a key; with a key from this site, naming works.

Sign keys for yourself and your testers now. `KINSHELF_LICENCE_SIGNING_KEY` is the private key; don't leave it in the shell history:

```
read -rs KINSHELF_LICENCE_SIGNING_KEY && export KINSHELF_LICENCE_SIGNING_KEY
python website/issue_key.py you@example.com
unset KINSHELF_LICENCE_SIGNING_KEY
```

### 6. Prepare the website change, don't merge it yet (day)

One pull request:

* The waitlist switch off, as its own notes in `README.md` say, so the buy buttons are back.
* `website/backend/tiers.json`: `"presale": false`. This alone changes the buy buttons (Pre-order → Buy), the note above the
  prices, the key emails, the keys page, the thank-you page and what search engines read.
* `website/backend/tiers.json`: set `list_price_cents` equal to `price_cents` unless the higher price was really charged (see
  "The struck-through price" below).
* `website/site/index.html`:
  * nav and hero buttons: "Pre-order" → "Get your key", "Pre-order – pay once" → "Get your key – pay once"
  * delete the question "What does pre-order mean?"
  * "your product key will be checked" → "your product key is checked" (twice)
  * "Try it free on Windows" → "Get the free Viewer": after step 8 the free download no longer organizes
* `website/site/terms.html` section 2 and `refunds.html` "Pre-orders": keep them only if someone pre-ordered.
* The download link: `viewer.download_url` in `tiers.json` →
  `https://github.com/bpenwell/PenwellFamilyOrganizer/releases/latest/download/HandDownDrive.exe`, which starts the
  download instead of opening a page for programmers. It always follows the newest release.

*Check:* `python -m pytest -q website infra/tests`, and `grep -rniE "pre-?order|waitlist" website/site` finds only what
you mean to keep (the Mac, Linux and phone waitlists stay).

### 7. Real money on, then the website (day)

1. `python3 infra/deploy.py stripe`, answer `y`, and paste the **live** restricted key (`rk_live_…`, Checkout Sessions: Write), then the
   live secret key it asks for once. This makes the live products and the live webhook.
2. Merge the website pull request. It deploys by itself in about 5 minutes.

*Check, in a private browser window:*

* `curl -s SITE/api/tiers` shows `"presale": false` and `"payments": "stripe"`.
* `python3 infra/deploy.py check` has no "test mode" line.
* Buy Personal with your own card. Within a minute: the thank-you page says "Order confirmed", one email arrives,
  and its key works in the build from step 5.
* Stripe › Developers › Webhooks: the event shows 200. Refund it in Stripe: the refund email arrives and the key's id is in
  `SITE/api/licences/revoked`.

**Don't go on until that purchase worked.**

*Undo:* revert the website pull request (selling stops, the waitlist is back, about 5 minutes). Keys already sold stay good.
To go back to test mode, run `deploy.py stripe` again with test keys, and only after selling has stopped.

### 8. The app release (day)

Merge the pull request from step 5. GitHub builds it and publishes the release (about 20 minutes).

*Check:* the release has exactly one `HandDownDrive.exe`; the download link on the site gets it; on a computer with the old
version, App updates offers it and it opens as the Viewer; paste your key and organize something.

*Undo:* a release can't be taken back from computers that have it. Put `PUBLIC_KEY_HEX = ""` back with a new `changes/` file
and merge: that release unlocks everything for everyone again, and saved keys are kept for later.

### 9. Tell people

* The waitlist: `python website/waitlist_export.py -o waitlist.csv` (keep the file out of the repo). They agreed to **one** email, so make it count, once steps 7 and 8 are checked.
* Anyone who pre-ordered: tell them to update and paste their key. Nothing sends this by itself. Their 30-day refund runs from today.

## The first two weeks, daily

* Stripe › Webhooks: any event that isn't 200? A failed one is an email that didn't go out. Stripe sends it again for up to 3 days and
  the site then sends only what's missing. The reason is in CloudWatch › Log groups › the ApiLogs group (search `wasn't sent`).
* The orders mailbox: drives to set up. Send the tracking number yourself, by replying to the buyer.
* Refunds: refund in Stripe, nothing else to do. A **full** refund takes the key back. For a drive with a key where the person keeps
  the key, refund only the drive's part: a partial refund changes nothing on the site and sends no email, so write to them.

## The struck-through price

The cards show ~~$49~~ and ~~$89~~ next to the launch prices. Nobody was ever charged those. Showing a "was" price that was never
really charged can count as a deceptive reference price (in the US, the FTC's Guides Against Deceptive Pricing), and it is exactly
what a buyer worried about scams looks for. This is a flag, not legal advice. Choose one:

* **Simplest and safest:** `list_price_cents` = `price_cents`. One price, no line through anything.
* **A true launch offer:** no line-through; say "$39 at launch. Goes up to $49 on <date>." Only with a date, and only if the price
  really goes up that day.
