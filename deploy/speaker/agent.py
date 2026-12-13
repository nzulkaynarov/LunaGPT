"""The speaker in the room, on an old Android phone in Termux: Luna's ears and mouth, never her head.

It keeps one WebSocket open to Luna on the home server and sends the microphone into it without a pause,
16 kHz 16-bit mono from PulseAudio's OpenSL ES source. Luna listens for her name there and sends back what
to do: play her answer, start music, turn the volume, stop. Music and answers play through mpv to the
phone's output, which Android sends on to the paired Bluetooth speaker.

The phone's screen is Luna's face: a page served here, on the phone only (face.html), shows the clock, that
she is listening or thinking, what she heard and what she says; a tap on it stops her voice.

Nothing is stored here: answers are played from a temporary file and removed. Runs as a termux-services
service (install.sh); the server address and the token are in ~/.config/luna-speaker/."""

import asyncio
import contextlib
import json
import logging
import os
import shutil
import subprocess
import tempfile
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from websockets.asyncio.client import ClientConnection, connect
from websockets.asyncio.server import ServerConnection, serve
from websockets.datastructures import Headers
from websockets.exceptions import ConnectionClosed
from websockets.http11 import Request, Response

HOME = Path.home()
CONFIG = HOME / ".config" / "luna-speaker"
SOUNDS = HOME / "luna-speaker" / "sounds"
PREFIX = Path(os.environ.get("PREFIX", "/data/data/com.termux/files/usr"))
MUSIC_SOCKET = PREFIX / "tmp" / "luna-music.sock"
RATE, CHUNK = 16_000, 3200  # 0.1 s of sound per frame sent
DUCKED, FULL = 20, 100  # music volume while Luna listens or talks, and otherwise
STEP = 2  # of Android's 15 media volume steps per «громче» / «тише»
RETRY_SECONDS = (1, 2, 5, 10, 30)
BATTERY_SECONDS = 60
FACE_FILE = Path(__file__).with_name("face.html")
FACE_PORT = 8377  # the screen's page, on the phone only
FACE_OPEN_SECONDS = 20  # with no page showing this long after the start, the browser is opened on it
LIGHT_SECONDS = 30
# The Bluetooth speaker plays on after a player exits: a 1 kHz beep was heard at the microphone 0.4-0.5 s
# after mpv returned (measured 2026-12-13). Her own sound must not reach Luna's ears, so the microphone is
# sent as silence while anything of hers plays and for this long after.
ECHO_TAIL_SECONDS = 0.5
TICK_SECONDS = 0.5
STALL_SECONDS = 2.0  # the event loop held this long is logged
LIGHT_SENSOR = "Ambient Light Sensor Non-wakeup"
NIGHT_LUX, DAY_LUX = 3.0, 8.0  # the room is dark below the first and light again above the second

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("luna-speaker")


def _run(*args: str, timeout: float = 15) -> str:
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def ensure_pulse() -> None:
    """PulseAudio up, with the phone's microphone as its default source and never put to sleep."""
    if subprocess.run(["pulseaudio", "--check"], check=False).returncode != 0:
        _run("pulseaudio", "--start", "--exit-idle-time=-1")
    microphone = _microphone()
    if microphone is None:
        _run("pactl", "load-module", "module-sles-source")
        microphone = _microphone()
    _run("pactl", "unload-module", "module-suspend-on-idle")
    if microphone is None:
        log.warning("no microphone in PulseAudio; has Termux the microphone permission?")
        return
    _run("pactl", "set-default-source", microphone)


def _microphone() -> str | None:
    """The phone's microphone source; the output's monitor is named after OpenSL too, and is not one."""
    for line in _run("pactl", "list", "short", "sources").splitlines():
        fields = line.split("\t")
        if len(fields) > 2 and "sles" in fields[2].lower() and not fields[1].endswith(".monitor"):
            return fields[1]
    return None


