#!/usr/bin/env python3
"""Creates, deploys, and publishes the Native Workflow Builder Finance Policy sample agent.

Lifecycle executed against Discovery Engine v1alpha:
1. Create agent draft from agent_definition.json (POST .../agents)
2. Deploy the low-code draft to the live runtime (POST ...:deployLowCode)
3. Transition state to ENABLED (POST ...:requestAgentReview and/or ...:enable)
4. Optionally lock sharingConfig.scope to RESTRICTED when --restricted is passed.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time
from typing import Any

import google.auth
from google.auth.transport.requests import Request
import requests

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from shared.config import SampleConfig, load_config  # noqa: E402
from shared.ge_client import list_agents  # noqa: E402

DEFAULT_DEFINITION_PATH = SCRIPT_DIR / "agent_definition.json"
DEFAULT_INSTRUCTION_PATH = SCRIPT_DIR / "instruction.md"
# States the agent passes through while it's still being created or deployed.
TRANSITIONAL_STATES = ("CREATING", "DEPLOYING")
SETTLE_TIMEOUT_SECONDS = 180


def load_definition(definition_path: Path, instruction_path: Path) -> dict[str, Any]:
    """Loads agent_definition.json and injects instruction.md into empty LLM nodes."""
    definition = json.loads(definition_path.read_text(encoding="utf-8"))
    if instruction_path.exists():
        instruction_text = instruction_path.read_text(encoding="utf-8").strip()
        for node in definition.get("lowCodeAgentDefinition", {}).get("nodes", []):
            llm_node = node.get("llmAgentNode")
            if isinstance(llm_node, dict) and not llm_node.get("instruction"):
                llm_node["instruction"] = instruction_text
    return definition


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


def create_or_reuse_agent(
    config: SampleConfig,
    token: str,
    definition: dict[str, Any],
    force_create: bool = False,
) -> dict[str, Any]:
    agents_url = f"https://{config.api_host}/v1alpha/{config.assistant_path()}/agents"
    headers = _headers(token, config.project_id)
    display_name = definition["displayName"]

    if not force_create:
        list_status, list_body = list_agents(config, token)
        if list_status != 200 or not isinstance(list_body, dict):
            raise RuntimeError(f"ListAgents failed ({list_status}): {list_body}")
        for existing in list_body.get("agents", []):
            if existing.get("displayName") == display_name:
                print(
                    f"Reusing existing Workflow Builder agent '{display_name}': "
                    f"{existing.get('name')} (pass --force-create to create a new copy)."
                )
                return existing

    resp = requests.post(agents_url, headers=headers, json=definition, timeout=60)
    if resp.status_code != 200:
        raise RuntimeError(
            f"CreateAgent failed ({resp.status_code}): {resp.text}\n\n"
            "Tip: If v1alpha lowCodeAgentDefinition creation is not enabled on "
            "your project, create the agent via the Gemini Enterprise Web App "
            "Workflow Builder UI using the prompt in agent_definition.json "
            "(see sample-agents/README.md)."
        )
    return resp.json()


def _wait_for_settled_state(
    agent_url: str, headers: dict[str, str], agent: dict[str, Any]
) -> dict[str, Any]:
    """Polls the agent while it's still being created or deployed."""
    deadline = time.monotonic() + SETTLE_TIMEOUT_SECONDS
    while agent.get("state") in TRANSITIONAL_STATES and time.monotonic() < deadline:
        print(f"Agent state is {agent.get('state')}; waiting for it to settle...")
        time.sleep(5)
        resp = requests.get(agent_url, headers=headers, timeout=60)
        resp.raise_for_status()
        agent = resp.json()
    return agent


def deploy_and_enable(
    config: SampleConfig,
    token: str,
    agent_name: str,
    restricted: bool = False,
) -> dict[str, Any]:
    agent_url = f"https://{config.api_host}/v1alpha/{agent_name}"
    headers = _headers(token, config.project_id)

    dep_resp = requests.post(
        f"{agent_url}:deployLowCode", headers=headers, json={}, timeout=120
    )
    if dep_resp.status_code != 200:
        raise RuntimeError(
            f":deployLowCode failed ({dep_resp.status_code}): {dep_resp.text}"
        )

    get_resp = requests.get(agent_url, headers=headers, timeout=60)
    get_resp.raise_for_status()
    agent = _wait_for_settled_state(agent_url, headers, get_resp.json())
    state = agent.get("state")
    print(f"State after :deployLowCode = {state}")

    if state == "PRIVATE":
        rev_resp = requests.post(
            f"{agent_url}:requestAgentReview", headers=headers, json={}, timeout=60
        )
        if rev_resp.status_code != 200:
            raise RuntimeError(
                f":requestAgentReview failed ({rev_resp.status_code}): {rev_resp.text}"
            )
        agent = rev_resp.json()
        state = agent.get("state")
        print(f"State after :requestAgentReview = {state}")

    if state in ("DISABLED", "SUSPENDED"):
        en_resp = requests.post(
            f"{agent_url}:enable", headers=headers, json={}, timeout=60
        )
        if en_resp.status_code != 200:
            raise RuntimeError(
                f":enable failed ({en_resp.status_code}): {en_resp.text}"
            )
        agent = en_resp.json()
        state = agent.get("state")
        print(f"State after :enable = {state}")

    if restricted:
        patch_resp = requests.patch(
            f"{agent_url}?updateMask=sharingConfig",
            headers=headers,
            json={"sharingConfig": {"scope": "RESTRICTED"}},
            timeout=60,
        )
        if patch_resp.status_code != 200:
            raise RuntimeError(
                f"Setting RESTRICTED failed ({patch_resp.status_code}): {patch_resp.text}"
            )
        agent = patch_resp.json()

    return agent


