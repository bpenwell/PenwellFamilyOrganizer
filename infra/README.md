# Hand-Down Drive website infrastructure (AWS CDK, Python)

One CloudFormation stack, `HandDownDriveSite` in us-east-2 (Ohio), deployed by GitHub Actions ([DEPLOY-SETUP.md](DEPLOY-SETUP.md)):

```
CloudFront ── /*      ──> S3 (private, Origin Access Control)    website/site
           └─ /api/*  ──> Lambda function URL (Python 3.13, arm64) website/backend
                             ├─ DynamoDB (on-demand)             orders, licence keys, family keys
                             ├─ SES                              key and keys-page emails
                             └─ SSM Parameter Store              licence signing key, Stripe secrets, session key
```

No API Gateway, VPC, NAT gateway, load balancer, Secrets Manager or always-on server. The function URL
only answers requests that carry a per-stack header CloudFront adds. Paid orders and keys (the table) are
kept if the stack is deleted.

## Check it without an AWS account

```
cd infra
pip install -r requirements.txt pytest
python -m pytest -q tests
npx aws-cdk@2 synth          # writes the CloudFormation template to cdk.out/
```

## Deploy

Deploys run from GitHub Actions (`.github/workflows/website.yml`): `cdk diff` on pull requests, `cdk deploy`
on `main` or a manual run, signed in through GitHub OpenID Connect (no stored AWS keys). The one-time AWS
side, roles from [`github-deploy-access.yaml`](github-deploy-access.yaml), `cdk bootstrap` (skip it if us-east-2 has a `CDKToolkit` stack) and the secrets,
is in **[DEPLOY-SETUP.md](DEPLOY-SETUP.md)**.

Secrets live in SSM Parameter Store (SecureString, free) under `/handdowndrive/`: `licence-signing-key`,
`session-key`, `stripe-secret-key` and `stripe-webhook-secret`. The stack writes `/handdowndrive/site-url`. Cloud tagging
(`POST /api/tag`, docs/ai-tags.md) needs no key: the function asks Amazon Bedrock with its own AWS role. It is why the function may
run 70 s and CloudFront waits 60 s for it. Its model, effort and spending caps come from the cdk.json context `aiModel`, `aiEffort`,
`aiDailyUsd` and `aiMonthlyUsd`.

The steps around the deploy are one command each in [`deploy.py`](deploy.py) (CloudShell or your computer):
`secrets` makes or asks for those four, `stripe` makes the Stripe products and webhook and stores its secret
(again with live keys to go live), `setup` fills in the domain and the legal pages' business details, and
`check` lists what's left. After each deploy the workflow checks the live site and its API answer, and fails if they don't
(`website/health_check.py`; `.github/workflows/site-health.yml` runs it every 4 hours too). The deployed
`index.html` carries the site's full address (link previews, canonical), with `sitemap.xml` and its line in
`robots.txt` made at deploy time.

Settings in `cdk.json` › `context` (or `-c key=value`), none secret:

* `domainName` (`handdowndrive.com`) + `hostedZoneId` (its Route 53 zone): the stack makes the certificate (in
  us-east-1, the only region CloudFront takes them from),
  serves `handdowndrive.com` and `www.handdowndrive.com`, adds the DNS records and verifies the domain in SES
  (DKIM records, `bounce.handdowndrive.com` as MAIL FROM, and a `_dmarc` record with `p=none` if the domain has none). Until `hostedZoneId` is set the site is on its `*.cloudfront.net` address. A
  domain with DNS elsewhere: `certificateArn` (ACM, us-east-1) instead of `hostedZoneId`, records by hand. The ARN
  contains the AWS account id and this repo is public, so prefer `hostedZoneId`.
* `mailFrom` / `mailDomain`: only needed without `hostedZoneId` (then `hello@<domainName>`).
* `supportEmail`: where replies to the key emails go (the address on the legal pages).
* `mailbox` and `forwardTo`: mail to `<name>@<domainName>` for each name is received by SES and sent on to that inbox
  (`handdowndrive_infra/mailbox/`), with the sender as the reply-to. Likely spam arrives with `[Spam?]` in the subject, viruses don't arrive. Copies are
  deleted after 14 days. An answer goes out from the owner's own address. The deploy stops, changing nothing, if the AWS account already receives other
  mail in this region or the domain has an MX record.
* `numbersEmail`: the only address that can ask for a sign-in link to the numbers page, whoever gets support or order mail.
* `stripeProducts`: the Stripe product ids per plan. They stay `kinshelf_personal` / `kinshelf_family`:
  Stripe product ids can't be renamed, and buyers only see the product names (Hand-Down Drive Personal / Family).
  `stripeAutomaticTax`: `true` once a tax registration is added in Stripe Tax.
