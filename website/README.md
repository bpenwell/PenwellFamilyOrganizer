# Kinshelf website

The marketing and pre-order site for Kinshelf, with its small backend: checkout, licence keys and
family keys. It lives in this repo for now and is self-contained (`website/` + `infra/`), so it can move
to its own repositories later. It does not touch the desktop app.

## Try it on your computer

```
python website/dev_server.py            # then open http://localhost:8080
python website/dev_server.py --reset    # start over with no orders, keys or emails
```

Python 3.10+ and nothing to install. Local test mode is fully offline:

* **Payments are fake.** "Pre-order" goes to a pretend checkout page (`mock-checkout.html`) instead of Paddle.
* **Emails are fake.** They're printed in the terminal and shown at http://localhost:8080/dev-inbox.html,
  with working links.
* **Orders and keys** are kept in `website/.local/store.json`, and keys are signed with a test key made on
  first run (`website/.local/licence-signing-key.txt`). That folder is ignored by git.

A full walk-through: pre-order Family with any email → Pay (pretend) → open the mock mailbox → click the
keys-page link → copy your key → send a key to a family member → open their email in the mock mailbox →
take their key back.

## Prices

All prices and seat counts are in [`backend/tiers.json`](backend/tiers.json). The page, the checkout
and the invite limits read that file, so a price change is a one-line edit.

| id | name | pre-order price | price after launch | keys |
| --- | --- | --- | --- | --- |
| (none) | Viewer | free | free | none needed |
| personal | Personal | $39 | $49 | 1 (2 PCs) |
| family | Family | $69 | $89 | 5: the buyer + 4 family (2 PCs each) |

`"presale": true` shows the pre-order note and "launch price" labels; set it to `false` at launch and set
`price_cents` to the list price. Anyone can browse a drive with the free Viewer; a key is for organizing.
The reasoning is in the market research doc (Kinshelf market feasibility).

## Licence keys

No accounts and no passwords. Paying emails the buyer a **licence key** and a link to their **keys page**.

```
KS1.<payload>.<signature>      both base64url; payload is JSON:
{"by":"","email":"ann@example.com","id":"k7m2q9xd4b","issued":"2026-12-20","pcs":2,"role":"owner","tier":"family","v":1}
```

The signature is Ed25519 over `b"kinshelf-licence-v1\n" + payload`, made with a private key only the site
holds. The desktop app will keep the public key and check keys **offline** (`licence.read_key`), so keys
keep working with no network and even if this website goes away. `ed25519.py` is a plain-Python RFC 8032
implementation (Lambda has no compiled crypto packages); the tests check it against the RFC's vectors and
the `cryptography` package.

* **Keys page.** Opened from an emailed link (`account.html#link=…`, 7 days), which the page swaps for a
  30-day session in the browser tab. "Email me a link" sends a fresh one (at most one per 10 minutes, and
  the same answer whether or not the email has keys). "Sign out everywhere" ends every link and session.
* **Family keys.** The buyer of Family types a family member's email; that person gets their own key
  (`role: family`, `by: <buyer>`) and their own keys-page link. "Take back" revokes the key and frees the
  seat. Revoked key ids are public at `GET /api/licences/revoked`; an app that is online can check them now
  and then, but nothing depends on it.
* **Buying again** adds a key and keeps the bigger plan. A family member who buys their own leaves the old
  family (that key is revoked and the seat goes back to the buyer).
* For the app and support: `GET /api/licences/public-key`, `POST /api/licences/check {key}`.

Make the real signing key once with `python website/make_licence_key.py` (it prints the AWS command to
store it). Nothing in the app reads keys yet; that is the next app change once pre-orders justify it.

## How it fits together

* `site/` plain HTML, CSS and JavaScript (no build step, no web fonts). Cookieless PostHog analytics, see below. Paddle.js loads from
  Paddle's CDN only when someone clicks Pre-order. `mock-checkout.html` and `dev-inbox.html` exist only
  locally; the AWS deploy leaves them out.
* `backend/kinshelf_web/` the API (standard library Python; `boto3` in Lambda).
  The same `App` runs in Lambda (`lambda_entry.handler`) and in `dev_server.py`.
  * `app.py` routes: tiers, checkout, Paddle webhook, keys page, family keys, licence checks
  * `licence.py` + `ed25519.py` licence keys; `auth.py` emails and signed page links
  * `store.py` memory / JSON file / DynamoDB
  * `mailer.py` mock outbox / Amazon SES; `emails.py` the email texts
  * `payments.py` mock / Paddle (checkout details for Paddle.js, `Paddle-Signature` webhook check)
* `tools/make_og.py` redraws `site/assets/og.png` (link preview card) and `apple-touch-icon.png` from the logo shapes;
  run it by hand after a logo change and commit the PNGs.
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
| `cta_clicked` | hero and nav Pre-order buttons | `cta` |
| `download_clicked` | free Viewer links | `where` |
| `pricing_viewed` | price section scrolled into view (once a page view) | `presale` |
| `faq_opened` | a question opened | `question` |
| `checkout_opened` | a plan's Pre-order button (email box opens) | `tier`, `value`, `currency` |
| `checkout_started` | the order is made and payment opens | `tier`, `value`, `currency`, `payments` |
| `checkout_failed` | checkout answered with an error | `tier`, `error` |
| `purchase_completed` | thank-you page once the order is paid (once per order) | `tier`, `revenue`, `currency` |
| `key_copied` | keys page, Copy key | `tier` |
| `order_fulfilled` | server, when an order is paid and its key emailed (the count to trust: ad blockers can't hide it) | `tier`, `revenue`, `currency`, `presale`, `repeat_buyer`, `payments` |
| `family_key_sent` | server, a buyer sends a family key | `tier`, `keys_used`, `keys_allowed` |

Server events use the order id (or a throwaway id) and never an email or a key. A new payment provider only
needs to call `App.fulfill(order_id)`, which sends `order_fulfilled`; keep `checkout_started` in `site.js`.

### Paddle

Paddle is the merchant of record: it charges the card and files sales tax and VAT, for 5% + $0.50 a sale.
The page asks for the email, then opens Paddle's overlay with the plan's price id and the order id in
`customData`. Paddle's `transaction.completed` webhook (checked with `Paddle-Signature`, HMAC-SHA256 of
`ts:body`) fulfils the order once. With a Paddle API key, the email the buyer typed in Paddle wins over
the one on our page. Setup is in [`infra/README.md`](../infra/README.md).

## Deploying

See [`infra/README.md`](../infra/README.md).
