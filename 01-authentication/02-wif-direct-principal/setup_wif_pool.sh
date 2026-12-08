#!/usr/bin/env bash
# Provisions the Workload Identity Pool, OIDC Provider, and Layer-1 project IAM
# (roles/discoveryengine.user) used by Case 2 (Direct WIF) and Case 3 (WIF + SA).
#
# By default, configures a local demo OIDC JWKS (.local-idp/jwks.json) so you can
# test end-to-end without an external cloud account. Pass --issuer-uri to point
# at a real enterprise IdP (such as Microsoft Entra ID or GitHub Actions) instead.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"

if [[ -f "${REPO_ROOT}/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "${REPO_ROOT}/.env"
  set +a
fi

CUSTOM_ISSUER_URI=""
ALLOWED_AUDIENCES=""
ASSIGN_LICENSE=false
LICENSE_SUBJECTS=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    --issuer-uri)
      CUSTOM_ISSUER_URI="$2"
      shift 2
      ;;
    --allowed-audiences)
      ALLOWED_AUDIENCES="$2"
      shift 2
      ;;
    --assign-license)
      ASSIGN_LICENSE=true
      shift
      ;;
    --license-subject)
      ASSIGN_LICENSE=true
      LICENSE_SUBJECTS+=("$2")
      shift 2
      ;;
    -h|--help)
      cat <<EOF
Usage: $0 [options]