class Music:
    """One mpv playing music, steered over its IPC socket."""

    def __init__(self) -> None:
        self.process: asyncio.subprocess.Process | None = None
        self.title = ""

    @property
    def playing(self) -> bool:
        return self.process is not None and self.process.returncode is None

    async def play(self, query: str) -> None:
        await self.stop()
        with contextlib.suppress(FileNotFoundError):
            MUSIC_SOCKET.unlink()
        self.title = ""
        self.process = await asyncio.create_subprocess_exec(
            "mpv", "--no-video", "--really-quiet", "--ao=pulse", f"--input-ipc-server={MUSIC_SOCKET}",
            "--ytdl-format=bestaudio/best", f"--volume={FULL}", f"ytdl://ytsearch10:{query}",
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )  # fmt: skip

    async def stop(self) -> None:
        if self.playing and self.process is not None:
            self.process.terminate()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.process.wait(), 5)
        self.process, self.title = None, ""

    async def command(self, *words: Any) -> Any:
        if not self.playing:
            return None
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_unix_connection(str(MUSIC_SOCKET)), 2)
        except (OSError, TimeoutError):
            return None
        try:
            writer.write(json.dumps({"command": list(words)}).encode() + b"\n")
            await writer.drain()
            while True:
                line = await asyncio.wait_for(reader.readline(), 2)
                if not line:
                    return None
                answer = json.loads(line)
                if "event" not in answer:
                    return answer.get("data")
        except (OSError, TimeoutError, ValueError):
            return None
        finally:
            writer.close()

    async def volume(self, level: int) -> None:
        await self.command("set_property", "volume", level)


def media_volume() -> int:
    try:
        streams = json.loads(_run("termux-volume") or "[]")
    except ValueError:
        return 10
    return next((int(s["volume"]) for s in streams if s.get("stream") == "music"), 10)


def battery() -> dict[str, Any]:
    """The phone's battery for the owner's health screen: it sits on a charger all day."""
    try:
        status = json.loads(_run("termux-battery-status") or "{}")
    except ValueError:
        return {}
    found: dict[str, Any] = {}
    if isinstance(status.get("percentage"), (int, float)):
        found["pct"] = status["percentage"]
    if isinstance(status.get("temperature"), (int, float)):
        found["c"] = round(float(status["temperature"]), 1)
    if isinstance(status.get("plugged"), str):
        found["plugged"] = status["plugged"] != "UNPLUGGED"
    return found


def room_light() -> float | None:
    """How light the room is, in lux, from the phone's sensor; None when it gave no reading."""
    try:
        reading = json.loads(_run("termux-sensor", "-s", LIGHT_SENSOR, "-n", "1", timeout=10) or "{}")
        return float(next(iter(reading.values()))["values"][0])
    except (ValueError, StopIteration, KeyError, IndexError, TypeError):
        return None


class Face:
    """The phone's screen: a page served here, on the phone only, and told what to show."""

    def __init__(self) -> None:
        self.showing: dict[str, Any] = {
            "mode": "idle", "heard": "", "text": "", "title": "", "weather": "", "next": None,
            "night": False, "online": False,
        }  # fmt: skip
        self.pages: set[ServerConnection] = set()
        self.on_tap: Any = None

    async def show(self, **changes: Any) -> None:
        if all(self.showing.get(key) == value for key, value in changes.items()):
            return
        self.showing.update(changes)
        frame = json.dumps(self.showing, ensure_ascii=False)
        for page in list(self.pages):
            with contextlib.suppress(ConnectionClosed):
                await page.send(frame)

    def _http(self, connection: ServerConnection, request: Request) -> Response | None:
        if request.path == "/ws":
            return None  # the page's own line
        if request.path != "/":
            return connection.respond(404, "not here\n")
        try:
            body = FACE_FILE.read_bytes()
        except OSError:
            return connection.respond(500, "face.html is missing\n")
        headers = Headers(
            {"Content-Type": "text/html; charset=utf-8", "Content-Length": str(len(body)), "Cache-Control": "no-store"}
        )
        return Response(200, "OK", headers, body)

    async def _page(self, page: ServerConnection) -> None:
        self.pages.add(page)
        try:
            await page.send(json.dumps(self.showing, ensure_ascii=False))
            async for frame in page:
                if isinstance(frame, str) and json.loads(frame).get("type") == "tap" and self.on_tap is not None:
                    await self.on_tap()
        except (ConnectionClosed, ValueError):
            pass
        finally:
            self.pages.discard(page)

    async def serve(self) -> None:
        async with serve(self._page, "127.0.0.1", FACE_PORT, process_request=self._http):
            await asyncio.sleep(FACE_OPEN_SECONDS)
            if not self.pages:  # after a restart of the agent the page that was open comes back by itself
                await asyncio.to_thread(_run, "termux-open-url", f"http://127.0.0.1:{FACE_PORT}/")
            await asyncio.Future()

    async def light(self) -> None:
        """Night on the screen when the room is dark, with a gap between the two marks so it does not flicker."""
        while True:
            lux = await asyncio.to_thread(room_light)
            if lux is not None and (lux < NIGHT_LUX or lux > DAY_LUX):
                await self.show(night=lux < NIGHT_LUX)
            await asyncio.sleep(LIGHT_SECONDS)


