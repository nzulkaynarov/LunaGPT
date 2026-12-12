"""The speaker in the room: its own commands, and Luna's messages to it turned into speech."""

import math
from array import array
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram import Bot
from aiogram.methods import SendMessage
from aiogram.methods.base import Response
from aiogram.types import BufferedInputFile, Message

from lunagpt.assistant import access, gateway, llm, speech
from lunagpt.assistant.llm import ReplyOptions
from lunagpt.assistant.telegram import send_model_reply
from lunagpt.speaker import commands
from lunagpt.speaker.relay import Relay, Said
from lunagpt.speaker.server import PART_CHARS, for_speech, parts_of

DEVICE = -101


@pytest.mark.parametrize(
    ("said", "action", "value"),
    [
        ("Стоп.", "stop", ""),
        ("Луна, стоп", "stop", ""),
        ("выключи музыку", "stop", ""),
        ("Включи музыку", "music", commands.DEFAULT_MUSIC),
        ("включи музыку для сна, пожалуйста", "music", "музыка для сна"),
        ("Поставь Queen", "music", "queen"),
        ("Включи песню Bohemian Rhapsody", "music", "bohemian rhapsody"),
        ("Сделай погромче", "louder", ""),
        ("тише ещё", "quieter", ""),
        ("Громкость 5", "volume", "5"),
        ("громкость 40", "volume", "10"),
        ("Что сейчас играет?", "playing", ""),
        ("следующая песня", "next", ""),
        ("пауза", "pause", ""),
        ("продолжай", "resume", ""),
        ("поставь таймер на 5 минут", "luna", "напомни через 5 минут, что таймер закончился"),
    ],
)
def test_the_speakers_own_commands_are_understood_without_a_model(said: str, action: str, value: str) -> None:
    assert commands.parse(said) == commands.Command(action, value)


@pytest.mark.parametrize(
    "said",
    ["поставь будильник на 7 утра", "включи новости", "какая погода", "включи свет", "напомни купить хлеб"],
)
def test_everything_else_is_a_question_for_luna(said: str) -> None:
    assert commands.parse(said) is None


def test_a_bare_name_is_a_call_not_a_request() -> None:
    assert commands.is_only_name("Луна?") and commands.is_only_name("луна, пожалуйста")
    assert not commands.is_only_name("Луна, который час")


def test_a_message_is_said_without_pictures_markup_or_links() -> None:
    text = "🔔 **Напомню** завтра в 9:00: позвонить маме\nПодробнее: https://example.com\n✖ Отменить"
    assert for_speech(text) == "Напомню завтра в 9:00: позвонить маме. Подробнее. Отменить"


async def test_what_luna_sends_the_speaker_in_a_turn_is_kept_not_sent() -> None:
    """Through the bot itself, as Luna sends: the answer comes back as a Message and nothing reaches Telegram."""
    relay = Relay()
    bot = Bot("123456:" + "A" * 35)
    bot.session.middleware(relay)
    async with relay.turn(DEVICE) as turn:
        thinking = await bot.send_message(DEVICE, "Ищу в интернете…")
        assert isinstance(thinking, Message) and thinking.chat.id == DEVICE
        assert await bot.delete_message(DEVICE, thinking.message_id) is True
        reply = await bot.send_message(DEVICE, "Черно")
        await bot.edit_message_text("Чернови", chat_id=DEVICE, message_id=reply.message_id)
        await bot.edit_message_text("Ответ.", chat_id=DEVICE, message_id=reply.message_id)
        await bot.send_voice(DEVICE, BufferedInputFile(b"OggS-voice", "luna.ogg"))
        rich = await send_model_reply(bot, DEVICE, "**Плюс пять**, вечером дождь.")
        assert rich and rich[0] > 0
        assert await bot.send_chat_action(DEVICE, "typing") is True
    kept = [(s.text, s.sound, s.deleted) for s in turn.said]
    assert kept == [
        ("Ищу в интернете…", None, True),
        ("Ответ.", None, False),
        ("", b"OggS-voice", False),
        ("**Плюс пять**, вечером дождь.", None, False),
    ]
    await bot.session.close()


async def test_a_ring_outside_a_turn_goes_to_the_speaker_at_once_and_people_still_get_telegram() -> None:
    delivered: list[tuple[int, list[Said]]] = []

    async def deliver(device: int, said: list[Said]) -> None:
        delivered.append((device, said))

    sent: list[Any] = []

    async def telegram(bot: Bot, method: Any) -> Response[Any]:
        sent.append(method)
        return cast(Response[Any], True)

    relay = Relay(deliver)
    bot = Bot("123456:" + "A" * 35)
    await relay(telegram, bot, SendMessage(chat_id=DEVICE, text="🔔 Выключить плиту"))
    await relay(telegram, bot, SendMessage(chat_id=545, text="🔔 Позвонить маме"))
    assert [(device, [s.text for s in said]) for device, said in delivered] == [(DEVICE, ["🔔 Выключить плиту"])]
    assert [m.chat_id for m in sent] == [545]
    await bot.session.close()


