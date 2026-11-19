"""Lightweight HTTP helpers for invoking Gemini Enterprise Agent APIs."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
import uuid

import requests

from shared.config import SampleConfig


@dataclass
class ApiResult:
    status_code: int
    raw_body: Any
    answer_text: str = ""
    session_or_context_id: str | None = None
    error_message: str | None = None


def _headers(access_token: str, project_id: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json",
        "X-Goog-User-Project": project_id,
    }


def list_agents(config: SampleConfig, access_token: str) -> tuple[int, Any]:
    """Lists registered agents in the Gemini Enterprise app (v1alpha)."""
    url = f"https://{config.api_host}/v1alpha/{config.assistant_path()}/agents"
    resp = requests.get(
        url, headers=_headers(access_token, config.project_id), timeout=60
    )
    return resp.status_code, _safe_json(resp)


def get_a2a_card(
    config: SampleConfig, access_token: str, agent_id: str
) -> tuple[int, Any]:
    """Fetches the A2A Agent Card for a registered agent (v1)."""
    url = f"https://{config.api_host}/v1/{config.agent_path(agent_id)}/a2a/v1/card"
    resp = requests.get(
        url, headers=_headers(access_token, config.project_id), timeout=60
    )
    return resp.status_code, _safe_json(resp)


def invoke_a2a_send(
    config: SampleConfig,
    access_token: str,
    agent_id: str,
    prompt: str,
    context_id: str | None = None,
    message_id: str | None = None,
) -> ApiResult:
    """Calls a Gemini Enterprise agent via the public v1 A2A proxy (message:send)."""
    url = (
        f"https://{config.api_host}/v1/{config.agent_path(agent_id)}"
        "/a2a/v1/message:send"
    )
    message: dict[str, Any] = {
        "messageId": message_id or f"msg-{uuid.uuid4().hex[:12]}",
        "role": "ROLE_USER",
        "content": [{"text": prompt}],
    }
    if context_id:
        message["contextId"] = context_id

    resp = requests.post(
        url,
        headers=_headers(access_token, config.project_id),
        json={"message": message},
        timeout=120,
    )
    body = _safe_json(resp)
    if resp.status_code != 200:
        err_msg = (
            body.get("error", {}).get("message")
            if isinstance(body, dict)
            else str(body)
        )
        return ApiResult(
            status_code=resp.status_code,
            raw_body=body,
            error_message=err_msg,
        )

    msg = body.get("message", {}) if isinstance(body, dict) else {}
    answer_text = "".join(
        part.get("text", "") for part in msg.get("content", [])
    ).strip()
    return ApiResult(
        status_code=resp.status_code,
        raw_body=body,
        answer_text=answer_text,
        session_or_context_id=msg.get("contextId"),
    )


def invoke_stream_assist(
    config: SampleConfig,
    access_token: str,
    prompt: str,
    agent_id: str | None = None,
    session: str | None = None,
    api_version: str = "v1",
    answer_generation_mode: str | None = None,
) -> ApiResult:
    """Calls Gemini Enterprise via :streamAssist and extracts non-thought reply text."""
    url = (
        f"https://{config.api_host}/{api_version}/{config.assistant_path()}"
        ":streamAssist"
    )
    payload: dict[str, Any] = {"query": {"text": prompt}}
    if session:
        payload["session"] = session
    if agent_id:
        payload["agentsSpec"] = {"agentSpecs": [{"agentId": agent_id}]}
    if answer_generation_mode:
        payload["answerGenerationMode"] = answer_generation_mode

    resp = requests.post(
        url,
        headers=_headers(access_token, config.project_id),
        json=payload,
        timeout=120,
    )
    body = _safe_json(resp)
    if resp.status_code != 200:
        err_msg = (
            body.get("error", {}).get("message")
            if isinstance(body, dict)
            else str(body)
        )
        return ApiResult(
            status_code=resp.status_code,
            raw_body=body,
            error_message=err_msg,
        )

    chunks = body if isinstance(body, list) else [body]
    texts: list[str] = []
    session_name: str | None = None
    for chunk in chunks:
        if not isinstance(chunk, dict):
            continue
        if "error" in chunk:
            return ApiResult(
                status_code=resp.status_code,
                raw_body=body,
                error_message=chunk["error"].get("message"),
            )
        for reply in chunk.get("answer", {}).get("replies", []):
            content = reply.get("groundedContent", {}).get("content", {})
            if not content.get("thought", False) and content.get("text"):
                texts.append(content["text"])
        if chunk.get("sessionInfo", {}).get("session"):
            session_name = chunk["sessionInfo"]["session"]

    return ApiResult(
        status_code=resp.status_code,
        raw_body=body,
        answer_text="".join(texts).strip(),
        session_or_context_id=session_name,
    )


def _safe_json(resp: requests.Response) -> Any:
    try:
        return resp.json()
    except ValueError:
        return resp.text
