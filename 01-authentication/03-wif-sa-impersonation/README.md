# Case 3: Workload Identity Federation with Service Account Impersonation

Use this pattern when your caller workload runs **outside Google Cloud** (Azure / Entra ID, ServiceNow, AWS, GitHub Actions), **and** your organization wants external workloads to authenticate to Gemini Enterprise as a **Google Cloud Service Account** via a **2-hop keyless exchange**.

## Architecture Flow

```mermaid
sequenceDiagram
    participant Bot as External Workload<br/>(fin-bot-1, dept=finance)
    participant IdP as External OIDC IdP<br/>(Entra ID / OIDC Issuer)
    participant STS as Google STS<br/>(sts.googleapis.com)
    participant IAM as IAM Credentials API<br/>(:generateAccessToken)
    participant GE as Gemini Enterprise<br/>(RESTRICTED Finance Agent)

    Bot->>IdP: Fetch signed OIDC JWT (sub, department=finance)
    IdP-->>Bot: External OIDC JWT
    Bot->>STS: Hop 1: POST /v1/token (token exchange)
    STS-->>Bot: Federated STS token
    Bot->>IAM: Hop 2: POST .../serviceAccounts/{WIF_SA_EMAIL}:generateAccessToken (TTL=900s)
    Note over IAM: Checks roles/iam.workloadIdentityUser<br/>on {WIF_SA_EMAIL}
    IAM-->>Bot: Short-lived GCP Service Account token
    Bot->>GE: POST /v1/.../agents/{WORKFLOW_AGENT_ID}/a2a/v1/message:send<br/>Authorization: Bearer <SA_TOKEN><br/>X-Goog-User-Project: <PROJECT_ID>
    Note over GE: Layer 1: roles/discoveryengine.user (Project)<br/>Layer 2: roles/discoveryengine.agentUser (Agent)
    GE-->>Bot: HTTP 200 JSON response (POLICY-FIN-2026)
```

## When to Choose Pattern 2 (Direct WIF) vs. Pattern 3 (WIF + SA Impersonation)

| Criterion | Pattern 2: Direct WIF (`02-wif-direct-principal/`) | Pattern 3: WIF + SA Impersonation (`03-wif-sa-impersonation/`) |
| --- | --- | --- |
| **Network hops per token** | **1 hop** (`STS` only, lowest latency) | **2 hops** (`STS` -> `iamcredentials`) |
| **GCP Service Accounts to manage** | **Zero** | **One per logical role / persona** |
| **Per-agent IAM binding** | `principal://...` or `principalSet://...` | `serviceAccount:<WIF_SA_EMAIL>` |
| **Identity fan-in** | Each pool/attribute bound directly on the agent | Many external pools/attributes can fan into **one** Service Account |
| **Custom short TTLs & kill-switch** | Fixed 1-hour STS token TTL | Configurable TTL down to minutes (e.g. `900s`) + instant SA disable |
| **Audit log identity (`principalEmail`)** | Federated `principal://` subject | Standard `*@*.iam.gserviceaccount.com` email |

## Step-by-Step Walkthrough

