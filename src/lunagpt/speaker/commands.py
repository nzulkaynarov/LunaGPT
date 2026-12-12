"""Requests the speaker carries out itself, with no model: music, volume, stop. Everything else is Luna's.

These are said many times a day and must work at once and for free. A phrase is read whole: «поставь
будильник» is not music, and «включи новости» is a question for Luna, who searches for them."""

import re
from dataclasses import dataclass

DEFAULT_MUSIC = "популярная музыка микс"


@dataclass(frozen=True)
class Command:
    action: str  # stop | pause | resume | next | louder | quieter | volume | music | playing | luna
    value: str = ""


_POLITE = re.compile(r"^(?:луна|пожалуйста|а|ну|слушай)(?:\s+|$)|\s+пожалуйста$")
_STOP = re.compile(
    r"^(?:стоп|хватит|замолчи|молчи|тихо|перестань|остановись|остановить|выключи(?:сь)?"
    r"|(?:выключи|останови|отключи)\s+(?:музыку|песню|радио|звук|это))$"
)
_PAUSE = re.compile(r"^(?:пауза|на паузу|поставь на паузу|подожди)$")
_RESUME = re.compile(r"^(?:продолжи|продолжай|играй дальше|сними с паузы|включи обратно|верни музыку)$")
_NEXT = re.compile(r"^(?:следующ(?:ая|ую|ий)(?:\s+(?:песня|песню|трек))?|дальше|переключи|другую(?:\s+песню)?)$")
_LOUDER = re.compile(r"^(?:громче|погромче|сделай (?:по)?громче|прибавь(?: громкость| звук)?)(?:\s+(?:ещё|еще))?$")
_QUIETER = re.compile(r"^(?:тише|потише|сделай (?:по)?тише|убавь(?: громкость| звук)?)(?:\s+(?:ещё|еще))?$")
_VOLUME = re.compile(r"^(?:громкость|сделай громкость|поставь громкость)\s+(?:на\s+)?(\d{1,2})$")
_PLAYING = re.compile(r"^(?:что (?:сейчас )?играет|что это за (?:песня|музыка|трек)|как называется (?:эта )?песня)$")
_TIMER = re.compile(r"^(?:поставь|заведи|включи)\s+таймер\s+(?:на\s+)?(.+)$")
_PLAY = re.compile(r"^(?:включи|поставь|сыграй|запусти|играй)\s+(.+)$")
_MUSIC_WORDS = re.compile(r"\b(?:музык\w*|песн\w*|трек\w*|альбом\w*|плейлист\w*|радио)\b")
# What «включи …» means when it is not music: Luna's own features, or a device the speaker cannot reach.
_NOT_MUSIC = re.compile(
    r"^(?:будильник|напоминани|таймер|новост|погод|свет|телевизор|тв\b|чайник|кондиционер|отоплени|"
    r"режим|интернет|вай|wi-?fi|сказк|мультик|фильм|видео|компьютер)"
)
_WHAT_FOR = re.compile(r"^(?:для|про|под|из|в стиле|как)\b")
_LEADING_MUSIC = re.compile(r"^(?:какую-нибудь\s+|что-нибудь\s+)?(?:музыку|песню|песни|трек)(?:\s+|$)")


def _clean(text: str) -> str:
    text = re.sub(r"[^\w\s-]", " ", text.lower().replace("ё", "е"))
    text = re.sub(r"\s+", " ", text).strip()
    while True:
        cleaner = _POLITE.sub("", text).strip()
        if cleaner == text:
            return text
        text = cleaner


def parse(text: str) -> Command | None:
    """The speaker's own command in a request, or None for Luna to answer."""
    said = _clean(text)
    if not said:
        return None
    for pattern, action in (
        (_STOP, "stop"),
        (_PAUSE, "pause"),
        (_RESUME, "resume"),
        (_NEXT, "next"),
        (_LOUDER, "louder"),
        (_QUIETER, "quieter"),
        (_PLAYING, "playing"),
    ):
        if pattern.match(said):
            return Command(action)
    volume = _VOLUME.match(said)
    if volume:
        return Command("volume", str(min(10, int(volume.group(1)))))
    timer = _TIMER.match(said)
    if timer:  # a timer is a reminder that rings on the speaker
        return Command("luna", f"напомни через {timer.group(1)}, что таймер закончился")
    play = _PLAY.match(said)
    if play is None:
        return None
    what = play.group(1).strip()
    if _NOT_MUSIC.match(what) and not _MUSIC_WORDS.search(what):
        return None
    query = _LEADING_MUSIC.sub("", what).strip()
    if _WHAT_FOR.match(query):  # «музыку для сна» is searched as music, not as «для сна»
        query = f"музыка {query}"
    return Command("music", query or DEFAULT_MUSIC)


def is_only_name(text: str) -> bool:
    """«Луна?» and nothing else: she is being called, the request is still to come."""
    return not _clean(text)