def enable_low_code_web_ui(config: SampleConfig, token: str) -> None:
    """Enables no-code-agent-builder on the Engine so LowCodeAgent cards appear in the Web App."""
    engine_url = (
        f"https://{config.api_host}/v1alpha/projects/{config.project_id}"
        f"/locations/{config.location}/collections/default_collection"
        f"/engines/{config.engine_id}"
    )
    headers = _headers(token, config.project_id)
    get_resp = requests.get(engine_url, headers=headers, timeout=60)
    get_resp.raise_for_status()
    features = dict(get_resp.json().get("features") or {})
    if features.get("no-code-agent-builder") == "FEATURE_STATE_ON":
        return
    features["no-code-agent-builder"] = "FEATURE_STATE_ON"
    patch_resp = requests.patch(
        f"{engine_url}?updateMask=features",
        headers=headers,
        json={"features": features},
        timeout=60,
    )
    patch_resp.raise_for_status()
    print("Enabled 'no-code-agent-builder' feature toggle on Gemini Enterprise app.")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Create, deploy, and enable the Native Workflow Builder Finance Policy agent."
    )
    parser.add_argument(
        "--definition",
        type=Path,
        default=DEFAULT_DEFINITION_PATH,
        help=f"Path to agent definition JSON (default: {DEFAULT_DEFINITION_PATH.name}).",
    )
    parser.add_argument(
        "--instruction",
        type=Path,
        default=DEFAULT_INSTRUCTION_PATH,
        help=f"Path to prompt instruction file (default: {DEFAULT_INSTRUCTION_PATH.name}).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the assembled agent definition JSON and exit without calling GCP.",
    )
    parser.add_argument(
        "--restricted",
        action="store_true",
        help="Set sharingConfig.scope=RESTRICTED immediately after publishing.",
    )
    parser.add_argument(
        "--enable-web-ui",
        action="store_true",
        help="Enable the 'no-code-agent-builder' Engine feature so the agent appears in the Web App UI.",
    )
    parser.add_argument(
        "--force-create",
        action="store_true",
        help="Create a new agent even if one with the same displayName already exists.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    definition = load_definition(args.definition, args.instruction)
    if args.restricted:
        definition["sharingConfig"] = {"scope": "RESTRICTED"}

    if args.dry_run:
        print(json.dumps(definition, indent=2))
        return

    config = load_config(require_engine=True)
    token = _get_adc_token()

    if args.enable_web_ui:
        enable_low_code_web_ui(config, token)

    created = create_or_reuse_agent(
        config=config,
        token=token,
        definition=definition,
        force_create=args.force_create,
    )
    agent = deploy_and_enable(
        config=config,
        token=token,
        agent_name=created["name"],
        restricted=args.restricted,
    )

    agent_id = agent["name"].split("/")[-1]
    print("\nPublished Gemini Enterprise Workflow Builder Agent:")
    print(
        json.dumps(
            {
                "agentId": agent_id,
                "name": agent.get("name"),
                "displayName": agent.get("displayName"),
                "state": agent.get("state"),
                "sharingConfig": agent.get("sharingConfig"),
                "deployedRootAgentId": agent.get("lowCodeAgentDefinition", {}).get(
                    "deployedRootAgentId"
                ),
            },
            indent=2,
        )
    )
    print(f"\nAdd to your .env:\n  WORKFLOW_AGENT_ID={agent_id}")

    state = agent.get("state")
    if state != "ENABLED":
        raise SystemExit(
            f"\nError: the agent's state is {state}, not ENABLED. Principals with "
            "roles/discoveryengine.agentUser can call a Workflow Builder agent only "
            "after it's published and ENABLED. Publish or enable it in the Gemini "
            "Enterprise web app, then rerun this script."
        )


if __name__ == "__main__":
    main()
