"""The speaker's line into Luna: a WebSocket on the home network that the phone in the room keeps open.

The phone sends the microphone, 16 kHz 16-bit mono, without a pause, and plays what it is told to. Here
the name is listened for, the request is put into words, and either the speaker's own command is sent back
(music, volume, stop) or Luna answers it as she answers a message from the speaker's member. What she
says is voiced with her own voice and played on the phone.

Nothing heard is stored: the sound stays in memory for a few seconds and only a request goes to the
gateway to be put into words, as a voice note in Telegram would."""

import asyncio
import hmac
import json
import logging
import re
import time
from typing import Any

from aiogram import Bot
from aiogram.types import Message
from aiohttp import WSMsgType, web
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from lunagpt.assistant import brief, gateway, speech
from lunagpt.assistant.llm import transcribe_pcm
from lunagpt.models import AssistantMember, AssistantReminder
from lunagpt.speaker import commands
from lunagpt.speaker.ears import Ears, Heard, louder
from lunagpt.speaker.relay import Relay, Said

logger = logging.getLogger("lunagpt.speaker")

DEVICE_ID = -101  # the speaker's member; negative, as no Telegram user is
DEVICE_NAME = "Колонка"
DEVICE_ROLE = "adult"  # the owner's choice on 2026-12-13: everyone at home talks to it as an adult
PATH = "/speaker"
QUESTION_END = re.compile(r"\?\s*$")
EMOJI = re.compile("[\U0001f000-\U0001faff\U00002600-\U000027bf\U0001f1e6-\U0001f1ff⬀-⯿️‍←-⇿⌀-⏿]")
MARKUP = re.compile(r"[*_`#>|~]+")
LINK = re.compile(r"https?://\S+|www\.\S+")
SPOKEN_LIMIT = 1500
NOT_HEARD = "Не расслышала. Повтори, пожалуйста."
FACE_SECONDS = 60  # how often the phone's screen is told the next thing to ring
WEATHER_SECONDS = 30 * 60.0
FACE_TEXT_CHARS = 200
BYTES_PER_SECOND = 2 * 16_000  # the microphone's line: 16 kHz, 16-bit, mono
SENTENCE_END = re.compile(r"(?<=[.!?…])\s+")
PART_CHARS = 300


def for_speech(text: str) -> str:
    """A message as it should sound: no pictures, no markup, no links, no lines of buttons."""
    text = LINK.sub("", EMOJI.sub("", text))
    text = MARKUP.sub("", text)
    lines = [line.strip(" -•·:") for line in text.splitlines()]
    spoken = ". ".join(line for line in lines if line).replace("..", ".")
    return spoken[:SPOKEN_LIMIT].strip()


def parts_of(text: str) -> list[str]:
    """The first sentence alone, so it is voiced fast, then the rest in pieces of a few sentences."""
    sentences = [s.strip() for s in SENTENCE_END.split(text) if s.strip()]
    if not sentences:
        return []
    parts, current = [sentences[0]], ""
    for sentence in sentences[1:]:
        if current and len(current) + len(sentence) > PART_CHARS:
            parts.append(current)
            current = ""
        current = f"{current} {sentence}".strip()
    return [*parts, current] if current else parts


