"""Luna's home control: adults' requests go to Home Assistant's assistant; children and guests are refused."""

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from lunagpt.assistant import home
from lunagpt.assistant.chat_context import ChatContext
from lunagpt.config import settings
from lunagpt.models import AssistantMember


@pytest.fixture
def ha(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "luna_ha_url", "http://ha.test/")
    monkeypatch.setattr(settings, "luna_ha_token", "token")
    monkeypatch.setattr(settings, "luna_ha_agent", "conversation.luna_fast")


def answering(seen: list[dict[str, Any]], speech: str, kind: str = "action_done") -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url == "http://ha.test/api/conversation/process"
        assert request.headers["Authorization"] == "Bearer token"
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"response": {"response_type": kind, "speech": {"plain": {"speech": speech}}}})

    return httpx.MockTransport(handler)


async def test_an_adults_request_goes_to_the_luna_agent_in_russian(ha: None) -> None:
    seen: list[dict[str, Any]] = []
    said = await home.control("adult", " выключи телевизор в зале ", answering(seen, "Телевизор выключен."))
    assert said == "Ответ дома: Телевизор выключен."
    assert seen == [{"text": "выключи телевизор в зале", "language": "ru", "agent_id": "conversation.luna_fast"}]


async def test_children_and_guests_are_refused_without_asking_the_home(ha: None) -> None:
    seen: list[dict[str, Any]] = []
    for role in ("kid", "guest"):
        assert await home.control(role, "выключи телевизор", answering(seen, "")) == home.ADULTS_ONLY
    assert seen == []


async def test_a_home_that_does_not_answer_or_fails_is_said_plainly(ha: None) -> None:
    down = httpx.MockTransport(lambda request: httpx.Response(502))
    assert await home.control("owner", "включи свет", down) == home.HOME_DOWN
    said = await home.control("owner", "включи свет", answering([], "Нет такого устройства.", "error"))
    assert said == "Дом ответил ошибкой: Нет такого устройства."
    assert await home.control("owner", "  ", down) == "Не сказано, что сделать дома."


def member(role: str) -> AssistantMember:
    return AssistantMember(telegram_id=7, name="Мама", role=role)


def context() -> ChatContext:
    return ChatContext(
        MagicMock(), reminders=MagicMock(), lists=MagicMock(names=AsyncMock(return_value=([], []))),
        school=MagicMock(), calendar=MagicMock(), stories=MagicMock(), phrases=MagicMock(),
    )  # fmt: skip


async def test_the_tool_is_offered_only_when_the_home_is_set_and_tells_each_role_its_part(
    ha: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    adult = {a.name: a for a in await context().actions(member("adult"))}["control_home"]
    assert adult.prompt == home.HOME_BLOCK and adult.hint == home.HOME_HINT
    kid = {a.name: a for a in await context().actions(member("kid"))}["control_home"]
    assert kid.prompt == home.NOT_ADULT_BLOCK
    assert await kid.run({"request": "выключи телевизор"}) == home.ADULTS_ONLY  # whatever the model sends

    monkeypatch.setattr(settings, "luna_ha_token", "")
    assert "control_home" not in {a.name for a in await context().actions(member("owner"))}


def test_help_names_the_home_only_for_adults_and_only_when_it_is_set(ha: None, monkeypatch: pytest.MonkeyPatch) -> None:
    from lunagpt.assistant import menu

    assert menu.HOME_LINE in menu.help_text("owner") and menu.HOME_LINE in menu.help_text("adult")
    assert menu.HOME_LINE not in menu.help_text("kid") and menu.HOME_LINE not in menu.help_text("guest")
    monkeypatch.setattr(settings, "luna_ha_url", "")
    assert menu.HOME_LINE not in menu.help_text("owner")
