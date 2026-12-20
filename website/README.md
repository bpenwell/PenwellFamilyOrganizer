# Kinshelf website

The marketing and purchase site for Kinshelf, with its small backend: checkout, accounts and
family invites. It lives in this repo for now and is self-contained (`website/` + `infra/`), so it
can move to its own repositories later. It does not touch the desktop app.

## Try it on your computer

```
python website/dev_server.py            # then open http://localhost:8080
python website/dev_server.py --reset    # start over with no accounts
```

Python 3.10+ and nothing to install. Local test mode is fully offline:

* **Payments are fake.** "Buy" goes to a pretend checkout page (`mock-checkout.html`) instead of Stripe.
* **Emails are fake.** They're printed in the terminal and shown at http://localhost:8080/dev-inbox.html.
* **Accounts** are kept in `website/.local/store.json` (ignored by git).

A full walk-through: buy the Family plan with any email → Pay (pretend) → open the mock mailbox
and copy the temporary password → Sign in → choose a password → invite a family member → sign
out, sign in as them with the password from their email.

## Prices

All prices and seat counts are in [`backend/tiers.json`](backend/tiers.json). The page, the checkout
and the invite limits read that file, so a price change is a one-line edit. Prices are provisional.

| id | name | price | invites |
| --- | --- | --- | --- |
| solo | Just me | $20 | 0 |
| family | Family | $50 | 5 |
| clan | Extended family | $100 | 10 |

## How it fits together

* `site/` plain HTML, CSS and JavaScript (no build step, no web fonts, no trackers).
  `mock-checkout.html` and `dev-inbox.html` exist only locally; the AWS deploy leaves them out.
* `backend/kinshelf_web/` the API (standard library Python; `boto3` in Lambda).
  The same `App` runs in Lambda (`lambda_entry.handler`) and in `dev_server.py`.
  * `app.py` routes: tiers, checkout, Stripe webhook, sign in, passwords, invites
  * `auth.py` PBKDF2 password hashes, readable temporary passwords, signed tokens
  * `store.py` memory / JSON file / DynamoDB
  * `mailer.py` mock outbox / Amazon SES; `emails.py` the email texts
  * `payments.py` mock / Stripe Checkout (plain HTTPS) and webhook signature checks
* `tests/` run with `python -m pytest -q website`.

### Accounts and invites

* Paying creates an **owner** account and emails a temporary password. The first sign-in asks for a new password.
* An owner can invite as many family members as the plan allows. Each gets their own account (a
  **member**) and a temporary password by email. Taking an invite back deletes that member's account and frees the seat.
* Buying again with the same email keeps the bigger plan. A member who buys becomes an owner.
* Forgot password emails a temporary one (at most one per 10 minutes); the old password keeps
  working until the temporary one is used. Ten wrong passwords lock sign-in for 15 minutes.
* Changing a password signs out every other device (tokens carry a password version).

### For the desktop app later

The app can check a licence with `POST /api/login {email, password}` → `{token, account}`, and
`GET /api/account` with `Authorization: Bearer <token>`. `account.plan` is present when the copy is paid for.
Nothing in the app uses this yet.

## Deploying

See [`infra/README.md`](../infra/README.md).
