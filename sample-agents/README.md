# Sample Gemini Enterprise Agents

This directory contains two minimal, deterministic sample agents in **distinct business domains** (IT Operations vs. Finance) so you can verify both end-to-end Machine-to-Machine (M2M) authentication and **cross-agent `RESTRICTED` IAM isolation** within the same Gemini Enterprise app:

| Sample Agent | Domain | Runtime | Registration Type | Deterministic Verification Output |
| --- | --- | --- | --- | --- |
| [`adk-it-incident-agent/`](adk-it-incident-agent/) | **IT Operations** | **ADK** on **Vertex AI Agent Engine** (`us-central1`) | `adkAgentDefinition` | `INC-100` → `OPEN (P1)` + `VERIFIED-ADK-2026` |
| [`workflow-finance-policy-agent/`](workflow-finance-policy-agent/) | **Finance** | **Gemini Enterprise Workflow Builder** (native 1-node low-code) | `lowCodeAgentDefinition` | Tier-1 hotel cap `$350/night` + `POLICY-FIN-2026` |

## Why Two Distinct Domains?

- **Proves real agent execution:** Both agents return deterministic codes (`VERIFIED-ADK-2026` via a Python tool; `POLICY-FIN-2026` with Google Search disabled) so a generic fallback answer can never be mistaken for a successful agent call.
- **Proves per-agent IAM isolation:** Granting an `it-ops` bot `roles/discoveryengine.agentUser` on the **IT Incident Agent** returns `200 OK`, while calling the **Finance Expense Policy Agent** in the *same* Gemini Enterprise app returns `403 PERMISSION_DENIED`.

## 1. ADK IT Incident Agent (`adk-it-incident-agent/`)

### Prerequisites
- Project IAM bootstrapped via `../00-iam-setup/setup_project_iam.sh --bootstrap-adk` (grants `roles/aiplatform.user` to the Discovery Engine service agent `service-<PROJECT_NUMBER>@gcp-sa-discoveryengine.iam.gserviceaccount.com`).
- A Cloud Storage staging bucket for Vertex AI Agent Engine deployment (for example, `gs://<PROJECT_ID>-agent-staging`).
- ADK deployment dependencies installed (kept separate from the root `requirements.txt` so M2M caller-only environments stay lightweight):
  ```bash
  pip install -r sample-agents/adk-it-incident-agent/requirements.txt
  ```

### Deploy & Register
```bash
# Deploy to Vertex AI Agent Engine (us-central1) and register in Gemini Enterprise
python sample-agents/adk-it-incident-agent/deploy_and_register.py \
  --staging-bucket gs://<YOUR_STAGING_BUCKET>

# Optional: register an already-deployed Reasoning Engine resource
python sample-agents/adk-it-incident-agent/deploy_and_register.py \
  --reasoning-engine projects/<PROJECT_ID>/locations/us-central1/reasoningEngines/<ID>
```

Pass `--restricted` to lock the agent to `RESTRICTED` visibility immediately on registration, or lock it later using [`00-iam-setup/set_agent_iam.py`](../00-iam-setup/set_agent_iam.py):
```bash
python 00-iam-setup/set_agent_iam.py --agent-id <ADK_AGENT_ID> --set-restricted
```

### Local Development (Optional)
Because the agent package lives in `adk-it-incident-agent/incident_agent/`, you can also test it locally with ADK before deploying:
```bash
cd sample-agents/adk-it-incident-agent
adk web
```

## 2. Native Workflow Builder Finance Policy Agent (`workflow-finance-policy-agent/`)

This 1-node low-code agent runs natively inside Gemini Enterprise with no external Vertex AI Agent Engine hosting required.

### Option A: Programmatic Create & Publish
```bash
python sample-agents/workflow-finance-policy-agent/create_and_publish.py
```
Pass `--restricted` to lock the agent to `RESTRICTED` visibility immediately, or lock it later via `00-iam-setup/set_agent_iam.py --agent-id <WORKFLOW_AGENT_ID> --set-restricted`. The script waits for the agent to finish deploying and exits with an error if it doesn't end up `ENABLED`, because principals with `roles/discoveryengine.agentUser` can call a Workflow Builder agent only after it's published and `ENABLED`.

> **Note (Web App UI visibility):** New Gemini Enterprise apps default the **Enable chat agents** (`no-code-agent-builder`) toggle to off, which hides Workflow Builder (`LowCodeAgent`) cards in the Web App's **Your agents** section even when the agent is `ENABLED` and working via API. Turn on **Enable chat agents** in Cloud Console (**Configurations → Feature management**) or pass `--enable-web-ui` to `create_and_publish.py` if you also want to view the agent in the Web App.

### Option B: Create via Gemini Enterprise Web App (UI Fallback)
If `v1alpha` programmatic creation of `lowCodeAgentDefinition` is not enabled on your project, create the exact same agent in under a minute in the Gemini Enterprise Web App (**Agent Designer / Workflow Builder**):
1. Create a new agent named **`Finance Expense Policy Agent`**.
2. Copy the prompt from [`workflow-finance-policy-agent/instruction.md`](workflow-finance-policy-agent/instruction.md) into the agent's instructions and disable Google Search grounding.
3. Publish/enable the agent, copy its numeric Agent ID into `.env` as `WORKFLOW_AGENT_ID`, and lock it to `RESTRICTED` using `00-iam-setup/set_agent_iam.py`.
