"""Minimal ADK sample agent for Gemini Enterprise M2M authentication demos.

Exposes a deterministic Python tool (`lookup_incident`) that returns a known
verification code so callers can confirm end-to-end execution through Gemini
Enterprise and Vertex AI Agent Engine.
"""

from __future__ import annotations

from google.adk.agents import Agent
from google.adk.models import Gemini
from google.genai import types

MODEL_ID = "gemini-3.6-flash"

# Deterministic mock incident store for reproducible M2M verification tests.
_INCIDENT_RECORDS: dict[str, dict[str, str]] = {
    "INC-100": {
        "ticket_id": "INC-100",
        "status": "OPEN",
        "severity": "P1",
        "summary": "Primary EU database failover awaiting automated health check.",
        "verification_code": "VERIFIED-ADK-2026",
    },
    "INC-200": {
        "ticket_id": "INC-200",
        "status": "MITIGATED",
        "severity": "P2",
        "summary": "API gateway latency stabilized after autoscaling.",
        "verification_code": "VERIFIED-ADK-2026-P2",
    },
}


def lookup_incident(ticket_id: str) -> dict[str, str]:
    """Looks up the status and verification code for an IT incident ticket.

    Args:
        ticket_id: The incident ticket identifier (for example, 'INC-100').

    Returns:
        A dictionary containing the ticket status, summary, and verification code.
    """
    normalized = ticket_id.strip().upper()
    record = _INCIDENT_RECORDS.get(normalized)
    if record is None:
        return {
            "ticket_id": normalized,
            "status": "NOT_FOUND",
            "message": (
                f"No incident record found for {normalized}. "
                "Try INC-100 or INC-200."
            ),
        }
    return dict(record)


root_agent = Agent(
    name="it_incident_lookup_agent",
    model=Gemini(
        model=MODEL_ID,
        client_kwargs={"location": "global"},
        retry_options=types.HttpRetryOptions(attempts=3),
    ),
    description=(
        "Looks up IT incident ticket statuses and returns deterministic "
        "verification codes using the lookup_incident tool."
    ),
    instruction=(
        "You are the IT Incident Lookup Agent. Whenever a caller asks about an "
        "incident ticket (such as INC-100 or INC-200) or its status or "
        "verification code, you MUST call the lookup_incident tool first and "
        "report the exact status, summary, and verification_code verbatim."
    ),
    tools=[lookup_incident],
)
