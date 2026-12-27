"""What the family's wall panel shows from Luna: the family's shopping list, copied into Home Assistant.

Luna stays the only place where the list changes. The open lines are set as the state of one Home Assistant
sensor, which the panel reads. Home Assistant forgets a state set from outside when it restarts, so the
copy is sent again every couple of minutes even when nothing changed; an unchanged state costs it nothing."""

import asyncio
import logging
import time
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from lunagpt.assistant import lists
from lunagpt.config import settings
from lunagpt.models import AssistantFamilyList, AssistantFamilyListItem

logger = logging.getLogger("lunagpt.assistant.wall_panel")

SHOPPING_ENTITY = "sensor.luna_shopping"
CHECK_SECONDS = 30.0
RESEND_SECONDS = 120.0
MAX_LINES = 40
TIMEOUT_SECONDS = 10.0


async def shopping(sessions: async_sessionmaker[AsyncSession]) -> dict[str, Any]:
    """The family's open shopping lines as a Home Assistant state: how many, and the lines themselves."""
    async with sessions() as db:
        rows = await db.scalars(
            select(AssistantFamilyListItem.text)
            .join(AssistantFamilyList, AssistantFamilyList.id == AssistantFamilyListItem.list_id)
            .where(
                AssistantFamilyList.owner_id.is_(None),
                AssistantFamilyList.name == lists.SHOPPING,
                AssistantFamilyListItem.done_at.is_(None),
            )
            .order_by(AssistantFamilyListItem.id)
        )
        lines = list(rows)
    return {
        "state": str(len(lines)),
        "attributes": {"items": lines[:MAX_LINES], "friendly_name": "Луна: покупки", "icon": "mdi:cart-outline"},
    }


async def send(state: dict[str, Any], transport: httpx.AsyncBaseTransport | None = None) -> bool:
    try:
        async with httpx.AsyncClient(transport=transport) as client:
            response = await client.post(
                f"{settings.luna_ha_url.rstrip('/')}/api/states/{SHOPPING_ENTITY}",
                json=state,
                headers={"Authorization": f"Bearer {settings.luna_ha_token}"},
                timeout=TIMEOUT_SECONDS,
            )
        response.raise_for_status()
    except httpx.HTTPError as exc:
        logger.warning("the shopping list did not reach home assistant: %s", type(exc).__name__)
        return False
    return True


async def mirror_shopping(
    sessions: async_sessionmaker[AsyncSession],
    transport: httpx.AsyncBaseTransport | None = None,
    rounds: int | None = None,
) -> None:
    """Keep Home Assistant's copy of the shopping list current; `rounds` ends the loop in tests."""
    sent: dict[str, Any] | None = None
    sent_at = 0.0
    while rounds is None or rounds > 0:
        state = await shopping(sessions)
        due = state != sent or time.monotonic() - sent_at >= RESEND_SECONDS
        if due and await send(state, transport):
            sent, sent_at = state, time.monotonic()
        if rounds is not None:
            rounds -= 1
        await asyncio.sleep(CHECK_SECONDS)
