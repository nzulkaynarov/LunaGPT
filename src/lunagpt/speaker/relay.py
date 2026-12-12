"""The speaker is a member of the family whose chat is a loudspeaker.

Luna answers the speaker the way she answers anyone: she "sends" it messages. Those never reach Telegram.
A request middleware on the bot's session takes every call addressed to a device and keeps it:
- inside a turn (one spoken request), what Luna sends is collected and said once she is done, so a
  "searching…" note she deletes again is never heard, and a voice reply she made is played as it is;
- outside a turn (a reminder ringing, a task done on time), it is said at once.
Telegram's answer is made up here, so the code that sent the message goes on as usual.

Device members have negative ids, which no Telegram user has."""

import itertools
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, cast, get_args

from aiogram import Bot
from aiogram.client.session.middlewares.base import BaseRequestMiddleware, NextRequestMiddlewareType
from aiogram.methods import (
    DeleteMessage,
    EditMessageCaption,
    EditMessageText,
    SendAudio,
    SendVoice,
    TelegramMethod,
)
from aiogram.methods.base import Response, TelegramType
from aiogram.types import BufferedInputFile, Message

from lunagpt.assistant import access

logger = logging.getLogger("lunagpt.speaker.relay")


def is_device(chat_id: object) -> bool:
    return isinstance(chat_id, int) and access.is_device(chat_id)


@dataclass
class Said:
    """One message Luna sent a device: its text, or the sound of a voice reply she made."""

    message_id: int
    text: str = ""
    sound: bytes | None = None  # OGG/Opus, as Telegram would have got it
    deleted: bool = False


@dataclass
class Turn:
    device: int
    said: list[Said] = field(default_factory=list)
    closed: bool = False


Deliver = Callable[[int, list[Said]], Awaitable[None]]


def _text_of(method: TelegramMethod[Any]) -> str:
    """The words of a message, wherever the method keeps them: Luna's answers go as rich Markdown."""
    rich = getattr(method, "rich_message", None)
    if rich is not None:
        return str(getattr(rich, "markdown", "") or "")
    return str(getattr(method, "text", None) or getattr(method, "caption", None) or "")


_TURN: ContextVar[Turn | None] = ContextVar("speaker_turn", default=None)
_IDS = itertools.count(1_000_000)


class Relay(BaseRequestMiddleware):
    """Put it on the bot's session; give it where loose messages go (a reminder ringing)."""

    def __init__(self, deliver: Deliver | None = None) -> None:
        self.deliver = deliver
        self._recent: dict[int, Said] = {}

    @asynccontextmanager
    async def turn(self, device: int) -> AsyncIterator[Turn]:
        """Collect what Luna sends this device while the block runs."""
        turn = Turn(device)
        token = _TURN.set(turn)
        try:
            yield turn
        finally:
            turn.closed = True
            _TURN.reset(token)

    async def __call__(
        self,
        make_request: NextRequestMiddlewareType[TelegramType],
        bot: Bot,
        method: TelegramMethod[TelegramType],
    ) -> Response[TelegramType]:
        chat_id = getattr(method, "chat_id", None)
        if not is_device(chat_id):
            return await make_request(bot, method)
        assert isinstance(chat_id, int)
        result = await self._keep(chat_id, method)
        # aiogram's chain hands back the result itself, though the base class names it a Response.
        return cast(Response[TelegramType], result)

    async def _keep(self, device: int, method: TelegramMethod[Any]) -> Any:
        turn = _TURN.get()
        if turn is not None and (turn.closed or turn.device != device):
            turn = None
        if isinstance(method, (EditMessageText, EditMessageCaption)):
            said = self._recent.get(int(method.message_id or 0))
            if said is not None:
                said.text = _text_of(method)
            return True
        if isinstance(method, DeleteMessage):
            said = self._recent.get(int(method.message_id))
            if said is not None:
                said.deleted = True
            return True
        returning = getattr(method, "__returning__", None)
        if returning is not Message and Message not in get_args(returning):
            return True if returning is bool or bool in get_args(returning) else []
        said = Said(next(_IDS), text=_text_of(method))
        if isinstance(method, (SendVoice, SendAudio)):
            file = method.voice if isinstance(method, SendVoice) else method.audio
            if isinstance(file, BufferedInputFile):
                said.sound = file.data
        if said.text or said.sound:
            self._recent[said.message_id] = said
            if len(self._recent) > 200:
                self._recent.pop(next(iter(self._recent)))
            if turn is not None:
                turn.said.append(said)
            elif self.deliver is not None:
                await self.deliver(device, [said])
            else:
                logger.info("a message for device %s was dropped: no speaker is listening", device)
        return Message.model_validate(
            {
                "message_id": said.message_id,
                "date": int(time.time()),
                "chat": {"id": device, "type": "private"},
                "text": said.text or None,
            }
        )
