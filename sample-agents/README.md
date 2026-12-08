# Sample Gemini Enterprise Agents

This directory contains two minimal, deterministic sample agents in **distinct business domains** (IT Operations vs. Finance) so you can verify both end-to-end Machine-to-Machine (M2M) authentication and **cross-agent `RESTRICTED` IAM isolation** within the same Gemini Enterprise app:

| Sample Agent | Domain | Runtime | Registration Type | Deterministic Verification Output |
| --- | --- | --- | --- | --- |
| [`adk-it-incident-agent/`](adk-it-incident-agent/) | **IT Operations** | **ADK** on **Vertex AI Agent Engine** (`us-central1`) | `adkAgentDefinition` | `INC-100` → `OPEN (P1)` + `VERIFIED-ADK-2026` |
| [`workflow-finance-policy-agent/`](workflow-finance-policy-agent/) | **Finance** | **Gemini Enterprise Workflow Builder** (native 1-node chat agent) | Created in the Gemini Enterprise web app | Tier-1 hotel cap `$350/night` + `POLICY-FIN-2026` |

## Why Two Distinct Domains?

- **Proves real agent execution:** Both agents return deterministic codes (`VERIFIED-ADK-2026` via a Python tool; `POLICY-FIN-2026` from the agent's instructions, with no data sources or tools attached) so a generic fallback answer can never be mistaken for a successful agent call.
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

This 1-node chat agent runs natively inside Gemini Enterprise with no external Vertex AI Agent Engine hosting required. Create it in the Gemini Enterprise web app with Workflow Builder; it takes about a minute.

### Prerequisites
- A Gemini Enterprise administrator has turned on the **Enable chat agents** and **Enable Agent Gallery** feature toggles for the app (in the Google Cloud console, open your app on the **Gemini Enterprise** page, click **Configurations**, then the **Feature Management** tab). For details, see [Manage web app features](https://cloud.google.com/gemini/enterprise/docs/manage-web-app-features).

### Create the agent
Follow [Create a chat agent using the flow builder](https://cloud.google.com/gemini/enterprise/docs/workflow-builder/create-chat-agent#create-agent-flow):
1. Open your Gemini Enterprise web app and click **+ New agent > Chat agent**, then click **Proceed to builder**.
2. Click the agent node and set:
   - **Name:** `Finance Expense Policy Agent`
   - **Description:** `Answers internal Finance travel and procurement policy questions.`
   - **Instructions:** paste the contents of [`workflow-finance-policy-agent/instruction.md`](workflow-finance-policy-agent/instruction.md).
   - **Model:** a **Flash** model.
   - **Data and tools:** leave empty. Don't add data sources or tools (including Google Search), so answers come only from the instructions.
3. In the **Preview** tab, ask `What is the Tier-1 city hotel cap and Policy ID?` and confirm the answer includes `$350` and `POLICY-FIN-2026`.
4. Click **Create** to publish the agent. (Leaving the canvas without clicking **Create** keeps the agent as a draft, which can't be shared.)

### Find the agent ID and lock the agent to `RESTRICTED`
1. Find the agent's numeric ID by following [Find the agent ID](https://cloud.google.com/gemini/enterprise/docs/invoke-agent-streamassist#find-agent-id) (listing agents requires an admin role), and set it in `.env` as `WORKFLOW_AGENT_ID`.
2. Check the agent's state, then lock it to `RESTRICTED`:
   ```bash
   python3 00-iam-setup/set_agent_iam.py --agent-id "${WORKFLOW_AGENT_ID}" --show
   python3 00-iam-setup/set_agent_iam.py --agent-id "${WORKFLOW_AGENT_ID}" --set-restricted
   ```
   Callers with `roles/discoveryengine.agentUser` can use the agent only when its state is `ENABLED`. If `--show` reports `PRIVATE` (available only to its creator), share the agent from the web app first, as described in [Share a chat agent](https://cloud.google.com/gemini/enterprise/docs/workflow-builder/share-chat-agent); `set_agent_iam.py` can't update the policy of a `PRIVATE` agent.
