#!/usr/bin/env python3
"""Case 3: Invoke a RESTRICTED Gemini Enterprise agent via WIF + Service Account Impersonation.

2-hop token flow (zero static keys):
  1. External OIDC JWT -> Google STS (sts.googleapis.com/v1/token) -> Federated STS token
  2. Federated STS token -> IAM Credentials (:generateAccessToken) -> Short-lived SA token
  3. Short-lived SA token -> Gemini Enterprise RESTRICTED Agent
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from shared.config import load_config  # noqa: E402
from shared.ge_client import invoke_a2a_send  # noqa: E402
from shared.wif_utils import (  # noqa: E402
    exchange_oidc_for_sts_token,
    impersonate_service_account,
    mint_demo_oidc_jwt,
)

DEFAULT_PROMPT = (
    "What is the Tier-1 city hotel cap, who approves a $6,500 software purchase, "
    "and what is the Policy ID?"
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Call a RESTRICTED Gemini Enterprise agent via WIF + Service Account "
            "impersonation (2-hop keyless exchange)."
        )
    )
    parser.add_argument(
        "--agent-id",
        default="",
        help="Target GE agent ID (defaults to WORKFLOW_AGENT_ID from .env).",
    )
    parser.add_argument(
        "--prompt",
        default=DEFAULT_PROMPT,
        help="Prompt to send.",
    )
    parser.add_argument(
        "--subject-token",
        default=os.getenv("EXTERNAL_OIDC_TOKEN", ""),
        help="Real OIDC JWT from Entra ID / external IdP (if omitted, mints a local demo JWT).",
    )
    parser.add_argument(
        "--subject",
        default="fin-bot-1",
        help="Simulated OIDC `sub` claim when minting a local demo JWT (default: fin-bot-1).",
    )
    parser.add_argument(
        "--department",
        default="finance",
        help="Simulated OIDC `department` claim when minting a local demo JWT (default: finance).",
    )
    parser.add_argument(
        "--lifetime",
        type=int,
        default=900,
        help="Impersonated Service Account token TTL in seconds (default: 900 = 15 min).",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    config = load_config()

    pool_id = config.wif_pool_id or "ge-m2m-external-pool"
    provider_id = config.wif_provider_id or "external-oidc-provider"
    sa_email = (
        config.wif_sa_email
        or f"ge-m2m-wif-caller@{config.project_id}.iam.gserviceaccount.com"
    )
    agent_id = args.agent_id.strip() or config.workflow_agent_id
    if not agent_id or agent_id == "your-workflow-agent-id":
        raise SystemExit("Error: Pass --agent-id or set WORKFLOW_AGENT_ID in .env.")

    subject_token = args.subject_token.strip()
    if subject_token:
        ext_desc = "External OIDC JWT (--subject-token)"
    else:
        subject_token = mint_demo_oidc_jwt(
            project_number=config.project_number,
            pool_id=pool_id,
            provider_id=provider_id,
            subject=args.subject,
            department=args.department,
        )
        ext_desc = f"sub={args.subject!r}, department={args.department!r}"

    # Hop 1: External OIDC JWT -> Google STS federated token
    sts_token = exchange_oidc_for_sts_token(
        project_number=config.project_number,
        pool_id=pool_id,
        provider_id=provider_id,
        subject_token=subject_token,
    )

    # Hop 2: Federated STS token -> Short-lived GCP Service Account token
    iam_status, sa_token_or_err = impersonate_service_account(
        sts_token=sts_token,
        service_account_email=sa_email,
        lifetime_seconds=args.lifetime,
    )
    print(f"External Caller : {ext_desc}")
    print(f"Impersonated SA : {sa_email} (TTL={args.lifetime}s)")
    if iam_status != 200:
        print(f"Hop 2 Failed    : HTTP {iam_status} — {sa_token_or_err}")
        raise SystemExit(1)

    print(f"Target Agent ID : {agent_id}")
    print(f"Prompt          : {args.prompt}\n")

    result = invoke_a2a_send(
        config=config,
        access_token=sa_token_or_err,
        agent_id=agent_id,
        prompt=args.prompt,
    )
    print(f"HTTP Status     : {result.status_code}")
    if result.status_code != 200:
        print(f"Error           : {result.error_message}")
        raise SystemExit(1)

    if result.session_or_context_id:
        print(f"Context ID      : {result.session_or_context_id}")
    print(f"\nAgent Response:\n{result.answer_text}")


if __name__ == "__main__":
    main()
