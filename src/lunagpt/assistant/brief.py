"""Morning brief: the day, the weather in the person's city and today's reminders, sent first by Luna.

Weather comes from Open-Meteo (free, no key, only the city's coordinates leave the house), not
from a model, so the numbers are the forecast's and not a paraphrase of a search snippet."""

import logging
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

import httpx

from lunagpt.assistant.telegram import Rich, esc, rich_table

logger = logging.getLogger("lunagpt.assistant.brief")

GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
HTTP_TIMEOUT = 10.0
BRIEF_TIMES = ("06:30", "07:00", "07:30", "08:00", "09:00")
# A brief later than this after its time is stale: the PC was off in the morning.
LATE_LIMIT_HOURS = 3
MONTHS = (
    "января",
    "февраля",
    "марта",
    "апреля",
    "мая",
    "июня",
    "июля",
    "августа",
    "сентября",
    "октября",
    "ноября",
    "декабря",
)
DAY_NAMES = ("понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье")
# WMO weather interpretation codes, as documented by Open-Meteo.
WEATHER = {
    0: "ясно ☀️",
    1: "в основном ясно 🌤",
    2: "переменная облачность ⛅",
    3: "пасмурно ☁️",
    45: "туман 🌫",
    48: "изморозь 🌫",
    51: "морось 🌦",
    53: "морось 🌦",
    55: "сильная морось 🌧",
    56: "ледяная морось 🌧",
    57: "ледяная морось 🌧",
    61: "небольшой дождь 🌦",
    63: "дождь 🌧",
    65: "сильный дождь 🌧",
    66: "ледяной дождь 🌧",
    67: "ледяной дождь 🌧",
    71: "небольшой снег 🌨",
    73: "снег 🌨",
    75: "сильный снег ❄️",
    77: "снежная крупа 🌨",
    80: "ливни 🌦",
    81: "ливни 🌧",
    82: "сильные ливни ⛈",
    85: "снегопад 🌨",
    86: "сильный снегопад ❄️",
    95: "гроза ⛈",
    96: "гроза с градом ⛈",
    99: "гроза с градом ⛈",
}


@dataclass(frozen=True)
class Place:
    name: str
    lat: float
    lon: float


@dataclass(frozen=True)
class Forecast:
    low: float
    high: float
    rain_chance: int | None
    code: int


async def find_city(name: str, transport: httpx.AsyncBaseTransport | None = None) -> Place | None:
    """The best match for a city name, or None when there is none or the service is down."""
    params: dict[str, str | int] = {"name": name.strip()[:100], "count": 1, "language": "ru", "format": "json"}
    try:
        async with httpx.AsyncClient(transport=transport) as http:
            response = await http.get(GEOCODE_URL, params=params, timeout=HTTP_TIMEOUT)
            response.raise_for_status()
            results = response.json().get("results") or []
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("city lookup failed: %s", type(exc).__name__)
        return None
    if not results:
        return None
    first = results[0]
    return Place(str(first["name"]), float(first["latitude"]), float(first["longitude"]))


async def forecast(lat: float, lon: float, transport: httpx.AsyncBaseTransport | None = None) -> Forecast | None:
    params: dict[str, str | float | int] = {
        "latitude": lat,
        "longitude": lon,
        "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max,weather_code",
        "timezone": "auto",
        "forecast_days": 1,
    }
    try:
        async with httpx.AsyncClient(transport=transport) as http:
            response = await http.get(FORECAST_URL, params=params, timeout=HTTP_TIMEOUT)
            response.raise_for_status()
            daily = response.json()["daily"]
        chance = daily["precipitation_probability_max"][0]
        return Forecast(
            low=float(daily["temperature_2m_min"][0]),
            high=float(daily["temperature_2m_max"][0]),
            rain_chance=None if chance is None else int(chance),
            code=int(daily["weather_code"][0]),
        )
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
        logger.warning("forecast failed: %s", type(exc).__name__)
        return None


