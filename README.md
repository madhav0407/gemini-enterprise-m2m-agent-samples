# Gemini Enterprise M2M Agent Samples

Runnable reference samples demonstrating how external machines, services, and orchestrators can securely authenticate to **Gemini Enterprise (GE)** agents using least-privilege per-agent IAM (`RESTRICTED` visibility) and invoke them programmatically.

## Architecture Overview

![Keyless M2M Access with Per-Agent IAM](assets/m2m-architecture-overview.png)

Every call to a `RESTRICTED` Gemini Enterprise agent passes through two authorization layers:

1. **Project-level IAM (`roles/discoveryengine.user`):** Allows calling Gemini Enterprise endpoints and consuming quota without granting app-wide admin permissions (`roles/discoveryengine.editor` and `agentspaceAdmin` must **not** be granted to caller bots, as `discoveryengine.agents.manage` bypasses `RESTRICTED` sharing).
2. **Per-agent IAM (`roles/discoveryengine.agentUser`):** Grants access strictly to the specific `RESTRICTED` agent via `v1alpha .../agents/{AGENT_ID}:setIamPolicy`.

## Repository Structure

```text
gemini-enterprise-m2m-agent-samples/
├── 00-iam-setup/                         # Shared 2-layer IAM & agent lockdown helpers
│   ├── setup_project_iam.sh              # Grants least-privilege project IAM (+ ADK service-agent role)
│   └── set_agent_iam.py                  # Safe :getIamPolicy -> :setIamPolicy updater (preserves etag & owner)
├── 01-authentication/                    # 3 Machine-to-Machine Authentication Patterns
│   ├── 01-direct-google-identity/        # Case 1: Native GCP Service Account / ADC
│   ├── 02-wif-direct-principal/          # Case 2: External IdP (e.g., Entra ID) -> STS -> GE (principal:// & principalSet://)
│   └── 03-wif-sa-impersonation/          # Case 3: External IdP -> STS -> Service Account Impersonation -> GE
├── assets/                               # Architecture overview diagram
├── sample-agents/                        # Minimal deterministic ADK + Workflow Builder sample agents
│   ├── adk-it-incident-agent/            # Custom ADK agent (IT Operations domain, Vertex AI Agent Engine -> GE)
│   └── workflow-finance-policy-agent/    # Native GE Workflow Builder agent (Finance Policy domain)
└── shared/                               # Shared configuration loader & lightweight GE API client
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
   # Edit .env with your GCP Project ID, Project Number, Engine ID, and Agent IDs
   ```
3. **Follow the phases in order:**
   - Start with [`00-iam-setup/`](00-iam-setup/README.md) to configure least-privilege project IAM.
   - Deploy and register the sample agents in [`sample-agents/`](sample-agents/README.md) (or point `.env` at your own existing GE agents), then lock them to `RESTRICTED` with `00-iam-setup/set_agent_iam.py`.
   - Explore the three M2M authentication patterns in [`01-authentication/`](01-authentication/README.md).
