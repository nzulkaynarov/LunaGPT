"""The speaker in the room: its own commands, and Luna's messages to it turned into speech."""

import asyncio
import contextlib
import json
import math
from array import array
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram import Bot
from aiogram.methods import SendMessage
from aiogram.methods.base import Response
from aiogram.types import BufferedInputFile, Message

from lunagpt.assistant import access, audio, gateway, llm, speech
from lunagpt.assistant.llm import ReplyOptions
from lunagpt.assistant.telegram import send_model_reply
from lunagpt.speaker import commands
from lunagpt.speaker.ears import Ears, Heard, louder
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
        self.resets = 0
        self.wakes: list[bool] = []
        self.chimes: list[bool] = []

    def feed(self, pcm: bytes) -> None:
        self.fed.append(pcm)

    def take_wake(self) -> bool:
        return self.wakes.pop(0) if self.wakes else False

    def take_chime(self) -> bool:
        return self.chimes.pop(0) if self.chimes else False

    def open(self, seconds: float = 0) -> None:
        self.opened += 1

    def reset(self) -> None:
        self.resets += 1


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
async def test_a_chime_is_asked_for_only_when_the_name_came_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    """The phone silences its microphone while its chime plays: a chime over a request being said would cut it."""
    speaker, sent, _ = _speaker(monkeypatch)
    speaker._ears.wakes = [True, False, False]
    speaker._ears.chimes = [False, False, True]
    sound = b"\x10\x20" * 1600
    for _ in range(3):
        await speaker._hear(sound)
    assert sent == [{"type": "wake", "chime": False}, {"type": "listen"}]
    assert speaker._ears.fed == [sound] * 3  # the server no longer blanks anything itself


@pytest.mark.asyncio
async def test_a_pause_between_two_pieces_of_her_answer_is_not_its_end(monkeypatch: pytest.MonkeyPatch) -> None:
    """Her question opens listening without the name only once all of the answer has played."""
    speaker, _, _ = _speaker(monkeypatch)
    speaker._follow_up = True
    speaker._replying = True  # the second piece is still being voiced
    speaker._state({"type": "state", "speaking": True})
    speaker._state({"type": "state", "speaking": False})
    await speaker._hear(b"\x10\x20" * 1600)
    assert speaker._ears.opened == 0 and speaker._follow_up and speaker._ears.fed == []
    speaker._replying = False
    speaker._state({"type": "state", "speaking": True})
    speaker._state({"type": "state", "speaking": False})
    assert speaker._ears.opened == 1 and not speaker._follow_up and speaker._ears.resets == 2


@pytest.mark.asyncio
async def test_a_request_without_words_is_asked_again_aloud(monkeypatch: pytest.MonkeyPatch) -> None:
    from lunagpt.speaker import server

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


class _Recognizer:
    """Vosk, scripted: it ends a phrase with the given words on the next piece of sound."""

    def __init__(self) -> None:
        self.words: list[dict[str, Any]] = []

    def AcceptWaveform(self, _pcm: bytes) -> bool:  # noqa: N802 - Vosk's name
        return bool(self.words)

    def Result(self) -> str:  # noqa: N802 - Vosk's name
        words, self.words = self.words, []
        return json.dumps({"result": words})


def _word(word: str, start: float, end: float, conf: float = 1.0) -> dict[str, Any]:
    return {"word": word, "start": start, "end": end, "conf": conf}


def _ears(monkeypatch: pytest.MonkeyPatch) -> tuple[Ears, _Recognizer]:
    recognizer = _Recognizer()
    monkeypatch.setattr(Ears, "_new_recognizer", lambda self: recognizer)
    return Ears(None), recognizer


class _Vad:
    """webrtcvad, scripted: a voice wherever the test says there is one."""

    def __init__(self) -> None:
        self.speech = False

    def is_speech(self, _frame: bytes, _rate: int) -> bool:
        return self.speech


def _voiced(monkeypatch: pytest.MonkeyPatch) -> tuple[Ears, _Recognizer, _Vad]:
    ears, recognizer = _ears(monkeypatch)
    vad = _Vad()
    ears._vad = vad
    return ears, recognizer, vad


def _quiet(ears: Ears, seconds: float) -> Heard | None:
    heard = None
    for _ in range(round(seconds / 0.1)):
        heard = heard or ears.feed(bytes(3200))
    return heard


def test_a_quick_word_after_the_name_is_the_request_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    ears, recognizer = _ears(monkeypatch)
    assert _quiet(ears, 1.5) is None
    recognizer.words = [_word("луна", 0.2, 0.6), _word("стоп", 0.8, 1.1)]
    heard = _quiet(ears, 0.5)
    assert heard == Heard(b"", True, "стоп") and ears.take_wake()
    assert commands.parse(heard.text) == commands.Command("stop")


