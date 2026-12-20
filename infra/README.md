# Kinshelf website infrastructure (AWS CDK, Python)

One stack, `KinshelfSite`:

```
CloudFront ── /*      ──> S3 (private, Origin Access Control)    website/site
           └─ /api/*  ──> Lambda function URL (Python 3.13, arm64) website/backend
                             ├─ DynamoDB (on-demand)             accounts, orders
                             ├─ SES                              sign-in and invite emails
                             └─ SSM Parameter Store              Stripe keys, session key
```

No API Gateway, VPC, NAT gateway, load balancer, Secrets Manager or always-on server. The function URL
only answers requests that carry a per-stack header CloudFront adds. Paid accounts (the table) are kept
if the stack is deleted.

## Check it without an AWS account

```
cd infra
pip install -r requirements.txt pytest
python -m pytest -q tests
npx aws-cdk@2 synth          # writes the CloudFormation template to cdk.out/
```

## Deploy (when ready; nothing here has been deployed)

1. `aws configure` with an account, then once per account/region: `npx aws-cdk@2 bootstrap`.
2. Secrets, as SecureString parameters (free), never in the repo:
   ```
   aws ssm put-parameter --type SecureString --name /kinshelf/session-key --value "$(openssl rand -hex 32)"
   aws ssm put-parameter --type SecureString --name /kinshelf/stripe-secret-key --value sk_live_...
   aws ssm put-parameter --type SecureString --name /kinshelf/stripe-webhook-secret --value whsec_...
   ```
3. Settings in `cdk.json` → `context` (or `-c key=value`):
   * `mailFrom` the sender, e.g. `Kinshelf <hello@yourdomain>`; `mailDomain` to have SES verify that domain
     (add the DKIM records it shows). New SES accounts are in the sandbox: request production access in the SES console.
   * `domainName` + `certificateArn` (an ACM certificate in us-east-1) for a custom domain. Without them the
     site is on its `*.cloudfront.net` address.
   * `alertEmail` creates an AWS Budget that emails at 80% of `monthlyBudgetUsd` (default $5).
4. `npx aws-cdk@2 deploy`. The outputs show the site address and the Stripe webhook URL.
5. In the Stripe dashboard, add a webhook endpoint at that URL for `checkout.session.completed` and
   `checkout.session.async_payment_succeeded`, and put its signing secret in step 2.

## What it costs

Estimated for a small launch (a few thousand visitors and a few hundred sales a month), US East, list prices as of December 2026:

| Piece | Usage | Monthly |
| --- | --- | --- |
| CloudFront | well under 1 TB / 10 M requests (always-free allowance) | $0 |
| S3 | a few MB of site files | < $0.01 |
| Lambda | thousands of calls × ~0.3 s × 512 MB (1 M calls and 400,000 GB-s free every month) | $0 |
| DynamoDB on-demand | thousands of reads/writes, < 1 GB (25 GB storage free) | < $0.01 |
| DynamoDB point-in-time recovery | $0.20 per GB-month of a tiny table | < $0.01 |
| SES | $0.10 per 1,000 emails | < $0.10 |
| SSM Parameter Store | standard parameters | $0 |
| CloudWatch Logs | 1-month retention, small | $0 |
| AWS Budgets | first budgets free | $0 |
| **AWS total** | | **about $0–1** |
| Route 53 (optional) | hosted zone for a custom domain | $0.50 + domain (~$12–15/year) |

Stripe charges per sale, not per month: 2.9% + $0.30 for US cards (about $0.88 on a $20 sale, $1.75 on $50).
Traffic spikes only cost more past the free allowances; the Budget alarm is the backstop.
