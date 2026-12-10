#!/usr/bin/env bash
# Set up GitHub Actions -> GCP auth with Workload Identity Federation (no SA keys).
#
# Creates, if missing (safe to re-run; never deletes anything):
#   - service account github-ci with project-level roles/bigquery.jobUser + roles/bigquery.user
#     (run jobs, create the per-PR ci_pr_<N>* datasets, which it then owns). No grant on any
#     ccl_* dataset and no project-level data role: CI reads the public thelook dataset and
#     builds every layer into ci_pr_<N>_*
#     (docs/adr/0001-pii-protected-by-permissions-not-prompts.md).
#   - WIF pool "github" + OIDC provider "github-actions" that only accepts tokens from
#     the GitHub repo Surendra-thota1640/customer-context-layer
#   - roles/iam.workloadIdentityUser on the SA for that repo only
#   - service account github-nightly for .github/workflows/nightly.yml: no data roles of its
#     own, only roles/iam.serviceAccountTokenCreator on dbt-runner (dbt build, export to
#     ccl_certified_metrics) and on ai-reader (kpi_checks, parity through the MCP server).
#     It can be assumed only by the nightly workflow on refs/heads/main of this repo (the
#     provider's attribute.nightly is 'main' only for that workflow_ref), never by PR runs,
#     which keep the PII isolation of github-ci.
# Then prints the values to store as GitHub secrets (WIF_PROVIDER, WIF_SERVICE_ACCOUNT,
# WIF_NIGHTLY_SERVICE_ACCOUNT).
#
# Usage: scripts/setup_wif.sh          (needs gcloud logged in as a project owner/IAM admin)
#
# Changes IAM: a human runs this, never Claude (CLAUDE.md).
set -euo pipefail

PROJECT_ID="${PROJECT_ID:-ccl-surendrathota-01}"
SA_NAME="${SA_NAME:-github-ci}"
POOL_ID="${POOL_ID:-github}"
PROVIDER_ID="${PROVIDER_ID:-github-actions}"
GITHUB_REPO="Surendra-thota1640/customer-context-layer"
# Immutable GitHub IDs (api.github.com/repos/<repo>): pinning them stops a different repo
# that later takes the same owner/name from matching.
GITHUB_REPO_ID="1490359266"
GITHUB_OWNER_ID="58666159"
SA_ROLES=(roles/bigquery.jobUser roles/bigquery.user)
NIGHTLY_SA_NAME="${NIGHTLY_SA_NAME:-github-nightly}"
NIGHTLY_WORKFLOW_REF="${GITHUB_REPO}/.github/workflows/nightly.yml@refs/heads/main"
# Service accounts github-nightly may impersonate (they hold the data roles).
NIGHTLY_IMPERSONATES=(dbt-runner ai-reader)
APIS=(iam.googleapis.com iamcredentials.googleapis.com sts.googleapis.com cloudresourcemanager.googleapis.com)

SA_EMAIL="${SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
NIGHTLY_SA_EMAIL="${NIGHTLY_SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
log() { printf '==> %s\n' "$*"; }

# Retry a command a few times: IAM is eventually consistent right after creating an SA.
retry() {
  local n
  for n in 1 2 3 4 5; do
    "$@" && return 0
    log "retrying in $((n * 5))s: $*"
    sleep $((n * 5))
  done
  return 1
}

command -v gcloud >/dev/null || { echo "gcloud not found" >&2; exit 1; }
PROJECT_NUMBER="$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')"
log "Project ${PROJECT_ID} (${PROJECT_NUMBER}) as $(gcloud config get-value account 2>/dev/null)"

log "Enabling APIs: ${APIS[*]}"
gcloud services enable "${APIS[@]}" --project "$PROJECT_ID"

# --- Service account ---------------------------------------------------------------
if gcloud iam service-accounts describe "$SA_EMAIL" --project "$PROJECT_ID" >/dev/null 2>&1; then
  log "Service account exists: ${SA_EMAIL}"
else
  log "Creating service account ${SA_EMAIL}"
  gcloud iam service-accounts create "$SA_NAME" --project "$PROJECT_ID" \
    --display-name "GitHub Actions CI" \
    --description "Used by GitHub Actions in ${GITHUB_REPO} via Workload Identity Federation"
fi

for role in "${SA_ROLES[@]}"; do
  log "Granting ${role} on ${PROJECT_ID} to ${SA_EMAIL}"
  retry gcloud projects add-iam-policy-binding "$PROJECT_ID" \
    --member "serviceAccount:${SA_EMAIL}" --role "$role" --condition None --quiet >/dev/null
done

# --- Workload Identity pool + provider ------------------------------------------------
if gcloud iam workload-identity-pools describe "$POOL_ID" --project "$PROJECT_ID" --location global >/dev/null 2>&1; then
  log "Workload Identity pool exists: ${POOL_ID}"
else
  log "Creating Workload Identity pool ${POOL_ID}"
  gcloud iam workload-identity-pools create "$POOL_ID" --project "$PROJECT_ID" --location global \
    --display-name "GitHub Actions"