def test_quick_words_with_more_said_are_transcribed(monkeypatch: pytest.MonkeyPatch) -> None:
    ears, recognizer = _ears(monkeypatch)
    _quiet(ears, 3.0)
    # «Луна, дальше расскажи про космос»: Vosk ended the phrase at the comma, the voice went on
    recognizer.words = [_word("луна", 0.2, 0.6), _word("дальше", 0.8, 1.2)]
    ears._last_voice = 2.6
    heard = _quiet(ears, 2.0)
    assert heard is not None and heard.text == "" and heard.woke and heard.sound
    # a word that is not a quick one beside it
    at = ears.now
    recognizer.words = [
        _word("луна", at - 1.2, at - 0.9),
        _word("стоп", at - 0.8, at - 0.5),
        _word("[unk]", at - 0.5, at),
    ]
    heard = _quiet(ears, 2.0)
    assert heard is not None and heard.text == ""
    # a quick word heard unclearly
    at = ears.now
    recognizer.words = [_word("луна", at - 0.9, at - 0.6), _word("тише", at - 0.5, at - 0.2, conf=0.5)]
    heard = _quiet(ears, 2.0)
    assert heard is not None and heard.text == ""


@pytest.mark.asyncio
async def test_quick_words_are_carried_out_without_a_transcription(monkeypatch: pytest.MonkeyPatch) -> None:
    from lunagpt.speaker import server

    speaker, sent, _ = _speaker(monkeypatch)
    transcribe = AsyncMock()
    monkeypatch.setattr(server, "transcribe_pcm", transcribe)
    await speaker._serve(Heard(b"", True, "тише"))
    transcribe.assert_not_awaited()
    assert sent == [{"type": "heard", "text": "тише"}, {"type": "control", "action": "quieter", "value": ""}]


def test_the_speaker_tells_the_owners_screen_how_it_is(monkeypatch: pytest.MonkeyPatch) -> None:
    speaker, _, _ = _speaker(monkeypatch)
    assert speaker.health() == {"online": False}
    speaker._ws = MagicMock(closed=False)
    speaker._state({"type": "state", "speaking": False, "battery": {"pct": 92, "c": 26.7, "plugged": True}})
    assert speaker.health() == {"online": True, "battery_pct": 92, "battery_c": 26.7, "plugged": True}
    speaker._state({"type": "state", "speaking": False})  # an older phone agent says nothing of the battery
    assert speaker.health()["battery_pct"] == 92
    speaker._ws = MagicMock(closed=True)
    assert speaker.health() == {"online": False}  # a battery reading from before the line broke is not news


@pytest.mark.asyncio
async def test_the_heartbeat_carries_the_speaker_only_where_there_is_one(monkeypatch: pytest.MonkeyPatch) -> None:
    from lunagpt.assistant import monitor

    sent: list[tuple[list[int], dict[str, Any] | None]] = []

    class Pi:
        async def heartbeat(self, people: list[int], speaker: dict[str, Any] | None = None) -> dict[str, Any]:
            sent.append((people, speaker))
            raise asyncio.CancelledError  # one beat is enough

    members = [MagicMock(telegram_id=7), MagicMock(telegram_id=-101)]
    monkeypatch.setattr(access, "list_members", AsyncMock(return_value=members))
    sessions = MagicMock()
    sessions.return_value.__aenter__ = AsyncMock(return_value=MagicMock())
    sessions.return_value.__aexit__ = AsyncMock(return_value=False)
    for health in (None, lambda: {"online": True, "battery_pct": 92}):
        with pytest.raises(asyncio.CancelledError):
            await monitor.send_heartbeats(cast(Any, Pi()), sessions, health)
    assert sent == [([7], None), ([7], {"online": True, "battery_pct": 92})]


@pytest.mark.asyncio
async def test_the_screen_gets_the_words_with_each_piece_of_her_voice(monkeypatch: pytest.MonkeyPatch) -> None:
    from lunagpt.speaker import server

    speaker: Any = server.Speaker(MagicMock(), MagicMock(), MagicMock(), Relay(), token="t", key="k", model_path="/")
    sent: list[tuple[dict[str, Any], bytes | None]] = []

    async def send(message: dict[str, Any], sound: bytes | None = None) -> None:
        sent.append((message, sound))

    async def speak(part: str, fast: bool = False) -> Any:
        return MagicMock(ogg=part.encode()) if fast else None

    monkeypatch.setattr(speaker, "_send", send)
    monkeypatch.setattr(speech, "speak_reply", speak)
    await speaker._say([Said(1, text="Плюс пять. Вечером дождь, возьми зонт.")])
    assert [(m["type"], m["text"], s.decode() if s else "") for m, s in sent] == [
        ("play", "Плюс пять.", "Плюс пять."),
        ("play", "Вечером дождь, возьми зонт.", "Вечером дождь, возьми зонт."),
    ]


