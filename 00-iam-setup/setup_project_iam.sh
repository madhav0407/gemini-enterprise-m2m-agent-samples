#!/usr/bin/env bash
# Configures least-privilege project-level IAM for Gemini Enterprise M2M callers
# and optionally bootstraps the Discovery Engine service agent for ADK agents.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

if [[ -f "${REPO_ROOT}/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "${REPO_ROOT}/.env"
  set +a
fi

BOOTSTRAP_ADK=false
MEMBER=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --bootstrap-adk)
      BOOTSTRAP_ADK=true
      shift
      ;;
    --member)
      MEMBER="$2"
      shift 2
      ;;
    *)
      echo "Unknown option: $1" >&2
      echo "Usage: $0 [--bootstrap-adk] [--member <IAM_MEMBER>]" >&2
      exit 1
      ;;
  esac
done

if [[ "${BOOTSTRAP_ADK}" == "false" && -z "${MEMBER}" ]]; then
  echo "Usage: $0 [--bootstrap-adk] [--member <IAM_MEMBER>]" >&2
  exit 1
fi

if [[ -z "${PROJECT_ID:-}" || "${PROJECT_ID}" == "your-gcp-project-id" ]]; then
  echo "Error: Set PROJECT_ID in .env or environment first." >&2
  exit 1
fi

if [[ "${BOOTSTRAP_ADK}" == "true" ]]; then
  echo "==> Enabling required Google Cloud APIs on ${PROJECT_ID}..."
  gcloud services enable \
    discoveryengine.googleapis.com \
    aiplatform.googleapis.com \
    iam.googleapis.com \
    iamcredentials.googleapis.com \
    sts.googleapis.com \
    --project="${PROJECT_ID}"

  echo "==> Ensuring Discovery Engine service agent exists..."
  gcloud beta services identity create \
    --service=discoveryengine.googleapis.com \
    --project="${PROJECT_ID}" || true

  PROJECT_NUM="$(gcloud projects describe "${PROJECT_ID}" --format='value(projectNumber)')"
  DE_SERVICE_AGENT="service-${PROJECT_NUM}@gcp-sa-discoveryengine.iam.gserviceaccount.com"

  echo "==> Granting roles/aiplatform.user to ${DE_SERVICE_AGENT} (required for ADK Agent Engine invocation)..."
  gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
    --member="serviceAccount:${DE_SERVICE_AGENT}" \
    --role="roles/aiplatform.user" \
    --condition=None \
    --quiet
fi

if [[ -n "${MEMBER}" ]]; then
  echo "==> Granting least-privilege roles/discoveryengine.user to ${MEMBER}..."
  gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
    --member="${MEMBER}" \
    --role="roles/discoveryengine.user" \
    --condition=None \
    --quiet
  echo "Done. (Note: IAM propagation can take 30-60 seconds.)"
fi
