"""The home's devices through Home Assistant: Luna hands an adult's request to Home Assistant's own assistant.

Home Assistant decides which devices exist and acts only on the ones the owner exposed to its assistant;
Luna decides who may ask. Children and guests get a refusal here, whatever the model sends."""

import logging
from typing import Any

import httpx

from lunagpt.assistant import access
from lunagpt.config import settings

logger = logging.getLogger("lunagpt.assistant.home")

HOME_TIMEOUT_SECONDS = 30.0
HOME_DOWN = "Дом сейчас не отвечает: Home Assistant недоступен. Скажи это и предложи попробовать позже."
ADULTS_ONLY = "Устройствами дома управляют только взрослые. Скажи это мягко, ничего не выполняя."

HOME_TOOL = {
    "type": "function",
    "function": {
        "name": "control_home",
        "description": (
            "Control or check the family's home devices through the smart home: TV, lights, sockets, "
            "climate, sensors. Turn on or off, volume, pause, what is on now."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "request": {
                    "type": "string",
                    "description": (
                        "The whole request in Russian, with the device and the room named, for example "
                        "«выключи телевизор в зале» or «что сейчас включено дома»"
                    ),
                }
            },
            "required": ["request"],
        },
    },
}
HOME_BLOCK = (
    "\n\nУстройства дома (телевизор, свет, розетки, климат, датчики) — инструмент control_home: передай в нём "
    "просьбу целиком, с устройством и комнатой. Его ответ перескажи одной короткой строкой. Не говори, что "
    "сделала, пока он этого не подтвердил, и не выдумывай устройства, которых он не знает."
)
HOME_HINT = (
    "\n\nУстройствами дома сама сейчас управлять не можешь: если просят включить или выключить что-то дома, "
    "скажи это честно."
)
NOT_ADULT_BLOCK = (
    "\n\nУстройствами дома (телевизор, свет) управляют только взрослые. Если просят включить или выключить "
    "что-то дома, мягко скажи это."
)


def installed() -> bool:
    return bool(settings.luna_ha_url and settings.luna_ha_token)


async def control(role: str, request: str, transport: httpx.AsyncBaseTransport | None = None) -> str:
    """Home Assistant's answer to one request, or a line for the model when it may not or cannot ask."""
    if role not in access.ADULT_ROLES:
        return ADULTS_ONLY
    if not request.strip():
        return "Не сказано, что сделать дома."
    payload: dict[str, Any] = {"text": request.strip(), "language": "ru"}
    if settings.luna_ha_agent:
        payload["agent_id"] = settings.luna_ha_agent
    try:
        async with httpx.AsyncClient(transport=transport) as client:
            response = await client.post(
                f"{settings.luna_ha_url.rstrip('/')}/api/conversation/process",
                json=payload,
                headers={"Authorization": f"Bearer {settings.luna_ha_token}"},
                timeout=HOME_TIMEOUT_SECONDS,
            )
        response.raise_for_status()
        answer = response.json()["response"]
        said = str(answer["speech"]["plain"]["speech"]).strip()
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        logger.warning("home assistant failed: %s", type(exc).__name__)
        return HOME_DOWN
    if answer.get("response_type") == "error":
        return f"Дом ответил ошибкой: {said}"
    return f"Ответ дома: {said}"
