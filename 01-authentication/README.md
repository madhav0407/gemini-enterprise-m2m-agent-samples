# 01: Machine-to-Machine Authentication Patterns

This section demonstrates **three production patterns** for authenticating non-human callers to a `RESTRICTED` Gemini Enterprise agent:

| Pattern | Folder | Auth Hops | Per-Agent IAM Member Format | Best For |
| :--- | :--- | :--- | :--- | :--- |
| **1. Direct Google Identity** | [`01-direct-google-identity/`](01-direct-google-identity/README.md) | 0 (native ADC / SA) | `serviceAccount:...@...iam.gserviceaccount.com` | Workloads running inside GCP (Cloud Run, GKE, Workflows) |
| **2. Direct WIF (External IdP)** | [`02-wif-direct-principal/`](02-wif-direct-principal/README.md) | 1 (`sts.googleapis.com`) | `principal://...` or `principalSet://...` | External callers (Entra ID, ServiceNow, AWS) without managing Service Accounts |
| **3. WIF + SA Impersonation** | [`03-wif-sa-impersonation/`](03-wif-sa-impersonation/README.md) | 2 (`sts` → `iamcredentials`) | `serviceAccount:...@...iam.gserviceaccount.com` | External callers needing a Google SA identity, fan-in, or SA-based governance |

## Before You Start

Complete [`00-iam-setup/`](../00-iam-setup/README.md) first: Layer-1 project IAM, a `RESTRICTED` agent, and a Gemini Enterprise license for each caller identity. Each setup script below accepts `--assign-license`, or you can turn on automatic license assignment for the app's multi-region.

IAM changes can take several minutes to take effect. Each `verify_case*.py` script waits up to 7 minutes for each change by default; pass `--max-wait <SECONDS>` to adjust.

