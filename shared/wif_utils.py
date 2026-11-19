#!/usr/bin/env python3
"""Shared Workload Identity Federation (WIF) helpers and local OIDC simulator.

Used by Case 2 (Direct WIF) and Case 3 (WIF + Service Account Impersonation):
- Generates a gitignored local RSA keypair + JWKS (.local-idp/) so anyone can
  test OIDC federation end-to-end without paying for an external IdP tenant.
- Mints standards-compliant RS256 OIDC JWTs with `sub` and `department` claims.
- Exchanges any external OIDC JWT (real Entra ID / GitHub / ServiceNow or local
  demo JWT) at Google Security Token Service (https://sts.googleapis.com/v1/token).
"""

from __future__ import annotations

import argparse
import base64
import json
from pathlib import Path
import time

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
import requests

REPO_ROOT = Path(__file__).resolve().parent.parent
LOCAL_IDP_DIR = REPO_ROOT / ".local-idp"
PRIVATE_KEY_PATH = LOCAL_IDP_DIR / "private.pem"
JWKS_PATH = LOCAL_IDP_DIR / "jwks.json"

DEMO_ISSUER_URI = "https://idp.example.internal"
DEMO_KEY_ID = "demo-oidc-key-1"
STS_TOKEN_URL = "https://sts.googleapis.com/v1/token"
CLOUD_PLATFORM_SCOPE = "https://www.googleapis.com/auth/cloud-platform"


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_uint(value: int) -> str:
    byte_len = max(1, (value.bit_length() + 7) // 8)
    return _b64url(value.to_bytes(byte_len, "big"))


def wif_audience(project_number: str, pool_id: str, provider_id: str) -> str:
    """Returns the canonical WIF provider audience URI expected by Google STS."""
    return (
        f"//iam.googleapis.com/projects/{project_number}"
        f"/locations/global/workloadIdentityPools/{pool_id}"
        f"/providers/{provider_id}"
    )


def principal_uri(project_number: str, pool_id: str, subject: str) -> str:
    """Returns a single-identity WIF IAM member string (`principal://...`)."""
    return (
        f"principal://iam.googleapis.com/projects/{project_number}"
        f"/locations/global/workloadIdentityPools/{pool_id}"
        f"/subject/{subject}"
    )


def principal_set_pool_uri(project_number: str, pool_id: str) -> str:
    """Returns a pool-wide WIF IAM member string (`principalSet://.../*`)."""
    return (
        f"principalSet://iam.googleapis.com/projects/{project_number}"
        f"/locations/global/workloadIdentityPools/{pool_id}/*"
    )


def principal_set_department_uri(
    project_number: str, pool_id: str, department: str
) -> str:
    """Returns an attribute-scoped WIF IAM member string (`principalSet://.../attribute.department/...`)."""
    return (
        f"principalSet://iam.googleapis.com/projects/{project_number}"
        f"/locations/global/workloadIdentityPools/{pool_id}"
        f"/attribute.department/{department}"
    )


def ensure_local_idp_keys() -> Path:
    """Creates .local-idp/private.pem and .local-idp/jwks.json if missing."""
    LOCAL_IDP_DIR.mkdir(parents=True, exist_ok=True)
    if PRIVATE_KEY_PATH.exists():
        private_key = serialization.load_pem_private_key(
            PRIVATE_KEY_PATH.read_bytes(), password=None
        )
    else:
        private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        pem = private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
        PRIVATE_KEY_PATH.write_bytes(pem)
        PRIVATE_KEY_PATH.chmod(0o600)

    pub_numbers = private_key.public_key().public_numbers()
    jwks = {
        "keys": [
            {
                "kty": "RSA",
                "alg": "RS256",
                "use": "sig",
                "kid": DEMO_KEY_ID,
                "n": _b64url_uint(pub_numbers.n),
                "e": _b64url_uint(pub_numbers.e),
            }
        ]
    }
    JWKS_PATH.write_text(json.dumps(jwks, indent=2) + "\n", encoding="utf-8")
    return JWKS_PATH


def mint_demo_oidc_jwt(
    project_number: str,
    pool_id: str,
    provider_id: str,
    subject: str,
    department: str,
    lifetime_seconds: int = 3600,
) -> str:
    """Mints a signed RS256 OIDC JWT matching the local demo JWKS."""
    if not PRIVATE_KEY_PATH.exists():
        ensure_local_idp_keys()

    private_key = serialization.load_pem_private_key(
        PRIVATE_KEY_PATH.read_bytes(), password=None
    )
    now = int(time.time())
    header = {"alg": "RS256", "typ": "JWT", "kid": DEMO_KEY_ID}
    payload = {
        "iss": DEMO_ISSUER_URI,
        "sub": subject,
        "aud": wif_audience(project_number, pool_id, provider_id),
        "department": department,
        "iat": now,
        "exp": now + lifetime_seconds,
    }
    signing_input = (
        f"{_b64url(json.dumps(header, separators=(',', ':')).encode('utf-8'))}."
        f"{_b64url(json.dumps(payload, separators=(',', ':')).encode('utf-8'))}"
    )
    signature = private_key.sign(
        signing_input.encode("ascii"),
        padding.PKCS1v15(),
        hashes.SHA256(),
    )
    return f"{signing_input}.{_b64url(signature)}"


def exchange_oidc_for_sts_token(
    project_number: str,
    pool_id: str,
    provider_id: str,
    subject_token: str,
) -> str:
    """Exchanges an external OIDC JWT for a short-lived federated Google STS token."""
    resp = requests.post(
        STS_TOKEN_URL,
        json={
            "audience": wif_audience(project_number, pool_id, provider_id),
            "grantType": "urn:ietf:params:oauth:grant-type:token-exchange",
            "requestedTokenType": "urn:ietf:params:oauth:token-type:access_token",
            "scope": CLOUD_PLATFORM_SCOPE,
            "subjectTokenType": "urn:ietf:params:oauth:token-type:jwt",
            "subjectToken": subject_token,
        },
        timeout=30,
    )
    if resp.status_code != 200:
        raise RuntimeError(
            f"Google STS token exchange failed ({resp.status_code}): {resp.text}"
        )
    return resp.json()["access_token"]


def impersonate_service_account(
    sts_token: str,
    service_account_email: str,
    lifetime_seconds: int = 900,
) -> tuple[int, str]:
    """Exchanges a federated STS token for a short-lived GCP Service Account access token.

    Returns:
        (http_status_code, access_token_or_error_message)
    """
    url = (
        "https://iamcredentials.googleapis.com/v1/projects/-"
        f"/serviceAccounts/{service_account_email}:generateAccessToken"
    )
    resp = requests.post(
        url,
        headers={
            "Authorization": f"Bearer {sts_token}",
            "Content-Type": "application/json",
        },
        json={
            "scope": [CLOUD_PLATFORM_SCOPE],
            "lifetime": f"{lifetime_seconds}s",
        },
        timeout=30,
    )
    if resp.status_code != 200:
        try:
            err = resp.json().get("error", {}).get("message", resp.text)
        except ValueError:
            err = resp.text
        return resp.status_code, err
    return 200, resp.json()["accessToken"]


def _main() -> None:
    parser = argparse.ArgumentParser(
        description="Initialize local demo OIDC JWKS or mint a test OIDC JWT."
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser(
        "init-keys", help="Generate .local-idp/private.pem and .local-idp/jwks.json."
    )

    mint = sub.add_parser("mint-jwt", help="Mint a signed demo OIDC JWT to stdout.")
    mint.add_argument("--project-number", required=True)
    mint.add_argument("--pool-id", default="ge-m2m-external-pool")
    mint.add_argument("--provider-id", default="external-oidc-provider")
    mint.add_argument("--subject", default="it-bot-1")
    mint.add_argument("--department", default="it-ops")

    args = parser.parse_args()
    if args.cmd == "init-keys":
        jwks_path = ensure_local_idp_keys()
        print(jwks_path)
    elif args.cmd == "mint-jwt":
        print(
            mint_demo_oidc_jwt(
                project_number=args.project_number,
                pool_id=args.pool_id,
                provider_id=args.provider_id,
                subject=args.subject,
                department=args.department,
            )
        )


if __name__ == "__main__":
    _main()
