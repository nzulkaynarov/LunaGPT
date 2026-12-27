"""The wall panel's copy of the family's shopping list in Home Assistant."""

import json
from datetime import datetime
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from lunagpt.assistant import wall_panel
from lunagpt.config import settings
from lunagpt.models import AssistantFamilyList, AssistantFamilyListItem, AssistantMember


@pytest.fixture
def ha(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "luna_ha_url", "http://ha.test/")
    monkeypatch.setattr(settings, "luna_ha_token", "token")
    monkeypatch.setattr(wall_panel, "CHECK_SECONDS", 0)


async def _lists(db_sessions: async_sessionmaker[AsyncSession]) -> None:
    async with db_sessions() as db:
        db.add(AssistantMember(telegram_id=2, name="Камила", role="adult"))
        await db.flush()
        family = AssistantFamilyList(name="Покупки")
        chores = AssistantFamilyList(name="Дела по дому")
        own = AssistantFamilyList(name="Покупки", owner_id=2)
        db.add_all([family, chores, own])
        await db.flush()
        db.add_all(
            [
                AssistantFamilyListItem(list_id=family.id, text="молоко"),
                AssistantFamilyListItem(list_id=family.id, text="хлеб", done_at=datetime.now().astimezone()),
                AssistantFamilyListItem(list_id=family.id, text="яйца"),
                AssistantFamilyListItem(list_id=chores.id, text="починить кран"),
                AssistantFamilyListItem(list_id=own.id, text="подарок"),
            ]
        )
        await db.commit()


def receiving(seen: list[dict[str, Any]], status: int = 200) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url == "http://ha.test/api/states/sensor.luna_shopping"
        assert request.headers["Authorization"] == "Bearer token"
        seen.append(json.loads(request.content))
        return httpx.Response(status, json={})

    return httpx.MockTransport(handler)


async def test_only_the_familys_open_shopping_lines_are_copied(db_sessions: async_sessionmaker[AsyncSession]) -> None:
    await _lists(db_sessions)
    state = await wall_panel.shopping(db_sessions)
    assert state["state"] == "2"
    assert state["attributes"]["items"] == ["молоко", "яйца"]


async def test_an_empty_or_missing_list_is_zero_not_an_error(db_sessions: async_sessionmaker[AsyncSession]) -> None:
    state = await wall_panel.shopping(db_sessions)
    assert state["state"] == "0" and state["attributes"]["items"] == []


async def test_the_copy_is_sent_once_while_nothing_changes(
    ha: None, db_sessions: async_sessionmaker[AsyncSession]
) -> None:
    await _lists(db_sessions)
    seen: list[dict[str, Any]] = []
    await wall_panel.mirror_shopping(db_sessions, receiving(seen), rounds=3)
    assert len(seen) == 1 and seen[0]["state"] == "2"


async def test_the_copy_is_sent_again_after_a_while_and_until_it_arrives(
    ha: None, db_sessions: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    await _lists(db_sessions)
    refused: list[dict[str, Any]] = []
    await wall_panel.mirror_shopping(db_sessions, receiving(refused, status=500), rounds=3)
    assert len(refused) == 3
    monkeypatch.setattr(wall_panel, "RESEND_SECONDS", 0)
    seen: list[dict[str, Any]] = []
    await wall_panel.mirror_shopping(db_sessions, receiving(seen), rounds=2)
    assert len(seen) == 2