def set_media_volume(level: int) -> None:
    _run("termux-volume", "music", str(max(0, min(15, level))))


class Speaker:
    def __init__(self, url: str, token: str) -> None:
        self.url, self.token = url, token
        self.music = Music()
        self.speaking = False
        self.ws: ClientConnection | None = None
        self.replies: asyncio.Queue[tuple[bytes, str]] = asyncio.Queue()
        self.battery: dict[str, Any] = {}
        self.face = Face()
        self.face.on_tap = self.hush
        self.saying: asyncio.subprocess.Process | None = None
        self.said = ""  # the words of the answer being spoken, for the screen
        self.playing = 0  # sounds of hers playing now: a chime, a piece of her voice
        self.deaf_until = 0.0  # monotonic time until which her last sound may still be heard

    def deaf(self) -> bool:
        """True while the microphone would hear Luna herself."""
        return self.playing > 0 or time.monotonic() < self.deaf_until

    @contextlib.asynccontextmanager
    async def own_sound(self) -> AsyncIterator[None]:
        self.playing += 1
        try:
            yield
        finally:
            self.playing -= 1
            self.deaf_until = time.monotonic() + ECHO_TAIL_SECONDS

    async def state(self) -> None:
        if self.ws is None:
            return
        with contextlib.suppress(ConnectionClosed):
            await self.ws.send(
                json.dumps(
                    {
                        "type": "state",
                        "speaking": self.speaking,
                        "music": self.music.playing,
                        "title": self.music.title,
                        "battery": self.battery,
                    }
                )
            )

    async def chime(self, name: str) -> None:
        sound = SOUNDS / f"{name}.wav"
        if sound.exists():
            async with self.own_sound():
                process = await asyncio.create_subprocess_exec(
                    "paplay", str(sound), stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL
                )
                await process.wait()

    async def microphone(self) -> None:
        """The microphone into the line, for as long as the line is open."""
        while True:
            await asyncio.to_thread(ensure_pulse)
            microphone = await asyncio.to_thread(_microphone)
            if microphone is None:
                await asyncio.sleep(30)
                continue
            process = await asyncio.create_subprocess_exec(
                "parec", f"--device={microphone}", "--raw", f"--rate={RATE}", "--channels=1", "--format=s16le",
                "--latency-msec=100",
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            )  # fmt: skip
            assert process.stdout is not None
            try:
                while chunk := await process.stdout.readexactly(CHUNK):
                    if self.deaf():
                        chunk = bytes(len(chunk))  # the stream goes on: Luna's clock must not jump
                    if self.ws is not None:
                        with contextlib.suppress(ConnectionClosed):
                            await self.ws.send(chunk)
            except asyncio.IncompleteReadError:
                log.warning("the microphone stopped; starting it again")
            finally:
                if process.returncode is None:
                    process.terminate()
            await asyncio.sleep(2)

    async def voice(self) -> None:
        """Luna's answers, one after another, with the music turned down under them."""
        while True:
            sound, words = await self.replies.get()
            self.speaking = True
            await self.state()
            await self.music.volume(DUCKED)
            self.said = f"{self.said} {words}".strip()
            await self.face.show(mode="speaking", text=self.said)
            with tempfile.NamedTemporaryFile(suffix=".ogg", dir=PREFIX / "tmp", delete=False) as file:
                file.write(sound)
            try:
                async with self.own_sound():
                    self.saying = await asyncio.create_subprocess_exec(
                        "mpv", "--no-video", "--really-quiet", "--ao=pulse", file.name,
                        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                    )  # fmt: skip
                    await self.saying.wait()
            finally:
                self.saying = None
                os.unlink(file.name)
            await asyncio.sleep(ECHO_TAIL_SECONDS)  # she has not stopped until the speaker has
            if self.replies.empty():
                self.speaking = False
                await self.music.volume(FULL)
                await self.state()
                await self.face.show(mode="idle")

    async def hush(self) -> None:
        """A tap on the screen: Luna stops talking at once."""
        while not self.replies.empty():
            self.replies.get_nowait()
        if self.saying is not None and self.saying.returncode is None:
            self.saying.terminate()

    async def handle(self, message: dict[str, Any], sound: bytes | None) -> None:
        kind = message.get("type")
        if kind == "wake":
            self.said = ""
            await self.face.show(mode="listening", heard="", text="")
            await self.music.volume(DUCKED)
            if message.get("chime", True):  # with the request already being said, a chime would cover it
                await self.chime("wake")
        elif kind == "listen":
            await self.face.show(mode="listening", heard="", text="")
            await self.chime("listen")
        elif kind == "heard":
            self.said = ""
            await self.face.show(mode="thinking", heard=str(message.get("text") or ""), text="")
        elif kind in ("idle", "error"):
            if kind == "error":
                await self.chime("error")
            if not self.speaking:
                await self.music.volume(FULL)
                await self.face.show(mode="idle")
        elif kind == "play" and sound is not None:
            await self.replies.put((sound, str(message.get("text") or "")))
        elif kind == "face":
            await self.face.show(weather=str(message.get("weather") or ""), next=message.get("next"))
        elif kind == "music":
            await self.music.play(str(message.get("query") or ""))
            await self.state()
            await self.face.show(mode="idle")
        elif kind == "control":
            await self.control(str(message.get("action")), str(message.get("value") or ""))

    async def control(self, action: str, value: str) -> None:
        music = self.music
        if action == "stop":
            await music.stop()
        elif action == "pause":
            await music.command("set_property", "pause", True)
        elif action == "resume":
            await music.command("set_property", "pause", False)
        elif action == "next":
            await music.command("playlist-next", "force")
        elif action in ("louder", "quieter"):
            level = media_volume() + (STEP if action == "louder" else -STEP)
            await asyncio.to_thread(set_media_volume, level)
        elif action == "volume" and value.isdigit():
            await asyncio.to_thread(set_media_volume, round(int(value) * 1.5))
        if action != "stop":
            await music.volume(FULL)
        await self.state()
        await self.face.show(mode="idle", title=music.title)

    async def titles(self) -> None:
        """What is playing, for «что играет»."""
        while True:
            if self.music.playing:
                title = await self.music.command("get_property", "media-title")
                if isinstance(title, str) and title != self.music.title and not title.startswith("ytdl://"):
                    self.music.title = title
                    await self.state()
            await self.face.show(title=self.music.title if self.music.playing else "")
            await asyncio.sleep(5)

    async def health(self) -> None:
        """The battery, once a minute, for Luna to pass on."""
        while True:
            self.battery = await asyncio.to_thread(battery)
            await self.state()
            await asyncio.sleep(BATTERY_SECONDS)

    async def line(self) -> None:
        attempt = 0
        while True:
            try:
                async with connect(
                    self.url,
                    additional_headers={"Authorization": f"Bearer {self.token}"},
                    max_size=8 * 1024 * 1024,
                    ping_interval=20,
                ) as ws:
                    self.ws, attempt = ws, 0
                    log.info("connected to Luna")
                    await self.state()
                    await self.face.show(online=True)
                    header: dict[str, Any] | None = None
                    async for frame in ws:
                        if isinstance(frame, str):
                            message = json.loads(frame)
                            if message.get("type") == "play":
                                header = message  # the sound comes in the next frame
                            else:
                                await self.handle(message, None)
                        elif header is not None:
                            await self.handle(header, frame)
                            header = None
            except (OSError, ConnectionClosed) as exc:
                log.warning("the line to Luna is down: %s: %s", type(exc).__name__, exc)
            self.ws = None
            await self.face.show(online=False, mode="idle")
            await asyncio.sleep(RETRY_SECONDS[min(attempt, len(RETRY_SECONDS) - 1)])
            attempt += 1

    async def watch_loop(self) -> None:
        """Log when this phone's own event loop was held: the line drops when pings go unanswered for 20 s."""
        while True:
            before = time.monotonic()
            await asyncio.sleep(TICK_SECONDS)
            if (late := time.monotonic() - before - TICK_SECONDS) >= STALL_SECONDS:
                log.warning("the event loop was held for %.1f s", late)

    async def run(self) -> None:
        await asyncio.gather(
            self.line(), self.microphone(), self.voice(), self.titles(), self.health(),
            self.face.serve(), self.face.light(), self.watch_loop(),
        )  # fmt: skip


def main() -> None:
    url = (CONFIG / "url").read_text().strip()
    token = (CONFIG / "token").read_text().strip()
    for tool in ("pulseaudio", "parec", "paplay", "mpv", "yt-dlp"):
        if shutil.which(tool) is None:
            log.warning("%s is not installed", tool)
    asyncio.run(Speaker(url, token).run())


if __name__ == "__main__":
    main()
