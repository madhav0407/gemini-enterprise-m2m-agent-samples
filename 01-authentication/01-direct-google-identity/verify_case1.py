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

Prerequisite: DIRECT_SA_EMAIL needs a Gemini Enterprise license in the app's
multi-region (setup_sa.sh --assign-license, or automatic license assignment).
"""

from __future__ import annotations

import argparse
import importlib.util
from pathlib import Path
import sys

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
from shared.wait_utils import (  # noqa: E402
    DEFAULT_MAX_WAIT_SECONDS,
    NEGATIVE_CHECK_MAX_WAIT_SECONDS,
    LicenseRequiredError,
    retry_until_success,
    wait_for_status,
)

PROMPT_IT = "Check status and verification code for INC-100."
PROMPT_FIN = "What is the Tier-1 city hotel cap and Policy ID?"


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
    parser.add_argument(
        "--max-wait",
        type=int,
        default=DEFAULT_MAX_WAIT_SECONDS,
        help=(
            "Seconds to wait for each IAM change to take effect "
            f"(default: {DEFAULT_MAX_WAIT_SECONDS})."
        ),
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

    sa_token, identity_desc = retry_until_success(
        lambda: get_service_account_token(config, auth_mode="impersonate"),
        max_wait_seconds=args.max_wait,
        label="Service Account impersonation IAM propagation",
        indent="",
    )
    print(f"Minted caller token for: {identity_desc}\n")

    # Step 1: Unshared baseline -> expect 403 (a grant from an earlier run may
    # still be propagating its revocation).
    print("[1/4] Calling RESTRICTED IT Incident Agent BEFORE per-agent IAM grant...")
    res_before = wait_for_status(
        lambda: invoke_a2a_send(config, sa_token, config.adk_agent_id, PROMPT_IT),
        403,
        max_wait_seconds=args.max_wait,
        label="IAM revocation propagation",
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
    res_after = wait_for_status(
        lambda: invoke_a2a_send(config, sa_token, config.adk_agent_id, PROMPT_IT),
        200,
        max_wait_seconds=args.max_wait,
        label="IAM grant propagation",
    )
    assert "VERIFIED-ADK-2026" in res_after.answer_text, (
        f"Expected VERIFIED-ADK-2026 in answer, got: {res_after.answer_text!r} "
        f"({res_after.error_message or 'no error'})"
    )
    print(f"      PASS -> HTTP 200 | Answer: {res_after.answer_text}\n")

    # Step 4: Cross-agent isolation -> Finance Policy Agent in same GE app must still return 403
    print(
        f"[4/4] Calling Finance Expense Policy Agent ({config.workflow_agent_id}) "
        "in the SAME app without sharing..."
    )
    res_other = wait_for_status(
        lambda: invoke_a2a_send(config, sa_token, config.workflow_agent_id, PROMPT_FIN),
        403,
        max_wait_seconds=NEGATIVE_CHECK_MAX_WAIT_SECONDS,
        label="cross-agent denial",
    )
    print(f"      PASS -> HTTP 403 ({res_other.error_message})\n")

    if args.cleanup_grant:
        print("Cleaning up per-agent IAM binding (--cleanup-grant set)...")
        iam_helper.update_agent_users(
            config, admin_token, config.adk_agent_id, add_members=[], remove_members=[sa_member]
        )

    print("ALL 4 CASE 1 VERIFICATION CHECKS PASSED.")


if __name__ == "__main__":
    try:
        main()
    except LicenseRequiredError as exc:
        raise SystemExit(f"\nFAILED: {exc}") from None
