# Signing the app

Windows is below. [The Mac app](#the-mac-app) is at the end. Linux needs none.

# The Windows app

A signature makes Windows show who made `HandDownDrive.exe` instead of "unknown publisher". It doesn't remove
"Windows protected your PC" on the first day: that fades as signed releases are downloaded.

The release build signs with [Azure Artifact Signing](https://learn.microsoft.com/azure/artifact-signing/overview)
($9.99 a month, no USB key). It is **off until the repository variable `SIGNING_ACCOUNT` is set**; until then
releases go out unsigned, as before.

Signing is its own job, *sign*, in `.github/workflows/build.yml`, and the only one allowed to sign in to Azure. It is
skipped while the variable is missing, so nothing in the workflow needs changing to turn signing on.

These steps sign as a **person**. What Windows shows is that person's legal name, and the certificate inside every
download also shows their city, state and country (not the street address or email). Signing as a company
later means a new identity check and a new profile, and Windows may start building trust again.

## 1. Open an Azure account (10 minutes)

1. Sign up for **pay as you go** at [azure.microsoft.com](https://azure.microsoft.com/pricing/purchase-options/azure-account),
   as a person, not a business. Free and trial subscriptions are refused for signing: if you start on the free
   trial, upgrade it first.
2. In the [Azure portal](https://portal.azure.com) open **Cost Management + Billing › Properties**. Check that:
   * **Account type** is *Individual*
   * the name and sold-to address are exactly those on your driver's license, or on a recent bank statement or
     utility bill (spelling, unit number, ZIP code)

   The identity check copies them from here and can't be edited later.

## 2. Make the signing account (5 minutes)

Click the **Cloud Shell** icon (`>_`, top bar), choose **Bash**, and paste:

```
git clone --depth 1 https://github.com/bpenwell/PenwellFamilyOrganizer && cd PenwellFamilyOrganizer
bash tools/signing_setup.sh start
```

The monthly fee starts here. If it stops partway, run it again.

## 3. Prove who you are (15 minutes, then a wait)

Have your ID and a phone with **Microsoft Authenticator** ready.

1. In the portal, search for **Artifact Signing Accounts** and open the one that was just made.
2. **Identity validations**: change the *Organization* dropdown to **Individual**, then **New identity › Public**.
   (Greyed out? Wait a few minutes for step 2 to take effect and reload.)
3. Select your billing account, check the filled-in details and the certificate preview, **Create**.
4. When the status says **Action Required**, click your name, open the link, and sign in with the same email
   address as the request. Choose **Get verified here through our trusted ID-verifiers** and follow it on your phone:
   photos of your ID, a selfie, then add the result to Authenticator and share it.
5. Wait for **Completed**. It is often minutes; Microsoft says it can take up to 30 business days.
6. Open the completed check and copy its **Identity validation Id**.

## 4. Finish (5 minutes)

In Cloud Shell again, with the id from step 3 (if the folder is gone, run the `git clone` line from step 2 first):

```
cd ~/PenwellFamilyOrganizer
bash tools/signing_setup.sh finish <identity validation id>
```

It lets this repository's `main` branch sign, and nothing else, then prints six values. Add each one on GitHub under
**Settings › Secrets and variables › Actions › Variables › New repository variable**. None is a secret.
Add `SIGNING_ACCOUNT` last, because it turns signing on.

## 5. Check it

GitHub › **Actions › Build and release › Run workflow** on `main` signs a build without publishing it. In the job
*sign*, the step *Check the signature* should say "Signed and timestamped". From then on every release is signed.

## When something goes wrong

* **A release fails at *Sign in to Azure* or *Sign HandDownDrive.exe*:** nothing was published and the last release
  stays up. Fix it and re-run, or delete the `SIGNING_ACCOUNT` variable to go back to unsigned releases.
* **`AADSTS700213` or "no matching federated identity":** the `subject` in the log differs from the one in
  `tools/signing_setup.sh`, for example after renaming the repository. Correct it under **Microsoft Entra ID › App
  registrations › handdowndrive-github-signing › Certificates & secrets › Federated credentials**.
* **`403` while signing:** permissions can take a few minutes to arrive. After that, check the endpoint matches the
  account's region.
* **The identity check expires:** Azure emails reminders from 60 days before. Renew it in time or signing stops.

# The Mac app

Until this is done, a Mac says "Apple could not verify Hand-Down Drive is free of malware" the first time, and the person has to go to
**System Settings › Privacy & Security › Open Anyway**. Signed and checked by Apple ("notarized"), it opens with one ordinary question.

It needs an [Apple Developer account](https://developer.apple.com/programs/enroll/) ($99 a year; an identity check, often a day or two). The
name on the account is the name Macs show. `mac.yml` signs only when the repository variable `MAC_SIGNING` is `on`, and never for a pull request.

1. **Certificate.** On a Mac: Keychain Access › Certificate Assistant › Request a Certificate From a Certificate Authority, saved to disk. At
   [developer.apple.com › Certificates](https://developer.apple.com/account/resources/certificates/add) choose **Developer ID Application**,
   give it that file, download the certificate and open it. In Keychain Access export it, with its key, as a `.p12` with a password.
2. **Key for Apple's check.** [App Store Connect › Users and Access › Integrations](https://appstoreconnect.apple.com/access/integrations/api) ›
   Team Keys: a new key with the role *Developer*. Download the `.p8` (only possible once) and note its Key ID and the Issuer ID.
3. **On GitHub**, Settings › Secrets and variables › Actions:

   | Kind | Name | What |
   | --- | --- | --- |
   | Secret | `MAC_CERTIFICATE_P12` | the `.p12` as text: `base64 -i certificate.p12` |
   | Secret | `MAC_CERTIFICATE_PASSWORD` | its password |
   | Secret | `MAC_NOTARY_KEY` | everything in the `.p8` file |
   | Variable | `MAC_NOTARY_KEY_ID`, `MAC_NOTARY_ISSUER` | from step 2 |
   | Variable | `MAC_SIGNING` | `on`, last: this turns it on |

The next release is signed. If one goes wrong, the release keeps its Windows and Linux downloads and gets no Mac ones; delete `MAC_SIGNING` to go
back to unsigned, and run the workflow *Mac* by hand with that version's tag.