* `posthogKey` + `posthogHost`: analytics (empty `posthogKey` turns them off). See `website/README.md`.
* `alertEmail` (better: the `ALERT_EMAIL` repository variable, this repo is public): an AWS Budget that emails at 80% of
  `monthlyBudgetUsd` ($10; it watches the whole AWS account), an SNS topic with two alarms (trouble in the API's log, 5xx answers) and SES bounces and complaints
  to the same address. AWS emails a link to confirm once; nothing arrives before that. The `cdk diff` on pull requests runs without the
  address, so it lists these as removed: they aren't, the deploy has it.

By hand, with admin credentials: `cd infra && npx aws-cdk@2 deploy HandDownDriveSite`.

Everything in the stack is tagged `app=handdowndrive`. Kept from the Kinshelf days on purpose, because the
code and sold keys depend on them: the backend package `kinshelf_web`, its `KINSHELF_*` settings, and the
Stripe product ids.

## What it costs

Estimated for a small launch (a few thousand visitors and a few hundred orders a month), US East, list prices as of December 2026:

| Piece | Usage | Monthly |
| --- | --- | --- |
| CloudFront | well under 1 TB / 10 M requests (always-free allowance) | $0 |
| S3 | a few MB of site files | < $0.01 |
| Lambda | thousands of calls × ~0.1 s × 256 MB (1 M calls and 400,000 GB-s free every month) | $0 |
| DynamoDB on-demand | thousands of reads/writes, < 1 GB (25 GB storage free) | < $0.01 |
| DynamoDB point-in-time recovery | $0.20 per GB-month of a tiny table | < $0.01 |
| SES | $0.10 per 1,000 emails | < $0.10 |
| SES receiving | $0.10 per 1,000 emails, plus their copies in S3 for 14 days | < $0.10 |
| SSM Parameter Store | standard parameters | $0 |
| CloudWatch Logs | 1-month retention, small | $0 |
| AWS Budgets | first budgets free | $0 |
| CloudWatch alarms | 2 alarms and 1 custom metric (10 of each always free) | $0 |
| SNS | a few alert emails (1,000 a month always free) | $0 |
| CloudFront Functions | 1 per request (2 M a month always free, then $0.10 per million) | $0 |
| **AWS total** | | **about $0–1** |
| Route 53 (optional) | hosted zone for a custom domain | $0.50 + domain (~$12–15/year) |

Stripe charges per sale, not per month: 2.9% + $0.30 for US cards (about $1.43 on a $39 sale, $2.30 on $69),
plus 0.5% with Stripe Tax on and 1.5% more for cards from outside the US.
Traffic spikes only cost more past the free allowances; the Budget alarm is the backstop.

Cloud tagging is the one piece that costs per use. It is on the AWS bill, under Bedrock: about $0.10 for 1,000 photos (measured with 12 public ones).

## AI tags

The AI is Google's open model Gemma 4 31B on Amazon Bedrock. **One setting says who is asked: `aiModel` in `cdk.json`.**

| `aiModel` | Who | What it keeps |
| --- | --- | --- |
| `google.gemma-4-31b` | Gemma 4 on Bedrock (`bedrock-mantle`) | nothing |
| `us.anthropic.claude-haiku-5-5` | Claude on Bedrock; not offered to our account so far, so it is tried once an hour (rule `AiTryAgain`) | nothing |
| `claude-haiku-5-5` | Anthropic itself, with a key: `python3 infra/deploy.py ai key`, or Parameter Store › `/handdowndrive/anthropic-api-key`, SecureString | up to 30 days |

Other models on Bedrock work too, once their price is in `website/backend/kinshelf_web/open_models.py`; docs/ai-tags.md, "Which AI", says how to compare them.
`website/site/privacy.html` and the app's own words have to name the one that is used.

The deploy sets it up by itself (`handdowndrive_infra/ai_setup/`): it makes a Bedrock project named `hand-down-drive-cloud` that
keeps nothing (data retention `none`), checks that, and says hello to the model. When that doesn't work, the site deploys anyway and
AI tags stay closed; the output `AiSetupSays` has Amazon's words. `https://handdowndrive.com/api/tag/check` says whether the AI answers, and why not.
To run the setup again, raise `SETUP` in `site_stack.py`.

What keeps the cost down, from the inside out:

* each plan has a number of photos (`ai_photos` in `website/backend/tiers.json`: 20,000 Personal, 40,000 Family) and an amount of money behind it ($5 for 20,000);
* one key can ask 12 times a minute;
* the whole service stops at `aiDailyUsd` ($5) a day and `aiMonthlyUsd` ($25) a month, and an alarm email says so. The app tells people to try again later.

From CloudShell: `python3 infra/deploy.py ai` shows what was used, `ai off` closes it at once without a deploy, `ai on` opens it again,
and `ai add <email> <photos>` gives one customer more photos.
