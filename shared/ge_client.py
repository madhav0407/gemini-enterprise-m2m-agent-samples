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
    # Set when an A2A call returns a `task` instead of a `message`.
    task_id: str | None = None
    task_state: str | None = None


A2A_TASK_COMPLETED = "TASK_STATE_COMPLETED"


def _headers(access_token: str, project_id: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json",
        "X-Goog-User-Project": project_id,
    }


def list_agents(config: SampleConfig, access_token: str) -> tuple[int, Any]:
    """Lists all registered agents in the Gemini Enterprise app (v1alpha), following pagination.

    Admin-only: listing agents requires `discoveryengine.agents.manage` (for
    example, roles/discoveryengine.agentspaceAdmin). Runtime M2M callers that
    hold only roles/discoveryengine.user can't use it.
    """
    url = f"https://{config.api_host}/v1alpha/{config.assistant_path()}/agents"
    headers = _headers(access_token, config.project_id)
    all_agents: list[dict[str, Any]] = []
    page_token = ""

    while True:
        params = {"pageToken": page_token} if page_token else None
        resp = requests.get(url, headers=headers, params=params, timeout=60)
        body = _safe_json(resp)
        if resp.status_code != 200 or not isinstance(body, dict):
            return resp.status_code, body
        all_agents.extend(body.get("agents", []))
        page_token = body.get("nextPageToken", "")
        if not page_token:
            return 200, {"agents": all_agents}


def get_a2a_card(
    config: SampleConfig, access_token: str, agent_id: str
) -> tuple[int, Any]:
    """Fetches the A2A Agent Card for a registered agent (v1).

    For custom and Workflow Builder agents, GET .../a2a/v1/card requires
    `discoveryengine.agents.manage` or agent ownership, so runtime callers that
    hold only roles/discoveryengine.user get HTTP 403. They can skip the card
    and call message:send directly.
    """
    url = f"https://{config.api_host}/v1/{config.agent_path(agent_id)}/a2a/v1/card"
    resp = requests.get(
        url, headers=_headers(access_token, config.project_id), timeout=60
    )
    return resp.status_code, _safe_json(resp)


def _extract_parts_text(parts: list[Any]) -> str:
    texts: list[str] = []
    for part in parts:
        if not isinstance(part, dict):
            continue
        if isinstance(part.get("text"), str):
            texts.append(part["text"])
        elif isinstance(part.get("root"), dict) and isinstance(
            part["root"].get("text"), str
        ):
            texts.append(part["root"]["text"])
    return "".join(texts)


def _extract_a2a_payload_text_and_context(body: Any) -> tuple[str, str | None]:
    """Extracts text and contextId from either an A2A Message or Task payload."""
    if not isinstance(body, dict):
        return "", None

    msg = body.get("message")
    if isinstance(msg, dict):
        parts = msg.get("content") or msg.get("parts") or []
        return _extract_parts_text(parts).strip(), msg.get("contextId")

    task = body.get("task")
    if isinstance(task, dict):
        texts: list[str] = []
        for artifact in task.get("artifacts", []):
            if isinstance(artifact, dict):
                parts = artifact.get("parts") or artifact.get("content") or []
                texts.append(_extract_parts_text(parts))
        if not "".join(texts).strip():
            status_msg = task.get("status", {}).get("message", {})
            if isinstance(status_msg, dict):
                parts = status_msg.get("content") or status_msg.get("parts") or []
                texts.append(_extract_parts_text(parts))
        return "".join(texts).strip(), task.get("contextId")

    # Direct Message or Task fields at top-level (e.g. streamed event chunks)
    if "content" in body or "parts" in body:
        parts = body.get("content") or body.get("parts") or []
        return _extract_parts_text(parts).strip(), body.get("contextId")

    artifact = body.get("artifactUpdate", {}).get("artifact")
    if isinstance(artifact, dict):
        parts = artifact.get("parts") or artifact.get("content") or []
        return _extract_parts_text(parts).strip(), body.get("contextId")

    status_msg = body.get("statusUpdate", {}).get("status", {}).get("message")
    if isinstance(status_msg, dict):
        parts = status_msg.get("content") or status_msg.get("parts") or []
        return _extract_parts_text(parts).strip(), body.get("contextId")

    return "", body.get("contextId")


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

    if isinstance(body, dict) and "task" in body and not body.get("message"):
        return _result_from_task(resp.status_code, body)

    answer_text, resolved_context = _extract_a2a_payload_text_and_context(body)
    return ApiResult(
        status_code=resp.status_code,
        raw_body=body,
        answer_text=answer_text,
        session_or_context_id=resolved_context,
    )


