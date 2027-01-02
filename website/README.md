# Hand-Down Drive website

The marketing and purchase site for Hand-Down Drive, with its small backend: checkout, licence keys and
family keys. It lives in this repo for now and is self-contained (`website/` + `infra/`), so it can move
to its own repositories later. It does not touch the desktop app.

## Waitlist only, until launch

`"sales_open"` at the top of [`backend/tiers.json`](backend/tiers.json) is the launch switch.

* `false` (before December 24, 2026): every buy and download button on the site joins the waitlist, and `POST /api/checkout` answers 403, so no
  payment page can open. Prices, plans and drives still show. Anything other than `true` counts as `false`.
* `true` (now): the buy, drive and download buttons show. Change that one line, merge, and the deploy does the rest.

`python website/dev_server.py --on-sale` shows the launched site on your computer without changing the file.
Refunds, the keys page and keys made with `issue_key.py` work either way. In `site/prices.html` and `site/download.html`, parts marked `when-wait` show before
launch and `when-sale` after.

The deployed site also stays shut while Stripe is in test mode, whatever the switch says, because a test card would get a real key
for nothing. `GET /api/ready` says what is still missing, and `python website/open_sales_check.py` puts it in words.

## Try it on your computer

```
python website/dev_server.py            # then open http://localhost:8080
python website/dev_server.py --reset    # start over with no orders, keys or emails
```

Python 3.10+ and nothing to install. Local test mode is fully offline:

* **Payments are fake** (start with `--on-sale` to see them if the switch is off). "Buy" goes to a pretend checkout page (`mock-checkout.html`) instead of Stripe.
* **Emails are fake.** They're printed in the terminal and shown at http://localhost:8080/dev-inbox.html,
  with working links.
* **Orders and keys** are kept in `website/.local/store.json`, and keys are signed with a test key made on
  first run (`website/.local/licence-signing-key.txt`). That folder is ignored by git.

A full walk-through: pre-order Family with any email → Pay (pretend) → open the mock mailbox → click the
keys-page link → copy your key → send a key to a family member → open their email in the mock mailbox →
take their key back. `POST /api/mock/refund {"session": "ord_…"}` plays a refund: the key is revoked.

### With Stripe's test mode

```
export STRIPE_SECRET_KEY=sk_test_...        # Stripe Dashboard › Developers › API keys (test mode)
stripe listen --forward-to localhost:8080/api/stripe/webhook   # prints whsec_...; leave it running
export STRIPE_WEBHOOK_SECRET=whsec_...
python website/dev_server.py --stripe
```

Pay with card 4242 4242 4242 4242 on Stripe's page; refund it in the Dashboard to see the key revoked.
Emails still land in the mock mailbox. Live keys are refused in this mode. The test-mode account needs the
two products too (`kinshelf_personal`, `kinshelf_family`; see [PRODUCTION.md](PRODUCTION.md)).

## Prices

A drive you can't get right now: add `"sold_out": true` to it in `tiers.json`. Never delete a drive or plan that was ever sold, or its
orders can't be refunded or shipped.

All prices and seat counts are in [`backend/tiers.json`](backend/tiers.json). The page, the checkout
and the invite limits read that file, so a price change is a one-line edit.
A price for a while is the `deal` block there: which key, the price, the last day and the moment it ends. The server puts the
usual price back by itself (`config.apply_deal`), and the banner on `/prices` goes with it.

| id | name | price | keys |
| --- | --- | --- | --- |
| (none) | Viewer | free | none needed |
| personal | Personal | $39 | 1 (2 PCs) |
| family | Family | $69 | 5: the buyer + 4 family (2 PCs each) |
| drive-2tb + personal | 2 TB drive + Personal key | $209 | 1 |
| drive-2tb + family | 2 TB drive + Family key | $239 | 5 |

The drive is always sold with a key (`needs_key`), and the site names its exact model. See [PRODUCTION.md](PRODUCTION.md) › Drives.

`"presale"` stays `false`: selling starts with a working paid app, not with pre-orders (`true` turns the pre-order
wording in the emails and on the keys page back on). Anyone can browse a drive with the free Viewer; a key is for organizing.
The reasoning is in the market research doc (Hand-Down Drive market feasibility).

