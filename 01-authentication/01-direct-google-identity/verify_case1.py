#!/usr/bin/env python3
"""Automated 4-step verification for Case 1 (Direct Google Identity / Service Account).

Verifies:
1. Unshared baseline   : Service Account with project-level roles/discoveryengine.user
                         gets HTTP 403 on the RESTRICTED ADK agent before sharing.
2. Per-agent IAM grant : Admin grants roles/discoveryengine.agentUser to
                         serviceAccount:<DIRECT_SA_EMAIL> ONLY on ADK_AGENT_ID.
3. Authorized call     : Same Service Account now gets HTTP 200 and VERIFIED-ADK-2026
                         from ADK_AGENT_ID.
4. Cross-agent 403     : Same Service Account still gets HTTP 403 when calling
                         WORKFLOW_AGENT_ID (Finance Expense Policy Agent) in the same app.
"""

from __future__ import annotations

import argparse
import importlib.util
from pathlib import Path
import sys
import time

import google.auth
from google.auth.transport.requests import Request

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent.parent
for path in (str(REPO_ROOT), str(SCRIPT_DIR)):
    if path not in sys.path:
        sys.path.insert(0, path)

from call_agent import get_service_account_token  # noqa: E402
from shared.config import load_config  # noqa: E402
from shared.ge_client import invoke_a2a_send  # noqa: E402


def _load_set_agent_iam_module():
    module_path = REPO_ROOT / "00-iam-setup" / "set_agent_iam.py"
    spec = importlib.util.spec_from_file_location("set_agent_iam", module_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load {module_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _get_admin_adc_token() -> str:
    creds, _ = google.auth.default(
        scopes=["https://www.googleapis.com/auth/cloud-platform"]
    )
    creds.refresh(Request())
    return creds.token


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run the 4-point live verification matrix for Case 1."
    )
    parser.add_argument(
        "--cleanup-grant",
        action="store_true",
        help="Remove the per-agent IAM binding at the end of the test.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    config = load_config()
    if not config.direct_sa_email or not config.adk_agent_id or not config.workflow_agent_id:
        raise SystemExit(
            "Error: Ensure DIRECT_SA_EMAIL, ADK_AGENT_ID, and WORKFLOW_AGENT_ID are set in .env."
        )

    iam_helper = _load_set_agent_iam_module()
    admin_token = _get_admin_adc_token()
    sa_member = f"serviceAccount:{config.direct_sa_email}"

    print(f"=== Case 1 Verification: {sa_member} ===\n")

    # Ensure clean starting state (no pre-existing grant on either agent)
    iam_helper.update_agent_users(
        config, admin_token, config.adk_agent_id, add_members=[], remove_members=[sa_member]
    )

    sa_token = ""
    identity_desc = ""
    for attempt in range(1, 13):
        try:
            sa_token, identity_desc = get_service_account_token(
                config, auth_mode="impersonate"
            )
            break
        except Exception as exc:  # noqa: BLE001
            if attempt == 12:
                raise
            print(
                f"Waiting for Service Account impersonation IAM propagation "
                f"(attempt {attempt}/12: {exc})..."
            )
            time.sleep(5)
    print(f"Minted caller token for: {identity_desc}\n")

    # Step 1: Unshared baseline -> expect 403
    print("[1/4] Calling RESTRICTED IT Incident Agent BEFORE per-agent IAM grant...")
    res_before = None
    for attempt in range(1, 7):
        res_before = invoke_a2a_send(
            config,
            sa_token,
            config.adk_agent_id,
            "Check status and verification code for INC-100.",
        )
        if res_before.status_code == 403:
            break
        print(f"      Waiting for IAM revocation propagation (attempt {attempt}/6, got {res_before.status_code})...")
        time.sleep(5)
    assert res_before is not None and res_before.status_code == 403, (
        f"Expected HTTP 403 before grant, got {res_before.status_code if res_before else None}: "
        f"{res_before.raw_body if res_before else None}"
    )
    print(f"      PASS -> HTTP 403 ({res_before.error_message})\n")

    # Step 2: Grant roles/discoveryengine.agentUser ONLY on ADK_AGENT_ID
    print(f"[2/4] Granting roles/discoveryengine.agentUser on IT Incident Agent ({config.adk_agent_id})...")
    updated_policy = iam_helper.update_agent_users(
        config, admin_token, config.adk_agent_id, add_members=[sa_member], remove_members=[]
    )
    print(f"      PASS -> Updated bindings: {updated_policy.get('bindings')}\n")

    # Step 3: Authorized call -> expect 200 + VERIFIED-ADK-2026
    print("[3/4] Calling IT Incident Agent AFTER per-agent IAM grant...")
    res_after = None
    for attempt in range(1, 13):
        res_after = invoke_a2a_send(
            config,
            sa_token,
            config.adk_agent_id,
            "Check status and verification code for INC-100.",
        )
        if res_after.status_code == 200:
            break
        print(f"      Waiting for IAM grant propagation (attempt {attempt}/12, got {res_after.status_code})...")
        time.sleep(5)
    assert res_after is not None and res_after.status_code == 200, (
        f"Expected HTTP 200 after grant, got {res_after.status_code if res_after else None}: "
        f"{res_after.error_message if res_after else None}"
    )
    assert "VERIFIED-ADK-2026" in res_after.answer_text, (
        f"Expected VERIFIED-ADK-2026 in answer, got: {res_after.answer_text!r}"
    )
    print(f"      PASS -> HTTP 200 | Answer: {res_after.answer_text}\n")

    # Step 4: Cross-agent isolation -> Finance Policy Agent in same GE app must still return 403
    print(
        f"[4/4] Calling Finance Expense Policy Agent ({config.workflow_agent_id}) "
        "in the SAME app without sharing..."
    )
    res_other = invoke_a2a_send(
        config,
        sa_token,
        config.workflow_agent_id,
        "What is the Tier-1 city hotel cap and Policy ID?",
    )
    assert res_other.status_code == 403, (
        f"Expected HTTP 403 on unshared Finance agent, got {res_other.status_code}: {res_other.raw_body}"
    )
    print(f"      PASS -> HTTP 403 ({res_other.error_message})\n")

    if args.cleanup_grant:
        print("Cleaning up per-agent IAM binding (--cleanup-grant set)...")
        iam_helper.update_agent_users(
            config, admin_token, config.adk_agent_id, add_members=[], remove_members=[sa_member]
        )

    print("ALL 4 CASE 1 VERIFICATION CHECKS PASSED.")


if __name__ == "__main__":
    main()
