#!/usr/bin/env bash
# Provisions Case 3 (WIF + Service Account Impersonation):
# 1. Ensures the Workload Identity Pool & OIDC Provider exist (reusing Case 2).
# 2. Creates the target GCP Service Account (WIF_SA_EMAIL).
# 3. Grants Layer-1 project IAM (roles/discoveryengine.user) to WIF_SA_EMAIL.
# 4. Grants roles/iam.workloadIdentityUser on WIF_SA_EMAIL strictly to the
#    specified WIF attribute group (default: department=finance).

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"

if [[ -f "${REPO_ROOT}/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "${REPO_ROOT}/.env"
  set +a
fi

ALLOWED_DEPARTMENT="finance"
GRANT_AGENT_ACCESS=false
ASSIGN_LICENSE=false

while [[ $# -gt 0 ]]; do
  case "$1" in
    --department)
      ALLOWED_DEPARTMENT="$2"
      shift 2
      ;;
    --grant-agent-access)
      GRANT_AGENT_ACCESS=true
      shift
      ;;
    --assign-license)
      ASSIGN_LICENSE=true
      shift
      ;;
    -h|--help)
      cat <<EOF
Usage: $0 [options]

Options:
  --department <DEPT>     WIF department attribute allowed to impersonate WIF_SA_EMAIL
                          via roles/iam.workloadIdentityUser (default: finance).
  --grant-agent-access    Also grant roles/discoveryengine.agentUser on WORKFLOW_AGENT_ID
                          immediately (omit to test the 403 unshared baseline first).
  --assign-license        Assign a Gemini Enterprise license to WIF_SA_EMAIL (the identity
                          Gemini Enterprise sees in this pattern) using LICENSE_CONFIG_ID
                          from .env. Skip if the app's multi-region uses automatic license
                          assignment.
EOF
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 1
      ;;
  esac
done

if [[ -z "${PROJECT_ID:-}" || "${PROJECT_ID}" == "your-gcp-project-id" ]]; then
  echo "Error: Set PROJECT_ID in .env first." >&2
  exit 1
fi
if [[ -z "${PROJECT_NUMBER:-}" || "${PROJECT_NUMBER}" == "123456789012" ]]; then
  PROJECT_NUMBER="$(gcloud projects describe "${PROJECT_ID}" --format='value(projectNumber)')"
fi

WIF_POOL_ID="${WIF_POOL_ID:-ge-m2m-external-pool}"
if [[ -z "${WIF_SA_EMAIL:-}" || "${WIF_SA_EMAIL}" == *"your-gcp-project-id"* ]]; then
  WIF_SA_EMAIL="ge-m2m-wif-caller@${PROJECT_ID}.iam.gserviceaccount.com"
fi

SA_NAME="${WIF_SA_EMAIL%@*}"
EXPECTED_DOMAIN="${PROJECT_ID}.iam.gserviceaccount.com"
if [[ "${WIF_SA_EMAIL#*@}" != "${EXPECTED_DOMAIN}" ]]; then
  echo "Error: WIF_SA_EMAIL (${WIF_SA_EMAIL}) must belong to ${EXPECTED_DOMAIN}." >&2
  exit 1
fi

echo "==> Checking Workload Identity Pool '${WIF_POOL_ID}'..."
if ! gcloud iam workload-identity-pools describe "${WIF_POOL_ID}" \
  --location="global" \
  --project="${PROJECT_ID}" >/dev/null 2>&1; then
  echo "    Pool not found; bootstrapping via Case 2 setup_wif_pool.sh..."
  "${REPO_ROOT}/01-authentication/02-wif-direct-principal/setup_wif_pool.sh"
else
  echo "    Reusing existing pool '${WIF_POOL_ID}'."
fi

echo "==> Checking Service Account ${WIF_SA_EMAIL}..."
if gcloud iam service-accounts describe "${WIF_SA_EMAIL}" --project="${PROJECT_ID}" >/dev/null 2>&1; then
  echo "    Service Account already exists."
else
  echo "    Creating Service Account ${SA_NAME}..."
  gcloud iam service-accounts create "${SA_NAME}" \
    --display-name="GE M2M WIF Impersonated Caller" \
    --description="Target Service Account impersonated by external WIF workloads (Case 3)" \
    --project="${PROJECT_ID}"
fi

# Layer 1: Grant project-level roles/discoveryengine.user to the Service Account
"${REPO_ROOT}/00-iam-setup/setup_project_iam.sh" --member "serviceAccount:${WIF_SA_EMAIL}"

PYTHON_BIN="${REPO_ROOT}/.venv/bin/python"
if [[ ! -x "${PYTHON_BIN}" ]]; then
  PYTHON_BIN="python3"
fi

# License: Gemini Enterprise sees the impersonated Service Account (not the
# external workload), so the Service Account is the identity that needs a license.
if [[ "${ASSIGN_LICENSE}" == "true" ]]; then
  echo "==> Assigning a Gemini Enterprise license to ${WIF_SA_EMAIL}..."
  "${PYTHON_BIN}" "${REPO_ROOT}/00-iam-setup/assign_license.py" \
    --member "serviceAccount:${WIF_SA_EMAIL}"
else
  echo "==> Skipping license assignment (pass --assign-license, or rely on automatic license assignment)."
fi

WIF_IMPERSONATOR_MEMBER="principalSet://iam.googleapis.com/projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${WIF_POOL_ID}/attribute.department/${ALLOWED_DEPARTMENT}"
echo "==> Granting roles/iam.workloadIdentityUser on ${WIF_SA_EMAIL} to:"
echo "    ${WIF_IMPERSONATOR_MEMBER}"
gcloud iam service-accounts add-iam-policy-binding "${WIF_SA_EMAIL}" \
  --member="${WIF_IMPERSONATOR_MEMBER}" \
  --role="roles/iam.workloadIdentityUser" \
  --project="${PROJECT_ID}" \
  --quiet

if [[ "${GRANT_AGENT_ACCESS}" == "true" ]]; then
  if [[ -z "${WORKFLOW_AGENT_ID:-}" || "${WORKFLOW_AGENT_ID}" == "your-workflow-agent-id" ]]; then
    echo "Error: Set WORKFLOW_AGENT_ID in .env before passing --grant-agent-access." >&2
    exit 1
  fi
  echo "==> Granting per-agent roles/discoveryengine.agentUser on Finance Agent ${WORKFLOW_AGENT_ID}..."
  "${PYTHON_BIN}" "${REPO_ROOT}/00-iam-setup/set_agent_iam.py" \
    --agent-id "${WORKFLOW_AGENT_ID}" \
    --add-member "serviceAccount:${WIF_SA_EMAIL}"
else
  echo "==> Skipping per-agent IAM grant (pass --grant-agent-access or run verify_case3.py)."
fi

echo "Done."