## The blog

One or two useful posts a week, at `/blog`. Each post is its text in `blog/<slug>.html`, a line in `blog/posts.json` and a picture drawn from
`blog/pictures/<slug>.html`. `python website/tools/make_blog.py --pictures` writes the pages, the list, and the feed (`/blog.xml`)
into `site/`; commit them too. The sitemap reads `posts.json`. Leave out `--pictures` when only words changed.

Posts written ahead wait outside this repo, because it is public. `python website/tools/release_post.py <folder>` puts one in, dated today,
and links to it from older posts.

* Open every page a post links to, and say so in the post when sources disagree or a step wasn't tried.
* Never change a slug after publishing. Set `updated` only after a real change. No prices in a post: link to `/#prices` (the home page sends that on to `/prices`).
* This repo is public: a story about a real person needs their yes to the finished page first, and their photos never go here without it.

## Waitlists

Until sales open, `windows` is the launch list, and it remembers which plans or drives each person selected (`wants`). iPhone
and iPad, and Android have their own at the end of `/prices`, before and after launch. The Mac and Linux lists closed when those versions came
out: nobody can join them, and the export still has them.
`POST /api/waitlist {platform, email, consent: true, wants: ["family"]}` saves the email in its own DynamoDB table
(`platform` / `email`, output `WaitlistTableName`). Joining sends no email. A hidden honeypot field and a
per-address limit keep scripts out. The platforms are listed in `backend/kinshelf_web/waitlist.py`.