async def outlook(
    lat: float, lon: float, days: int = 3, transport: httpx.AsyncBaseTransport | None = None
) -> str | None:
    """The weather now and for the next days, as lines for the chat model; None when the service is down."""
    params: dict[str, str | float | int] = {
        "latitude": lat,
        "longitude": lon,
        "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m",
        "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max,weather_code",
        "wind_speed_unit": "ms",
        "timezone": "auto",
        "forecast_days": max(1, min(days, 7)),
    }
    try:
        async with httpx.AsyncClient(transport=transport) as http:
            response = await http.get(FORECAST_URL, params=params, timeout=HTTP_TIMEOUT)
            response.raise_for_status()
            data = response.json()
        now, daily = data["current"], data["daily"]
        lines = [
            f"Сейчас {round(now['temperature_2m'])}°, ощущается как {round(now['apparent_temperature'])}°, "
            f"{_sky(now['weather_code'])}, ветер {round(now['wind_speed_10m'])} м/с."
        ]
        for i, day in enumerate(daily["time"]):
            when = date.fromisoformat(day)
            chance = daily["precipitation_probability_max"][i]
            rain = "" if chance is None else f", вероятность осадков {int(chance)}%"
            lines.append(
                f"{DAY_NAMES[when.weekday()].capitalize()}, {when.day} {MONTHS[when.month - 1]}: "
                f"от {round(daily['temperature_2m_min'][i])}° до {round(daily['temperature_2m_max'][i])}°, "
                f"{_sky(daily['weather_code'][i])}{rain}."
            )
        return "\n".join(lines)
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
        logger.warning("weather outlook failed: %s", type(exc).__name__)
        return None


async def current(lat: float, lon: float, transport: httpx.AsyncBaseTransport | None = None) -> str | None:
    """The weather this minute in a few words, for a screen: «4°, переменная облачность»."""
    params: dict[str, str | float] = {"latitude": lat, "longitude": lon, "current": "temperature_2m,weather_code"}
    try:
        async with httpx.AsyncClient(transport=transport) as http:
            response = await http.get(FORECAST_URL, params=params, timeout=HTTP_TIMEOUT)
            response.raise_for_status()
            now = response.json()["current"]
        return f"{round(now['temperature_2m'])}°, {_sky(now['weather_code'])}"
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        logger.warning("current weather failed: %s", type(exc).__name__)
        return None


def _sky(code: Any) -> str:
    """The sky in words, without the emoji that ends each description."""
    return WEATHER.get(int(code), "").rsplit(" ", 1)[0] or "без описания"


def weather_line(city: str, weather: Forecast) -> str:
    sky = WEATHER.get(weather.code, "")
    line = f"🌡 {city}: от {round(weather.low)}° до {round(weather.high)}°"
    if sky:
        line += f", {sky}"
    if weather.rain_chance is not None and weather.rain_chance >= 30:
        line += f". Осадки {weather.rain_chance}%, возьми зонт ☂️"
    return line + "."


def date_line(day: date) -> str:
    return f"Сегодня {DAY_NAMES[day.weekday()]}, {day.day} {MONTHS[day.month - 1]}."


def compose(
    name: str, day: date, weather: str | None, today: list[tuple[datetime, str]], extra: list[str] | None = None
) -> str:
    """The brief as a rich screen; `today` holds this day's reminders as (local time, text), `extra` the lessons
    and tasks."""
    parts = [f"<h3>☀️ Доброе утро, {esc(name)}!</h3>", f"<p>{esc(date_line(day))}</p>"]
    if weather:
        parts.append(f"<p>{esc(weather)}</p>")
    parts += [f"<p>{esc(line)}</p>" for line in extra or []]
    if today:
        rows = [(f"{moment:%H:%M}", text or "напоминание") for moment, text in today]
        parts.append(rich_table(rows, caption="🔔 Сегодня"))
    else:
        parts.append("<p>Напоминаний на сегодня нет. Скажи «напомни…», и я напомню.</p>")
    screen: str = Rich("".join(parts))
    return screen


def is_due(brief_time: str | None, sent_on: date | None, now: datetime) -> bool:
    """Whether the brief should go out now: its time has come today, it was not sent, and it is not stale."""
    if not brief_time or sent_on == now.date():
        return False
    hour, minute = (int(part) for part in brief_time.split(":"))
    planned = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return planned <= now and (now - planned).total_seconds() < LATE_LIMIT_HOURS * 3600
