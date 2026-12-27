"""Entry point: python -m lunagpt.assistant."""

import asyncio
import logging
import os
from datetime import UTC, datetime, timedelta

from aiogram import Bot, Dispatcher

from lunagpt.assistant import home, usage, wall_panel
from lunagpt.assistant.bot import LunaBot, build_router
from lunagpt.assistant.internet_desk import watch_time_requests
from lunagpt.assistant.llm import generate_quiz, generate_reply
from lunagpt.assistant.memories import Memory
from lunagpt.assistant.model_health import ModelHealth
from lunagpt.assistant.monitor import send_heartbeats, supervise, watch_event_loop, watch_family, watch_pi
from lunagpt.assistant.pi_client import PiClient
from lunagpt.assistant.profile import apply_profile
from lunagpt.config import settings
from lunagpt.db import async_session_factory
from lunagpt.langfuse_api import Langfuse

logger = logging.getLogger("lunagpt.assistant")


def local_now() -> datetime:
    """The family's wall clock, without a timezone, as the weekly report compares hours and days."""
    return (datetime.now(UTC) + timedelta(hours=settings.luna_utc_offset_hours)).replace(tzinfo=None)


async def main() -> None:
    if not settings.luna_telegram_bot_token or not settings.litellm_assistant_key:
        raise SystemExit("LUNA_TELEGRAM_BOT_TOKEN and LITELLM_ASSISTANT_KEY are required")
    # CAD projects are shared with the luna-cad worker and the owner's desktop as one group: what Luna
    # creates there must be writable by that group, or the worker cannot fill a version's folder.
    os.umask(0o002)
    bot = Bot(settings.luna_telegram_bot_token)
    me = await bot.get_me()
    await apply_profile(bot)
    pi = PiClient()
    memory = Memory(async_session_factory)
    langfuse = Langfuse()
    luna = LunaBot(
        bot, async_session_factory, generate_reply, generate_quiz, pi, str(me.username), memory, langfuse=langfuse
    )
    dispatcher = Dispatcher()
    dispatcher.include_router(build_router(luna))
    resumed = await luna.projects.resume(luna.member)  # builds that were under way when Luna last stopped
    if resumed:
        logger.info("%d project builds were under way when Luna stopped", resumed)
    logger.info("Luna AI Assistant started as @%s", me.username)
    # The wall panel reads the shopping list from Home Assistant; without a home there is nowhere to copy it.
    with_home = (
        [supervise("wall panel", lambda: wall_panel.mirror_shopping(async_session_factory))] if home.installed() else []
    )
    await asyncio.gather(
        dispatcher.start_polling(
            bot,
            allowed_updates=["message", "callback_query", "message_reaction", "stopped_message_generation"],
            handle_signals=False,
        ),
        supervise("pi", lambda: watch_pi(bot, pi, async_session_factory)),
        supervise("heartbeats", lambda: send_heartbeats(pi, async_session_factory)),
        supervise("event loop", watch_event_loop),
        supervise("family", lambda: watch_family(bot, pi, async_session_factory)),
        supervise("time requests", lambda: watch_time_requests(bot, pi, async_session_factory)),
        supervise("reminders", luna.reminders.watch),
        supervise("updates", luna.watch_updates),
        supervise(
            "weekly report",
            lambda: usage.watch_weekly(bot, async_session_factory, local_now, ModelHealth(langfuse).lines),
        ),
        *with_home,
    )


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    logging.getLogger("aiogram.event").setLevel(logging.WARNING)
    asyncio.run(main())
