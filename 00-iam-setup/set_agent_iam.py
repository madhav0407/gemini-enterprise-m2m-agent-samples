#!/usr/bin/env python3
"""Safe helper for viewing and updating Gemini Enterprise per-agent IAM policies.

Automates the read-modify-write procedure in "Share an agent using the Discovery
Engine API" (Preview; the agent getIamPolicy and setIamPolicy methods are
available only through REST, not client libraries):
https://cloud.google.com/gemini/enterprise/docs/share-custom-agents#share-with-service-account

Because :setIamPolicy replaces the entire policy, this script always:
1. Reads the current policy with :getIamPolicy?options.requestedPolicyVersion=3,
   so conditional role bindings come back intact.
2. Copies back the policy `version`, `etag`, and every non-agentUser binding
   (such as roles/discoveryengine.agentOwner) unchanged, and keeps conditional
   roles/discoveryengine.agentUser grants conditional.
3. Changes only the members of the unconditional agentUser binding, refuses to
   add an agent owner to it, and re-reads and retries if the etag went stale.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterable
import json
from pathlib import Path
import sys
import time
from typing import Any

import google.auth
from google.auth.transport.requests import Request
import requests

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from shared.config import SampleConfig, load_config  # noqa: E402

AGENT_USER_ROLE = "roles/discoveryengine.agentUser"
AGENT_OWNER_ROLE = "roles/discoveryengine.agentOwner"
# Policy version 3 is required to read and write conditional role bindings.
POLICY_VERSION = 3
SET_POLICY_ATTEMPTS = 3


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
    """Reads the agent's IAM policy at version 3 (includes conditional bindings)."""
    resp = requests.get(
        f"{_agent_base_url(config, agent_id)}:getIamPolicy",
        headers=_headers(token, config.project_id),
        params={"options.requestedPolicyVersion": POLICY_VERSION},
        timeout=60,
    )
    resp.raise_for_status()
    return resp.json()


def build_updated_policy(
    current: dict[str, Any],
    add_members: Iterable[str],
    remove_members: Iterable[str],
) -> dict[str, Any]:
    """Returns the complete policy to write back, changing only agentUser members.

    - Copies `version`, `etag`, and every non-agentUser binding verbatim.
    - Keeps conditional agentUser bindings conditional; members listed in
      `remove_members` are still removed from them.
    - Adds `add_members` only to the unconditional agentUser binding.
    """
    etag = current.get("etag")
    if not etag:
        raise RuntimeError(f"Expected etag in :getIamPolicy response, got: {current}")

    to_add = list(dict.fromkeys(add_members))
    to_remove = set(remove_members)
    current_bindings = current.get("bindings", [])

    owners = {
        member
        for binding in current_bindings
        if binding.get("role") == AGENT_OWNER_ROLE
        for member in binding.get("members", [])
    }
    owner_clash = sorted(owners.intersection(to_add))
    if owner_clash:
        raise ValueError(
            f"These principals own the agent and can't also be listed in "
            f"{AGENT_USER_ROLE}: {owner_clash}"
        )

    bindings: list[dict[str, Any]] = []
    plain_users: list[str] = []
    for binding in current_bindings:
        if binding.get("role") != AGENT_USER_ROLE:
            # Owner, editor, viewer, ...: the API rejects any change to these.
            bindings.append(binding)
        elif binding.get("condition"):
            # Never fold a conditional (for example, expiring) grant into the
            # unconditional binding; that would silently make it permanent.
            kept = [m for m in binding.get("members", []) if m not in to_remove]
            if kept:
                bindings.append({**binding, "members": kept})
        else:
            plain_users.extend(binding.get("members", []))

    users = [
        member
        for member in dict.fromkeys(plain_users + to_add)
        if member not in to_remove
    ]
    if users:
        bindings.append({"role": AGENT_USER_ROLE, "members": users})

    policy: dict[str, Any] = {"etag": etag, "bindings": bindings}
    if "version" in current:
        policy["version"] = current["version"]
    return policy


def _is_stale_etag(resp: requests.Response) -> bool:
    text = resp.text.lower()
    return (
        resp.status_code == 409
        or "updated since you last loaded" in text
        or "concurrent policy changes" in text
    )


def _failure_hint(resp: requests.Response) -> str:
    text = resp.text.lower()
    if "private agent" in text:
        return (
            "The agent is PRIVATE (available only to its creator). Publish or "
            "enable it before you share it."
        )
    if "only bindings with" in text:
        return (
            f"Only {AGENT_USER_ROLE} members can change. Every other binding must "
            "be written back exactly as :getIamPolicy returned it."
        )
    if "does not have manage" in text:
        return (
            "Run this script as a Gemini Enterprise Admin "
            "(roles/discoveryengine.agentspaceAdmin) or as the agent's owner."
        )
    return ""


def update_agent_users(
    config: SampleConfig,
    token: str,
    agent_id: str,
    add_members: Iterable[str],
    remove_members: Iterable[str],
    attempts: int = SET_POLICY_ATTEMPTS,
) -> dict[str, Any]:
    """Adds or removes agentUser members with a full read-modify-write."""
    add_members = list(add_members)
    remove_members = list(remove_members)
    url = f"{_agent_base_url(config, agent_id)}:setIamPolicy"

    for attempt in range(1, attempts + 1):
        current = get_iam_policy(config, token, agent_id)
        policy = build_updated_policy(current, add_members, remove_members)
        resp = requests.post(
            url,
            headers=_headers(token, config.project_id),
            json={"policy": policy},
            timeout=60,
        )
        if resp.status_code == 200:
            return resp.json()
        if _is_stale_etag(resp) and attempt < attempts:
            print(
                f"The agent's policy changed after it was read (attempt "
                f"{attempt}/{attempts}); reading it again and retrying..."
            )
            time.sleep(2 * attempt)
            continue
        hint = _failure_hint(resp)
        raise RuntimeError(
            f":setIamPolicy failed ({resp.status_code}): {resp.text}"
            + (f"\nHint: {hint}" if hint else "")
        )
    raise RuntimeError("Unreachable")


def _check_agent_state(agent: dict[str, Any]) -> None:
    """Exits on PRIVATE agents and warns when callers can't use the agent yet."""
    state = agent.get("state")
    if state == "PRIVATE":
        raise SystemExit(
            "Error: the agent is PRIVATE (available only to its creator), so its "
            "IAM policy can't be updated. Publish or enable it first."
        )
    if state != "ENABLED":
        print(
            f"Warning: the agent's state is {state}. Principals with "
            f"{AGENT_USER_ROLE} can call it only when its state is ENABLED "
            "(Workflow Builder agents must also be published).",
            file=sys.stderr,
        )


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
        _check_agent_state(get_agent(config, token, args.agent_id))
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
        if agent.get("state") != "ENABLED":
            print(
                f"Warning: the agent's state is {agent.get('state')}; callers can "
                "use it only when it's ENABLED.",
                file=sys.stderr,
            )


if __name__ == "__main__":
    main()
