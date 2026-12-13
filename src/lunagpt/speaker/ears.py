"""What the speaker's microphone hears: «Луна» at the start of a phrase, and what was said after it.

A small Russian Vosk model listens to the whole stream with a grammar of one word and its look-alikes, so
«лунный свет» is heard as «лунный», not as the name. Only a phrase that starts with the name, heard
clearly, wakes Luna: «полная луна над городом» does not. Measured on Gemini-voiced samples on 2026-12-13:
three phrases starting with «Луна» woke it, three with the moon in them did not.

With a grammar of one name the rest of a request is no words to Vosk, so where a request ends is told by
webrtcvad: when the voice has been quiet for JOIN_SECONDS. A person who stops to think for less goes on
in the same request.

The few words said many times a day («стоп», «тише», «громче») are in the grammar too. A request made
only of them is known the moment Vosk ends the phrase: no wait for the pause, no transcription, no network."""

import json
import logging
import math
from array import array
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger("lunagpt.speaker")

RATE = 16_000
SAMPLE_BYTES = 2
WAKE_WORD = "луна"
LOOK_ALIKES = ["лунный", "лунная", "лунное", "лунные", "луну", "луной", "луне", "луны", "лун"]
# Each is a whole command to commands.parse; with any other word beside them the request is transcribed.
QUICK_WORDS = frozenset({"стоп", "хватит", "тише", "потише", "громче", "погромче", "пауза", "дальше", "продолжай"})
GRAMMAR = [WAKE_WORD, *LOOK_ALIKES, *sorted(QUICK_WORDS), "[unk]"]
MIN_CONFIDENCE = 0.85
JOIN_SECONDS = 1.0  # a pause shorter than this inside a request does not end it
OPEN_SECONDS = 6.0  # after a bare «Луна» or a question of hers, the next phrase needs no name
KEEP_SECONDS = 40.0
VAD_MODE = 2  # webrtcvad: 0 lets most noise through as voice, 3 cuts soft speech
FRAME_SECONDS = 0.03
FRAME_BYTES = int(RATE * FRAME_SECONDS) * SAMPLE_BYTES
QUIET_BEFORE_SECONDS = 0.3  # a voice after this much quiet starts a new phrase
MAX_REQUEST_SECONDS = 20.0
QUICK_QUIET_SECONDS = 0.4  # quiet after quick words that makes them the whole request
QUICK_TAIL_SECONDS = 0.35  # a voice going on for longer after the quick words is saying something else
QUICK_MAX_SECONDS = 1.2  # the quick words of one request, first to last
EDGE_SECONDS = 0.25
AFTER_NAME_SECONDS = 0.15  # a voice going on longer than this after the name is the request being said
# Quiet this long after the name, and the name came alone: a chime asks for the request. The pause at the comma
# of «Луна, дальше» is shorter, and a chime there would cover «дальше»: the phone's microphone is silent while
# a chime of hers plays.
ALONE_SECONDS = 0.8
LEVEL_WINDOW = RATE // 5  # a request's loudness is judged in fifths of a second
VOICE_RMS = 90  # a fifth of a second quieter than this holds no voice
TARGET_RMS = 3000  # the level a voice is brought up to, about -21 dBFS
MAX_GAIN = 30.0  # sound kept around the words, so the first and last sounds are not cut


