"""What the speaker's microphone hears: «Луна» at the start of a phrase, and what was said after it.

A small Russian Vosk model listens to the whole stream with a grammar of one word and its look-alikes, so
«лунный свет» is heard as «лунный», not as the name. Only a phrase that starts with the name, heard
clearly, wakes Luna: «полная луна над городом» does not. Measured on Gemini-voiced samples on 2026-12-13:
three phrases starting with «Луна» woke it, three with the moon in them did not.

With a grammar of one name the rest of a request is no words to Vosk, so where a request ends is told by
webrtcvad: when the voice has been quiet for JOIN_SECONDS. A person who stops to think for less goes on
in the same request."""

import json
from dataclasses import dataclass
from typing import Any

RATE = 16_000
SAMPLE_BYTES = 2
WAKE_WORD = "луна"
GRAMMAR = ["луна", "лунный", "лунная", "лунное", "лунные", "луну", "луной", "луне", "луны", "лун", "[unk]"]
MIN_CONFIDENCE = 0.85
JOIN_SECONDS = 1.0  # a pause shorter than this inside a request does not end it
OPEN_SECONDS = 6.0  # after a bare «Луна» or a question of hers, the next phrase needs no name
KEEP_SECONDS = 40.0
VAD_MODE = 2  # webrtcvad: 0 lets most noise through as voice, 3 cuts soft speech
FRAME_SECONDS = 0.03
FRAME_BYTES = int(RATE * FRAME_SECONDS) * SAMPLE_BYTES
QUIET_BEFORE_SECONDS = 0.3  # a voice after this much quiet starts a new phrase
MAX_REQUEST_SECONDS = 20.0
EDGE_SECONDS = 0.25  # sound kept around the words, so the first and last sounds are not cut


def _vad() -> Any:
    import webrtcvad  # noqa: PLC0415 - only where the speaker runs

    return webrtcvad.Vad(VAD_MODE)


@dataclass
class Heard:
    """A request: the sound after the name (empty when only the name was said)."""

    sound: bytes
    woke: bool  # the name was said; False for a follow-up heard while listening was open


@dataclass
class _Pending:
    start: float  # seconds of the stream where the request's sound begins
    end: float
    woke: bool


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
                if self._pending is None and self._voice_start <= self._open_until:
                    self._pending = _Pending(max(0.0, self._voice_start - EDGE_SECONDS), self._frame_end, woke=False)
                    self._open_until = -1.0
            self._last_voice = self._frame_end

    def _phrase(self, words: list[dict[str, Any]]) -> None:
        first = words[0]
        if self._pending is not None or first["word"] != WAKE_WORD:
            return
        if float(first.get("conf", 0)) < MIN_CONFIDENCE:
            return
        after = self._base / RATE + float(first["end"])
        self._pending = _Pending(after, after, woke=True)
        self._open_until = -1.0
        self._woke = True

    def _sound(self, start: float, end: float) -> bytes:
        first = max(int(start * RATE), self._buffer_start)
        last = min(int(end * RATE), self._fed)
        if last <= first:
            return b""
        offset = (first - self._buffer_start) * SAMPLE_BYTES
        return bytes(self._buffer[offset : offset + (last - first) * SAMPLE_BYTES])