@pytest.mark.asyncio
async def test_the_screen_is_told_the_weather_and_the_next_thing_to_ring(monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import UTC, datetime

    from lunagpt.assistant import brief
    from lunagpt.speaker import server

    speaker, sent, _ = _speaker(monkeypatch)
    await speaker._face()
    assert sent == []  # nobody on the line: nothing is asked of the database or the weather
    speaker._ws = MagicMock(closed=False)
    member = MagicMock(brief_city="Ташкент", brief_lat=41.3, brief_lon=69.2)
    ring = MagicMock(due_at=datetime(2026, 12, 13, 15, 0, tzinfo=UTC), text="таймер закончился")
    db = MagicMock(get=AsyncMock(return_value=member), scalars=AsyncMock(return_value=MagicMock(first=lambda: ring)))
    speaker._sessions = MagicMock()
    speaker._sessions.return_value.__aenter__ = AsyncMock(return_value=db)
    speaker._sessions.return_value.__aexit__ = AsyncMock(return_value=False)
    current = AsyncMock(return_value="4°, переменная облачность")
    monkeypatch.setattr(brief, "current", current)
    await speaker._face()
    await speaker._face()
    face = {"type": "face", "weather": "Ташкент: 4°, переменная облачность"}
    assert sent == [{**face, "next": {"at": 1797174000, "text": "таймер закончился"}}] * 2
    current.assert_awaited_once()  # the weather is asked for every half hour, not every minute
    assert server.WEATHER_SECONDS >= 600


@pytest.mark.asyncio
async def test_the_weather_this_minute_is_a_few_words() -> None:
    import httpx

    from lunagpt.assistant import brief

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"current": {"temperature_2m": 3.6, "weather_code": 2}})

    assert await brief.current(41.3, 69.2, httpx.MockTransport(handler)) == "4°, переменная облачность"
    assert await brief.current(1.0, 1.0, httpx.MockTransport(lambda request: httpx.Response(500))) is None


def _tone(rms: float, seconds: float) -> bytes:
    peak = rms * math.sqrt(2)
    return array("h", (int(peak * math.sin(i * 0.3)) for i in range(int(16_000 * seconds)))).tobytes()


def _rms(pcm: bytes) -> float:
    samples = array("h", pcm)
    return math.sqrt(sum(s * s for s in samples) / len(samples))


def test_a_voice_from_across_the_room_is_brought_up_and_a_quiet_room_is_nothing() -> None:
    room = _tone(40, 1.0)  # the room with nobody talking, as measured
    voice = _tone(300, 1.5)  # a voice at two metres
    request = room + voice + room
    assert _rms(request) < 250  # as it comes, it is near what a voice note's check calls silence (100)
    raised = louder(request)
    assert len(raised) == len(request) and 2000 < _rms(raised[len(room) : len(room) + len(voice)]) < 4000
    assert not audio.is_silent(raised)
    assert louder(room) == b"" and louder(b"") == b""
    clap = _tone(300, 1.5) + _tone(9000, 0.2) + _tone(300, 0.6)  # one loud moment does not keep the voice down
    assert _rms(louder(clap)[:16_000]) > 2000
    near = _tone(5000, 1.0)
    assert louder(near) == near  # already loud enough: left as it is


@pytest.mark.asyncio
async def test_the_name_and_then_nothing_goes_quiet_without_a_second_chime(monkeypatch: pytest.MonkeyPatch) -> None:
    from lunagpt.speaker import server

    speaker, sent, said = _speaker(monkeypatch)
    transcribe = AsyncMock(return_value="")
    monkeypatch.setattr(server, "transcribe_pcm", transcribe)
    await speaker._serve(Heard(b"", woke=True))  # the ears waited for the request after the name; none came
    await speaker._serve(Heard(_tone(40, 0.5), woke=False))  # her question, and only the room's quiet after it
    assert sent == [{"type": "idle"}, {"type": "idle"}] and speaker._ears.opened == 0 and said == []
    transcribe.assert_not_awaited()


