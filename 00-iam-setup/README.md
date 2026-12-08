# 00: Shared IAM, License & Agent Lockdown Setup

This folder configures what every authentication pattern in `01-authentication/` relies on: two IAM layers plus a Gemini Enterprise license for each machine caller.

## What a Machine Caller Needs

1. **Project-level IAM (`roles/discoveryengine.user`)**
   Grants `discoveryengine.assistants.assist` and `serviceusage.services.use` without granting `discoveryengine.agents.manage`. Gemini Enterprise User (`roles/discoveryengine.agentspaceUser`, which includes `roles/discoveryengine.user`) also works.
   > **Important:** Never grant `roles/discoveryengine.editor` or `roles/discoveryengine.agentspaceAdmin` to caller bots. Those roles include `discoveryengine.agents.manage`, which bypasses `RESTRICTED` visibility across every agent in the app. `setup_project_iam.sh` refuses to grant them.
2. **Per-agent IAM (`RESTRICTED` + `roles/discoveryengine.agentUser`)**
   Locks the target agent to `sharingConfig.scope = "RESTRICTED"` and explicitly lists which `serviceAccount:`, `principal://`, or `principalSet://` identities may invoke it via `v1alpha .../agents/{AGENT_ID}:setIamPolicy` (Preview; REST only). Callers can use the agent only while its state is `ENABLED`.
3. **Gemini Enterprise license**
   An active license in the app's multi-region for each caller identity. The license API matches the **bare** identifier: the service account email or the workload's exact `google.subject`, never the `serviceAccount:` or `principal://` prefix. When you share an agent with a `principalSet://`, each distinct `google.subject` that calls it needs its own license.

## Who Runs These Scripts

The scripts use your Application Default Credentials (`gcloud auth application-default login`). Run them as an admin with **Gemini Enterprise Admin** (`roles/discoveryengine.agentspaceAdmin`). It includes `discoveryengine.agents.getIamPolicy`, `discoveryengine.agents.setIamPolicy`, and `discoveryengine.agents.manage` (a custom role needs all three unless you own the agent), plus the license permissions (`discoveryengine.userStores.batchUpdateUserLicenses` and `discoveryengine.userStores.listUserLicenses`). The machine callers never need these permissions.

## Scripts

### 1. Grant Least-Privilege Project IAM (`setup_project_iam.sh`)
```bash
# Enable APIs + grant roles/aiplatform.user to the Discovery Engine service agent (required for ADK agents)
./00-iam-setup/setup_project_iam.sh --bootstrap-adk

# Grant roles/discoveryengine.user to a specific caller principal
./00-iam-setup/setup_project_iam.sh \
  --member "serviceAccount:ge-m2m-direct-caller@${PROJECT_ID}.iam.gserviceaccount.com"

# Optional: grant Gemini Enterprise User instead
./00-iam-setup/setup_project_iam.sh \
  --member "serviceAccount:ge-m2m-direct-caller@${PROJECT_ID}.iam.gserviceaccount.com" \
  --role roles/discoveryengine.agentspaceUser
```

### 2. Inspect or Update Per-Agent IAM (`set_agent_iam.py`)
`:setIamPolicy` replaces the whole policy, so the script follows the documented read-modify-write:
- Reads the policy with `:getIamPolicy?options.requestedPolicyVersion=3`.
- Writes back the returned `version`, `etag`, and every non-`agentUser` binding (such as `roles/discoveryengine.agentOwner`) unchanged, and keeps conditional `agentUser` grants conditional.
- Changes only `roles/discoveryengine.agentUser` members, refuses to add an agent owner to that role, and reads the policy again and retries if the `etag` is stale.
- Stops on `PRIVATE` agents and warns when the agent isn't `ENABLED`.

```bash
# Inspect sharingConfig and current IAM policy
python3 00-iam-setup/set_agent_iam.py --agent-id "${ADK_AGENT_ID}" --show

# Lock agent to RESTRICTED and grant access to a Service Account or WIF principal
python3 00-iam-setup/set_agent_iam.py \
  --agent-id "${ADK_AGENT_ID}" \
  --set-restricted \
  --add-member "serviceAccount:ge-m2m-direct-caller@${PROJECT_ID}.iam.gserviceaccount.com"
```

### 3. Assign Licenses to Machine Callers (`assign_license.py`)
Skip this step if the app's multi-region uses automatic license assignment, which assigns a seat to each new caller on its first request. Otherwise:
```bash
# Find your license config (subscription) ID, then set LICENSE_CONFIG_ID in .env
python3 00-iam-setup/assign_license.py --list-subscriptions

# Assign licenses (IAM member strings are converted to the bare identifier)
python3 00-iam-setup/assign_license.py \
  --member "serviceAccount:ge-m2m-direct-caller@${PROJECT_ID}.iam.gserviceaccount.com" \
  --member it-bot-1 --member it-bot-2 --member fin-bot-1

# Check license state
python3 00-iam-setup/assign_license.py --check --member it-bot-1
```

The verification scripts call Gemini Enterprise as these identities (each setup script in `01-authentication/` can license them with `--assign-license`):

| Pattern | Identity that calls Gemini Enterprise | Bare identifier to license |
| --- | --- | --- |
| Case 1 | `serviceAccount:ge-m2m-direct-caller@...` | `ge-m2m-direct-caller@<PROJECT_ID>.iam.gserviceaccount.com` |
| Case 2 | `principal://.../subject/it-bot-1`, `.../it-bot-2`, `.../fin-bot-1` | `it-bot-1`, `it-bot-2`, `fin-bot-1` |
| Case 3 | `serviceAccount:ge-m2m-wif-caller@...` (the impersonated Service Account) | `ge-m2m-wif-caller@<PROJECT_ID>.iam.gserviceaccount.com` |

In Case 2, `it-bot-2` and `fin-bot-1` are expected to be blocked. License them anyway so that those `403` checks test IAM rather than licensing.

## Documentation

- [Share an agent using the Discovery Engine API](https://cloud.google.com/gemini/enterprise/docs/share-custom-agents#share-with-service-account) (Preview)
- [Assign licenses](https://cloud.google.com/gemini/enterprise/docs/licenses#license-assignment)
- [Gemini Enterprise roles and permissions](https://cloud.google.com/gemini/enterprise/docs/access-control)