The download page has an optional box, "Want the link by email?", kept in the same table as platform `tips`. It is hidden, and the API refuses it, until
`tips_emails` in `tiers.json` is `true`. Saving the address is all the site does: turn it on only once those emails are really being sent (from Loops, in a team of
its own, never the one of the company's other product). The numbers page leaves these people out of the waitlist.

To write to everyone when a version ships, export the list (your own AWS credentials, read-only):

```
python website/waitlist_export.py -o ../waitlist.csv         # every list (outside the repo: it's public)
python website/waitlist_export.py --platform windows -o ../launch.csv   # everyone waiting for the launch
python website/waitlist_export.py --platform linux -o ../linux.csv
python website/waitlist_export.py --local                    # the local test site's list
```

## Licence keys

No passwords. A free account is an email address somebody opened a link on ([docs/licensing.md](../docs/licensing.md), Signing in). Paying emails the buyer a **licence key** and a link to their **keys page**.

```
KS1.<payload>.<signature>      both base64url; payload is JSON:
{"by":"","email":"ann@example.com","id":"k7m2q9xd4b","issued":"2026-12-20","pcs":2,"role":"owner","tier":"family","v":1}
```

The signature is Ed25519 over `b"kinshelf-licence-v1\n" + payload`, made with a private key only the site
holds. The desktop app will keep the public key and check keys **offline** (`licence.read_key`), so keys
work with no network. `ed25519.py` is a plain-Python RFC 8032
implementation (Lambda has no compiled crypto packages); the tests check it against the RFC's vectors and
the `cryptography` package.

* **Keys page.** Opened from an emailed link (`account.html#link=…`, 7 days), which the page swaps for a
  30-day session in the browser tab. "Email me a link" sends a fresh one (at most one per 10 minutes, and
  the same answer whether or not the email has keys; an address we don't know gets a link that makes a free account). "Sign out everywhere" ends every link and session.
* **Personal to Family** (`upgrades.py`). The keys page offers Family for the difference between today's two prices (while a deal makes both cost the same, the move is free: one press, no payment page, an order of $0). The key keeps its id and its
  computers and is signed again with the bigger plan, so the old text and the new one both work and nobody is locked out. It is a Family key
  while one of the payments for the move stands. If the first payment is refunded too, the key stops and the owner gets a "REFUND NEEDED" email
  for the rest. On Stripe it uses the Family product with the smaller amount, and discount codes don't apply. The numbers page counts the money, not
  another order.
* **Family keys.** The buyer of Family types a family member's email; that person gets their own key
  (`role: family`, `by: <buyer>`) and their own keys-page link. "Take back" revokes the key and frees the
  seat. Revoked key ids are public at `GET /api/licences/revoked`; an app that is online can check them now
  and then, but nothing depends on it.
* **Buying again** adds a key and keeps the bigger plan. A family member who buys their own leaves the old
  family (that key is revoked and the seat goes back to the buyer).
* **Gifts.** The gift buttons on `/prices#gift` (`gift: true` at checkout) email the buyer a page with a card to print (`gift-card.html`, `gift.js`) instead of
  a key. The key is made when somebody types the card's code and their own email on `/gift` (`POST /api/gift/open`); until then nobody but the buyer hears
  from us, and we never ask who it's for. The code (`gift_code` on the order, looked up through the item `gift_<code>`, whose `to` is who opened it) has no end date and works once. The 30 days for a refund start
  at payment, and a refund stops the card and the key. The names and note on the card never leave the buyer's browser.
* For the app and support: `GET /api/licences/public-key`, `POST /api/licences/check {key}`.

Make the real signing key once with `python website/make_licence_key.py` (it prints the AWS command to
store it). The app side (offline check, the free Viewer lock, the admin override until keys go on sale) is
`familyphotos/licensing.py`; the contract between the two is [docs/licensing.md](../docs/licensing.md).
"Give a free key" on the numbers page makes one for yourself, testers and gifts, kept on the site's records so the keys page and
unlocking by email work. `python website/issue_key.py you@example.com` signs one offline, which the site knows nothing about.

## How it fits together

* `site/` plain HTML, CSS and JavaScript (no build step, no web fonts). Cookieless PostHog analytics, see below. Checkout is Stripe's hosted page, so
  no Stripe script runs on this site. `terms.html`, `privacy.html` and `refunds.html` are drafts to review
  (fill-ins are highlighted). `mock-checkout.html` and `dev-inbox.html` exist only locally; the AWS deploy
  leaves them out.
* **Buying takes one press** (`site/buy.js`): the button makes the order and opens Stripe's page, which asks for the email. The order has an empty `email` until
  Stripe says who paid. On the home and phone pages a button sells the key that gives the most for the lowest price; without the prices it is a link to `/prices`.
* `backend/kinshelf_web/` the API (standard library Python; `boto3` in Lambda).
  The same `App` runs in Lambda (`lambda_entry.handler`) and in `dev_server.py`.
  * `app.py` routes: tiers, checkout, Stripe webhook, refunds, keys page, family keys, licence checks
  * `licence.py` + `ed25519.py` licence keys; `auth.py` emails and signed page links
  * `store.py` memory / JSON file / DynamoDB
  * `numbers.py` counting visits and the owner's numbers page
  * `mailer.py` mock outbox / Amazon SES; `emails.py` the email texts; `email_receipt.py` the HTML of the key emails (pictures: `tools/make_email_pictures.py`)
  * `payments.py` mock / Stripe (Checkout Sessions over plain HTTPS, `Stripe-Signature` webhook check)
* `tools/make_og.py` copies the logo from `brand/` (repository root) into `site/assets/` and redraws `og.png` (link
  preview card), `apple-touch-icon.png`, `icon-512.png` and `site/favicon.ico`; run it by hand after a logo change
  and commit the results (needs Playwright with Chromium).
* `tests/` run with `python -m pytest -q website`.

### Analytics

PostHog, set up to suit a family-photo audience: **cookieless** (`cookieless_mode: "always"`; PostHog counts
visitors with a hash of the day, browser and IP that it never stores), no local storage, no person profiles,
no session recording, no autocapture, no heatmaps. Visitors with Do Not Track or Global Privacy Control on
send nothing. Page addresses lose their `#fragment` and every query value except campaign tags (`utm_*`,
`gclid`, `ref`…) before they are sent, so keys-page links and order ids never reach PostHog.

* Off unless `POSTHOG_KEY` is set (the public `phc_…` project key; `POSTHOG_HOST` defaults to
  `https://us.i.posthog.com`). `GET /api/config` hands it to the pages; `site/analytics.js` then loads
  posthog-js from PostHog's CDN. Locally it stays off unless you set `POSTHOG_KEY` before `dev_server.py`.
* The PostHog project needs **Settings › Web analytics › Cookieless tracking** turned on, or it drops the events.
* Blocked by an ad blocker? The site works the same; only the count is lower. A reverse proxy
  (`/ingest` on CloudFront → PostHog) would fix that later; set `POSTHOG_HOST` to it.

| Event | Where | Properties |
| --- | --- | --- |
| `$pageview`, `$pageleave` | every page | address (cleaned), referrer, campaign tags |
| `waitlist_opened` | a waitlist button (email box opens) | `platform`, `wants`, `where` (part of the page) |
| `waitlist_submitted` | the visitor sees "You're on the list" (the browser's side of `waitlist_joined`) | `platform`, `wants`, `where` |
| `waitlist_failed` | joining answered with an error | `platform`, `where`, `error` |
| `waitlist_joined` | server, someone new joined a list | `platform`, `wants`, `ref` |
| `cta_clicked` | the buttons and links between pages (`hero_download`, `hero_key`, `price_prices`...; all in `numbers.BUTTONS`), and "try it free first" by the prices (`try_first`; until January 1, 2027 also `try_first_order` in the order box) | `cta` |
| `prices_failed` | the prices could not load, twice | |
| `download_clicked` | a file was downloaded: pressed on the download page, or started by itself because they came from "Download it free" (`download#start`) | `where` |
| `pricing_viewed` | price section scrolled into view (once a page view) | `presale`, `waitlist` |
| `video_watched` | a demo video played for 10 seconds (once a page view) | `video` |
| `sent_to_pc` | on a phone, "Download it free" emailed the download link (`site/topc.js`, `POST /api/download-link`, once a page view) | `how` (`email`; until January 1, 2027 also `share`, `copy`), `where` |
| `faq_opened` | a question opened | `question` |
| `checkout_opened` | a buy button was pressed (until January 1, 2027 it opened a box that asked for the email) | `tier`, `drive`, `gift`, `value`, `currency` |
| `checkout_started` | the order is made and payment opens | `tier`, `value`, `currency`, `payments`, `gift`, `upgrade` (from the keys page) |
| `checkout_failed` | checkout answered with an error | `tier`, `drive`, `error` |
| `purchase_completed` | thank-you page once the order is paid (once per order) | `tier`, `revenue`, `currency` |
| `key_copied` | keys page, Copy key | `tier` |
| `order_fulfilled` | server, when an order is paid and its key emailed (the count to trust: ad blockers can't hide it) | `tier`, `revenue`, `currency`, `presale`, `repeat_buyer`, `upgrade`, `payments`, `live`, `ref`, `gift` |
| `gift_opened` | server, the code on a gift card was used | `tier` |
| `family_key_sent` | server, a buyer sends a family key | `tier`, `keys_used`, `keys_allowed` |

Server events use the order id (or a throwaway id) and never an email or a key. A new payment provider only
needs to call `App.fulfill(order_id)`, which sends `order_fulfilled`; keep `checkout_started` in `buy.js`.

### Your numbers

`/numbers` is a private page for the owner: visits, where they came from, the waitlist, orders, drives to ship, and what is left
after costs against the two margin rules. Nothing links to it and search engines are asked to skip it. To open it:

* `python3 infra/deploy.py numbers` in CloudShell prints a link that works for an hour (also before email is approved), or
* type the owner's address on the page, and the link is emailed. Only `numbersEmail` in `infra/cdk.json` gets one; any other
  address sees the same answer and gets nothing.

**The lasting link** (`/numbers#view=…`) shows the same numbers and never runs out, so it can be bookmarked. It can't change anything. It is in
that email and under "Your link to this page" when signed in, and a device that was signed in keeps showing the numbers with it. Whoever has it sees the numbers:
"Replace the link" ends the old one at once (`POST /api/numbers/view`).

Signed in, the device can change things for 30 days. To end every sign-in at once, change the session key in AWS (that ends buyers' keys-page
links too; they can ask for new ones). `python website/dev_server.py --sample` shows the page with made-up numbers.

* **Try buying a key** (owner only, `POST /api/numbers/buy`) opens the real payment page, also while sales are closed. In Stripe's test mode a test
  card pays; with live keys the price is $0. No sales tax is worked out, so it opens before Stripe Tax is set up. The webhook, key and emails are a buyer's; the order carries the ref name `mine`, so it isn't counted.
* **Give a free key** (owner only, `POST /api/numbers/give`) makes and emails a key without a payment. There's no order, so it never
  counts as a sale. An address with a working key is refused; `orders.py revoke-key` stops a key given by mistake.
* **A read-only code** (owner only, `POST /api/numbers/reader`, "Let a helper read these numbers" on the page) lets a person or a program call
  `GET /api/numbers?days=30` with `Authorization: Bearer <code>` for 90 days, and nothing else. Changing the session key ends it early.
* **Visits** are our own totals, one database item per day: no cookies, addresses or ids. Someone who comes back is counted again.
  The same counts are kept by the hour for a week (`HOURS`, `HPAGES`), and `?days=1` adds those up: the last 24 hours. Numbers are compared with the same number of days before, once
  that many were counted.
* **Who pressed a buy or waitlist button** lists those presses one by one, with the hour, page, kind of device and link (`PRESSES`, kept 200 days; before January 2, 2027 only the day). "That was me"
  (owner only, `POST /api/numbers/press`) takes one out of every count; it is a line in the log, so Undo puts it back. What was stored never changes.
  `POST /api/hit` takes only `visit`, `pricing`, `buy`, `waitbox`, `download`, `sent` and `video` (a demo video watched for 10 seconds), and skips robots and anyone with Do Not Track or
  Global Privacy Control. PostHog carries on beside it. Reloading a page, going back to it and coming back from paying aren't new visits.
* **How each page did** (a box for each page, and "Each link, page by page") comes from the same address: `{page, steps}`, sent together when somebody leaves the page, each step once for
  each time it was opened. `open`; `did` (moved the mouse, touched or typed: a program that checks links doesn't); `s25` to `s100` how far down; `t10` to `t180` seconds on the screen;
  `at-<data-part>` a part came into view; `b-<data-track-cta>` a button; `q-<data-ask>` a question. Only names in `numbers.py` (`PAGES`, `PARTS`, `BUTTONS`, `QUESTIONS`) are counted, so a new one in
  a page goes there too (a test checks). One database item for each day, page and kind of device, kept apart by link for the first 20 names. Totals only: nothing says which steps were the same
  person, and the privacy page promises that. So no "people who did this also did that", and nothing that follows somebody from page to page or into the app.
* **The owner's own visits** are left out of this page and of PostHog. Signing in on the page, or opening any page with `?internal=1`, marks that browser (`handdowndrive-mine` in
  local storage, and a cookie `handdowndrive_mine` that the server sets with `POST /api/numbers/device`, because Safari forgets local storage after a week away; the server skips whatever
  comes with it), and `analytics.js` then sends nothing from it; a sign-up or an order from there is kept with the ref name `mine` and not
  counted. "Your own visits" at the end of the page can also leave out the network you're on: only a keyed hash of its address is
  stored, and every visit, sign-up, order and app check-in from it is skipped. Visits counted before that can't be taken out.
* **Our own checks** (people, scripts, Claude) must never look like visitors. Give the program's User-Agent `HandDownDrive-check`, or, where that
  can't be set, open the first page with `?internal=1`: that marks the browser like the owner's (`?internal=0` takes it back). The numbers
  page and PostHog skip both, and any browser driven by a program (`navigator.webdriver`).
* **Links you post** can end in `?ref=name` (small letters, digits and dashes, up to 20). The name is kept with a sign-up and an order,
  so the page can say which link sold something. The first 40 names a day are kept apart. Each step is counted under the link's name too
  (`ref:<name>:<event>`), and a visit also as `on-windows`, `on-phone`, `on-mac` or `on-other`, told from the browser's User-Agent.
  `on-tablet` is counted beside `on-phone` (from January 2, 2027): a tablet can't run the app, but an iPad's browser says it's a Mac, so an ad for computers only may still reach it.
* **From visit to order** has a list of the links: pick one, and the steps are of its visits alone, up to "Went to pay" (orders made with that name, paid or not) and "Paid". New free
  accounts are only in the steps of all links: the app doesn't know which link brought somebody, and the privacy page promises that.
* **Meta's "landing page views"** say nothing here: Meta counts them with its pixel, which this site doesn't have, or in its own in-app browser, which an ad shown on computers only
  doesn't open in. What is left is an estimate. Compare an ad's link clicks with the visits of its `?ref=` name.
* **Ads** use the names `ad-full`, `ad-tapes`, `ad-story`, `ad-bill` and `ad-names`, with `-2`, `-3`… for a later round. The home page tells the maker's own story
  (free download); `site/hero.js` puts the words and picture of `ad-story` ("my dad's photos"), `ad-names` ("Keep the names") and `ad-tapes` at the top (`ad-story` and everybody else see the app's video there, and the picture further down); `ad-full` and `ad-bill` are sent on to `/phone-photos` (`PAGE_ADDRESS_JS` in `infra/`, and `dev_server.py`).
  Each page is for one kind of visitor and has one main button: keep it that way, and give a new audience a page of its own instead of another part on the home page. The ads' own pictures are in `site/assets/ads/`, where Meta fetches them from (no page links to them). There is no advertising pixel on the site: ads are judged from these counts.
* **Money** counts live, paid orders only, without sales tax. Test cards and refunds never count; a refund takes off Stripe's fee.
  Part refunds made in Stripe aren't seen. Costs are in [`backend/costs.json`](backend/costs.json), which the margin test reads too.
* **The log** (questions, phone imports that worked or failed, ad money, the AWS bill) is what you type in: the app reports nothing back.
* The API answers with totals only, and its access to the waitlist table leaves emails out.

Cost: each event is one small database write. 100,000 visits with three events each is 300,000 to 600,000 write units, about 20 to 40
cents at DynamoDB's on-demand price as we know it ($0.625 a million; check the AWS price page). A normal month costs under a cent.

### Experiments

An ad's visitors can be split between versions of a page, to see which one gets more people to download. `backend/experiments.json` lists the experiments (`[]` when there
are none), and a merge to `main` starts, changes or ends one:

```json
{"id": 1, "name": "Try it on the page", "started": "2027-01-03", "running": true, "issue": 512, "page": "/", "refs": ["ad-story"], "enough": 110, "stop": 220,
 "versions": [{"id": "a", "name": "Home page", "page": "/", "share": 50}, {"id": "b", "name": "Try it here", "page": "/try", "share": 50}]}
```

**To start one**
1. Write down the bet: what changes, why it should bring more downloads, and how many visits it needs. One big change at a time; another wording isn't an experiment.
2. Open the GitHub issue that cleans it up, with pictures of each version. It says what goes when it's decided: the losing pages, their files, tests and the lines in `experiments.json`. Its number is `issue`, and a test fails without one.
3. Build each version as a page of its own, with `noindex` and the same `analytics.js`, and leave it out of the sitemap. The first version is always the page as it is today.
4. Get the owner's yes to the pages, then add the experiment. `started` is the day it goes live, in Seattle; nothing from before counts. `refs` are the links that join, with anything after them (`ad-story` takes `ad-story-3` too).

**How the split works.** The edge function (`PAGE_ADDRESS_JS` in `infra/`) works the version out from the visitor's address and browser, so the same browser on the same network gets the same one.
Nothing is stored for it. The link's name then says it: `ad-story-3` becomes `ad-story-3-x1b` (experiment 1, version b), and goes along to the download and the order like any link name.
Programs that make link previews get the page as it is. `python website/dev_server.py` splits the same way, and a test checks that both agree.

**How to read it.** "Experiments" on `/numbers`, or `experiments` in `GET /api/numbers` with a read-only code. It counts from `started`, whatever `days` is. Each has `verdict`, `winner`, `to_go` (visits on a computer
still needed for the version with the fewest), `uneven` (the split is broken: fix that first) and `versions`; each version has `visits`, `computer`, `phone`, `stayed` (10 seconds), `stayed_computer`, `downloads`, `downloads_computer`, `sent`, `pricing`, `pressed_buy`,
`checkouts`, `orders`, `revenue`, `rate` (`downloads_computer` of `computer`) with `low` and `high`, `chance` (that it beats the first version), and `links`: the same counts for each ad by itself.

**The rule**, the same for every experiment and set before it starts:
* Only `rate` decides. The rest explains it. Orders are too few to judge a page by.
* `waiting`: not every version has `enough` visits on a computer. Change nothing, however good it looks. 110 each shows a page that gets 17 in 100 to download where the old one got 5.
* `won`: a version is at least 97.5% sure to beat the first. `today_won`: the first beats them all. `close`: look again, up to `stop`. `no_winner`: the page stays as it is, and the next idea gets its turn.
* Looked at every day, this calls a winner about 9 times in 100 when two new versions are really no better.

**To end one**, do what its issue says. Set `running` to `false` first if the split has to stop at once: everybody then gets the page as it is, and the counts stay.

### Stripe

Stripe Checkout (hosted page, one-time payment). `POST /api/checkout` makes a Checkout Session for the plan's
Stripe product with the amount from `tiers.json` (inline `price_data`, so prices still live in one file), the
email typed on our page, and our order id as `client_reference_id`. Card statements read `HANDDOWN* DRIVE` (the account's short descriptor `HANDDOWN` plus the suffix `DRIVE`).
The name, icon and colours at the top of Stripe's page are sent with each session (`branding_settings`); if Stripe refuses the page, it is asked
once more without them. The terms line and receipts use the account's own name, set in Stripe.

The webhook (`/api/stripe/webhook`, checked with `Stripe-Signature`: HMAC-SHA256 of `t.body`) handles:

| event | what happens |
| --- | --- |
| `checkout.session.completed` (paid) / `checkout.session.async_payment_succeeded` | the order is fulfilled once: licence key + keys-page link by email; the email typed on Stripe's page wins |
| `charge.refunded` (full refund) | that order's key is revoked, a refund email goes out; if it was the buyer's last key, the family keys they gave are revoked too |
| `charge.dispute.created` | a drive that hasn't left: whoever ships gets a HOLD email; the key keeps working |
| `charge.dispute.closed` (lost) | same as a refund, without the email |
| any event, when an email can't be sent | answers 500, so Stripe sends the event again later; only the emails still missing (`emails_left` on the order) are tried, the key is made once |
| anything else, or the other mode (test vs live) | acknowledged and ignored |

Settings (environment variables; secrets come from SSM in AWS):

| variable | |
| --- | --- |
| `KINSHELF_PAYMENTS=stripe` | turn Stripe on (`mock` locally) |
| `STRIPE_SECRET_KEY` | `sk_test_…` / `sk_live_…`, or a restricted key with Checkout Sessions write. SSM: `<prefix>/stripe-secret-key` |
| `STRIPE_WEBHOOK_SECRET` | `whsec_…` of the webhook endpoint. SSM: `<prefix>/stripe-webhook-secret` |
| `STRIPE_PRODUCTS` | only the ones that differ from the defaults `personal=kinshelf_personal,family=kinshelf_family,drive-2tb=handdown_drive_2tb` |
| `KINSHELF_SUPPORT_EMAIL` | where replies to our emails go (Reply-To); every email invites a reply and the sending address has no mailbox. The stack sets it from `supportEmail` in `infra/cdk.json`; SSM: `<prefix>/support-email` |
| `KINSHELF_ORDERS_EMAIL` | who sets up and ships drives: gets one email per paid drive order, with the address, and a DON'T SHIP one if it's refunded. SSM: `<prefix>/orders-email`; the support email if unset |
| `KINSHELF_NUMBERS_EMAIL` | the only address that can ask for a link to the numbers page (empty: nobody). The stack sets it from `numbersEmail` in `infra/cdk.json` |
| `STRIPE_AUTOMATIC_TAX` | `1` to add sales tax / VAT with Stripe Tax (needs a tax registration first) |
| `STRIPE_PROMO_CODES` | `1` to show "Add promotion code" on Stripe's page |

Stripe is not a merchant of record: sales tax and VAT are the seller's to register for and file (Stripe Tax
calculates and can file). See [PRODUCTION.md](PRODUCTION.md).

## Deploying

See [`infra/README.md`](../infra/README.md).
