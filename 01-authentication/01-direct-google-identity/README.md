# Case 1: Direct Google Identity (GCP Service Account / Keyless ADC)

Use this pattern when your caller workload **already runs on Google Cloud** (such as **Cloud Run**, **GKE**, **Compute Engine**, **Cloud Workflows**, or **Cloud Scheduler**) and authenticates natively with an attached **Google Cloud Service Account**.

## Architecture Flow

```mermaid
sequenceDiagram
    participant Workload as GCP Workload<br/>(Service Account)
    participant MDS as Metadata Server / IAM<br/>(Keyless ADC)
    participant GE as Gemini Enterprise<br/>(RESTRICTED Agent)
    participant AE as Vertex AI Agent Engine<br/>(ADK Runtime)

    Workload->>MDS: Request OAuth2 access token (cloud-platform)
    MDS-->>Workload: Short-lived Bearer token
    Workload->>GE: POST /v1/.../agents/{ADK_AGENT_ID}/a2a/v1/message:send<br/>Authorization: Bearer <SA_TOKEN><br/>X-Goog-User-Project: <PROJECT_ID>
    Note over GE: Layer 1: roles/discoveryengine.user (Project)<br/>Layer 2: roles/discoveryengine.agentUser (Agent)
    GE->>AE: Invoke ADK Reasoning Engine
    AE-->>GE: Tool result (VERIFIED-ADK-2026)
    GE-->>Workload: HTTP 200 JSON response
```

## Required 2-Layer IAM Configuration

| Layer | Resource | Role | Member | Why It Is Needed |
| --- | --- | --- | --- | --- |
| **1. Project IAM** | `projects/<PROJECT_ID>` | `roles/discoveryengine.user` | `serviceAccount:<DIRECT_SA_EMAIL>` | Allows calling Gemini Enterprise endpoints and billing quota without granting admin/bypass permissions. |
| **2. Per-Agent IAM** | `.../agents/<ADK_AGENT_ID>` | `roles/discoveryengine.agentUser` | `serviceAccount:<DIRECT_SA_EMAIL>` | Grants access strictly to this `RESTRICTED` agent while keeping other agents in the same app blocked (`403`). |

> **License:** `<DIRECT_SA_EMAIL>` also needs a Gemini Enterprise license in the app's multi-region. Pass `--assign-license` to `setup_sa.sh` (uses `LICENSE_CONFIG_ID` from `.env`), or turn on automatic license assignment. Requests from an unlicensed caller fail with `HTTP 400`.

> **Security Best Practice (Zero JSON Keys):** Never download Service Account JSON keys. Inside GCP (Cloud Run, GKE, GCE), `call_agent.py` uses `google.auth.default()` automatically. From a local workstation, pass `--allow-local-impersonation` to `setup_sa.sh` so `call_agent.py` mints short-lived tokens via `impersonated_credentials` (`roles/iam.serviceAccountTokenCreator`).

## Step-by-Step Walkthrough

### 1. Provision the Caller Service Account
From the repository root:
```bash
./01-authentication/01-direct-google-identity/setup_sa.sh --allow-local-impersonation --assign-license
```
This creates `ge-m2m-direct-caller@<PROJECT_ID>.iam.gserviceaccount.com` and grants **only** project-level `roles/discoveryengine.user` (leaving per-agent IAM ungranted so you can verify `403` enforcement first). `--assign-license` also assigns the Service Account a Gemini Enterprise license; omit it if the app's multi-region uses automatic license assignment.

### 2. Run the Automated 4-Point Verification
```bash
python 01-authentication/01-direct-google-identity/verify_case1.py
```
`verify_case1.py` proves (waiting up to 7 minutes for each IAM change to take effect; pass `--max-wait` to adjust):
1. Calling the `RESTRICTED` **IT Incident Lookup Agent** *before* sharing returns **`HTTP 403`**.
2. Granting `roles/discoveryengine.agentUser` to `serviceAccount:<DIRECT_SA_EMAIL>` via `:setIamPolicy` succeeds while preserving the policy `version`, `etag`, and existing bindings such as the owner.
3. Calling the **IT Incident Lookup Agent** *after* sharing returns **`HTTP 200`** with `VERIFIED-ADK-2026`.
4. Calling the **Finance Expense Policy Agent** in the *same* Gemini Enterprise app with the *same* Service Account token still returns **`HTTP 403`** (cross-agent isolation).

### 3. Manual Invocation (`call_agent.py` or `curl`)

**Python (supports `--show-card` and `--stream`):**
```bash
# Authorized agent -> HTTP 200 (VERIFIED-ADK-2026)
python 01-authentication/01-direct-google-identity/call_agent.py \
  --agent-id "$ADK_AGENT_ID" \
  --show-card \
  --prompt "Check status and verification code for INC-100."

# Streamed A2A SSE response (POST .../a2a/v1/message:stream)
python 01-authentication/01-direct-google-identity/call_agent.py \
  --agent-id "$ADK_AGENT_ID" \
  --stream \
  --prompt "Check status and verification code for INC-100."

# Unshared agent in the same app -> HTTP 403
python 01-authentication/01-direct-google-identity/call_agent.py \
  --agent-id "$WORKFLOW_AGENT_ID" \
  --prompt "What is the Tier-1 city hotel cap and Policy ID?"
```

**`curl` equivalent:**
```bash
SA_TOKEN="$(gcloud auth print-access-token --impersonate-service-account="${DIRECT_SA_EMAIL}")"

curl -sS -X POST \
  -H "Authorization: Bearer ${SA_TOKEN}" \
  -H "Content-Type: application/json" \
  -H "X-Goog-User-Project: ${PROJECT_ID}" \
  "https://discoveryengine.googleapis.com/v1/projects/${PROJECT_ID}/locations/${LOCATION}/collections/default_collection/engines/${ENGINE_ID}/assistants/default_assistant/agents/${ADK_AGENT_ID}/a2a/v1/message:send" \
  -d '{
    "message": {
      "messageId": "case1-test-001",
      "role": "ROLE_USER",
      "content": [{"text": "Check status and verification code for INC-100."}]
    }
  }'
```
