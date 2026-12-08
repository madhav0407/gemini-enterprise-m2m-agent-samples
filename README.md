# Gemini Enterprise M2M Agent Samples

Runnable reference samples demonstrating how external machines, services, and orchestrators can securely authenticate to **Gemini Enterprise (GE)** agents using least-privilege per-agent IAM (`RESTRICTED` visibility) and invoke them programmatically.

## Architecture Overview

![Keyless M2M Access with Per-Agent IAM](assets/m2m-architecture-overview.png)

Every call to a `RESTRICTED` Gemini Enterprise agent passes through two authorization layers, and the caller also needs a Gemini Enterprise license:

1. **Project-level IAM (`roles/discoveryengine.user`):** Allows calling Gemini Enterprise endpoints and consuming quota without granting app-wide admin permissions (`roles/discoveryengine.editor` and `agentspaceAdmin` must **not** be granted to caller bots, as `discoveryengine.agents.manage` bypasses `RESTRICTED` sharing).
2. **Per-agent IAM (`roles/discoveryengine.agentUser`):** Grants access strictly to the specific `RESTRICTED` agent via `v1alpha .../agents/{AGENT_ID}:setIamPolicy`. Sharing agents through this API is in **Preview**, and the agent `getIamPolicy` and `setIamPolicy` methods are available only through REST (not client libraries).
3. **Gemini Enterprise license:** Each caller identity (a service account email or a workload's `google.subject`) needs an active license in the app's multi-region. Requests from unlicensed callers fail with `HTTP 400` (`User must be assigned a license ...`).

## Prerequisites

- A Gemini Enterprise app and its multi-region (`global`, `us`, or `eu`).
- An **admin** identity for the setup and verification scripts, which run with your Application Default Credentials. Grant it **Gemini Enterprise Admin** (`roles/discoveryengine.agentspaceAdmin`), which can read and write agent IAM policies (`discoveryengine.agents.getIamPolicy`, `discoveryengine.agents.setIamPolicy`, and `discoveryengine.agents.manage`) and assign licenses. If you use a custom role and aren't the agent's owner, include all three agent permissions.
- Licenses for the machine callers: either turn on automatic license assignment for the app's multi-region, or set `LICENSE_CONFIG_ID` in `.env` so [`00-iam-setup/assign_license.py`](00-iam-setup/assign_license.py) can assign them.

## Repository Structure

```text
gemini-enterprise-m2m-agent-samples/
├── 00-iam-setup/                         # Shared IAM, license & agent lockdown helpers
│   ├── setup_project_iam.sh              # Grants least-privilege project IAM (+ ADK service-agent role)
│   ├── set_agent_iam.py                  # Safe :getIamPolicy -> :setIamPolicy updater (policy v3; keeps version, etag & bindings)
│   └── assign_license.py                 # Assigns Gemini Enterprise licenses to service accounts & workloads
├── 01-authentication/                    # 3 Machine-to-Machine Authentication Patterns
│   ├── 01-direct-google-identity/        # Case 1: Native GCP Service Account / ADC
│   ├── 02-wif-direct-principal/          # Case 2: External IdP (e.g., Entra ID) -> STS -> GE (principal:// & principalSet://)
│   └── 03-wif-sa-impersonation/          # Case 3: External IdP -> STS -> Service Account Impersonation -> GE
├── assets/                               # Architecture overview diagram
├── sample-agents/                        # Minimal deterministic ADK + Workflow Builder sample agents
│   ├── adk-it-incident-agent/            # Custom ADK agent (IT Operations domain, Vertex AI Agent Engine -> GE)
│   └── workflow-finance-policy-agent/    # Native GE Workflow Builder agent (Finance Policy domain)
└── shared/                               # Config loader, GE API client, WIF helpers & IAM-propagation polling
```

## Quick Start

1. **Create a virtual environment & install dependencies:**
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   ```
2. **Configure environment variables:**
   ```bash
   cp .env.example .env
   # Edit .env with your GCP Project ID, Project Number, Engine ID, Agent IDs,
   # and (unless you use automatic license assignment) LICENSE_CONFIG_ID
   ```
3. **Follow the phases in order:**
   - Start with [`00-iam-setup/`](00-iam-setup/README.md) to configure least-privilege project IAM and licenses.
   - Deploy and register the sample agents in [`sample-agents/`](sample-agents/README.md) (or point `.env` at your own existing GE agents), then lock them to `RESTRICTED` with `00-iam-setup/set_agent_iam.py`.
   - Explore the three M2M authentication patterns in [`01-authentication/`](01-authentication/README.md). Each setup script accepts `--assign-license` to license its caller identities.

> **Note:** IAM changes can take several minutes to take effect. The verification scripts wait up to 7 minutes for each change by default; pass `--max-wait <SECONDS>` to adjust.

## Official Documentation

- [Share an agent using the Discovery Engine API](https://cloud.google.com/gemini/enterprise/docs/share-custom-agents#share-with-service-account): the read-modify-write procedure that `00-iam-setup/set_agent_iam.py` automates (Preview).
- [Call an agent using its A2A endpoint](https://cloud.google.com/gemini/enterprise/docs/invoke-agent-a2a): the `message:send` and `message:stream` calls that each `call_agent.py` makes.
- [Call a specific agent with the StreamAssist API](https://cloud.google.com/gemini/enterprise/docs/invoke-agent-streamassist)
- [Assign licenses](https://cloud.google.com/gemini/enterprise/docs/licenses#license-assignment)
- [Access change propagation](https://cloud.google.com/iam/docs/access-change-propagation)