@pytest.mark.asyncio
async def test_she_asks_again_once_then_stops_listening_to_the_room(monkeypatch: pytest.MonkeyPatch) -> None:
    from lunagpt.speaker import server

    speaker, sent, said = _speaker(monkeypatch)
    monkeypatch.setattr(server, "transcribe_pcm", AsyncMock(return_value=""))
    await speaker._serve(Heard(_tone(300, 1.0), woke=False))
    assert len(said) == 1 and speaker._follow_up
    speaker._follow_up = False
    await speaker._serve(Heard(_tone(300, 1.0), woke=False))
    assert len(said) == 1 and not speaker._follow_up and sent[-1] == {"type": "idle"}
    monkeypatch.setattr(server, "transcribe_pcm", AsyncMock(return_value="тише"))
    await speaker._serve(Heard(_tone(300, 1.0), woke=True))
    assert speaker._unheard == 0


def test_after_the_name_alone_she_waits_for_the_request_past_her_chime(monkeypatch: pytest.MonkeyPatch) -> None:
    """The phone's microphone is silent while the chime plays: that silence is not the end of the request."""
    from lunagpt.speaker import ears as module

    ears, recognizer, vad = _voiced(monkeypatch)
    vad.speech = True
    assert _quiet(ears, 0.6) is None  # «Луна»
    vad.speech = False
    recognizer.words = [_word("луна", 0.1, 0.6)]
    assert _quiet(ears, 0.1) is None
    assert ears.take_wake() and not ears.take_chime()  # a comma's pause may follow the name
    assert _quiet(ears, module.ALONE_SECONDS) is None
    assert ears.take_chime() and not ears.take_chime()  # the name came alone: one chime asks for the request
    assert _quiet(ears, 2.0) is None  # longer than a request's pause, and still waiting
    vad.speech = True
    assert _quiet(ears, 1.2) is None  # «какая погода»
    vad.speech = False
    heard = _quiet(ears, module.JOIN_SECONDS + 0.3)
    assert heard is not None and heard.woke
    assert 1.4 < len(heard.sound) / 32_000 < 2.0  # the request's words, not the wait before them


def test_a_request_said_straight_after_the_name_gets_no_chime(monkeypatch: pytest.MonkeyPatch) -> None:
    ears, recognizer, vad = _voiced(monkeypatch)
    vad.speech = True
    assert _quiet(ears, 0.6) is None
    recognizer.words = [_word("луна", 0.1, 0.5)]
    assert _quiet(ears, 1.5) is None  # «Луна, какая погода», in one breath
    assert ears.take_wake() and not ears.take_wake()
    assert not ears.take_chime()  # the voice went on after the name: a chime would cover the request


def test_a_pause_at_the_comma_after_the_name_gets_no_chime(monkeypatch: pytest.MonkeyPatch) -> None:
    ears, recognizer, vad = _voiced(monkeypatch)
    vad.speech = True
    assert _quiet(ears, 0.6) is None
    vad.speech = False
    recognizer.words = [_word("луна", 0.1, 0.6)]
    assert _quiet(ears, 0.4) is None  # «Луна,»
    vad.speech = True
    assert _quiet(ears, 0.6) is None  # «дальше»
    assert ears.take_wake() and not ears.take_chime()


def test_the_name_and_then_nothing_ends_after_the_open_time(monkeypatch: pytest.MonkeyPatch) -> None:
    from lunagpt.speaker import ears as module

    ears, recognizer, _ = _voiced(monkeypatch)
    recognizer.words = [_word("луна", 0.1, 0.5)]
    assert _quiet(ears, module.OPEN_SECONDS) is None
    assert _quiet(ears, 0.5) == Heard(b"", True)


def test_a_name_heard_unsurely_is_logged_and_not_taken(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    ears, recognizer = _ears(monkeypatch)
    recognizer.words = [_word("луна", 0.1, 0.5, conf=0.62)]
    with caplog.at_level("INFO", logger="lunagpt.speaker"):
        assert _quiet(ears, 2.0) is None
    assert not ears.take_wake() and "confidence 0.62" in caplog.text


@pytest.mark.asyncio
async def test_a_held_event_loop_is_logged_with_the_code_holding_it(caplog: pytest.LogCaptureFixture) -> None:
    """The speaker's line drops when the loop does not answer pings: a stall must name its cause."""
    import asyncio
    import time

    from lunagpt.assistant import monitor

    def hold_the_loop() -> None:
        time.sleep(1.2)  # held past the bar for several of the watchdog's looks

    with caplog.at_level("WARNING", logger="lunagpt.assistant.monitor"):
        watch = asyncio.create_task(monitor.watch_event_loop(stall_seconds=0.3))
        await asyncio.sleep(0.3)
        hold_the_loop()
        await asyncio.sleep(0.3)
        watch.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await watch
    assert "has been held for" in caplog.text and "hold_the_loop" in caplog.text
    assert "was held for" in caplog.text
