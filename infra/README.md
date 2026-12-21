# Hand-Down Drive website infrastructure (AWS CDK, Python)

One stack, `KinshelfSite`:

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

## Deploy (when ready; nothing here has been deployed)

1. `aws configure` with an account, then once per account/region: `npx aws-cdk@2 bootstrap`.
2. Stripe: create the products `kinshelf_personal` and `kinshelf_family` in the Hand-Down Drive account, in test mode
   and live (see `website/PRODUCTION.md`). Make a **restricted
   key** (Developers › API keys › Create restricted key) with *Checkout Sessions: Write* and nothing else.
   The webhook comes after deploy (step 5).
3. Secrets, as SecureString parameters (free), never in the repo:
   ```
   python website/make_licence_key.py     # prints the licence signing key and the command below
   aws ssm put-parameter --type SecureString --name /kinshelf/licence-signing-key --value <64 hex characters>
   aws ssm put-parameter --type SecureString --name /kinshelf/session-key --value "$(openssl rand -hex 32)"
   aws ssm put-parameter --type SecureString --name /kinshelf/stripe-secret-key --value rk_live_...
   aws ssm put-parameter --type SecureString --name /kinshelf/stripe-webhook-secret --value whsec_...
   ```
   Keep an offline copy of the licence signing key: without it no new keys can be made (sold keys keep working).
4. Settings in `cdk.json` → `context` (or `-c key=value`):
   * `stripeProducts` (`{"personal": "kinshelf_personal", "family": "kinshelf_family"}`) and
     `stripeAutomaticTax` (`true` once a tax registration is added in Stripe Tax). Not secret.
   * `posthogKey` + `posthogHost` the PostHog project the site's analytics go to (public values; empty
     `posthogKey` turns analytics off). See "Analytics" in `website/README.md`.
   * `mailFrom` the sender, e.g. `Hand-Down Drive <hello@yourdomain>`; `mailDomain` to have SES verify that domain
     (add the DKIM records it shows). New SES accounts are in the sandbox: request production access in the SES console.
   * `domainName` + `certificateArn` (an ACM certificate in us-east-1) for a custom domain. Without them the
     site is on its `*.cloudfront.net` address.
   * `alertEmail` creates an AWS Budget that emails at 80% of `monthlyBudgetUsd` (default $5).
5. `npx aws-cdk@2 deploy`. The outputs show the site address and the Stripe webhook URL. In Stripe,
   Developers › Webhooks › Add endpoint at that URL with the events `checkout.session.completed`,
   `checkout.session.async_payment_succeeded`, `charge.refunded` and `charge.dispute.closed`, then put its
   signing secret in `/kinshelf/stripe-webhook-secret` (step 3). The function reads secrets when it starts,
   so redeploy or wait for a cold start after changing one.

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
| SSM Parameter Store | standard parameters | $0 |
| CloudWatch Logs | 1-month retention, small | $0 |
| AWS Budgets | first budgets free | $0 |
| **AWS total** | | **about $0–1** |
| Route 53 (optional) | hosted zone for a custom domain | $0.50 + domain (~$12–15/year) |

Stripe charges per sale, not per month: 2.9% + $0.30 for US cards (about $1.43 on a $39 sale, $2.30 on $69),
plus 0.5% with Stripe Tax on and 1.5% more for cards from outside the US.
Traffic spikes only cost more past the free allowances; the Budget alarm is the backstop.
