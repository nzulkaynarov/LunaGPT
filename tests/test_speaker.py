"""The speaker in the room: its own commands, and Luna's messages to it turned into speech."""

from typing import Any

import pytest
from aiogram import Bot
from aiogram.methods import DeleteMessage, EditMessageText, SendChatAction, SendMessage, SendVoice
from aiogram.methods.base import Response
from aiogram.types import BufferedInputFile, Message

from lunagpt.assistant import access, gateway
from lunagpt.speaker import commands
from lunagpt.speaker.relay import Relay, Said
from lunagpt.speaker.server import for_speech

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


async def _never(bot: Bot, method: Any) -> Response[Any]:
    raise AssertionError("a message to a device must not reach Telegram")


async def test_what_luna_sends_the_speaker_in_a_turn_is_kept_not_sent() -> None:
    relay = Relay()
    bot = Bot("123456:" + "A" * 35)
    async with relay.turn(DEVICE) as turn:
        thinking = (await relay(_never, bot, SendMessage(chat_id=DEVICE, text="Ищу в интернете…"))).result
        assert isinstance(thinking, Message)
        await relay(_never, bot, DeleteMessage(chat_id=DEVICE, message_id=thinking.message_id))
        reply = (await relay(_never, bot, SendMessage(chat_id=DEVICE, text="Черно"))).result
        assert isinstance(reply, Message)
        await relay(_never, bot, EditMessageText(chat_id=DEVICE, message_id=reply.message_id, text="Чернови"))
        await relay(_never, bot, EditMessageText(chat_id=DEVICE, message_id=reply.message_id, text="Ответ."))
        voice = BufferedInputFile(b"OggS-voice", "luna.ogg")
        await relay(_never, bot, SendVoice(chat_id=DEVICE, voice=voice))
        assert (await relay(_never, bot, SendChatAction(chat_id=DEVICE, action="typing"))).result is True
    kept = [(s.text, s.sound, s.deleted) for s in turn.said]
    assert kept == [("Ищу в интернете…", None, True), ("Ответ.", None, False), ("", b"OggS-voice", False)]
    await bot.session.close()


async def test_a_ring_outside_a_turn_goes_to_the_speaker_at_once_and_people_still_get_telegram() -> None:
    delivered: list[tuple[int, list[Said]]] = []

    async def deliver(device: int, said: list[Said]) -> None:
        delivered.append((device, said))

    sent: list[Any] = []

    async def telegram(bot: Bot, method: Any) -> Response[Any]:
        sent.append(method)
        return Response[Any](ok=True, result=True)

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
