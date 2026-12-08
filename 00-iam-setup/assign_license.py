#!/usr/bin/env python3
"""Assigns Gemini Enterprise licenses to machine callers (service accounts and workloads).

A service account or Workload Identity Federation identity needs an active
Gemini Enterprise license in the app's multi-region before it can call an agent.
Requests from unlicensed callers fail with HTTP 400 ("User must be assigned a
license ..."). Either enable automatic license assignment for the multi-region,
or assign licenses with this script.

The license API matches the caller by its *bare* identifier, so this script
converts IAM member strings before calling userStores.batchUpdateUserLicenses:

- serviceAccount:<EMAIL>        -> <EMAIL>
- principal://.../subject/<SUB> -> <SUB> (the exact google.subject)

If you pass the prefixed form to the API yourself, the request still succeeds,
but the license doesn't match the caller.

Docs:
- https://cloud.google.com/gemini/enterprise/docs/share-custom-agents#share-with-service-account-before-you-begin
- https://cloud.google.com/gemini/enterprise/docs/licenses#license-assignment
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

USER_STORE_ID = "default_user_store"
ASSIGNED_STATE = "ASSIGNED"
DEFAULT_OPERATION_TIMEOUT_SECONDS = 300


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


def to_user_principal(member: str) -> str:
    """Returns the bare identifier that the license API expects for `member`."""
    member = member.strip()
    if member.startswith(("serviceAccount:", "user:")):
        return member.split(":", 1)[1]
    if member.startswith("principal://"):
        if "/subject/" not in member:
            raise ValueError(
                f"Expected a principal://.../subject/<SUBJECT> identifier, got: {member}"
            )
        return member.rsplit("/subject/", 1)[1]
    if member.startswith("principalSet://"):
        raise ValueError(
            "Licenses are assigned per workload: license each google.subject in the "
            "principal set individually, or enable automatic license assignment. "
            f"Got: {member}"
        )
    if member.startswith("group:"):
        raise ValueError(f"Licenses can't be assigned to groups. Got: {member}")
    return member


def license_config_name(config: SampleConfig, license_config_id: str) -> str:
    """Accepts a license config ID or a full licenseConfigs resource name."""
    if license_config_id.startswith("projects/"):
        return license_config_id
    return (
        f"projects/{config.project_number}/locations/{config.location}"
        f"/licenseConfigs/{license_config_id}"
    )


def _user_store_url(config: SampleConfig) -> str:
    return (
        f"https://{config.api_host}/v1/projects/{config.project_id}"
        f"/locations/{config.location}/userStores/{USER_STORE_ID}"
    )


def wait_for_operation(
    config: SampleConfig,
    token: str,
    operation: dict[str, Any],
    timeout_seconds: float = DEFAULT_OPERATION_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Polls a long-running operation until it's done."""
    name = operation.get("name")
    deadline = time.monotonic() + timeout_seconds
    delay = 2.0
    while not operation.get("done"):
        if not name:
            raise RuntimeError(f"Expected a long-running operation, got: {operation}")
        if time.monotonic() >= deadline:
            raise TimeoutError(
                f"Operation {name} didn't finish within {timeout_seconds:.0f}s."
            )
        time.sleep(delay)
        delay = min(delay * 1.5, 15.0)
        resp = requests.get(
            f"https://{config.api_host}/v1/{name}",
            headers=_headers(token, config.project_id),
            timeout=60,
        )
        resp.raise_for_status()
        operation = resp.json()
    return operation


