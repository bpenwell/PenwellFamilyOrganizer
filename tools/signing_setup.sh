#!/usr/bin/env bash
# Sets up Azure Artifact Signing for the release build. Run it in Azure Cloud Shell (Bash): docs/signing.md.
#   bash tools/signing_setup.sh start                        before the identity check
#   bash tools/signing_setup.sh finish <identity check id>   once Azure shows the identity check as Completed
# Safe to run again. No password or key is created: GitHub signs in with its own short-lived token.
set -euo pipefail

GROUP=${GROUP:-handdowndrive-signing}
REGION=${REGION:-westus2}
ENDPOINT=${ENDPOINT:-https://wus2.codesigning.azure.net/}   # belongs to REGION: change both together
PROFILE=${PROFILE:-release}
APP=${APP:-handdowndrive-github-signing}
# GitHub signs in with the ids for a repository made after July 15, 2026 (as in infra/github-deploy-access.yaml)
SUBJECT=${SUBJECT:-repo:bpenwell@18432993/PenwellFamilyOrganizer@1502826068:ref:refs/heads/main}

SUBSCRIPTION=$(az account show --query id -o tsv)
# account names are unique across all of Azure, so part of the subscription id goes in
ACCOUNT=${ACCOUNT:-handdown${SUBSCRIPTION:0:8}}

start() {
  echo "Turning on the signing service (a few minutes the first time)..."
  az provider register --namespace Microsoft.CodeSigning --wait
  az extension add --name artifact-signing --upgrade --yes --only-show-errors
  az group create --name "$GROUP" --location "$REGION" -o none
  if ! az artifact-signing show -g "$GROUP" -n "$ACCOUNT" -o none 2>/dev/null; then
    echo "Making the signing account (this starts the monthly fee)..."
    az artifact-signing create -g "$GROUP" -n "$ACCOUNT" -l "$REGION" --sku Basic -o none
  fi
  az role assignment create --role "Artifact Signing Identity Verifier" -o none \
    --assignee-object-id "$(az ad signed-in-user show --query id -o tsv)" --assignee-principal-type User \
    --scope "/subscriptions/$SUBSCRIPTION/resourceGroups/$GROUP"
  echo
  echo "Done. Next: the identity check in the Azure portal, on the signing account $ACCOUNT (docs/signing.md)."
}

finish() {
  local identity=${1:?"Add the identity check id: signing_setup.sh finish <id>"}
  az extension add --name artifact-signing --upgrade --yes --only-show-errors
  if ! az artifact-signing certificate-profile show -g "$GROUP" --account-name "$ACCOUNT" -n "$PROFILE" -o none 2>/dev/null; then
    az artifact-signing certificate-profile create -g "$GROUP" --account-name "$ACCOUNT" -n "$PROFILE" \
      --profile-type PublicTrust --identity-validation-id "$identity" -o none
  fi

  local client
  client=$(az ad app list --display-name "$APP" --query "[0].appId" -o tsv)
  if [ -z "$client" ]; then
    client=$(az ad app create --display-name "$APP" --query appId -o tsv)
  fi
  az ad sp show --id "$client" -o none 2>/dev/null || az ad sp create --id "$client" -o none
  if [ -z "$(az ad app federated-credential list --id "$client" --query "[?name=='github-main'].name" -o tsv)" ]; then
    az ad app federated-credential create --id "$client" -o none --parameters "{\"name\": \"github-main\",
      \"issuer\": \"https://token.actions.githubusercontent.com\", \"subject\": \"$SUBJECT\",
      \"audiences\": [\"api://AzureADTokenExchange\"]}"
  fi

  local sp try
  sp=$(az ad sp show --id "$client" --query id -o tsv)
  for try in 1 2 3 4 5 6; do   # a new sign-in takes a moment to be known everywhere
    if az role assignment create --role "Artifact Signing Certificate Profile Signer" -o none \
      --assignee-object-id "$sp" --assignee-principal-type ServicePrincipal \
      --scope "/subscriptions/$SUBSCRIPTION/resourceGroups/$GROUP/providers/Microsoft.CodeSigning/codeSigningAccounts/$ACCOUNT/certificateProfiles/$PROFILE"
    then break; fi
    if [ "$try" = 6 ]; then echo "Couldn't allow GitHub to sign. Run this again in a few minutes." >&2; exit 1; fi
    sleep 10
  done

  echo
  echo "Done. Add these six repository variables on GitHub (none of them is a secret):"
  echo "  AZURE_CLIENT_ID         $client"
  echo "  AZURE_TENANT_ID         $(az account show --query tenantId -o tsv)"
  echo "  AZURE_SUBSCRIPTION_ID   $SUBSCRIPTION"
  echo "  SIGNING_ENDPOINT        $ENDPOINT"
  echo "  SIGNING_ACCOUNT         $ACCOUNT"
  echo "  SIGNING_PROFILE         $PROFILE"
}

case "${1:-}" in
  start) start ;;
  finish) shift; finish "$@" ;;
  *) sed -n '2,5p' "$0"; exit 1 ;;
esac
