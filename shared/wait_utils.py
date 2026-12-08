"""Polling helpers for the verification scripts.

Cloud IAM changes can take several minutes to take effect
(https://cloud.google.com/iam/docs/access-change-propagation), so the
verification scripts poll with exponential backoff up to a time budget instead
of a fixed number of short retries. A missing Gemini Enterprise license is
reported right away, because waiting doesn't fix it.
"""

from __future__ import annotations

from collections.abc import Callable
import time
from typing import TypeVar

from shared.ge_client import ApiResult

# Budget for checks that depend on an IAM grant or revocation taking effect.
DEFAULT_MAX_WAIT_SECONDS = 420
# Budget for checks that don't wait on any IAM change (for example, a principal
# that was never granted access must be denied right away).
NEGATIVE_CHECK_MAX_WAIT_SECONDS = 15

_INITIAL_DELAY_SECONDS = 5.0
_MAX_DELAY_SECONDS = 30.0
_BACKOFF_FACTOR = 1.5

LICENSE_HINT = (
    "The caller has no Gemini Enterprise license in this app's multi-region. "
    "Assign one with 00-iam-setup/assign_license.py (bare service account email "
    "or exact google.subject), or enable automatic license assignment."
)

T = TypeVar("T")


class LicenseRequiredError(RuntimeError):
    """Raised when Gemini Enterprise rejects a caller that has no license."""


def is_license_error(result: ApiResult) -> bool:
    text = f"{result.error_message or ''} {result.raw_body}".lower()
    return result.status_code == 400 and "must be assigned a license" in text


class _Backoff:
    """Hands out exponentially growing sleep intervals until a deadline."""

    def __init__(self, max_wait_seconds: float) -> None:
        self._deadline = time.monotonic() + max_wait_seconds
        self._delay = _INITIAL_DELAY_SECONDS

    def next_delay(self) -> float | None:
        remaining = self._deadline - time.monotonic()
        if remaining <= 0:
            return None
        delay = min(self._delay, remaining)
        self._delay = min(self._delay * _BACKOFF_FACTOR, _MAX_DELAY_SECONDS)
        return delay


def wait_for_status(
    call: Callable[[], ApiResult],
    expected_status: int,
    *,
    max_wait_seconds: float = DEFAULT_MAX_WAIT_SECONDS,
    label: str = "IAM propagation",
    indent: str = "      ",
) -> ApiResult:
    """Repeats `call()` until it returns `expected_status` or the budget runs out."""
    backoff = _Backoff(max_wait_seconds)
    attempt = 0
    while True:
        attempt += 1
        result = call()
        if result.status_code == expected_status:
            return result
        if is_license_error(result):
            raise LicenseRequiredError(f"{LICENSE_HINT}\nResponse: {result.error_message}")
        delay = backoff.next_delay()
        if delay is None:
            raise AssertionError(
                f"Expected HTTP {expected_status}, got {result.status_code} after "
                f"{attempt} attempt(s) (budget {max_wait_seconds:.0f}s): "
                f"{result.error_message or result.raw_body}"
            )
        print(
            f"{indent}Waiting for {label} (attempt {attempt}: got HTTP "
            f"{result.status_code}, expecting {expected_status}; retrying in {delay:.0f}s)..."
        )
        time.sleep(delay)


def retry_until_success(
    fn: Callable[[], T],
    *,
    max_wait_seconds: float = DEFAULT_MAX_WAIT_SECONDS,
    label: str = "IAM propagation",
    indent: str = "      ",
) -> T:
    """Repeats `fn()` while it raises, for steps such as minting a token."""
    backoff = _Backoff(max_wait_seconds)
    attempt = 0
    while True:
        attempt += 1
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001
            delay = backoff.next_delay()
            if delay is None:
                raise
            print(
                f"{indent}Waiting for {label} (attempt {attempt}: {exc}; "
                f"retrying in {delay:.0f}s)..."
            )
            time.sleep(delay)
