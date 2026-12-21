# Let GitHub deploy the website to AWS (one time, about 10 minutes)

GitHub Actions deploys the `HandDownDriveSite` CloudFormation stack with AWS CDK. It signs in with GitHub's
OpenID Connect token, so **no AWS access keys are created, stored or shared**. The roles it gets:

| Role | Who can use it | What it can do |
| --- | --- | --- |
| `HandDownDrive-GitHubDeploy` | workflows on `main` of `bpenwell/PenwellFamilyOrganizer` only | pass through to the CDK bootstrap roles, which update the stack through CloudFormation |
| `HandDownDrive-GitHubPlan` | pull requests opened from branches of that repository (never forks) | read-only `cdk diff` |

You do steps 1 to 4 in the AWS console, signed in as an administrator (or the root user). Everything
else happens in GitHub.

## 1. Pick the region (30 seconds)

Top right of the console, choose **US East (N. Virginia) us-east-1**. CloudFront certificates must live
there, so the whole website does.

## 2. Create the GitHub access roles (2 minutes)

1. Download [`github-deploy-access.yaml`](https://raw.githubusercontent.com/bpenwell/PenwellFamilyOrganizer/main/infra/github-deploy-access.yaml)
   (right click › Save link as).
2. Open **CloudFormation › Create stack › With new resources (standard)**.
3. **Upload a template file**, choose the file, **Next**.
4. Stack name: `HandDownDrive-GitHubAccess`. Leave the parameters as they are, unless
   **IAM › Identity providers** already lists `token.actions.githubusercontent.com`: then set
   `CreateOidcProvider` to `no`. **Next**, **Next**.
5. Tick *I acknowledge that AWS CloudFormation might create IAM resources with custom names*, **Submit**.
6. When it says `CREATE_COMPLETE` (about a minute), open the **Outputs** tab and keep it open: you need
   `DeployRoleArn` and `PlanRoleArn` in step 5.

## 3. Bootstrap CDK (3 minutes)

Click the **CloudShell** icon (`>_`, top bar) and paste:

```
npx -y aws-cdk@2 bootstrap aws://$(aws sts get-caller-identity --query Account --output text)/us-east-1
```

It creates the `CDKToolkit` stack: a bucket for the site files and Lambda code, and the roles CloudFormation
uses. Wait for `Environment ... bootstrapped`.

## 4. Store the secrets (3 minutes)

Still in CloudShell. These never go into GitHub or the repository.

```
git clone --depth 1 https://github.com/bpenwell/PenwellFamilyOrganizer && cd PenwellFamilyOrganizer
python3 website/make_licence_key.py
```

It prints the licence signing key and the `aws ssm put-parameter ...` command that stores it: run that
command, and **save the private key somewhere safe offline** (a password manager). Without it no new
licence keys can be made. Then:

```
aws ssm put-parameter --type SecureString --name /handdowndrive/session-key --value "$(openssl rand -hex 32)"
aws ssm put-parameter --type SecureString --name /handdowndrive/stripe-secret-key --value rk_live_PASTE_HERE
aws ssm put-parameter --type SecureString --name /handdowndrive/stripe-webhook-secret --value whsec_pending
```

* `rk_live_...` is a Stripe **restricted key** with only *Checkout Sessions: Write*
  (Stripe › Developers › API keys › Create restricted key). Never the full secret key.
* `whsec_pending` is a placeholder so the first deploy starts. The real one comes from the Stripe webhook,
  which needs the site's address (see "After the first deploy").

## 5. Tell GitHub the role names (1 minute)

GitHub › the repository › **Settings › Secrets and variables › Actions › Variables › New repository variable**:

* `AWS_DEPLOY_ROLE_ARN` = `DeployRoleArn` from step 2
* `AWS_PLAN_ROLE_ARN` = `PlanRoleArn` from step 2

(Role ARNs aren't secret, so they are variables, not secrets. Or send them to Claude, who can set them.)

## 6. Deploy

GitHub › **Actions › Website and infra › Run workflow** (branch `main`). Every merge to `main` that touches
`website/` or `infra/` deploys again. The run's summary shows the stack outputs: the site address
(`https://....cloudfront.net` until the domain is set up) and the Stripe webhook URL.

## After the first deploy

* **Stripe webhook**: Stripe › Developers › Webhooks › Add endpoint at the `StripeWebhookUrl` output, events
  `checkout.session.completed`, `checkout.session.async_payment_succeeded`, `charge.refunded`,
  `charge.dispute.closed`. Put its signing secret in place of the placeholder:
  `aws ssm put-parameter --overwrite --type SecureString --name /handdowndrive/stripe-webhook-secret --value whsec_...`
  then re-run the workflow (the function reads secrets when it starts).
* **Domain** `handdowndrive.com`: register it in **Route 53 › Registered domains** (about $15 a year; Route 53
  makes its hosted zone). Put the zone's id (`Z...`, Route 53 › Hosted zones) in `infra/cdk.json` as
  `hostedZoneId` and deploy: the stack adds the certificate, `handdowndrive.com` and `www.`, and the SES
  email records, and sends mail from `hello@handdowndrive.com`. A domain bought elsewhere: point its name
  servers at a Route 53 hosted zone you create, then the same.
* **SES production access**: new accounts can only email verified addresses. SES › Account dashboard ›
  Request production access (transactional emails: licence keys after purchase). Approval takes about a day.
* `alertEmail` in `infra/cdk.json` turns on the $5 a month budget alarm.

## Taking access away

Delete the `HandDownDrive-GitHubAccess` stack (or just the repository variables). The website keeps running;
nothing can deploy it until the roles come back.