Options:
  --issuer-uri <URI>          Configure a live external OIDC issuer (e.g.,
                              https://login.microsoftonline.com/<TENANT_ID>/v2.0)
                              instead of the local .local-idp/jwks.json simulator.
  --allowed-audiences <AUD>   Optional comma-separated allowed audiences when using
                              --issuer-uri (defaults to the WIF provider URI).
  --assign-license            Assign Gemini Enterprise licenses (LICENSE_CONFIG_ID in .env)
                              to the demo workload subjects it-bot-1, it-bot-2, and
                              fin-bot-1. Skip if the app's multi-region uses automatic
                              license assignment.
  --license-subject <SUB>     License this google.subject instead of the demo subjects
                              (repeatable; implies --assign-license).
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
WIF_PROVIDER_ID="${WIF_PROVIDER_ID:-external-oidc-provider}"
PYTHON_BIN="${REPO_ROOT}/.venv/bin/python"
if [[ ! -x "${PYTHON_BIN}" ]]; then
  PYTHON_BIN="python3"
fi

echo "==> Ensuring Workload Identity Pool '${WIF_POOL_ID}' exists in ${PROJECT_ID}..."
if gcloud iam workload-identity-pools describe "${WIF_POOL_ID}" \
  --location="global" \
  --project="${PROJECT_ID}" >/dev/null 2>&1; then
  echo "    Pool already exists."
else
  gcloud iam workload-identity-pools create "${WIF_POOL_ID}" \
    --location="global" \
    --display-name="GE External M2M Pool" \
    --description="Workload Identity Pool for external M2M callers to Gemini Enterprise" \
    --project="${PROJECT_ID}"
fi

ATTRIBUTE_MAPPING="google.subject=assertion.sub,attribute.department=assertion.department"
ATTRIBUTE_CONDITION="assertion.department in ['it-ops', 'finance']"

if [[ -n "${CUSTOM_ISSUER_URI}" ]]; then
  echo "==> Configuring live OIDC provider '${WIF_PROVIDER_ID}' (issuer: ${CUSTOM_ISSUER_URI})..."
  EXTRA_AUD_ARGS=()
  if [[ -n "${ALLOWED_AUDIENCES}" ]]; then
    EXTRA_AUD_ARGS+=(--allowed-audiences="${ALLOWED_AUDIENCES}")
  fi
  if gcloud iam workload-identity-pools providers describe "${WIF_PROVIDER_ID}" \
    --workload-identity-pool="${WIF_POOL_ID}" \
    --location="global" \
    --project="${PROJECT_ID}" >/dev/null 2>&1; then
    gcloud iam workload-identity-pools providers update-oidc "${WIF_PROVIDER_ID}" \
      --workload-identity-pool="${WIF_POOL_ID}" \
      --location="global" \
      --issuer-uri="${CUSTOM_ISSUER_URI}" \
      --attribute-mapping="${ATTRIBUTE_MAPPING}" \
      --attribute-condition="${ATTRIBUTE_CONDITION}" \
      "${EXTRA_AUD_ARGS[@]}" \
      --project="${PROJECT_ID}"
  else
    gcloud iam workload-identity-pools providers create-oidc "${WIF_PROVIDER_ID}" \
      --workload-identity-pool="${WIF_POOL_ID}" \
      --location="global" \
      --display-name="External OIDC Provider" \
      --issuer-uri="${CUSTOM_ISSUER_URI}" \
      --attribute-mapping="${ATTRIBUTE_MAPPING}" \
      --attribute-condition="${ATTRIBUTE_CONDITION}" \
      "${EXTRA_AUD_ARGS[@]}" \
      --project="${PROJECT_ID}"
  fi
else
  echo "==> Generating local gitignored OIDC JWKS (.local-idp/jwks.json)..."
  JWKS_FILE="$("${PYTHON_BIN}" "${REPO_ROOT}/shared/wif_utils.py" init-keys)"
  echo "    JWKS ready at ${JWKS_FILE}"

  echo "==> Configuring OIDC provider '${WIF_PROVIDER_ID}' with local JWKS..."
  if gcloud iam workload-identity-pools providers describe "${WIF_PROVIDER_ID}" \
    --workload-identity-pool="${WIF_POOL_ID}" \
    --location="global" \
    --project="${PROJECT_ID}" >/dev/null 2>&1; then
    gcloud iam workload-identity-pools providers update-oidc "${WIF_PROVIDER_ID}" \
      --workload-identity-pool="${WIF_POOL_ID}" \
      --location="global" \
      --issuer-uri="https://idp.example.internal" \
      --jwk-json-path="${JWKS_FILE}" \
      --attribute-mapping="${ATTRIBUTE_MAPPING}" \
      --attribute-condition="${ATTRIBUTE_CONDITION}" \
      --project="${PROJECT_ID}"
  else
    gcloud iam workload-identity-pools providers create-oidc "${WIF_PROVIDER_ID}" \
      --workload-identity-pool="${WIF_POOL_ID}" \
      --location="global" \
      --display-name="External OIDC Provider" \
      --issuer-uri="https://idp.example.internal" \
      --jwk-json-path="${JWKS_FILE}" \
      --attribute-mapping="${ATTRIBUTE_MAPPING}" \
      --attribute-condition="${ATTRIBUTE_CONDITION}" \
      --project="${PROJECT_ID}"
  fi
fi

# Layer 1: Grant project-level roles/discoveryengine.user to the WIF pool so
# federated STS tokens can call Discovery Engine APIs and attribute quota.
POOL_PRINCIPAL_SET="principalSet://iam.googleapis.com/projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${WIF_POOL_ID}/*"
"${REPO_ROOT}/00-iam-setup/setup_project_iam.sh" --member "${POOL_PRINCIPAL_SET}"

# Licenses are per workload: each google.subject that calls Gemini Enterprise
# needs its own license, even though Layer 1 is granted to the whole pool.
if [[ "${ASSIGN_LICENSE}" == "true" ]]; then
  if [[ ${#LICENSE_SUBJECTS[@]} -eq 0 ]]; then
    LICENSE_SUBJECTS=("it-bot-1" "it-bot-2" "fin-bot-1")
  fi
  LICENSE_ARGS=()
  for subject in "${LICENSE_SUBJECTS[@]}"; do
    LICENSE_ARGS+=(--member "${subject}")
  done
  echo "==> Assigning Gemini Enterprise licenses to workload subjects: ${LICENSE_SUBJECTS[*]}..."
  "${PYTHON_BIN}" "${REPO_ROOT}/00-iam-setup/assign_license.py" "${LICENSE_ARGS[@]}"
else
  echo "==> Skipping license assignment (pass --assign-license, or rely on automatic license assignment)."
fi

echo ""
echo "WIF Pool ready:"
echo "  Pool Member (Layer 1) : ${POOL_PRINCIPAL_SET}"
echo "  Single Bot (Layer 2)  : principal://iam.googleapis.com/projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${WIF_POOL_ID}/subject/${WIF_SUBJECT:-it-bot-1}"
echo "  Dept Group (Layer 2)  : principalSet://iam.googleapis.com/projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${WIF_POOL_ID}/attribute.department/${WIF_DEPARTMENT:-it-ops}"
