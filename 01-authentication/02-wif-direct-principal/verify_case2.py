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

Prerequisite: each workload subject (it-bot-1, it-bot-2, fin-bot-1) needs a Gemini
Enterprise license in the app's multi-region (setup_wif_pool.sh --assign-license,
or automatic license assignment). Licensing the subjects that are expected to be
blocked keeps the 403 checks about IAM rather than licensing.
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
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from shared.config import SampleConfig, load_config  # noqa: E402
from shared.ge_client import ApiResult, invoke_a2a_send  # noqa: E402
from shared.wait_utils import (  # noqa: E402
    DEFAULT_MAX_WAIT_SECONDS,
    NEGATIVE_CHECK_MAX_WAIT_SECONDS,
    LicenseRequiredError,
    retry_until_success,
    wait_for_status,
)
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
    config: SampleConfig,
    pool_id: str,
    provider_id: str,
    subject: str,
    department: str,
    max_wait_seconds: float,
) -> str:
    def _mint() -> str:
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

    return retry_until_success(
        _mint,
        max_wait_seconds=max_wait_seconds,
        label=f"WIF provider propagation ({subject})",
    )


def _expect_status(
    config: SampleConfig,
    token: str,
    agent_id: str,
    prompt: str,
    expected_status: int,
    max_wait_seconds: float,
) -> ApiResult:
    return wait_for_status(
        lambda: invoke_a2a_send(config, token, agent_id, prompt),
        expected_status,
        max_wait_seconds=max_wait_seconds,
    )


def _agent_user_members(policy: dict) -> list[str]:
    return [
        m
        for b in policy.get("bindings", [])
        if b.get("role") == "roles/discoveryengine.agentUser"
        for m in b.get("members", [])
    ]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run the live verification matrix for Case 2 (Direct WIF)."
    )
    parser.add_argument(
        "--cleanup-grant",
        action="store_true",
        help="Remove the WIF principalSet binding from ADK_AGENT_ID at the end.",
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
    print(f"  Current roles/discoveryengine.agentUser members: {_agent_user_members(clean_policy)}\n")

    print("Minting 1-hop Google STS tokens for 3 simulated external workloads:")
    tok_it_bot1 = _mint_sts_token(config, pool_id, provider_id, "it-bot-1", "it-ops", args.max_wait)
    tok_it_bot2 = _mint_sts_token(config, pool_id, provider_id, "it-bot-2", "it-ops", args.max_wait)
    tok_fin_bot1 = _mint_sts_token(config, pool_id, provider_id, "fin-bot-1", "finance", args.max_wait)
    print("  - it-bot-1  (sub='it-bot-1',  department='it-ops')")
    print("  - it-bot-2  (sub='it-bot-2',  department='it-ops')")
    print("  - fin-bot-1 (sub='fin-bot-1', department='finance')\n")

    prompt_it = "Check status and verification code for INC-100."
    prompt_fin = "What is the Tier-1 city hotel cap and Policy ID?"

    # --- Phase A: Unshared baseline ---
    print("[Step 1/3] Unshared Baseline (No WIF principals granted on IT Incident Agent)")
    print("  What we are testing: Pool has project-level roles/discoveryengine.user,")
    print("                       but ZERO per-agent roles/discoveryengine.agentUser bindings.")
    r_base = _expect_status(
        config, tok_it_bot1, config.adk_agent_id, prompt_it, 403, args.max_wait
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
    print(f"    Active agentUser members: {_agent_user_members(pol_step2)}")

    r_b1 = _expect_status(
        config, tok_it_bot1, config.adk_agent_id, prompt_it, 200, args.max_wait
    )
    assert "VERIFIED-ADK-2026" in r_b1.answer_text, (r_b1.answer_text, r_b1.error_message)
    print("  PASS -> it-bot-1 allowed on IT Agent: HTTP 200 (VERIFIED-ADK-2026)")

    r_b2 = _expect_status(
        config,
        tok_it_bot2,
        config.adk_agent_id,
        prompt_it,
        403,
        NEGATIVE_CHECK_MAX_WAIT_SECONDS,
    )
    print(
        f"  PASS -> sibling it-bot-2 (same pool & 'it-ops' dept, different sub) blocked: HTTP 403 ({r_b2.error_message})"
    )

    r_b1_fin = _expect_status(
        config,
        tok_it_bot1,
        config.workflow_agent_id,
        prompt_fin,
        403,
        NEGATIVE_CHECK_MAX_WAIT_SECONDS,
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
    print(f"    Active agentUser members: {_agent_user_members(pol_step3)}")

    r_c2 = _expect_status(
        config, tok_it_bot2, config.adk_agent_id, prompt_it, 200, args.max_wait
    )
    assert "VERIFIED-ADK-2026" in r_c2.answer_text, (r_c2.answer_text, r_c2.error_message)
    print("  PASS -> it-bot-2 (department=it-ops) now allowed via group: HTTP 200 (VERIFIED-ADK-2026)")

    r_c1 = _expect_status(
        config, tok_it_bot1, config.adk_agent_id, prompt_it, 200, args.max_wait
    )
    assert "VERIFIED-ADK-2026" in r_c1.answer_text, (r_c1.answer_text, r_c1.error_message)
    print("  PASS -> it-bot-1 (department=it-ops) allowed via group: HTTP 200 (VERIFIED-ADK-2026)")

    r_fin = _expect_status(
        config,
        tok_fin_bot1,
        config.adk_agent_id,
        prompt_it,
        403,
        NEGATIVE_CHECK_MAX_WAIT_SECONDS,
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
    try:
        main()
    except LicenseRequiredError as exc:
        raise SystemExit(f"\nFAILED: {exc}") from None