class Speaker:
    """The one speaker of the house: its member, its line and what it is doing."""

    def __init__(
        self,
        bot: Bot,
        luna: Any,
        sessions: async_sessionmaker[AsyncSession],
        relay: Relay,
        *,
        token: str,
        key: str,
        model_path: str,
    ) -> None:
        self._bot = bot
        self._luna = luna
        self._sessions = sessions
        self._relay = relay
        self._token = token
        self._key = key
        self._model_path = model_path
        self._model: Any = None
        self._ws: web.WebSocketResponse | None = None
        self._ears: Ears | None = None
        self._busy = False
        self._speaking = False
        self._follow_up = False
        self._title = ""
        self._seq = 0
        self._replying = False  # her answer is still being voiced and sent, piece by piece
        self._first_voice = 0.0  # monotonic time the first piece of the answer went to the phone
        self._battery: dict[str, Any] = {}  # the phone's last word about its battery
        self._weather = ""
        self._unheard = 0  # requests in a row with no words in them
        self._weather_at = -WEATHER_SECONDS
        relay.deliver = self._deliver

    async def ensure_member(self) -> None:
        """The speaker's member, made once; its reminders and lists live under it. It stands in the owner's home,
        so until it has a city of its own it takes the owner's, for the weather."""
        async with self._sessions() as db:
            await db.execute(
                insert(AssistantMember)
                .values(telegram_id=DEVICE_ID, name=DEVICE_NAME, role=DEVICE_ROLE)
                .on_conflict_do_nothing(index_elements=["telegram_id"])
            )
            with_city = AssistantMember.brief_city.is_not(None)
            found = await db.execute(select(AssistantMember).where(AssistantMember.role == "owner", with_city))
            owner = found.scalars().first()
            if owner is not None:
                await db.execute(
                    update(AssistantMember)
                    .where(AssistantMember.telegram_id == DEVICE_ID, AssistantMember.brief_city.is_(None))
                    .values(brief_city=owner.brief_city, brief_lat=owner.brief_lat, brief_lon=owner.brief_lon)
                )
            await db.commit()

    def health(self) -> dict[str, Any]:
        """The speaker for the owner's «🖥 Сервер»: on the line or not, and its battery while it is."""
        online = self._ws is not None and not self._ws.closed
        found: dict[str, Any] = {"online": online}
        if online:
            names = (("pct", "battery_pct"), ("c", "battery_c"), ("plugged", "plugged"))
            found.update({ours: self._battery[theirs] for theirs, ours in names if theirs in self._battery})
        return found

    async def _face(self) -> None:
        """What the phone's screen shows between requests: the weather and the next thing to ring."""
        if self._ws is None or self._ws.closed:
            return
        try:
            async with self._sessions() as db:
                member = await db.get(AssistantMember, DEVICE_ID)
                coming = await db.scalars(
                    select(AssistantReminder)
                    .where(AssistantReminder.member_id == DEVICE_ID, AssistantReminder.done_at.is_(None))
                    .where(AssistantReminder.kind == "remind")
                    .order_by(AssistantReminder.due_at)
                    .limit(1)
                )
                ring = coming.first()
            stale = time.monotonic() - self._weather_at > WEATHER_SECONDS
            if stale and member is not None and member.brief_lat is not None and member.brief_lon is not None:
                self._weather_at = time.monotonic()  # a failure is tried again in half an hour, not each minute
                found = await brief.current(member.brief_lat, member.brief_lon)
                self._weather = f"{member.brief_city}: {found}" if found else ""
            up_next = {"at": int(ring.due_at.timestamp()), "text": ring.text[:FACE_TEXT_CHARS]} if ring else None
            await self._send({"type": "face", "weather": self._weather, "next": up_next})
        except Exception:
            logger.warning("could not refresh the speaker's screen", exc_info=True)

    async def _keep_face(self) -> None:
        while True:
            await self._face()
            await asyncio.sleep(FACE_SECONDS)

    async def serve(self, host: str, port: int) -> None:
        from vosk import Model, SetLogLevel  # noqa: PLC0415 - loaded only where the speaker runs

        SetLogLevel(-1)
        self._model = await asyncio.to_thread(Model, self._model_path)
        await self.ensure_member()
        app = web.Application()
        app.router.add_get(PATH, self._connect)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        await web.TCPSite(runner, host, port).start()
        logger.info("the speaker's line is open on %s:%s", host, port)
        try:
            await self._keep_face()
        finally:
            await runner.cleanup()

    # ---------- the line ----------

    async def _connect(self, request: web.Request) -> web.StreamResponse:
        given = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
        if not self._token or not hmac.compare_digest(given.encode(), self._token.encode()):
            logger.warning("a speaker connection was refused: wrong token")
            raise web.HTTPUnauthorized()
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=8 * 1024 * 1024)
        await ws.prepare(request)
        if self._ws is not None:
            await self._ws.close()  # the phone came back: the old line is dead
        self._ws, self._ears = ws, Ears(self._model)
        self._busy = self._speaking = False
        logger.info("the speaker is connected")
        self._weather_at = -WEATHER_SECONDS
        asyncio.create_task(self._face())
        try:
            async for message in ws:
                if message.type == WSMsgType.BINARY:
                    await self._hear(message.data)
                elif message.type == WSMsgType.TEXT:
                    self._state(json.loads(message.data))
        finally:
            if self._ws is ws:
                self._ws = None
            logger.info("the speaker went away")
        return ws

    async def _hear(self, pcm: bytes) -> None:
        ears = self._ears
        if ears is None or self._speaking or self._replying:
            return  # her own voice is not listened to; the phone also sends silence while her sounds play
        heard = await asyncio.to_thread(ears.feed, pcm)
        if ears.take_wake():
            await self._send({"type": "wake", "chime": False})  # the phone turns the music down, silently
        if ears.take_chime():
            await self._send({"type": "listen"})  # the name came alone: a chime asks for the request
        if heard is not None and not self._busy:
            self._busy = True
            asyncio.create_task(self._serve(heard))

    def _state(self, state: dict[str, Any]) -> None:
        if state.get("type") != "state":
            return
        self._title = str(state.get("title") or "")
        if isinstance(state.get("battery"), dict):
            self._battery = state["battery"]
        speaking = bool(state.get("speaking"))
        if self._speaking and not speaking and self._ears is not None:
            self._ears.reset()  # what the microphone caught while she spoke is thrown away
            if self._follow_up and not self._replying:  # a pause between two pieces is not the end
                self._ears.open()
                self._follow_up = False
        self._speaking = speaking

    async def _send(self, message: dict[str, Any], sound: bytes | None = None) -> None:
        ws = self._ws
        if ws is None or ws.closed:
            return
        try:
            await ws.send_str(json.dumps(message, ensure_ascii=False))
            if sound is not None:
                await ws.send_bytes(sound)
        except ConnectionError:
            logger.info("the speaker's line broke while sending")

    # ---------- a request ----------

    async def _serve(self, heard: Heard) -> None:
        started = words_at = time.monotonic()
        self._first_voice = 0.0
        try:
            text: str | None = heard.text  # quick words need no transcription
            if not text:
                sound = await asyncio.to_thread(louder, heard.sound)
                if not sound:
                    await self._send({"type": "idle"})  # the name and then nothing, or no voice at all
                    return
                with gateway.using(self._key):
                    text = await transcribe_pcm(
                        DEVICE_ROLE, DEVICE_ID, sound, client_tag="luna-speaker", cloud_first=True
                    )
            words_at = time.monotonic()
            if text is None:
                await self._send({"type": "error"})
                return
            if text.strip() and commands.is_only_name(text) and self._ears is not None:
                self._ears.open()
                await self._send({"type": "listen"})
                return
            if not text.strip():
                # A chime alone left people guessing (2026-12-13). She asks again once: asked twice in a row,
                # she would go on taking the talk in the room for the answer.
                self._unheard += 1
                if self._unheard == 1:
                    await self._say([Said(0, text=NOT_HEARD)])
                    self._follow_up = True
                else:
                    await self._send({"type": "idle"})
                return
            self._unheard = 0
            await self._send({"type": "heard", "text": text.strip()[:FACE_TEXT_CHARS]})  # for the phone's screen
            command = commands.parse(text)
            if command is not None and command.action != "luna":
                await self._command(command)
            else:
                await self._ask(command.value if command is not None else text)
        except Exception:
            logger.exception("the speaker could not serve a request")
            await self._send({"type": "error"})
        finally:
            self._busy = False
            done = time.monotonic()
            logger.info(  # where the wait goes: the words, then the first piece of her voice
                "a speaker request (%s, %.1f s of sound): words in %.1f s, first voice in %s, all in %.1f s",
                "quick" if heard.text else "named" if heard.woke else "no name",
                len(heard.sound) / BYTES_PER_SECOND,
                words_at - started,
                f"{self._first_voice - started:.1f} s" if self._first_voice else "none",
                done - started,
            )
            await self._face()  # a timer just set is on the screen at once

    async def _command(self, command: commands.Command) -> None:
        if command.action == "music":
            await self._send({"type": "music", "query": command.value})
        elif command.action == "playing":
            now = f"Сейчас играет {self._title}." if self._title else "Сейчас ничего не играет."
            await self._say([Said(0, text=now)])
        else:
            await self._send({"type": "control", "action": command.action, "value": command.value})

    async def _ask(self, text: str) -> None:
        message = Message.model_validate(
            {
                "message_id": int(time.time() * 1000) % 2_000_000_000,
                "date": int(time.time()),
                "chat": {"id": DEVICE_ID, "type": "private"},
                "from": {"id": DEVICE_ID, "is_bot": False, "first_name": DEVICE_NAME},
                "text": text,
            }
        ).as_(self._bot)
        with gateway.using(self._key):
            async with self._relay.turn(DEVICE_ID) as turn:
                await self._luna.on_message(message)
            await self._say(turn.said)

    # ---------- her voice ----------

    async def _deliver(self, device: int, said: list[Said]) -> None:
        """A message for the speaker outside a request: a reminder ringing, a task done on time."""
        if device != DEVICE_ID:
            return
        with gateway.using(self._key):
            await self._say(said)

    async def _say(self, said: list[Said]) -> None:
        """Voice what Luna said in parts, all at once, and play each as soon as it and those before it are
        ready: the first sentence is heard while the rest is still being voiced."""
        heard = [item for item in said if not item.deleted]
        text = " ".join(for_speech(item.text) for item in heard if item.text).strip()
        texts = parts_of(text)
        parts = [asyncio.create_task(speech.speak_reply(part, fast=True)) for part in texts]
        sounds = [item.sound for item in heard if item.sound and not text]  # a voice made elsewhere, as it is
        self._follow_up = bool(QUESTION_END.search(text))
        played = 0
        self._replying = True
        try:
            for sound in sounds:
                played += await self._play(sound)
            for words, task in zip(texts, parts, strict=True):
                spoken = await task
                if spoken is not None:
                    played += await self._play(spoken.ogg, words)
        finally:
            self._replying = False
        if not played:
            await self._send({"type": "error" if text else "idle"})

    async def _play(self, sound: bytes, words: str = "") -> int:
        """A piece of her voice, with its words for the phone's screen."""
        self._seq += 1
        if not self._first_voice:
            self._first_voice = time.monotonic()
        await self._send({"type": "play", "seq": self._seq, "format": "ogg", "text": words}, sound)
        return 1