def louder(pcm: bytes) -> bytes:
    """A request from across the room, brought up to the level of a voice at a microphone; empty when there is
    no voice in it at all.

    Measured in the owner's room on 2026-12-13: a voice at two metres comes in at an RMS of 200-500 and the
    quiet room at 25-55, where a Telegram voice note is in the thousands. Unchanged, such a request was taken
    for silence and never transcribed."""
    samples = array("h", pcm)
    levels = []
    for start in range(0, len(samples) - LEVEL_WINDOW + 1, LEVEL_WINDOW):
        window = samples[start : start + LEVEL_WINDOW]
        levels.append(math.sqrt(sum(s * s for s in window) / LEVEL_WINDOW))
    voiced = sorted(level for level in levels if level >= VOICE_RMS)
    if not voiced:
        return b""
    gain = min(MAX_GAIN, TARGET_RMS / voiced[len(voiced) // 2])  # by the middle one: a clap must not set it
    if gain <= 1.0:
        return pcm
    return array("h", (max(-32767, min(32767, int(s * gain))) for s in samples)).tobytes()


def _vad() -> Any:
    import webrtcvad  # noqa: PLC0415 - only where the speaker runs

    return webrtcvad.Vad(VAD_MODE)


@dataclass
class Heard:
    """A request: the sound after the name (empty when only the name was said)."""

    sound: bytes
    woke: bool  # the name was said; False for a follow-up heard while listening was open
    text: str = ""  # the request's words when all of them were quick ones; else it is to be transcribed


@dataclass
class _Pending:
    start: float  # seconds of the stream where the request's sound begins
    end: float
    woke: bool
    quick: list[str] = field(default_factory=list)  # the quick words heard in it so far
    quick_start: float = 0.0  # where the first of them begins and the last ends, in stream seconds
    quick_end: float = 0.0
    other: bool = False  # something else was said in it too
    chimed: bool = False  # the name came alone and a chime has asked for the request


class Ears:
    """Feed it the stream; it answers with a request when one is complete."""

    def __init__(self, model: Any) -> None:
        self._model = model
        self._buffer = bytearray()
        self._buffer_start = 0  # stream sample of buffer[0]
        self._fed = 0  # stream samples fed so far
        self._base = 0  # stream sample where the recognizer started; its word times count from here
        self._pending: _Pending | None = None
        self._open_until = -1.0
        self._woke = False
        self._vad = _vad()
        self._frames = bytearray()
        self._frame_end = 0.0
        self._last_voice = -10.0
        self._voice_start = -10.0
        self._recognizer = self._new_recognizer()

    def _new_recognizer(self) -> Any:
        from vosk import KaldiRecognizer  # noqa: PLC0415 - only where the speaker runs

        recognizer = KaldiRecognizer(self._model, RATE, json.dumps(GRAMMAR, ensure_ascii=False))
        recognizer.SetWords(True)
        return recognizer

    @property
    def now(self) -> float:
        return self._fed / RATE

    def open(self, seconds: float = OPEN_SECONDS) -> None:
        """The next phrase is a request even without the name."""
        self._open_until = self.now + seconds

    def reset(self) -> None:
        """Forget what was heard: Luna's own voice from the loudspeaker must not become a request."""
        self._recognizer = self._new_recognizer()
        self._base = self._fed
        self._pending = None
        self._open_until = -1.0
        self._woke = False

    def feed(self, pcm: bytes) -> Heard | None:
        self._buffer += pcm
        self._fed += len(pcm) // SAMPLE_BYTES
        extra = len(self._buffer) // SAMPLE_BYTES - int(KEEP_SECONDS * RATE)
        if extra > 0:
            del self._buffer[: extra * SAMPLE_BYTES]
            self._buffer_start += extra
        self._listen_for_voice(pcm)
        if self._recognizer.AcceptWaveform(pcm):
            words = json.loads(self._recognizer.Result()).get("result", [])
            if words:
                self._phrase(words)
        pending = self._pending
        if pending is None:
            return None
        last = max(pending.end, self._last_voice)
        if (
            pending.woke
            and not pending.quick
            and not pending.other
            and self._last_voice <= pending.end + AFTER_NAME_SECONDS
        ):
            # Only the name so far. The request is said after her chime, and the microphone is silent while it
            # plays: the pause that ends a request has not begun yet.
            if self.now - pending.end < OPEN_SECONDS:
                return None
            self._pending = None
            return Heard(b"", woke=True)
        if pending.quick and not pending.other:
            # Vosk may end a phrase at a comma and fit «стол какой высоты» to «стоп»: a quick request is one
            # where the voice stops with the quick words, and they are short. The rest is transcribed.
            if (
                last - pending.quick_end > QUICK_TAIL_SECONDS
                or pending.quick_end - pending.quick_start > QUICK_MAX_SECONDS
            ):
                pending.other = True
            elif self.now - last >= QUICK_QUIET_SECONDS:
                self._pending = None
                return Heard(b"", pending.woke, " ".join(pending.quick))
        # Music or a television never lets the voice stop; a request is cut at its longest instead.
        too_long = self.now - pending.start >= MAX_REQUEST_SECONDS
        if not too_long and self.now - last < JOIN_SECONDS:
            return None
        self._pending = None
        return Heard(self._sound(pending.start, min(self.now, last + EDGE_SECONDS)), pending.woke)

    def take_wake(self) -> bool:
        """True once after the name was heard: music is turned down before the request is even over."""
        woke, self._woke = self._woke, False
        return woke

    def take_chime(self) -> bool:
        """True once when the name came alone and nothing has been said after it: a chime asks for the request.
        With the request already being said there is no chime, as it would cover the words."""
        pending = self._pending
        if (
            pending is None
            or not pending.woke
            or pending.chimed
            or pending.quick
            or pending.other
            or self._last_voice > pending.end + AFTER_NAME_SECONDS
            or self.now - pending.end < ALONE_SECONDS
        ):
            return False
        pending.chimed = True
        return True

    def _listen_for_voice(self, pcm: bytes) -> None:
        """Where a voice is, frame by frame: the request ends when the voice stops, whatever the words."""
        self._frames += pcm
        while len(self._frames) >= FRAME_BYTES:
            frame, self._frames = bytes(self._frames[:FRAME_BYTES]), self._frames[FRAME_BYTES:]
            self._frame_end += FRAME_SECONDS
            if not self._vad.is_speech(frame, RATE):
                continue
            if self._frame_end - self._last_voice > QUIET_BEFORE_SECONDS:
                self._voice_start = self._frame_end - FRAME_SECONDS
                pending = self._pending
                if pending is not None and pending.woke and self._last_voice <= pending.end + AFTER_NAME_SECONDS:
                    # The first words after a lone name: the wait before them is not part of the request.
                    pending.start = max(pending.start, self._voice_start - EDGE_SECONDS)
                if self._pending is None and self._voice_start <= self._open_until:
                    self._pending = _Pending(max(0.0, self._voice_start - EDGE_SECONDS), self._frame_end, woke=False)
                    self._open_until = -1.0
            self._last_voice = self._frame_end

    def _phrase(self, words: list[dict[str, Any]]) -> None:
        pending = self._pending
        if pending is None:
            first = words[0]
            if first["word"] != WAKE_WORD:
                return
            if float(first.get("conf", 0)) < MIN_CONFIDENCE:
                logger.info("the name was heard at confidence %.2f, under %.2f", first.get("conf", 0), MIN_CONFIDENCE)
                return
            after = self._base / RATE + float(first["end"])
            pending = self._pending = _Pending(after, after, woke=True)
            self._open_until = -1.0
            self._woke = True
            words = words[1:]
        for word in words:
            start, end = (self._base / RATE + float(word.get(edge, 0)) for edge in ("start", "end"))
            if end <= pending.start:
                continue  # said before the request began
            if word["word"] in QUICK_WORDS and float(word.get("conf", 0)) >= MIN_CONFIDENCE:
                if not pending.quick:
                    pending.quick_start = start
                pending.quick.append(word["word"])
                pending.quick_end = end
            else:
                pending.other = True

    def _sound(self, start: float, end: float) -> bytes:
        first = max(int(start * RATE), self._buffer_start)
        last = min(int(end * RATE), self._fed)
        if last <= first:
            return b""
        offset = (first - self._buffer_start) * SAMPLE_BYTES
        return bytes(self._buffer[offset : offset + (last - first) * SAMPLE_BYTES])
