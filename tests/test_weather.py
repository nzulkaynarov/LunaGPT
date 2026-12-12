"""The chat's weather: the numbers come from Open-Meteo, for the named city or the person's own."""

from typing import Any

import httpx
import pytest

from lunagpt.assistant import brief
from lunagpt.assistant.chat_context import weather_for
from lunagpt.models import AssistantMember


@pytest.mark.asyncio
async def test_the_outlook_has_the_weather_now_and_each_day() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["forecast_days"] == "2"
        assert request.url.params["wind_speed_unit"] == "ms"
        current = {"temperature_2m": -0.6, "apparent_temperature": -4.2, "weather_code": 71, "wind_speed_10m": 3.4}
        daily = {
            "time": ["2026-12-13", "2026-12-14"],
            "temperature_2m_min": [-2.0, 1.4],
            "temperature_2m_max": [3.6, 8.0],
            "precipitation_probability_max": [70, None],
            "weather_code": [73, 1],
        }
        return httpx.Response(200, json={"current": current, "daily": daily})

    text = await brief.outlook(41.3, 69.2, 2, httpx.MockTransport(handler))
    assert text == (
        "Сейчас -1°, ощущается как -4°, небольшой снег, ветер 3 м/с.\n"
        "Воскресенье, 13 декабря: от -2° до 4°, снег, вероятность осадков 70%.\n"
        "Понедельник, 14 декабря: от 1° до 8°, в основном ясно."
    )
    assert await brief.outlook(1.0, 1.0, 3, httpx.MockTransport(lambda request: httpx.Response(500))) is None


@pytest.mark.asyncio
async def test_the_weather_is_for_the_named_city_or_the_persons_own(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[tuple[float, float, int]] = []

    async def outlook(lat: float, lon: float, days: int = 3, transport: Any = None) -> str:
        asked.append((lat, lon, days))
        return "Сейчас 5°."

    async def find_city(name: str, transport: Any = None) -> brief.Place | None:
        return brief.Place("Самарканд", 39.6, 66.9) if name == "Самарканд" else None

    monkeypatch.setattr(brief, "outlook", outlook)
    monkeypatch.setattr(brief, "find_city", find_city)
    home = AssistantMember(telegram_id=-101, name="Колонка", role="adult")
    home.brief_city, home.brief_lat, home.brief_lon = "Ташкент", 41.3, 69.2

    assert await weather_for(home, "") == "Погода, Ташкент:\nСейчас 5°."
    assert await weather_for(home, "Самарканд", 2) == "Погода, Самарканд:\nСейчас 5°."
    assert asked == [(41.3, 69.2, 3), (39.6, 66.9, 2)]
    assert "не найден" in await weather_for(home, "Нигдебург")
    assert "не задан" in await weather_for(AssistantMember(telegram_id=1, name="Гость", role="guest"), "")
