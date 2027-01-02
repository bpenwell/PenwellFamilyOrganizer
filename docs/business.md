# The business: what is sold, and the path to an order

For anyone (Claude included) working on the website, checkout, emails or launch. This repo is public: no sales numbers, buyers, goals or plans
here. Those are private (see *Start here* in [CLAUDE.md](../CLAUDE.md)).

## What is sold

| | Price | What it is |
| --- | --- | --- |
| Viewer | free, with an email to sign in | The app without a key: browse, search, play videos, name three people, copy the whole drive for family |
| Personal key | $39 once | Everything, for one person on 2 computers |
| Family key | $69 once | The same for the buyer and 4 relatives |
| 2 TB drive with a key | $209 / $239 | A new drive with the app on it, shipped in the US |

Launch price, January 2027: the Family key is $39 through January 10, then $69 again, and with a drive $209 instead of $239. It is `deal` in
`tiers.json`, ends by itself, and is never shown as a crossed-out price.

Prices live only in [`website/backend/tiers.json`](../website/backend/tiers.json). The seller is InstantlyAnalyze LLC. US buyers only, for Windows 10 and 11, macOS 15 or newer and 64-bit Linux,
30-day refund. Keys come by email and are checked offline ([licensing.md](licensing.md)).
Either key can be bought as a gift: the buyer gets a card to print, and the key goes to whoever types its code on `/gift`.

## The path to an order

| Step | Counted as | What changes it |
| --- | --- | --- |
| Visit | `$pageview`, `visit` | links with `?ref=name`; the guides `site/guide-*.html`; the home page `site/index.html` (old family photos) and `site/phone-photos.html` (a full phone), each for one kind of visitor and ad |
| Looks at the prices | `pricing_viewed` | `site/prices.html` |
| Carries on at the computer | `sent_to_pc` | `site/topc.js`: on a phone "Download it free" asks for an email and we send the download link, with the link's `ref` |
| Tries it free | `download_clicked` | `site/download.html` (every download is in `tiers.json` `downloads`), then the app's first run |
| Signs in to the app | `account_made`, "Free accounts" on the numbers page | `familyphotos/web/account.js`, `backend/kinshelf_web/accounts.py`, `site/signin.html` ([licensing.md](licensing.md)) |
| Presses a buy button | `checkout_opened` | `site/site.js` (prices), `data-buy` links on the home and phone pages, `site/buy.js` |
| Goes to pay (the same press; Stripe asks for the email) | `checkout_started` | `site/buy.js`, `backend/kinshelf_web/app.py`, `payments.py` |
| Pays | `order_fulfilled` (server, the count to trust) | Stripe's hosted page; its name, logo and statement name are Stripe account settings, not code |
| Key arrives and works | the order's `emails_left`; `orders.py list` | `emails.py`, `email_receipt.py`; `web/licence.js` in the app |

Paths are inside `website/`. All events and their properties: [website/README.md](../website/README.md) › Analytics.

**What is known to stop people**
* The app isn't signed (for Macs the owner decided against paying for it), so Windows and Macs warn the first time, and PCs with Smart App Control or in S mode can't open it at all ([signing.md](signing.md)).
* It needs a computer (Windows, Mac or Linux), while many visitors are on a phone.
* It's a new app from one maker, with no reviews yet. Never invent any.

## Where the numbers are

* **The owner's numbers page**, `/numbers`: visits by link, downloads, how far people got on each page, waitlist, orders, money. Only the owner can sign in (or has the lasting link, which only shows them), but a read-only code
  from the page ("Let a helper read these numbers") opens the same totals: `GET /api/numbers?days=30`. Without one, ask for what you need.
* **Stripe**, the *Hand-Down Drive* account (not *InstantlyAnalyze*, another product of the same company). A paid $0 session is the owner's own trial, and
  unpaid sessions from `…@example.com` are setup checks: neither is an order. Real orders have a charge.
* **PostHog**, project 832755. The company's other product has its own project: check that `$host` is `handdowndrive.com` before believing a number.
* **Which version of a page does better?** "Experiments" on the same page, or `experiments` in the same answer. How to start, read and end one: [website/README.md](../website/README.md) › Experiments.
* **Is the shop open and working?** `python website/open_sales_check.py`, or `GET /api/ready`. `GET /api/config` answers `{}` to our own checks on purpose.

## Changing it safely

* The website: `python website/dev_server.py --on-sale` (fake payments), `python -m pytest -q website`, merge, then look at the end of the deploy log.
  Undo with a revert ([website/PRODUCTION.md](../website/PRODUCTION.md) › When something breaks).
* `"sales_open": false` in `tiers.json` stops selling in about 5 minutes. Keys already sold keep working.
* Only the owner decides or does: prices and discounts, spending money (ads, signing), Stripe and AWS account settings, refunds, and anything sent to
  people (emails, posts, messages). Prepare it ready to send and ask once.
* Say only what is true: not automatic, not a backup, doesn't free space on the phone, phone import tried with a real iPhone but not a real Android phone.

## More

[website/README.md](../website/README.md) how the shop works · [LAUNCH-DAY.md](../website/LAUNCH-DAY.md) opening sales and the daily checks ·
[PRODUCTION.md](../website/PRODUCTION.md) drives, trouble, restoring · [SUPPORT.md](../website/SUPPORT.md) ready answers · [infra/README.md](../infra/README.md) AWS
