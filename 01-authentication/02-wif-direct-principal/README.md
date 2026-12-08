# Case 2: Direct Workload Identity Federation (`principal://` & `principalSet://`)

Use this pattern when your caller workload runs **outside Google Cloud** (such as an orchestrator in **Microsoft Azure / Entra ID**, **ServiceNow**, **AWS**, **GitHub Actions**, or **Kubernetes on-prem**) and you want **1-hop authentication** directly to a `RESTRICTED` Gemini Enterprise agent **without creating or managing any Google Cloud Service Accounts**.

## Architecture Flow

```mermaid
sequenceDiagram
    participant Bot as External Workload<br/>(Azure / ServiceNow / GitHub)
    participant IdP as External OIDC IdP<br/>(Entra ID / OIDC Issuer)
    participant STS as Google STS<br/>(sts.googleapis.com)
    participant GE as Gemini Enterprise<br/>(RESTRICTED Agent)

    Bot->>IdP: Fetch signed OIDC JWT (sub, department)
    IdP-->>Bot: External OIDC JWT
    Bot->>STS: POST /v1/token (RFC 8693 token exchange)
    STS-->>Bot: Federated Google STS access token (1h)
    Bot->>GE: POST /v1/.../agents/{ADK_AGENT_ID}/a2a/v1/message:send<br/>Authorization: Bearer <STS_TOKEN><br/>X-Goog-User-Project: <PROJECT_ID>
    Note over GE: Layer 1: roles/discoveryengine.user (Pool)<br/>Layer 2: roles/discoveryengine.agentUser<br/>(principal:// or principalSet://)
    GE-->>Bot: HTTP 200 JSON response
```

> **Important (`X-Goog-User-Project` header is mandatory):** Unlike a GCP Service Account, a direct Workload Identity Federation `STS_TOKEN` has no home Google Cloud project attached to it. Always include `-H "X-Goog-User-Project: <PROJECT_ID>"` when calling Gemini Enterprise with a federated token.

## Choosing `principal://` vs. `principalSet://` on the Agent IAM Policy

| Grant Granularity | Per-Agent IAM Member Format (`roles/discoveryengine.agentUser`) | When to Use |
| --- | --- | --- |
| **Single workload (`principal://`)** | `principal://iam.googleapis.com/projects/<PROJECT_NUMBER>/locations/global/workloadIdentityPools/<POOL_ID>/subject/<SUB>` | Pin access to **one exact bot** (for example, `subject/it-bot-1` or an Entra ID App Object ID). |
| **Attribute group (`principalSet://`)** | `principalSet://iam.googleapis.com/projects/<PROJECT_NUMBER>/locations/global/workloadIdentityPools/<POOL_ID>/attribute.department/<DEPT>` | Grant access to **all bots sharing a verified OIDC claim** (for example, `attribute.department/it-ops`) without updating IAM per bot. |

> **Licenses are per workload:** each `google.subject` that calls Gemini Enterprise needs its own Gemini Enterprise license (for example, `it-bot-1`), even when you share the agent with an attribute group. That's also why these samples don't share agents with an entire pool (`principalSet://.../*`).

## Step-by-Step Walkthrough

### 1. Provision the Workload Identity Pool & OIDC Provider

**Option A: Self-contained local OIDC simulator (default, zero external accounts needed):**
```bash
./01-authentication/02-wif-direct-principal/setup_wif_pool.sh --assign-license
```
This generates a gitignored local RSA keypair + JWKS in `.local-idp/`, creates the pool `ge-m2m-external-pool` and provider `external-oidc-provider` mapping `google.subject=assertion.sub` and `attribute.department=assertion.department`, and grants project-level `roles/discoveryengine.user` to the pool. `--assign-license` assigns Gemini Enterprise licenses to the demo subjects `it-bot-1`, `it-bot-2`, and `fin-bot-1`, including the bots that the verification expects to be blocked, so those `403` checks test IAM rather than licensing. Omit it if the app's multi-region uses automatic license assignment.