def assign_licenses(
    config: SampleConfig,
    token: str,
    user_principals: Iterable[str],
    license_config_id: str,
    timeout_seconds: float = DEFAULT_OPERATION_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Assigns `license_config_id` to each bare user principal and waits for it."""
    license_config = license_config_name(config, license_config_id)
    body = {
        "inlineSource": {
            "userLicenses": [
                {"userPrincipal": principal, "licenseConfig": license_config}
                for principal in user_principals
            ],
            "updateMask": "userPrincipal,licenseConfig",
        },
        "deleteUnassignedUserLicenses": False,
    }
    resp = requests.post(
        f"{_user_store_url(config)}:batchUpdateUserLicenses",
        headers=_headers(token, config.project_id),
        json=body,
        timeout=60,
    )
    if resp.status_code != 200:
        raise RuntimeError(
            f"batchUpdateUserLicenses failed ({resp.status_code}): {resp.text}"
        )

    operation = wait_for_operation(config, token, resp.json(), timeout_seconds)
    if "error" in operation:
        raise RuntimeError(f"License assignment failed: {operation['error']}")
    error_samples = operation.get("response", {}).get("errorSamples", [])
    failure_count = int(operation.get("metadata", {}).get("failureCount", 0) or 0)
    if error_samples or failure_count:
        raise RuntimeError(
            f"{failure_count or len(error_samples)} license update(s) failed: "
            f"{json.dumps(error_samples, indent=2)}"
        )
    return operation


def _list_user_licenses(
    config: SampleConfig, token: str, filter_expr: str | None = None
) -> list[dict[str, Any]]:
    """Returns every UserLicense page for an optional filter."""
    params: dict[str, Any] = {"pageSize": 1000}
    if filter_expr:
        params["filter"] = filter_expr
    licenses: list[dict[str, Any]] = []
    while True:
        resp = requests.get(
            f"{_user_store_url(config)}/userLicenses",
            headers=_headers(token, config.project_id),
            params=params,
            timeout=60,
        )
        resp.raise_for_status()
        body = resp.json()
        licenses.extend(body.get("userLicenses", []))
        if not body.get("nextPageToken"):
            return licenses
        params["pageToken"] = body["nextPageToken"]


def get_user_licenses(
    config: SampleConfig, token: str, user_principal: str
) -> list[dict[str, Any]]:
    """Returns the UserLicense entries recorded for one bare user principal.

    The service matches `user_principal = <value>` only when the value is
    unquoted (a quoted value returns no results), so values that a bare filter
    can't express are matched client-side over the full list instead.
    """
    if any(ch.isspace() or ch in "\"'()" for ch in user_principal):
        candidates = _list_user_licenses(config, token)
    else:
        try:
            candidates = _list_user_licenses(
                config, token, f"user_principal = {user_principal}"
            )
        except requests.HTTPError:
            candidates = _list_user_licenses(config, token)
    wanted = user_principal.lower()
    return [
        lic
        for lic in candidates
        if (lic.get("userPrincipal") or "").lower() == wanted
    ]


def list_subscriptions(config: SampleConfig, token: str) -> list[dict[str, Any]]:
    """Lists license configs (subscriptions) and how many seats each one uses."""
    resp = requests.get(
        f"{_user_store_url(config)}/licenseConfigsUsageStats",
        headers=_headers(token, config.project_id),
        timeout=60,
    )
    resp.raise_for_status()
    return resp.json().get("licenseConfigUsageStats", [])


def _print_license_states(
    config: SampleConfig, token: str, user_principals: Iterable[str]
) -> bool:
    """Prints each principal's license state. Returns True if all are assigned."""
    all_assigned = True
    for principal in user_principals:
        licenses = get_user_licenses(config, token, principal)
        states = sorted({lic.get("licenseAssignmentState", "?") for lic in licenses})
        assigned = ASSIGNED_STATE in states
        all_assigned = all_assigned and assigned
        state_text = ", ".join(states) if states else "NO LICENSE RECORD"
        print(f"  {'OK ' if assigned else '-- '} {principal}: {state_text}")
    return all_assigned


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Assign Gemini Enterprise licenses to service accounts and workload "
            "identities, or check their license state."
        )
    )
    parser.add_argument(
        "--member",
        action="append",
        default=[],
        help=(
            "Caller to license (repeatable): serviceAccount:<EMAIL>, "
            "principal://.../subject/<SUBJECT>, a bare email, or a bare google.subject."
        ),
    )
    parser.add_argument(
        "--license-config-id",
        default="",
        help="License config (subscription) ID or full resource name "
        "(defaults to LICENSE_CONFIG_ID from .env).",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Only print the license state of each --member.",
    )
    parser.add_argument(
        "--list-subscriptions",
        action="store_true",
        help="List license configs (subscriptions) and their used seat counts.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_OPERATION_TIMEOUT_SECONDS,
        help="Seconds to wait for the license assignment operation (default: 300).",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    config = load_config(require_engine=False)
    token = _get_adc_token()

    if args.list_subscriptions:
        stats = list_subscriptions(config, token)
        if not stats:
            print("No license configs found in this multi-region.")
        for entry in stats:
            print(
                f"{entry.get('licenseConfig')}  "
                f"(used seats: {entry.get('usedLicenseCount', 0)})"
            )
        return

    if not args.member:
        raise SystemExit("Error: pass at least one --member (or --list-subscriptions).")
    principals = list(dict.fromkeys(to_user_principal(m) for m in args.member))

    if args.check:
        print("License state:")
        if not _print_license_states(config, token, principals):
            raise SystemExit(1)
        return

    license_config_id = args.license_config_id.strip() or config.license_config_id
    if not license_config_id:
        raise SystemExit(
            "Error: set LICENSE_CONFIG_ID in .env or pass --license-config-id. "
            "Run with --list-subscriptions to find it. (Skip this script if the "
            "app's multi-region uses automatic license assignment.)"
        )

    print(f"Assigning {license_config_name(config, license_config_id)} to:")
    for principal in principals:
        print(f"  - {principal}")
    assign_licenses(config, token, principals, license_config_id, args.timeout)

    print("License state:")
    if not _print_license_states(config, token, principals):
        raise SystemExit("Error: some principals still don't have an assigned license.")


if __name__ == "__main__":
    main()
