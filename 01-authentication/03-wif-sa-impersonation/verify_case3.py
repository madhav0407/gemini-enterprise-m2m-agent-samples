#!/usr/bin/env python3
"""Automated 4-step verification for Case 3 (WIF + Service Account Impersonation).

Verifies both layers of defense (SA impersonation gate + per-agent IAM gate):
1. Impersonation gate  : `it-bot-1` (`department=it-ops`) is rejected with HTTP 403 at
                         `iamcredentials.googleapis.com` when trying to impersonate
                         `ge-m2m-wif-caller@...` (only `department=finance` has
                         `roles/iam.workloadIdentityUser`).
2. Unshared baseline   : `fin-bot-1` (`department=finance`) successfully impersonates
                         `ge-m2m-wif-caller@...`, but gets HTTP 403 on the RESTRICTED
                         Finance Expense Policy Agent before `:setIamPolicy`.
3. Per-agent IAM grant : Admin grants `roles/discoveryengine.agentUser` to
                         `serviceAccount:ge-m2m-wif-caller@...` on WORKFLOW_AGENT_ID
                         (preserving version, `etag`, and existing bindings such as
                         `agentOwner`), and `fin-bot-1` receives HTTP 200 with `$350` +
                         `POLICY-FIN-2026`.
4. Reverse isolation   : That same `ge-m2m-wif-caller@...` token is rejected with
                         HTTP 403 when calling the unshared IT Incident Agent
                         (`ADK_AGENT_ID`) in the same Gemini Enterprise app.

Prerequisite: WIF_SA_EMAIL (the identity Gemini Enterprise sees in this pattern)
needs a Gemini Enterprise license in the app's multi-region
(setup_wif_impersonation.sh --assign-license, or automatic license assignment).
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
    impersonate_service_account,
    mint_demo_oidc_jwt,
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
        indent="    ",
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run the 4-step live verification matrix for Case 3 (WIF + SA Impersonation)."
    )
    parser.add_argument(
        "--cleanup-grant",
        action="store_true",
        help="Remove the per-agent IAM binding on WORKFLOW_AGENT_ID at the end.",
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
    sa_email = (
        config.wif_sa_email
        or f"ge-m2m-wif-caller@{config.project_id}.iam.gserviceaccount.com"
    )
    sa_member = f"serviceAccount:{sa_email}"

    if not config.adk_agent_id or not config.workflow_agent_id:
        raise SystemExit("Error: Set ADK_AGENT_ID and WORKFLOW_AGENT_ID in .env.")

    iam_helper = _load_set_agent_iam_module()
    admin_token = _get_admin_adc_token()

    print("=== Case 3 Verification: WIF + Service Account Impersonation ===\n")

    print(
        f"Resetting {sa_member} on Finance Policy Agent ({config.workflow_agent_id}) "
        "to establish a clean unshared baseline..."
    )
    clean_pol = iam_helper.update_agent_users(
        config,
        admin_token,
        config.workflow_agent_id,
        add_members=[],
        remove_members=[sa_member],
    )
    print(f"  Current Finance Agent IAM bindings: {clean_pol.get('bindings')}\n")

    # Hop 1 tokens for it-bot-1 (it-ops) and fin-bot-1 (finance)
    jwt_it = mint_demo_oidc_jwt(
        config.project_number, pool_id, provider_id, "it-bot-1", "it-ops"
    )
    sts_it = exchange_oidc_for_sts_token(
        config.project_number, pool_id, provider_id, jwt_it
    )

    jwt_fin = mint_demo_oidc_jwt(
        config.project_number, pool_id, provider_id, "fin-bot-1", "finance"
    )
    sts_fin = exchange_oidc_for_sts_token(
        config.project_number, pool_id, provider_id, jwt_fin
    )

    # --- Step 1: Impersonation gate at iamcredentials.googleapis.com ---
    print("[Step 1/4] Impersonation Gate (Unauthorized WIF caller -> Service Account)")
    print(
        f"  What we are testing: Only department='finance' has roles/iam.workloadIdentityUser on {sa_email}."
    )
    print("                       it-bot-1 (department='it-ops') attempts Hop-2 :generateAccessToken...")
    it_imp_status, it_imp_err = impersonate_service_account(sts_it, sa_email, 900)
    assert it_imp_status == 403, (
        f"Expected HTTP 403 when it-bot-1 impersonates {sa_email}, got {it_imp_status}: {it_imp_err}"
    )
    print(f"  PASS -> it-bot-1 blocked at IAM Credentials with HTTP 403 ({it_imp_err})\n")

    # --- Step 2: Authorized Hop-2 impersonation, unshared agent baseline ---
    print("[Step 2/4] Unshared Agent Baseline (Authorized WIF caller -> Unshared Finance Agent)")
    print(
        f"  fin-bot-1 (department='finance') exchanges STS token for 15-min {sa_email} token..."
    )

    def _impersonate_fin_bot() -> str:
        status_code, tok_or_err = impersonate_service_account(sts_fin, sa_email, 900)
        if status_code != 200:
            raise RuntimeError(f"HTTP {status_code}: {tok_or_err}")
        return tok_or_err

    fin_sa_token = retry_until_success(
        _impersonate_fin_bot,
        max_wait_seconds=args.max_wait,
        label="workloadIdentityUser IAM propagation",
        indent="    ",
    )
    print(f"  Hop-2 impersonation succeeded -> minted 900s token for {sa_email}")

    prompt_fin = (
        "What is the Tier-1 city hotel cap, who approves a $6,500 software purchase, "
        "and what is the Policy ID?"
    )
    prompt_it = "Check status and verification code for INC-100."

    r_before = _expect_status(
        config, fin_sa_token, config.workflow_agent_id, prompt_fin, 403, args.max_wait
    )
    print(
        f"  PASS -> {sa_email} blocked on Finance Agent before sharing: HTTP 403 ({r_before.error_message})\n"
    )

    # --- Step 3: Grant per-agent IAM on Finance Agent (preserving agentOwner!) ---
    print("[Step 3/4] Per-Agent IAM Grant on Finance Expense Policy Agent")
    print(
        f"  IAM change via :setIamPolicy on Finance Agent ({config.workflow_agent_id}):"
    )
    print(f"    + Added member to roles/discoveryengine.agentUser: {sa_member}")
    updated_pol = iam_helper.update_agent_users(
        config,
        admin_token,
        config.workflow_agent_id,
        add_members=[sa_member],
        remove_members=[],
    )
    print(f"    Active Finance Agent bindings: {updated_pol.get('bindings')}")

    r_after = _expect_status(
        config, fin_sa_token, config.workflow_agent_id, prompt_fin, 200, args.max_wait
    )
    assert "POLICY-FIN-2026" in r_after.answer_text, (r_after.answer_text, r_after.error_message)
    print(f"  PASS -> Finance Agent returned HTTP 200 | Answer: {r_after.answer_text}\n")

    # --- Step 4: Reverse cross-agent isolation against IT Incident Agent ---
    print("[Step 4/4] Reverse Cross-Agent Isolation (Same SA token -> Unshared IT Incident Agent)")
    print(
        f"  Calling IT Incident Agent ({config.adk_agent_id}) in the SAME app as {sa_email}..."
    )
    r_other = _expect_status(
        config,
        fin_sa_token,
        config.adk_agent_id,
        prompt_it,
        403,
        NEGATIVE_CHECK_MAX_WAIT_SECONDS,
    )
    print(
        f"  PASS -> {sa_email} blocked on IT Incident Agent: HTTP 403 ({r_other.error_message})\n"
    )

    if args.cleanup_grant:
        print("Cleaning up Finance Agent IAM binding (--cleanup-grant set)...")
        iam_helper.update_agent_users(
            config,
            admin_token,
            config.workflow_agent_id,
            add_members=[],
            remove_members=[sa_member],
        )

    print("ALL 4 CASE 3 (WIF + SERVICE ACCOUNT IMPERSONATION) CHECKS PASSED.")


if __name__ == "__main__":
    try:
        main()
    except LicenseRequiredError as exc:
        raise SystemExit(f"\nFAILED: {exc}") from None