**Option B: Real Microsoft Entra ID (or any public OIDC issuer):**
```bash
./01-authentication/02-wif-direct-principal/setup_wif_pool.sh \
  --issuer-uri "https://login.microsoftonline.com/<ENTRA_TENANT_ID>/v2.0" \
  --allowed-audiences "api://<ENTRA_APP_CLIENT_ID>" \
  --license-subject "<WORKLOAD_SUBJECT>"
```
With a real IdP, license each workload's exact `google.subject` with `--license-subject` (repeatable), or turn on automatic license assignment.

### 2. Run the Automated Verification (`principal://` + `principalSet://`)
```bash
python 01-authentication/02-wif-direct-principal/verify_case2.py
```
`verify_case2.py` verifies (waiting up to 7 minutes for each IAM change to take effect; pass `--max-wait` to adjust):
1. **Unshared baseline (`403`):** `it-bot-1` (`department=it-ops`) gets `HTTP 403` before per-agent sharing.
2. **Single-bot `principal://` precision:** Granting `.../subject/it-bot-1` gives `it-bot-1` **`HTTP 200`** (`VERIFIED-ADK-2026`), while blocking sibling `it-bot-2` (`HTTP 403`) and blocking `it-bot-1` on the unshared Finance Policy Agent (`HTTP 403`).
3. **Attribute-group `principalSet://` scaling:** Switching the binding to `.../attribute.department/it-ops` gives **both** `it-bot-1` and `it-bot-2` **`HTTP 200`**, while blocking `fin-bot-1` (`department=finance` in the *same* WIF pool → `HTTP 403`).

### 3. Manual Invocation (`call_agent.py` or `curl`)

**Python (supports `--cred-config`, `--show-card`, and `--stream`):**
```bash
# Simulated IT Ops bot -> HTTP 200 (VERIFIED-ADK-2026)
python 01-authentication/02-wif-direct-principal/call_agent.py \
  --subject it-bot-1 \
  --department it-ops \
  --show-card \
  --agent-id "$ADK_AGENT_ID"

# Pass a real OIDC JWT or a gcloud WIF credential config file:
python 01-authentication/02-wif-direct-principal/call_agent.py \
  --subject-token "$ENTRA_OIDC_JWT" \
  --agent-id "$ADK_AGENT_ID"
```

**`curl` equivalent (1-hop STS exchange -> Gemini Enterprise):**
```bash
OIDC_JWT="$(python shared/wif_utils.py mint-jwt \
  --project-number "${PROJECT_NUMBER}" \
  --pool-id "${WIF_POOL_ID}" \
  --provider-id "${WIF_PROVIDER_ID}" \
  --subject "it-bot-1" \
  --department "it-ops")"

STS_TOKEN="$(curl -sS -X POST "https://sts.googleapis.com/v1/token" \
  -H "Content-Type: application/json" \
  -d "{
    \"audience\": \"//iam.googleapis.com/projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${WIF_POOL_ID}/providers/${WIF_PROVIDER_ID}\",
    \"grantType\": \"urn:ietf:params:oauth:grant-type:token-exchange\",
    \"requestedTokenType\": \"urn:ietf:params:oauth:token-type:access_token\",
    \"scope\": \"https://www.googleapis.com/auth/cloud-platform\",
    \"subjectTokenType\": \"urn:ietf:params:oauth:token-type:jwt\",
    \"subjectToken\": \"${OIDC_JWT}\"
  }" | python3 -c 'import json,sys; print(json.load(sys.stdin)["access_token"])')"

curl -sS -X POST \
  -H "Authorization: Bearer ${STS_TOKEN}" \
  -H "Content-Type: application/json" \
  -H "X-Goog-User-Project: ${PROJECT_ID}" \
  "https://discoveryengine.googleapis.com/v1/projects/${PROJECT_ID}/locations/${LOCATION}/collections/default_collection/engines/${ENGINE_ID}/assistants/default_assistant/agents/${ADK_AGENT_ID}/a2a/v1/message:send" \
  -d '{
    "message": {
      "messageId": "case2-test-001",
      "role": "ROLE_USER",
      "content": [{"text": "Check status and verification code for INC-100."}]
    }
  }'
```
