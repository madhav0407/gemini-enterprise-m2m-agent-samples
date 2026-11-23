# 00: Shared IAM & Agent Lockdown Setup

This folder configures the two-layer security model shared by all authentication patterns (`01-authentication/`).

## Two-Layer Security Model

1. **Project-level IAM (`roles/discoveryengine.user`)**
   Grants `discoveryengine.assistants.assist` and `serviceusage.services.use` without granting `discoveryengine.agents.manage`.
   > **Important:** Never grant `roles/discoveryengine.editor` or `roles/discoveryengine.agentspaceAdmin` to caller bots. Those roles include `discoveryengine.agents.manage`, which bypasses `RESTRICTED` visibility across every agent in the app.
2. **Per-agent IAM (`RESTRICTED` + `roles/discoveryengine.agentUser`)**
   Locks the target agent to `sharingConfig.scope = "RESTRICTED"` and explicitly lists which `serviceAccount:`, `principal://`, or `principalSet://` identities may invoke it via `v1alpha .../agents/{AGENT_ID}:setIamPolicy`.

## Scripts

### 1. Grant Least-Privilege Project IAM (`setup_project_iam.sh`)
```bash
# Enable APIs + grant roles/aiplatform.user to the Discovery Engine service agent (required for ADK agents)
./00-iam-setup/setup_project_iam.sh --bootstrap-adk

# Grant roles/discoveryengine.user to a specific caller principal
./00-iam-setup/setup_project_iam.sh \
  --member "serviceAccount:ge-m2m-direct-caller@${PROJECT_ID}.iam.gserviceaccount.com"
```

### 2. Inspect or Update Per-Agent IAM (`set_agent_iam.py`)
```bash
# Inspect sharingConfig and current IAM policy
python3 00-iam-setup/set_agent_iam.py --agent-id "${ADK_AGENT_ID}" --show

# Lock agent to RESTRICTED and grant access to a Service Account or WIF principal
python3 00-iam-setup/set_agent_iam.py \
  --agent-id "${ADK_AGENT_ID}" \
  --set-restricted \
  --add-member "serviceAccount:ge-m2m-direct-caller@${PROJECT_ID}.iam.gserviceaccount.com"
```
