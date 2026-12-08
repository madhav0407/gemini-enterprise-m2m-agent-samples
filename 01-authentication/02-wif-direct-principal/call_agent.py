#!/usr/bin/env python3
"""Case 2: Invoke a RESTRICTED Gemini Enterprise agent via Direct Workload Identity Federation.

1-hop token flow (zero GCP Service Accounts):
  External OIDC JWT -> Google STS (sts.googleapis.com/v1/token) -> Gemini Enterprise

Pass --subject-token (or set EXTERNAL_OIDC_TOKEN) to exchange a real token from
Microsoft Entra ID, ServiceNow, or GitHub Actions. Omit it to mint a signed JWT
from the local gitignored OIDC simulator (.local-idp/).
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
from shared.ge_client import (  # noqa: E402
    get_a2a_card,
    invoke_a2a_send,
    invoke_a2a_stream,
)
from shared.wif_utils import (  # noqa: E402
    CLOUD_PLATFORM_SCOPE,
    exchange_oidc_for_sts_token,
    mint_demo_oidc_jwt,
    principal_set_department_uri,
    principal_uri,
)

DEFAULT_PROMPT = "Check status and verification code for INC-100."


def _token_from_cred_config(cred_config_path: str) -> str:
    import google.auth
    from google.auth.transport.requests import Request

    creds, _ = google.auth.load_credentials_from_file(
        cred_config_path, scopes=[CLOUD_PLATFORM_SCOPE]
    )
    creds.refresh(Request())
    return creds.token


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Call a RESTRICTED Gemini Enterprise agent directly with a "
            "Workload Identity Federation STS token (no Service Account)."
        )
    )
    parser.add_argument(
        "--agent-id",
        default="",
        help="Target GE agent ID (defaults to ADK_AGENT_ID from .env).",
    )
    parser.add_argument(
        "--prompt",
        default=DEFAULT_PROMPT,
        help=f"Prompt to send (default: {DEFAULT_PROMPT!r}).",
    )
    parser.add_argument(
        "--cred-config",
        default="",
        help=(
            "Optional path to a gcloud WIF credential config JSON file "
            "(uses google-auth automatically instead of manual STS HTTP exchange)."
        ),
    )
    parser.add_argument(
        "--subject-token",
        default=os.getenv("EXTERNAL_OIDC_TOKEN", ""),
        help="Real OIDC JWT from Entra ID / external IdP (if omitted, mints a local demo JWT).",
    )
    parser.add_argument(
        "--subject",
        default="",
        help="Simulated OIDC `sub` claim when minting a local demo JWT (defaults to WIF_SUBJECT).",
    )
    parser.add_argument(
        "--department",
        default="",
        help="Simulated OIDC `department` claim when minting a local demo JWT (defaults to WIF_DEPARTMENT).",
    )
    parser.add_argument(
        "--stream",
        action="store_true",
        help="Use A2A SSE streaming (POST .../a2a/v1/message:stream) instead of message:send.",
    )
    parser.add_argument(
        "--show-card",
        action="store_true",
        help="Fetch and print the agent's A2A Agent Card (GET .../a2a/v1/card) before invoking.",
    )
    return parser.parse_args()


def main() -> None:
    import json

    args = parse_args()
    config = load_config()

    pool_id = config.wif_pool_id or "ge-m2m-external-pool"
    provider_id = config.wif_provider_id or "external-oidc-provider"
    agent_id = args.agent_id.strip() or config.adk_agent_id
    if not agent_id or agent_id == "your-adk-agent-id":
        raise SystemExit("Error: Pass --agent-id or set ADK_AGENT_ID in .env.")

    if args.cred_config.strip():
        sts_token = _token_from_cred_config(args.cred_config.strip())
        caller_label = f"google-auth Credential Config ({args.cred_config.strip()})"
    else:
        subject_token = args.subject_token.strip()
        if subject_token:
            caller_label = "External OIDC JWT (--subject-token)"
        else:
            subject = args.subject.strip() or config.wif_subject or "it-bot-1"
            department = args.department.strip() or config.wif_department or "it-ops"
            subject_token = mint_demo_oidc_jwt(
                project_number=config.project_number,
                pool_id=pool_id,
                provider_id=provider_id,
                subject=subject,
                department=department,
            )
            caller_label = (
                f"{principal_uri(config.project_number, pool_id, subject)}\n"
                f"Attribute Group : {principal_set_department_uri(config.project_number, pool_id, department)}"
            )

        sts_token = exchange_oidc_for_sts_token(
            project_number=config.project_number,
            pool_id=pool_id,
            provider_id=provider_id,
            subject_token=subject_token,
        )

    print(f"WIF Principal   : {caller_label}")
    print(f"Target Agent ID : {agent_id}")

    if args.show_card:
        card_status, card_body = get_a2a_card(config, sts_token, agent_id)
        print(f"Agent Card HTTP : {card_status}")
        if card_status == 200 and isinstance(card_body, dict):
            print(
                "Agent Card      : "
                + json.dumps(
                    {
                        "name": card_body.get("name"),
                        "description": card_body.get("description"),
                        "capabilities": card_body.get("capabilities"),
                    }
                )
            )
        else:
            print(f"Agent Card Body : {card_body}")

    print(f"Invocation Mode : {'A2A message:stream' if args.stream else 'A2A message:send'}")
    print(f"Prompt          : {args.prompt}\n")

    # Note: Direct federated STS tokens have no inherent GCP billing project, so
    # X-Goog-User-Project (set inside invoke_a2a_send / invoke_a2a_stream) is mandatory.
    invoke_fn = invoke_a2a_stream if args.stream else invoke_a2a_send
    result = invoke_fn(
        config=config,
        access_token=sts_token,
        agent_id=agent_id,
        prompt=args.prompt,
    )
    print(f"HTTP Status     : {result.status_code}")
    if result.status_code != 200:
        print(f"Error           : {result.error_message}")
        raise SystemExit(1)
    if result.task_state and result.error_message:
        print(f"Task State      : {result.task_state}")
        print(f"Error           : {result.error_message}")
        raise SystemExit(1)

    if result.session_or_context_id:
        print(f"Context ID      : {result.session_or_context_id}")
    print(f"\nAgent Response:\n{result.answer_text}")


if __name__ == "__main__":
    main()
