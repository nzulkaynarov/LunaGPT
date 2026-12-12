"""Which gateway key a model call is made with.

Every call of Luna's goes out with the assistant's key, except those made for a household device such as
the speaker: it has a key of its own with its own budget, so a busy kitchen cannot use up the family's
month. The key is chosen for a whole turn, and tasks started inside the turn keep it."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from lunagpt.config import settings

_KEY: ContextVar[str | None] = ContextVar("gateway_key", default=None)


def key() -> str:
    return _KEY.get() or settings.litellm_assistant_key


@contextmanager
def using(value: str) -> Iterator[None]:
    """Model calls inside this block, and in tasks started from it, go out with this key."""
    token = _KEY.set(value or None)
    try:
        yield
    finally:
        _KEY.reset(token)
