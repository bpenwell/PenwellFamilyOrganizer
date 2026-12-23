# Launch day: from waitlist to a real sale

Do the steps in order. The site must be able to sell **before** the app starts asking for keys: from the release
in step 5 on, every computer without a key becomes the free Viewer, including your own and your family's.

Commands run from the repository folder, signed in to AWS as an administrator (CloudShell works; the region is us-east-2). `SITE` is
`https://handdowndrive.com`, or the `*.cloudfront.net` address until the domain is on.

Code changes marked (now) can be merged ahead of time; the ones marked (day) flip the switch.

## What "open sales" needs

`python website/open_sales_check.py` asks the live site what is missing. It needs no sign-in, so Claude can run it by running
the Website and infra workflow and reading the end of its deploy log. The pull request that sets `"sales_open": true` stays red, and a
deploy with it stops, until the first two are true. The site itself also refuses to sell while Stripe is in test mode.

| Only the owner can | How it's checked |
| --- | --- |
| Amazon SES production access (step 1) | the check, by itself |
| Live Stripe keys: `python3 infra/deploy.py stripe` (step 7.1), Stripe account name, statement name and receipts (step 1) | the check for the keys; the first payment page for the names |
| Sales tax: decide, and register if needed (step 1) | nothing can check this: the owner says so |
| Say "open sales" | |

Everything after that is a merge: the website change (step 7.2), then, once the owner's own purchase worked, the app release (step 8).

Tests run on every change: buying each plan and drive, the emails, a bought key unlocking the app, a refund locking it again.

## The days before

### 1. Things that take someone else's time

