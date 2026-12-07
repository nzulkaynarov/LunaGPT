"""The gateway call behind «🏗 Проекты»: one model answers only through tools, so what comes back is
data Luna can show with buttons, check and store. The roles themselves (the planner, the engineer, the
checker, the photo reader) are where they are used: maker_desk, engineer, cad.photo.
"""

import json
import logging
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

import httpx

from lunagpt.assistant import llm
from lunagpt.cad.store import Project

logger = logging.getLogger("lunagpt.assistant.projects")

# One gateway call: model, messages, tools, metadata, max_tokens, timeout -> the assistant message.
CallFn = Callable[
    [str, list[dict[str, Any]], list[dict[str, Any]], dict[str, Any], int, float], Awaitable[dict[str, Any]]
]


def _tool(name: str, description: str, properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": properties, "required": required},
        },
    }


class ModelsDown(Exception):
    """No model gave a usable answer; the project keeps its place and the person may try again."""


async def gateway_call(
    model: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    metadata: dict[str, Any],
    max_tokens: int,
    timeout: float,
    on_cost: Callable[[float], None] | None = None,
) -> dict[str, Any]:
    payload = {
        "model": model,
        "messages": messages,
        "tools": tools,
        "tool_choice": "required",
        "metadata": metadata,
        "max_tokens": max_tokens,
    }
    async with httpx.AsyncClient() as client:
        message: dict[str, Any] = await llm._chat(client, payload, on_cost, timeout)
    return message


def metadata(member_id: int, role: str, project: Project | None, feature: str) -> dict[str, Any]:
    """One Langfuse session per project, so the cost and the path of a project can be read in one place."""
    return {
        "trace_id": str(uuid.uuid4()),
        "user_id": f"member:{member_id}",
        "session_id": f"project:{project.id}" if project is not None else f"luna:{member_id}",
        "source": "luna_assistant",
        "tags": ["client:luna-assistant", f"feature:{feature}", f"role:{role}"],
    }


def _first_call(message: dict[str, Any], names: set[str]) -> tuple[str, dict[str, Any]]:
    for call in message.get("tool_calls") or []:
        name = str(call["function"]["name"])
        raw = call["function"].get("arguments")
        arguments = raw if isinstance(raw, dict) else json.loads(raw or "{}")
        if name in names and isinstance(arguments, dict):
            return name, arguments
    raise ValueError("the model did not call a known tool")