### 1. Provision the Impersonated Service Account & WIF Binding
```bash
./01-authentication/03-wif-sa-impersonation/setup_wif_impersonation.sh --assign-license
```
This reuses `ge-m2m-external-pool` from Case 2 (or creates it automatically if needed), creates `ge-m2m-wif-caller@<PROJECT_ID>.iam.gserviceaccount.com` with project-level `roles/discoveryengine.user`, and grants `roles/iam.workloadIdentityUser` on that Service Account **only** to `attribute.department/finance`. `--assign-license` assigns a Gemini Enterprise license to `ge-m2m-wif-caller@...`, the identity that Gemini Enterprise sees in this pattern (the external `fin-bot-1` workload doesn't need its own license here). Omit it if the app's multi-region uses automatic license assignment.

### 2. Run the Automated 4-Step Verification
```bash
python 01-authentication/03-wif-sa-impersonation/verify_case3.py
```
`verify_case3.py` verifies (waiting up to 7 minutes for each IAM change to take effect; pass `--max-wait` to adjust):
1. **Impersonation boundary (`403`):** `it-bot-1` (`department=it-ops`) is rejected with `HTTP 403` at `iamcredentials.googleapis.com` when attempting to impersonate `ge-m2m-wif-caller@...`.
2. **Unshared agent baseline (`403`):** `fin-bot-1` (`department=finance`) mints a 15-minute `ge-m2m-wif-caller` token, and gets `HTTP 403` on the `RESTRICTED` **Finance Expense Policy Agent** before sharing.
3. **Authorized call (`200`):** Granting `serviceAccount:<WIF_SA_EMAIL>` `roles/discoveryengine.agentUser` on `WORKFLOW_AGENT_ID` returns **`HTTP 200`** with `$350 per night`, `VP Finance`, and `POLICY-FIN-2026`.
4. **Reverse cross-agent isolation (`403`):** The same `ge-m2m-wif-caller` token still receives **`HTTP 403`** when calling the **IT Incident Lookup Agent** (`ADK_AGENT_ID`) in the same app.

### 3. Manual Invocation (`call_agent.py`, `google-auth` Credential Config, or `curl`)

**Python (explicit 2-hop exchange, supports `--show-card` and `--stream`):**
```bash
python 01-authentication/03-wif-sa-impersonation/call_agent.py \
  --subject fin-bot-1 \
  --department finance \
  --lifetime 900 \
  --show-card \
  --agent-id "$WORKFLOW_AGENT_ID"
```

**Production `google-auth` zero-code credential config (`--cred-config`):**
In production on Azure / AWS / on-prem, you can generate a keyless WIF credential configuration file so `google-auth` executes both hops automatically:
```bash
gcloud iam workload-identity-pools create-cred-config \
  "projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${WIF_POOL_ID}/providers/${WIF_PROVIDER_ID}" \
  --service-account="${WIF_SA_EMAIL}" \
  --credential-source-file="/var/run/secrets/oidc/token" \
  --output-file="wif-cred-config.json"

# Pass --cred-config (wif-cred-config.json contains zero private keys!)
python 01-authentication/03-wif-sa-impersonation/call_agent.py \
  --cred-config wif-cred-config.json \
  --agent-id "$WORKFLOW_AGENT_ID"
```

**`curl` equivalent (2-hop STS -> IAM Credentials -> Gemini Enterprise):**
```bash
OIDC_JWT="$(python shared/wif_utils.py mint-jwt \
  --project-number "${PROJECT_NUMBER}" \
  --pool-id "${WIF_POOL_ID}" \
  --provider-id "${WIF_PROVIDER_ID}" \
  --subject "fin-bot-1" \
  --department "finance")"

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

SA_TOKEN="$(curl -sS -X POST \
  "https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/${WIF_SA_EMAIL}:generateAccessToken" \
  -H "Authorization: Bearer ${STS_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{"scope": ["https://www.googleapis.com/auth/cloud-platform"], "lifetime": "900s"}' \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["accessToken"])')"

curl -sS -X POST \
  -H "Authorization: Bearer ${SA_TOKEN}" \
  -H "Content-Type: application/json" \
  -H "X-Goog-User-Project: ${PROJECT_ID}" \
  "https://discoveryengine.googleapis.com/v1/projects/${PROJECT_ID}/locations/${LOCATION}/collections/default_collection/engines/${ENGINE_ID}/assistants/default_assistant/agents/${WORKFLOW_AGENT_ID}/a2a/v1/message:send" \
  -d '{
    "message": {
      "messageId": "case3-test-001",
      "role": "ROLE_USER",
      "content": [{"text": "What is the Tier-1 city hotel cap and Policy ID?"}]
    }
  }'
```
