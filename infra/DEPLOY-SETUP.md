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

Top right of the console, choose **US East (Ohio) us-east-2**. The whole website lives there, except
the domain's certificate: CloudFront only takes those from us-east-1, and the stack makes it there by itself.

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

**Skip this step if CloudFormation in us-east-2 already lists a `CDKToolkit` stack**: the region is bootstrapped.

Click the **CloudShell** icon (`>_`, top bar) and paste:

```
npx -y aws-cdk@2 bootstrap aws://$(aws sts get-caller-identity --query Account --output text)/us-east-2
```

It creates the `CDKToolkit` stack: a bucket for the site files and Lambda code, and the roles CloudFormation
uses. Wait for `Environment ... bootstrapped`.

## 4. Store the secrets (3 minutes)

Still in CloudShell. These never go into GitHub or the repository.

```
git clone --depth 1 https://github.com/bpenwell/PenwellFamilyOrganizer && cd PenwellFamilyOrganizer
python3 infra/deploy.py secrets
```

It makes the session key and the **licence signing key** and stores them in SSM Parameter Store. It shows
the licence signing key once: **copy both lines into a password manager right away.** Without the private
key no new licence keys can be made (keys already sold keep working); the public key goes into the app.

It then asks for the Stripe key the website keeps. **Start with a test key**: in Stripe, click the account name
(top left) › **Sandboxes**, open one, then **API keys** and copy the secret key it comes with (`sk_test_…`). Keys
made outside a sandbox are live ones (`rk_live_…`, `sk_live_…`) and take real money. For real sales the website
gets a live key that can do one thing: *Create secret key*, custom permissions, *Checkout Sessions: Write*.
It also stores a placeholder webhook secret so the first deploy starts; step 7 replaces it.

## 5. Tell GitHub the role names (1 minute)

GitHub › the repository › **Settings › Secrets and variables › Actions › Variables › New repository variable**:

* `AWS_DEPLOY_ROLE_ARN` = `DeployRoleArn` from step 2
* `AWS_PLAN_ROLE_ARN` = `PlanRoleArn` from step 2

(Role ARNs aren't secret, so they are variables, not secrets. Or send them to Claude, who can set them.)

## 6. Deploy

GitHub › **Actions › Website and infra › Run workflow** (branch `main`). Every merge to `main` that touches
`website/` or `infra/` deploys again. The run's summary shows the stack outputs: the site address
(`https://....cloudfront.net` until the domain is set up) and the Stripe webhook URL.

If it stops at *Not authorized to perform sts:AssumeRoleWithWebIdentity*, the `GitHubRepo` parameter of the
`HandDownDrive-GitHubAccess` stack doesn't match the name GitHub signs in with. It must be
`owner@owner-id/name@repository-id` (the template's default; ids from `https://api.github.com/repos/<owner>/<name>`),
or plain `owner/name` for a repository made before July 15, 2026 and not renamed since.

## 7. After the first deploy: Stripe (2 minutes)

Back in CloudShell (in the `PenwellFamilyOrganizer` folder from step 4; `git pull` if it's been a while):

```
python3 infra/deploy.py stripe
```

It asks once for a full-access Stripe **secret key** (`sk_test_…`: the same sandbox key as in step 4; used for that
minute only, never saved), checks it's the same mode, test or live, as the website's own key, makes the two products, adds the webhook at the site's address with the five events the site
handles, opens and closes an unpaid payment page for each plan and drive to prove the website's key works, stores the webhook's signing secret and restarts the API. Nothing to copy by hand.

To switch from test mode to live later, run it again with the live keys: the limited one for the website, and a
full-access `sk_live_…` for the setup, which you can delete in Stripe right after.

## 8. Everything else, and what's left

```
python3 infra/deploy.py check
```

lists what's still missing before taking real orders, and checks the live site answers. The usual items:

* **Business details** for the terms, privacy and refunds pages: `python3 infra/deploy.py setup` fills
  them in (and finds the domain's Route 53 zone); commit the changed files, and merging deploys them.
* **Domain** `handdowndrive.com`: register it in **Route 53 › Registered domains** (about $15 a year; Route 53
  makes its hosted zone). `setup` puts the zone's id in `infra/cdk.json` (or copy the `Z...` id from Route 53 ›
  Hosted zones into `hostedZoneId`); deploy and the stack adds the certificate, `handdowndrive.com` and `www.`,
  and the SES email records, and sends mail from `hello@handdowndrive.com`. A domain bought elsewhere: point
  its name servers at a Route 53 hosted zone you create, then the same. Then run `deploy.py stripe` once
  more, so the webhook moves to the new address.
* **SES production access**: new accounts can only email verified addresses, so buyers wouldn't get their
  keys. SES › Account dashboard › Request production access: *Transactional*, and say something like
  "Licence keys and sign-in links for buyers of Hand-Down Drive, a desktop photo app; only people who bought
  or asked for a sign-in link are emailed; about 100 a month." Approval takes about a day.
* **Budget alarm**: add the repository variable `ALERT_EMAIL` (your email; kept out of the public repo) and
  the next deploy emails you at 80% of $10 a month.
* **Test, then go live**: `deploy.py stripe` opens (and closes, unpaid) a payment page for every plan and drive with the
  website's own key, so a missing permission shows there. The live site never sells while Stripe is in test mode. Then follow
  [LAUNCH-DAY.md](../website/LAUNCH-DAY.md).

## Taking access away

Delete the `HandDownDrive-GitHubAccess` stack (or just the repository variables). The website keeps running;
nothing can deploy it until the roles come back.