def invoke_a2a_stream(
    config: SampleConfig,
    access_token: str,
    agent_id: str,
    prompt: str,
    context_id: str | None = None,
    message_id: str | None = None,
) -> ApiResult:
    """Streams a Gemini Enterprise agent response via the v1 A2A SSE proxy (message:stream)."""
    import json

    url = (
        f"https://{config.api_host}/v1/{config.agent_path(agent_id)}"
        "/a2a/v1/message:stream"
    )
    message: dict[str, Any] = {
        "messageId": message_id or f"msg-{uuid.uuid4().hex[:12]}",
        "role": "ROLE_USER",
        "content": [{"text": prompt}],
    }
    if context_id:
        message["contextId"] = context_id

    headers = _headers(access_token, config.project_id)
    headers["Accept"] = "text/event-stream"

    resp = requests.post(
        url,
        headers=headers,
        json={"message": message},
        stream=True,
        timeout=120,
    )
    if resp.status_code != 200:
        body = _safe_json(resp)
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

    events: list[Any] = []
    chunks_text: list[str] = []
    resolved_context: str | None = None
    raw_lines: list[str] = []

    for raw_line in resp.iter_lines(decode_unicode=True):
        if not raw_line:
            continue
        if isinstance(raw_line, bytes):
            raw_line = raw_line.decode("utf-8", errors="replace")
        raw_lines.append(raw_line)
        line = raw_line.strip()
        if line.startswith("data:"):
            data_str = line[len("data:") :].strip()
            if not data_str or data_str == "[DONE]":
                continue
            try:
                event_obj = json.loads(data_str)
            except ValueError:
                continue
            events.append(event_obj)
            payload = event_obj.get("result", event_obj) if isinstance(event_obj, dict) else event_obj
            text_piece, ctx = _extract_a2a_payload_text_and_context(payload)
            if text_piece:
                chunks_text.append(text_piece)
            if ctx:
                resolved_context = ctx

    # Fallback if endpoint returned a non-SSE JSON array or single JSON object.
    # The response body was already consumed by iter_lines(), so parse the
    # collected lines instead of calling resp.json() again.
    if not events:
        raw_text = "\n".join(raw_lines)
        try:
            body = json.loads(raw_text) if raw_text else []
        except ValueError:
            body = raw_text
        items = body if isinstance(body, list) else [body]
        for item in items:
            payload = item.get("result", item) if isinstance(item, dict) else item
            text_piece, ctx = _extract_a2a_payload_text_and_context(payload)
            if text_piece:
                chunks_text.append(text_piece)
            if ctx:
                resolved_context = ctx
        events = items

    return ApiResult(
        status_code=200,
        raw_body=events,
        answer_text="".join(chunks_text).strip(),
        session_or_context_id=resolved_context,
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
    """Calls Gemini Enterprise via :streamAssist and extracts non-thought reply text.

    Use streamAssist for Core Assistant, Deep Research, and Workflow Builder
    agents. It can't call custom ADK, A2A, or Dialogflow agents headlessly (they
    return "Confirmation is required to execute the agent."); call those with
    invoke_a2a_send instead.
    """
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


def _result_from_task(status_code: int, body: dict[str, Any]) -> ApiResult:
    """Builds an ApiResult from an A2A `task` response.

    Gemini Enterprise returns a `task` instead of a `message` when asynchronous
    task handling is enabled or when the agent pauses mid-turn (for example,
    TASK_STATE_INPUT_REQUIRED or TASK_STATE_AUTH_REQUIRED). This sample's
    message-only flow doesn't resume paused tasks, so anything other than a
    completed task is reported as an error.
    """
    task = body.get("task") or {}
    state = (task.get("status") or {}).get("state")
    # Artifact text, falling back to the status message text.
    text, context_id = _extract_a2a_payload_text_and_context(body)

    if state == A2A_TASK_COMPLETED:
        return ApiResult(
            status_code=status_code,
            raw_body=body,
            answer_text=text,
            session_or_context_id=context_id,
            task_id=task.get("id"),
            task_state=state,
        )

    detail = f": {text}" if text else ""
    return ApiResult(
        status_code=status_code,
        raw_body=body,
        session_or_context_id=context_id,
        error_message=(
            f"The agent returned task {task.get('id')} in state {state}{detail}. "
            "This sample handles only completed responses."
        ),
        task_id=task.get("id"),
        task_state=state,
    )


def _safe_json(resp: requests.Response) -> Any:
    try:
        return resp.json()
    except ValueError:
        return resp.text
