#!/usr/bin/env python3
"""Deploys the ADK IT Incident Agent to Vertex AI Agent Engine and registers it in Gemini Enterprise.

Usage:
    # 1. Deploy to Vertex AI Agent Engine + register in Gemini Enterprise:
    python sample-agents/adk-it-incident-agent/deploy_and_register.py \
        --staging-bucket gs://<YOUR_BUCKET>

    # 2. Register an already-deployed Agent Engine resource only:
    python sample-agents/adk-it-incident-agent/deploy_and_register.py \
        --reasoning-engine projects/<PROJECT_ID>/locations/us-central1/reasoningEngines/<ID>

Pass --restricted to immediately set sharingConfig.scope=RESTRICTED on the
registered Gemini Enterprise agent (otherwise it keeps default visibility until
you lock it with 00-iam-setup/set_agent_iam.py).
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from typing import Any

import google.auth
from google.auth.transport.requests import Request
import requests

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent.parent
for path in (str(REPO_ROOT), str(SCRIPT_DIR)):
    if path not in sys.path:
        sys.path.insert(0, path)

from shared.config import SampleConfig, load_config  # noqa: E402
from shared.ge_client import list_agents  # noqa: E402

DEFAULT_DISPLAY_NAME = "IT Incident Lookup Agent"
DEFAULT_DESCRIPTION = (
    "ADK agent hosted on Vertex AI Agent Engine that looks up IT incident "
    "statuses and returns deterministic verification codes."
)
DEFAULT_VERTEX_LOCATION = "us-central1"

AGENT_ENGINE_REQUIREMENTS = [
    "google-cloud-aiplatform[adk,agent_engines]>=1.112.0",
    "google-adk>=1.5.0",
    "google-genai>=1.0.0",
    "cloudpickle>=3.0.0",
    "pydantic>=2.0.0",
]


def _get_adc_token() -> str:
    creds, _ = google.auth.default(
        scopes=["https://www.googleapis.com/auth/cloud-platform"]
    )
    creds.refresh(Request())
    return creds.token


def _ge_headers(token: str, project_id: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "X-Goog-User-Project": project_id,
    }


def deploy_to_agent_engine(
    project_id: str,
    vertex_location: str,
    staging_bucket: str,
    display_name: str,
    description: str,
) -> str:
    """Deploys incident_agent.root_agent to Vertex AI Agent Engine and returns its resource name."""
    if not staging_bucket.startswith("gs://"):
        raise ValueError(
            f"--staging-bucket must start with 'gs://', got: {staging_bucket!r}"
        )

    try:
        import vertexai
        from vertexai.agent_engines import AdkApp
    except ImportError as exc:
        raise RuntimeError(
            "Vertex AI / ADK deployment packages are not installed. Run:\n"
            "  pip install -r sample-agents/adk-it-incident-agent/requirements.txt"
        ) from exc

    from incident_agent.agent import root_agent

    print(
        f"Deploying '{display_name}' to Vertex AI Agent Engine "
        f"(project={project_id}, location={vertex_location}, bucket={staging_bucket})..."
    )

    vertexai.init(
        project=project_id,
        location=vertex_location,
        staging_bucket=staging_bucket,
    )
    client = vertexai.Client(project=project_id, location=vertex_location)
    adk_app = AdkApp(agent=root_agent)

    # Vertex AI tars extra_packages relative to CWD and extracts them into /code.
    # Switching CWD to SCRIPT_DIR ensures 'incident_agent' lands at /code/incident_agent
    # regardless of where the user invokes this script from.
    prev_cwd = Path.cwd()
    os.chdir(SCRIPT_DIR)
    try:
        remote_agent = client.agent_engines.create(
            agent=adk_app,
            config={
                "staging_bucket": staging_bucket,
                "requirements": AGENT_ENGINE_REQUIREMENTS,
                "extra_packages": ["incident_agent"],
                "display_name": display_name,
                "description": description,
            },
        )
    finally:
        os.chdir(prev_cwd)

    resource_name = getattr(
        getattr(remote_agent, "api_resource", None), "name", None
    ) or getattr(remote_agent, "resource_name", None)
    if not resource_name:
        raise RuntimeError(
            f"Deployed Agent Engine succeeded but resource name was not found on {remote_agent!r}"
        )
    print(f"Deployed Vertex AI Agent Engine resource:\n  {resource_name}")
    return resource_name


def register_in_gemini_enterprise(
    config: SampleConfig,
    token: str,
    reasoning_engine: str,
    display_name: str,
    description: str,
    restricted: bool = False,
    force_create: bool = False,
) -> dict[str, Any]:
    """Registers the deployed Agent Engine as an ADK agent in Gemini Enterprise (v1alpha)."""
    agents_url = f"https://{config.api_host}/v1alpha/{config.assistant_path()}/agents"
    headers = _ge_headers(token, config.project_id)

    if not force_create:
        list_status, list_body = list_agents(config, token)
        if list_status != 200 or not isinstance(list_body, dict):
            raise RuntimeError(f"ListAgents failed ({list_status}): {list_body}")
        for existing in list_body.get("agents", []):
            if existing.get("displayName") == display_name:
                current_re = (
                    existing.get("adkAgentDefinition", {})
                    .get("provisionedReasoningEngine", {})
                    .get("reasoningEngine")
                )
                if current_re == reasoning_engine:
                    print(
                        f"Found existing Gemini Enterprise agent '{display_name}' "
                        f"already pointing to {reasoning_engine}."
                    )
                    return existing
                agent_url = f"https://{config.api_host}/v1alpha/{existing['name']}"
                print(
                    f"Updating existing Gemini Enterprise agent '{display_name}' "
                    f"({existing['name']}) to Reasoning Engine:\n  {reasoning_engine}"
                )
                patch_body: dict[str, Any] = {
                    "displayName": display_name,
                    "description": description,
                    "adkAgentDefinition": {
                        "provisionedReasoningEngine": {
                            "reasoningEngine": reasoning_engine,
                        }
                    },
                }
                masks = ["displayName", "description", "adkAgentDefinition"]
                if restricted:
                    patch_body["sharingConfig"] = {"scope": "RESTRICTED"}
                    masks.append("sharingConfig")
                patch_resp = requests.patch(
                    f"{agent_url}?updateMask={','.join(masks)}",
                    headers=headers,
                    json=patch_body,
                    timeout=60,
                )
                if patch_resp.status_code != 200:
                    raise RuntimeError(
                        f"Updating existing GE agent failed ({patch_resp.status_code}): "
                        f"{patch_resp.text}"
                    )
                return patch_resp.json()

    payload: dict[str, Any] = {
        "displayName": display_name,
        "description": description,
        "adkAgentDefinition": {
            "provisionedReasoningEngine": {
                "reasoningEngine": reasoning_engine,
            }
        },
    }
    if restricted:
        payload["sharingConfig"] = {"scope": "RESTRICTED"}

    resp = requests.post(agents_url, headers=headers, json=payload, timeout=60)
    if resp.status_code != 200:
        raise RuntimeError(
            f"Gemini Enterprise agent registration failed ({resp.status_code}): {resp.text}"
        )
    return resp.json()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Deploy the ADK IT Incident Agent to Vertex AI Agent Engine and "
            "register it in Gemini Enterprise."
        )
    )
    parser.add_argument(
        "--vertex-location",
        default=os.getenv("VERTEX_LOCATION", DEFAULT_VERTEX_LOCATION),
        help=f"Vertex AI Agent Engine region (default: {DEFAULT_VERTEX_LOCATION}).",
    )
    parser.add_argument(
        "--staging-bucket",
        default=os.getenv("AGENT_ENGINE_STAGING_BUCKET", ""),
        help="GCS bucket (gs://...) for Agent Engine deployment staging.",
    )
    parser.add_argument(
        "--reasoning-engine",
        default="",
        help=(
            "Existing Vertex AI Reasoning Engine resource name "
            "(skips Agent Engine deployment and only registers in Gemini Enterprise)."
        ),
    )
    parser.add_argument(
        "--display-name",
        default=DEFAULT_DISPLAY_NAME,
        help=f"Agent display name (default: {DEFAULT_DISPLAY_NAME!r}).",
    )
    parser.add_argument(
        "--description",
        default=DEFAULT_DESCRIPTION,
        help="Agent description.",
    )
    parser.add_argument(
        "--skip-register",
        action="store_true",
        help="Deploy to Vertex AI Agent Engine only without registering in Gemini Enterprise.",
    )
    parser.add_argument(
        "--restricted",
        action="store_true",
        help="Set sharingConfig.scope=RESTRICTED immediately upon registration.",
    )
    parser.add_argument(
        "--force-create",
        action="store_true",
        help="Register a new GE agent even if one with the same displayName exists.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    config = load_config(require_engine=not args.skip_register)

    reasoning_engine = args.reasoning_engine.strip()
    if not reasoning_engine:
        if not args.staging_bucket:
            raise SystemExit(
                "Error: provide --staging-bucket gs://<BUCKET> (or set "
                "AGENT_ENGINE_STAGING_BUCKET) to deploy, or pass "
                "--reasoning-engine to register an existing deployment."
            )
        reasoning_engine = deploy_to_agent_engine(
            project_id=config.project_id,
            vertex_location=args.vertex_location,
            staging_bucket=args.staging_bucket,
            display_name=args.display_name,
            description=args.description,
        )

    if args.skip_register:
        print("Skipping Gemini Enterprise registration (--skip-register set).")
        return

    token = _get_adc_token()
    agent = register_in_gemini_enterprise(
        config=config,
        token=token,
        reasoning_engine=reasoning_engine,
        display_name=args.display_name,
        description=args.description,
        restricted=args.restricted,
        force_create=args.force_create,
    )
    agent_id = agent["name"].split("/")[-1]
    print("\nRegistered Gemini Enterprise ADK Agent:")
    print(
        json.dumps(
            {
                "agentId": agent_id,
                "name": agent.get("name"),
                "displayName": agent.get("displayName"),
                "state": agent.get("state"),
                "sharingConfig": agent.get("sharingConfig"),
                "reasoningEngine": reasoning_engine,
            },
            indent=2,
        )
    )
    print(f"\nAdd to your .env:\n  ADK_AGENT_ID={agent_id}")


if __name__ == "__main__":
    main()
