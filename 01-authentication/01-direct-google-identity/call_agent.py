#!/usr/bin/env python3
"""Case 1: Invoke a RESTRICTED Gemini Enterprise agent using a GCP Service Account.

Supports two keyless authentication modes (no Service Account JSON keys required):
- 'adc'         : Uses Application Default Credentials directly (for workloads
                  running on Cloud Run, GKE Workload Identity, GCE, etc.).
- 'impersonate' : Uses google.auth.impersonated_credentials to mint a short-lived
                  access token for DIRECT_SA_EMAIL from a local developer session.
- 'auto'        : Uses 'adc' when already running as DIRECT_SA_EMAIL, otherwise
                  falls back to 'impersonate'.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

import google.auth
from google.auth import impersonated_credentials
from google.auth.transport.requests import Request

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from shared.config import SampleConfig, load_config  # noqa: E402
from shared.ge_client import (  # noqa: E402
    get_a2a_card,
    invoke_a2a_send,
    invoke_a2a_stream,
)

CLOUD_PLATFORM_SCOPE = "https://www.googleapis.com/auth/cloud-platform"
DEFAULT_PROMPT = "Check status and verification code for INC-100."


def get_service_account_token(
    config: SampleConfig, auth_mode: str = "auto"
) -> tuple[str, str]:
    """Returns (access_token, resolved_identity_description) without JSON keys."""
    # Bill API usage (including the IAM Credentials call that impersonation
    # makes) to the sample project, not to whatever quota project your local
    # ADC happens to carry.
    source_creds, _ = google.auth.default(
        scopes=[CLOUD_PLATFORM_SCOPE], quota_project_id=config.project_id
    )
    attached_sa = getattr(source_creds, "service_account_email", None)

    use_adc = auth_mode == "adc" or (
        auth_mode == "auto"
        and bool(attached_sa)
        and attached_sa != "default"
        and (not config.direct_sa_email or attached_sa == config.direct_sa_email)
    )

    if use_adc:
        source_creds.refresh(Request())
        principal = attached_sa or "Application Default Credentials"
        return source_creds.token, f"ADC ({principal})"

    if not config.direct_sa_email:
        raise ValueError(
            "DIRECT_SA_EMAIL must be set in .env when using --auth-mode impersonate."
        )

    target_creds = impersonated_credentials.Credentials(
        source_credentials=source_creds,
        target_principal=config.direct_sa_email,
        target_scopes=[CLOUD_PLATFORM_SCOPE],
        lifetime=3600,
    )
    target_creds.refresh(Request())
    return target_creds.token, f"Impersonated SA ({config.direct_sa_email})"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Call a RESTRICTED Gemini Enterprise agent as a GCP Service Account."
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
        "--auth-mode",
        choices=("auto", "adc", "impersonate"),
        default="auto",
        help="Authentication mode (default: auto).",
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
    agent_id = args.agent_id.strip() or config.adk_agent_id
    if not agent_id or agent_id == "your-adk-agent-id":
        raise SystemExit("Error: Pass --agent-id or set ADK_AGENT_ID in .env.")

    token, identity_desc = get_service_account_token(config, args.auth_mode)
    print(f"Caller Identity : {identity_desc}")
    print(f"Target Agent ID : {agent_id}")

    if args.show_card:
        card_status, card_body = get_a2a_card(config, token, agent_id)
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

    invoke_fn = invoke_a2a_stream if args.stream else invoke_a2a_send
    result = invoke_fn(
        config=config,
        access_token=token,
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