def test_the_speaker_is_a_device_and_people_are_not() -> None:
    assert access.is_device(DEVICE) and not access.is_device(545165237)


def test_a_turn_can_spend_from_the_speakers_own_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("lunagpt.assistant.gateway.settings.litellm_assistant_key", "family")
    assert gateway.key() == "family"
    with gateway.using("speaker"):
        assert gateway.key() == "speaker"
    assert gateway.key() == "family"


def test_an_answer_is_voiced_first_sentence_alone_then_in_short_parts() -> None:
    text = "Сегодня плюс пять. " + "Вечером дождь, ветер слабый, зонт пригодится. " * 12
    parts = parts_of(text.strip())
    assert parts[0] == "Сегодня плюс пять."
    assert " ".join(parts) == text.strip()
    assert all(len(part) <= PART_CHARS + 60 for part in parts)
    assert parts_of("") == []


def test_the_speaker_asks_the_model_for_a_short_answer() -> None:
    assert ReplyOptions(spoken=True, device=True).device
    assert "одним-двумя короткими" in llm.SPEAKER_BLOCK


@pytest.mark.asyncio
async def test_the_speaker_hears_and_speaks_with_the_quicker_models_first(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []

    async def chat(_client: Any, payload: dict[str, Any], *_args: Any) -> dict[str, Any]:
        asked.append(payload["model"])
        return {"content": "какая погода"}

    monkeypatch.setattr(llm, "_chat", chat)
    pcm = array("h", (int(8000 * math.sin(i * 0.05)) for i in range(16_000))).tobytes()
    assert await llm.transcribe_pcm("adult", -101, pcm, cloud_first=True) == "какая погода"
    assert asked == [llm.VOICE_CLOUD_MODEL]
    assert speech.FAST_VOICE_MODELS[0] == "luna-voice-lite"
    assert set(speech.FAST_VOICE_MODELS) == set(speech.VOICE_MODELS)  # the same two, only the order differs


class _Ears:
    def __init__(self) -> None:
        self.fed: list[bytes] = []
        self.opened = 0

    def feed(self, pcm: bytes) -> None:
        self.fed.append(pcm)

    def take_wake(self) -> bool:
        return False

    def open(self, seconds: float = 0) -> None:
        self.opened += 1


def _speaker(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, list[dict[str, Any]], list[list[Said]]]:
    from lunagpt.speaker import server

    speaker: Any = server.Speaker(
        MagicMock(), MagicMock(), MagicMock(), Relay(), token="t", key="k", model_path="/nowhere"
    )
    sent: list[dict[str, Any]] = []
    said: list[list[Said]] = []

    async def send(message: dict[str, Any], sound: bytes | None = None) -> None:
        sent.append(message)

    async def say(items: list[Said]) -> None:
        said.append(items)

    monkeypatch.setattr(speaker, "_send", send)
    monkeypatch.setattr(speaker, "_say", say)
    speaker._ears = _Ears()
    return speaker, sent, said


@pytest.mark.asyncio
async def test_the_chime_is_not_heard_as_the_request(monkeypatch: pytest.MonkeyPatch) -> None:
    speaker, sent, _ = _speaker(monkeypatch)
    await speaker._chime({"type": "listen"})
    await speaker._hear(b"\x10\x20" * 1600)
    assert sent == [{"type": "listen"}] and speaker._ears.fed == [bytes(3200)]
    speaker._quiet_until = 0.0
    await speaker._hear(b"\x10\x20" * 1600)
    assert speaker._ears.fed[-1] == b"\x10\x20" * 1600


@pytest.mark.asyncio
async def test_a_request_without_words_is_asked_again_aloud(monkeypatch: pytest.MonkeyPatch) -> None:
    from lunagpt.speaker import server
    from lunagpt.speaker.ears import Heard

    speaker, sent, said = _speaker(monkeypatch)
    monkeypatch.setattr(server, "transcribe_pcm", AsyncMock(return_value=""))
    await speaker._serve(Heard(b"\x01\x02" * 8000, woke=True))
    assert [item.text for item in said[0]] == [server.NOT_HEARD] and speaker._follow_up
    monkeypatch.setattr(server, "transcribe_pcm", AsyncMock(return_value="Луна"))
    await speaker._serve(Heard(b"\x01\x02" * 8000, woke=True))
    assert sent[-1] == {"type": "listen"} and speaker._ears.opened == 1


def test_a_model_repeating_its_instructions_is_not_a_transcript() -> None:
    assert not llm._is_transcript("Follow these specific instructions for formatting the answer: Only output")
    assert not llm._is_transcript("00:01") and not llm._is_transcript("77501")
    assert llm._is_transcript("сколько будет 7 на 8")
