#!/usr/bin/env python3
"""Safe helper for viewing and updating Gemini Enterprise per-agent IAM policies.

Because Discovery Engine's :setIamPolicy is a full replace, this script always:
1. Fetches the current policy via :getIamPolicy to capture its etag.
2. Preserves all non-mutable bindings (such as roles/discoveryengine.agentOwner) verbatim.
3. Modifies only roles/discoveryengine.agentUser before posting to :setIamPolicy.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

import google.auth
from google.auth.transport.requests import Request
import requests

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from shared.config import SampleConfig, load_config  # noqa: E402

AGENT_USER_ROLE = "roles/discoveryengine.agentUser"


def _get_adc_token() -> str:
    creds, _ = google.auth.default(
        scopes=["https://www.googleapis.com/auth/cloud-platform"]
    )
    creds.refresh(Request())
    return creds.token


def _headers(token: str, project_id: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "X-Goog-User-Project": project_id,
    }


def _agent_base_url(config: SampleConfig, agent_id: str) -> str:
    return f"https://{config.api_host}/v1alpha/{config.agent_path(agent_id)}"


def get_agent(config: SampleConfig, token: str, agent_id: str) -> dict[str, Any]:
    resp = requests.get(
        _agent_base_url(config, agent_id),
        headers=_headers(token, config.project_id),
        timeout=60,
    )
    resp.raise_for_status()
    return resp.json()


def set_sharing_scope(
    config: SampleConfig, token: str, agent_id: str, scope: str
) -> dict[str, Any]:
    url = f"{_agent_base_url(config, agent_id)}?updateMask=sharingConfig"
    resp = requests.patch(
        url,
        headers=_headers(token, config.project_id),
        json={"sharingConfig": {"scope": scope}},
        timeout=60,
    )
    resp.raise_for_status()
    return resp.json()


def get_iam_policy(config: SampleConfig, token: str, agent_id: str) -> dict[str, Any]:
    url = f"{_agent_base_url(config, agent_id)}:getIamPolicy"
    resp = requests.get(url, headers=_headers(token, config.project_id), timeout=60)
    resp.raise_for_status()
    return resp.json()


def update_agent_users(
    config: SampleConfig,
    token: str,
    agent_id: str,
    add_members: list[str],
    remove_members: list[str],
) -> dict[str, Any]:
    current = get_iam_policy(config, token, agent_id)
    etag = current.get("etag")
    if not etag:
        raise RuntimeError(f"Expected etag in :getIamPolicy response, got: {current}")

    preserved_bindings = [
        b for b in current.get("bindings", []) if b.get("role") != AGENT_USER_ROLE
    ]
    existing_users: list[str] = []
    for binding in current.get("bindings", []):
        if binding.get("role") == AGENT_USER_ROLE:
            existing_users.extend(binding.get("members", []))

    updated_users = list(dict.fromkeys(existing_users))
    for member in add_members:
        if member not in updated_users:
            updated_users.append(member)
    updated_users = [m for m in updated_users if m not in remove_members]

    new_bindings = list(preserved_bindings)
    if updated_users:
        new_bindings.append({"role": AGENT_USER_ROLE, "members": updated_users})

    url = f"{_agent_base_url(config, agent_id)}:setIamPolicy"
    resp = requests.post(
        url,
        headers=_headers(token, config.project_id),
        json={"policy": {"etag": etag, "bindings": new_bindings}},
        timeout=60,
    )
    if resp.status_code != 200:
        raise RuntimeError(f":setIamPolicy failed ({resp.status_code}): {resp.text}")
    return resp.json()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="View or safely update Gemini Enterprise per-agent IAM policy."
    )
    parser.add_argument("--agent-id", required=True, help="Numeric GE agent ID.")
    parser.add_argument(
        "--show", action="store_true", help="Print agent status and current IAM policy."
    )
    parser.add_argument(
        "--set-restricted",
        action="store_true",
        help="Set sharingConfig.scope to RESTRICTED.",
    )
    parser.add_argument(
        "--add-member",
        action="append",
        default=[],
        help="IAM member to add to roles/discoveryengine.agentUser (repeatable).",
    )
    parser.add_argument(
        "--remove-member",
        action="append",
        default=[],
        help="IAM member to remove from roles/discoveryengine.agentUser (repeatable).",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    config = load_config()
    token = _get_adc_token()

    if args.set_restricted:
        updated_agent = set_sharing_scope(config, token, args.agent_id, "RESTRICTED")
        print("Updated sharingConfig:")
        print(
            json.dumps(
                {
                    "displayName": updated_agent.get("displayName"),
                    "state": updated_agent.get("state"),
                    "sharingConfig": updated_agent.get("sharingConfig"),
                },
                indent=2,
            )
        )

    if args.add_member or args.remove_member:
        updated_policy = update_agent_users(
            config, token, args.agent_id, args.add_member, args.remove_member
        )
        print("Updated Agent IAM Policy:")
        print(json.dumps(updated_policy, indent=2))
    elif args.show or not args.set_restricted:
        agent = get_agent(config, token, args.agent_id)
        policy = get_iam_policy(config, token, args.agent_id)
        print(
            json.dumps(
                {
                    "agent": {
                        "displayName": agent.get("displayName"),
                        "state": agent.get("state"),
                        "sharingConfig": agent.get("sharingConfig"),
                    },
                    "iamPolicy": policy,
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    main()