| What | How | Check |
| --- | --- | --- |
| Email to strangers | AWS › SES › Account dashboard › Request production access (about a day) | `python3 infra/deploy.py check` has no SES line |
| Domain and certificate | `hostedZoneId` in `infra/cdk.json` (`python3 infra/deploy.py setup`), merge | `https://handdowndrive.com` and `https://www.handdowndrive.com` open with a padlock |
| Legal pages | filled in: name, address and email | `python website/preflight.py` has no `site/…` lines; no yellow text on the pages |
| Stripe account | rename it from KinShelf, statement name, support email, receipts on (`PRODUCTION.md`) | the test checkout page says Hand-Down Drive |
| Business license | [Washington asks for one](https://dor.wa.gov/open-business/apply-business-license) if you sell something that sales tax is collected on, or do business under a name other than your full legal name. Applying online takes about 10 business days | the licence number (UBI) arrives |
| Sales tax | decide with an accountant, register in Stripe Tax, then `stripeAutomaticTax: true` in `infra/cdk.json` | a test checkout with a home-state address adds tax |
| Alerts | set the `ALERT_EMAIL` repository variable (GitHub › Settings › Secrets and variables › Actions › Variables), deploy, then click **Confirm subscription** in the email from AWS Notifications. Nothing is sent before that click | AWS › SNS › Subscriptions (us-east-2) says Confirmed; then the test in `PRODUCTION.md` › When something breaks |

### 2. Where replies and drive orders go

Every email says "just reply". Replies go to `supportEmail` in `infra/cdk.json`, and so do drive orders. To send drive orders
somewhere else, save that address in AWS and restart the site:

```
aws ssm put-parameter --region us-east-2 --type String --overwrite --name /handdowndrive/orders-email --value "WHO-SHIPS-ADDRESS"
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

### 4. A full rehearsal in Stripe test mode (optional)

The tests play the same steps against a pretend Stripe, and `deploy.py stripe` tries the website's key on real payment pages. To
also see it with your own eyes: with selling switched on for the rehearsal (step 6 on a branch, `python website/dev_server.py --stripe`, see `README.md`),
card `4242 4242 4242 4242`:

1. Buy Personal, Family, a drive with a Personal key, and a drive with a Family key. Each email arrives, once.
2. Paste a key into a build with the public key (step 5, built from the branch): it says the plan's name.
3. Send a family key, take it back.
4. Refund the drive with a key: the key is listed at `/api/licences/revoked`, and whoever ships gets a DON'T SHIP email.

## Launch day

### 5. Prepare the app release, don't merge it yet (day)

One pull request:

* `familyphotos/licensing.py`: `KEYS_REQUIRED = True`. The public key and the site address are already in it: the app takes and
  checks keys today, and locks nothing without one.
* `changes/keys-on-sale.md`: `minor` on the first line, then in everyday words: looking, searching, playing and naming three people stay
  free; organizing now needs a product key; nothing on the drive changes; where to paste it (Manage › More tools ›
  Product key). People who organized for free until now read this first, so say it plainly.

*Check:* the pull request's tests are green. Install its build on a computer and see: without a key, browsing works and
three people can be named, and the fourth asks for a key; with a key from this site, everyone can be named.

Sign keys for yourself and your testers now. `KINSHELF_LICENCE_SIGNING_KEY` is the private key; don't leave it in the shell history:

```
read -rs KINSHELF_LICENCE_SIGNING_KEY && export KINSHELF_LICENCE_SIGNING_KEY
python website/issue_key.py you@example.com
unset KINSHELF_LICENCE_SIGNING_KEY
```

### 6. Prepare the website change, don't merge it yet (day)

One pull request: `"sales_open": true` in `website/backend/tiers.json`, and take "Keys aren't on sale yet" out of the repo's front page
(`README.md`; buyers see it, the app is downloaded from there). The buy, drive and download buttons replace the
waitlist (the Mac, Linux and phone waitlists stay). The sale wording is already on the pages, waiting for that switch:
`python website/dev_server.py --on-sale` shows it.

### 7. Real money on, then the website (day)

1. `python3 infra/deploy.py stripe`, answer `y`, and paste the **live** restricted key (`rk_live_…`, Checkout Sessions: Write), then the
   live secret key it asks for once. This makes the live products and the live webhook. It then opens a payment page for every plan and
   drive with the website's key and closes it unpaid. If Stripe refuses one, the message says why and the site keeps its old key.
2. Merge the website pull request. It deploys by itself in about 5 minutes.

*Check, in a private browser window:*

* `curl -s SITE/api/tiers` shows `"sales_open": true` and `"payments": "stripe"`.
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

*Undo:* a release can't be taken back from computers that have it. Put `KEYS_REQUIRED = False` back with a new `changes/` file
and merge: that release unlocks everything for everyone again, and saved keys are kept for later.

### 9. Tell people

* The launch list: `python website/waitlist_export.py --platform windows -o ../launch.csv` (outside the repo, which is public). Only this
  list: the Mac, Linux, iPhone and Android ones were promised an email when *their* version is ready. They agreed to **one** email, so make it count, once steps 7 and 8 are checked.

## The first two weeks, daily

* Stripe › Webhooks: any event that isn't 200? A failed one is an email that didn't go out. Stripe sends it again for up to 3 days and
  the site then sends only what's missing. The reason is in CloudWatch › Log groups › the ApiLogs group (search `wasn't sent`).
* `python website/orders.py list`: a line with EMAIL NOT SENT is a buyer without a key (`orders.py resend <order>`).
* `python website/orders.py to-ship`: drives to set up, the most urgent first. After the post office:
  `orders.py shipped <order> usps <tracking>` emails the buyer. Can't make the date? `orders.py delay <order> <new date>` *before* it. Late, lost or returned drives: `PRODUCTION.md` › Drives.
* Refunds: refund in Stripe, nothing else to do. A **full** refund takes the key back. For a drive with a key where the person keeps
  the key, refund only the drive's part: a partial refund changes nothing on the site and sends no email, so write to them.
* Questions: ready answers, and the daily and weekly routine, are in [SUPPORT.md](SUPPORT.md). The site is down: `PRODUCTION.md` ›
  When something breaks.
