#!/usr/bin/env python3
"""Automated verification for Case 2 (Direct WIF: `principal://` & `principalSet://`).

Proves both single-workload (`principal://`) and attribute-group (`principalSet://`)
per-agent IAM enforcement with zero GCP Service Accounts:
1. Unshared baseline     : `it-bot-1` (`department=it-ops`) gets HTTP 403 before sharing.
2. `principal://` grant  : Granting `subject/it-bot-1` on ADK_AGENT_ID allows `it-bot-1`
                           (HTTP 200 + VERIFIED-ADK-2026), while blocking sibling
                           `it-bot-2` (HTTP 403) AND blocking `it-bot-1` on the unshared
                           Finance agent (HTTP 403).
3. `principalSet://`     : Replacing the single-subject binding with
   attribute grant         `attribute.department/it-ops` allows BOTH `it-bot-1` and
                           `it-bot-2` (HTTP 200), while blocking `fin-bot-1`
                           (`department=finance` in the same WIF pool -> HTTP 403).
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
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from shared.config import SampleConfig, load_config  # noqa: E402
from shared.ge_client import ApiResult, invoke_a2a_send  # noqa: E402
from shared.wif_utils import (  # noqa: E402
    exchange_oidc_for_sts_token,
    mint_demo_oidc_jwt,
    principal_set_department_uri,
    principal_uri,
)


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


def _mint_sts_token(
    config: SampleConfig, pool_id: str, provider_id: str, subject: str, department: str
) -> str:
    for attempt in range(1, 13):
        try:
            jwt_token = mint_demo_oidc_jwt(
                project_number=config.project_number,
                pool_id=pool_id,
                provider_id=provider_id,
                subject=subject,
                department=department,
            )
            return exchange_oidc_for_sts_token(
                project_number=config.project_number,
                pool_id=pool_id,
                provider_id=provider_id,
                subject_token=jwt_token,
            )
        except Exception as exc:  # noqa: BLE001
            if attempt == 12:
                raise
            print(
                f"      Waiting for WIF provider propagation ({subject}, attempt {attempt}/12: {exc})..."
            )
            time.sleep(5)
    raise RuntimeError("Unreachable")


def _call_with_expected_status(
    config: SampleConfig,
    token: str,
    agent_id: str,
    prompt: str,
    expected_status: int,
    max_attempts: int = 12,
) -> ApiResult:
    res: ApiResult | None = None
    for attempt in range(1, max_attempts + 1):
        res = invoke_a2a_send(config, token, agent_id, prompt)
        if res.status_code == expected_status:
            return res
        if attempt < max_attempts:
            print(
                f"      Waiting for IAM propagation (attempt {attempt}/{max_attempts}, "
                f"got HTTP {res.status_code}, expecting {expected_status})..."
            )
            time.sleep(5)
    assert res is not None
    raise AssertionError(
        f"Expected HTTP {expected_status} on agent {agent_id}, got {res.status_code}: {res.raw_body}"
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run the live verification matrix for Case 2 (Direct WIF)."
    )
    parser.add_argument(
        "--cleanup-grant",
        action="store_true",
        help="Remove the WIF principalSet binding from ADK_AGENT_ID at the end.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    config = load_config()
    pool_id = config.wif_pool_id or "ge-m2m-external-pool"
    provider_id = config.wif_provider_id or "external-oidc-provider"

    if not config.adk_agent_id or not config.workflow_agent_id:
        raise SystemExit("Error: Set ADK_AGENT_ID and WORKFLOW_AGENT_ID in .env.")

    iam_helper = _load_set_agent_iam_module()
    admin_token = _get_admin_adc_token()

    bot1_principal = principal_uri(config.project_number, pool_id, "it-bot-1")
    it_dept_set = principal_set_department_uri(config.project_number, pool_id, "it-ops")

    print("=== Case 2 Verification: Direct Workload Identity Federation ===\n")

    # Clean any prior Case 2 WIF bindings on ADK_AGENT_ID (preserving Case 1 SA or owners)
    print(
        f"Resetting WIF bindings on IT Incident Agent ({config.adk_agent_id}) "
        "to establish a clean unshared baseline..."
    )
    clean_policy = iam_helper.update_agent_users(
        config,
        admin_token,
        config.adk_agent_id,
        add_members=[],
        remove_members=[bot1_principal, it_dept_set],
    )
    initial_users = [
        m
        for b in clean_policy.get("bindings", [])
        if b.get("role") == "roles/discoveryengine.agentUser"
        for m in b.get("members", [])
    ]
    print(f"  Current roles/discoveryengine.agentUser members: {initial_users}\n")

    print("Minting 1-hop Google STS tokens for 3 simulated external workloads:")
    tok_it_bot1 = _mint_sts_token(config, pool_id, provider_id, "it-bot-1", "it-ops")
    tok_it_bot2 = _mint_sts_token(config, pool_id, provider_id, "it-bot-2", "it-ops")
    tok_fin_bot1 = _mint_sts_token(config, pool_id, provider_id, "fin-bot-1", "finance")
    print("  - it-bot-1  (sub='it-bot-1',  department='it-ops')")
    print("  - it-bot-2  (sub='it-bot-2',  department='it-ops')")
    print("  - fin-bot-1 (sub='fin-bot-1', department='finance')\n")

    prompt_it = "Check status and verification code for INC-100."
    prompt_fin = "What is the Tier-1 city hotel cap and Policy ID?"

    # --- Phase A: Unshared baseline ---
    print("[Step 1/3] Unshared Baseline (No WIF principals granted on IT Incident Agent)")
    print("  What we are testing: Pool has project-level roles/discoveryengine.user,")
    print("                       but ZERO per-agent roles/discoveryengine.agentUser bindings.")
    r_base = _call_with_expected_status(
        config, tok_it_bot1, config.adk_agent_id, prompt_it, expected_status=403
    )
    print(f"  PASS -> it-bot-1 blocked with HTTP 403 ({r_base.error_message})\n")

    # --- Phase B: Single-workload `principal://` ---
    print("[Step 2/3] Single-Workload Grant (`principal://`)")
    print(
        f"  IAM change via :setIamPolicy on IT Incident Agent ({config.adk_agent_id}):"
    )
    print(f"    + Added member : {bot1_principal}")
    pol_step2 = iam_helper.update_agent_users(
        config,
        admin_token,
        config.adk_agent_id,
        add_members=[bot1_principal],
        remove_members=[it_dept_set],
    )
    step2_users = [
        m
        for b in pol_step2.get("bindings", [])
        if b.get("role") == "roles/discoveryengine.agentUser"
        for m in b.get("members", [])
    ]
    print(f"    Active agentUser members: {step2_users}")

    r_b1 = _call_with_expected_status(
        config, tok_it_bot1, config.adk_agent_id, prompt_it, expected_status=200
    )
    assert "VERIFIED-ADK-2026" in r_b1.answer_text, r_b1.answer_text
    print("  PASS -> it-bot-1 allowed on IT Agent: HTTP 200 (VERIFIED-ADK-2026)")

    r_b2 = _call_with_expected_status(
        config, tok_it_bot2, config.adk_agent_id, prompt_it, expected_status=403, max_attempts=3
    )
    print(
        f"  PASS -> sibling it-bot-2 (same pool & 'it-ops' dept, different sub) blocked: HTTP 403 ({r_b2.error_message})"
    )

    r_b1_fin = _call_with_expected_status(
        config, tok_it_bot1, config.workflow_agent_id, prompt_fin, expected_status=403, max_attempts=3
    )
    print(
        f"  PASS -> it-bot-1 blocked on unshared Finance Agent ({config.workflow_agent_id}): HTTP 403 ({r_b1_fin.error_message})\n"
    )

    # --- Phase C: Attribute-group `principalSet://` ---
    print("[Step 3/3] Attribute-Group Grant (`principalSet://`)")
    print(
        f"  IAM change via :setIamPolicy on IT Incident Agent ({config.adk_agent_id}):"
    )
    print(f"    - Removed single subject : {bot1_principal}")
    print(f"    + Added attribute group  : {it_dept_set}")
    pol_step3 = iam_helper.update_agent_users(
        config,
        admin_token,
        config.adk_agent_id,
        add_members=[it_dept_set],
        remove_members=[bot1_principal],
    )
    step3_users = [
        m
        for b in pol_step3.get("bindings", [])
        if b.get("role") == "roles/discoveryengine.agentUser"
        for m in b.get("members", [])
    ]
    print(f"    Active agentUser members: {step3_users}")

    r_c2 = _call_with_expected_status(
        config, tok_it_bot2, config.adk_agent_id, prompt_it, expected_status=200
    )
    assert "VERIFIED-ADK-2026" in r_c2.answer_text, r_c2.answer_text
    print("  PASS -> it-bot-2 (department=it-ops) now allowed via group: HTTP 200 (VERIFIED-ADK-2026)")

    r_c1 = _call_with_expected_status(
        config, tok_it_bot1, config.adk_agent_id, prompt_it, expected_status=200
    )
    assert "VERIFIED-ADK-2026" in r_c1.answer_text, r_c1.answer_text
    print("  PASS -> it-bot-1 (department=it-ops) allowed via group: HTTP 200 (VERIFIED-ADK-2026)")

    r_fin = _call_with_expected_status(
        config, tok_fin_bot1, config.adk_agent_id, prompt_it, expected_status=403, max_attempts=3
    )
    print(
        f"  PASS -> fin-bot-1 (department=finance in the SAME pool) still blocked: HTTP 403 ({r_fin.error_message})\n"
    )

    if args.cleanup_grant:
        print("Cleaning up WIF binding on ADK_AGENT_ID (--cleanup-grant set)...")
        iam_helper.update_agent_users(
            config,
            admin_token,
            config.adk_agent_id,
            add_members=[],
            remove_members=[bot1_principal, it_dept_set],
        )

    print("ALL CASE 2 DIRECT WIF CHECKS (principal:// AND principalSet://) PASSED.")


if __name__ == "__main__":
    main()
