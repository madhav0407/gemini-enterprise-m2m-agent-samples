#!/usr/bin/env bash
# Provisions the dedicated caller Service Account for Case 1 (Direct Google Identity)
# with least-privilege project IAM (roles/discoveryengine.user) and optional keyless
# local impersonation for testing.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"

if [[ -f "${REPO_ROOT}/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "${REPO_ROOT}/.env"
  set +a
fi

ALLOW_LOCAL_IMPERSONATION=false
IMPERSONATOR_EMAIL=""
GRANT_AGENT_ACCESS=false
ASSIGN_LICENSE=false

while [[ $# -gt 0 ]]; do
  case "$1" in
    --allow-local-impersonation)
      ALLOW_LOCAL_IMPERSONATION=true
      shift
      ;;
    --impersonator)
      ALLOW_LOCAL_IMPERSONATION=true
      IMPERSONATOR_EMAIL="$2"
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
  --allow-local-impersonation   Grant roles/iam.serviceAccountTokenCreator on DIRECT_SA_EMAIL
                                to your active gcloud user for keyless local testing.
  --impersonator <EMAIL>        Grant roles/iam.serviceAccountTokenCreator to a specific user email.
  --grant-agent-access          Also grant roles/discoveryengine.agentUser on ADK_AGENT_ID immediately
                                (omit to test the 403 unshared baseline first).
  --assign-license              Assign a Gemini Enterprise license to DIRECT_SA_EMAIL using
                                LICENSE_CONFIG_ID from .env (skip if the app's multi-region uses
                                automatic license assignment).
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

if [[ -z "${DIRECT_SA_EMAIL:-}" || "${DIRECT_SA_EMAIL}" == *"your-gcp-project-id"* ]]; then
  DIRECT_SA_EMAIL="ge-m2m-direct-caller@${PROJECT_ID}.iam.gserviceaccount.com"
fi

SA_NAME="${DIRECT_SA_EMAIL%@*}"
EXPECTED_DOMAIN="${PROJECT_ID}.iam.gserviceaccount.com"
if [[ "${DIRECT_SA_EMAIL#*@}" != "${EXPECTED_DOMAIN}" ]]; then
  echo "Error: DIRECT_SA_EMAIL (${DIRECT_SA_EMAIL}) must belong to ${EXPECTED_DOMAIN}." >&2
  exit 1
fi

echo "==> Checking Service Account ${DIRECT_SA_EMAIL}..."
if gcloud iam service-accounts describe "${DIRECT_SA_EMAIL}" --project="${PROJECT_ID}" >/dev/null 2>&1; then
  echo "    Service Account already exists."
else
  echo "    Creating Service Account ${SA_NAME}..."
  gcloud iam service-accounts create "${SA_NAME}" \
    --display-name="GE M2M Direct Caller (Case 1)" \
    --description="Least-privilege caller Service Account for Gemini Enterprise M2M Case 1" \
    --project="${PROJECT_ID}"
fi

# Layer 1: Project-level least-privilege role (roles/discoveryengine.user)
"${REPO_ROOT}/00-iam-setup/setup_project_iam.sh" --member "serviceAccount:${DIRECT_SA_EMAIL}"

PYTHON_BIN="${REPO_ROOT}/.venv/bin/python"
if [[ ! -x "${PYTHON_BIN}" ]]; then
  PYTHON_BIN="python3"
fi

# License: the caller needs a Gemini Enterprise license in the app's multi-region.
if [[ "${ASSIGN_LICENSE}" == "true" ]]; then
  echo "==> Assigning a Gemini Enterprise license to ${DIRECT_SA_EMAIL}..."
  "${PYTHON_BIN}" "${REPO_ROOT}/00-iam-setup/assign_license.py" \
    --member "serviceAccount:${DIRECT_SA_EMAIL}"
else
  echo "==> Skipping license assignment (pass --assign-license, or rely on automatic license assignment)."
fi

if [[ "${ALLOW_LOCAL_IMPERSONATION}" == "true" ]]; then
  if [[ -z "${IMPERSONATOR_EMAIL}" ]]; then
    IMPERSONATOR_EMAIL="$(gcloud config get-value account 2>/dev/null || true)"
  fi
  if [[ -z "${IMPERSONATOR_EMAIL}" ]]; then
    echo "Error: Could not detect active gcloud user. Pass --impersonator <EMAIL>." >&2
    exit 1
  fi
  echo "==> Granting roles/iam.serviceAccountTokenCreator on ${DIRECT_SA_EMAIL} to user:${IMPERSONATOR_EMAIL} (keyless local testing)..."
  gcloud iam service-accounts add-iam-policy-binding "${DIRECT_SA_EMAIL}" \
    --member="user:${IMPERSONATOR_EMAIL}" \
    --role="roles/iam.serviceAccountTokenCreator" \
    --project="${PROJECT_ID}" \
    --quiet
fi

if [[ "${GRANT_AGENT_ACCESS}" == "true" ]]; then
  if [[ -z "${ADK_AGENT_ID:-}" || "${ADK_AGENT_ID}" == "your-adk-agent-id" ]]; then
    echo "Error: Set ADK_AGENT_ID in .env before passing --grant-agent-access." >&2
    exit 1
  fi
  echo "==> Granting per-agent roles/discoveryengine.agentUser on agent ${ADK_AGENT_ID}..."
  "${PYTHON_BIN}" "${REPO_ROOT}/00-iam-setup/set_agent_iam.py" \
    --agent-id "${ADK_AGENT_ID}" \
    --add-member "serviceAccount:${DIRECT_SA_EMAIL}"
else
  echo "==> Skipping per-agent IAM grant (pass --grant-agent-access or use 00-iam-setup/set_agent_iam.py when ready)."
fi

echo "Done."