fi

ATTRIBUTE_MAPPING="google.subject=assertion.sub,attribute.repository=assertion.repository,\
attribute.repository_id=assertion.repository_id,attribute.repository_owner_id=assertion.repository_owner_id,\
attribute.ref=assertion.ref,\
attribute.nightly=assertion.workflow_ref == '${NIGHTLY_WORKFLOW_REF}' ? 'main' : 'no'"
ATTRIBUTE_CONDITION="assertion.repository == '${GITHUB_REPO}' \
&& assertion.repository_id == '${GITHUB_REPO_ID}' \
&& assertion.repository_owner_id == '${GITHUB_OWNER_ID}'"

if gcloud iam workload-identity-pools providers describe "$PROVIDER_ID" --project "$PROJECT_ID" \
  --location global --workload-identity-pool "$POOL_ID" >/dev/null 2>&1; then
  log "Provider exists: ${PROVIDER_ID} (updating mapping + condition)"
  gcloud iam workload-identity-pools providers update-oidc "$PROVIDER_ID" --project "$PROJECT_ID" \
    --location global --workload-identity-pool "$POOL_ID" \
    --attribute-mapping "$ATTRIBUTE_MAPPING" --attribute-condition "$ATTRIBUTE_CONDITION"
else
  log "Creating OIDC provider ${PROVIDER_ID} (only ${GITHUB_REPO})"
  gcloud iam workload-identity-pools providers create-oidc "$PROVIDER_ID" --project "$PROJECT_ID" \
    --location global --workload-identity-pool "$POOL_ID" \
    --display-name "GitHub ${GITHUB_REPO##*/}" \
    --issuer-uri "https://token.actions.githubusercontent.com" \
    --attribute-mapping "$ATTRIBUTE_MAPPING" --attribute-condition "$ATTRIBUTE_CONDITION"
fi

# --- Let only this repo impersonate the SA -------------------------------------------
POOL_NAME="projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${POOL_ID}"
MEMBER="principalSet://iam.googleapis.com/${POOL_NAME}/attribute.repository/${GITHUB_REPO}"
log "Granting roles/iam.workloadIdentityUser on ${SA_EMAIL} to ${MEMBER}"
retry gcloud iam service-accounts add-iam-policy-binding "$SA_EMAIL" --project "$PROJECT_ID" \
  --role roles/iam.workloadIdentityUser --member "$MEMBER" --quiet >/dev/null

# --- Nightly service account (nightly.yml on main only) --------------------------------
if gcloud iam service-accounts describe "$NIGHTLY_SA_EMAIL" --project "$PROJECT_ID" >/dev/null 2>&1; then
  log "Service account exists: ${NIGHTLY_SA_EMAIL}"
else
  log "Creating service account ${NIGHTLY_SA_EMAIL}"
  gcloud iam service-accounts create "$NIGHTLY_SA_NAME" --project "$PROJECT_ID" \
    --display-name "GitHub Actions nightly" \
    --description "nightly.yml on main in ${GITHUB_REPO}: impersonates dbt-runner and ai-reader"
fi

for target in "${NIGHTLY_IMPERSONATES[@]}"; do
  target_email="${target}@${PROJECT_ID}.iam.gserviceaccount.com"
  log "Granting roles/iam.serviceAccountTokenCreator on ${target_email} to ${NIGHTLY_SA_EMAIL}"
  retry gcloud iam service-accounts add-iam-policy-binding "$target_email" --project "$PROJECT_ID" \
    --role roles/iam.serviceAccountTokenCreator --member "serviceAccount:${NIGHTLY_SA_EMAIL}" \
    --quiet >/dev/null
done

NIGHTLY_MEMBER="principalSet://iam.googleapis.com/${POOL_NAME}/attribute.nightly/main"
log "Granting roles/iam.workloadIdentityUser on ${NIGHTLY_SA_EMAIL} to ${NIGHTLY_MEMBER}"
retry gcloud iam service-accounts add-iam-policy-binding "$NIGHTLY_SA_EMAIL" --project "$PROJECT_ID" \
  --role roles/iam.workloadIdentityUser --member "$NIGHTLY_MEMBER" --quiet >/dev/null

PROVIDER_NAME="${POOL_NAME}/providers/${PROVIDER_ID}"
cat <<EOF

Done. Add these as GitHub Actions secrets in ${GITHUB_REPO}
(Settings > Secrets and variables > Actions > New repository secret):

  WIF_PROVIDER                 ${PROVIDER_NAME}
  WIF_SERVICE_ACCOUNT          ${SA_EMAIL}
  WIF_NIGHTLY_SERVICE_ACCOUNT  ${NIGHTLY_SA_EMAIL}

Use them with google-github-actions/auth (the job needs "permissions: id-token: write"):

  - uses: google-github-actions/auth@v3
    with:
      workload_identity_provider: \${{ secrets.WIF_PROVIDER }}
      service_account: \${{ secrets.WIF_SERVICE_ACCOUNT }}
EOF
