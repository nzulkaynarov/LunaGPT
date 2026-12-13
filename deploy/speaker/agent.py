"""The speaker in the room, on an old Android phone in Termux: Luna's ears and mouth, never her head.

It keeps one WebSocket open to Luna on the home server and sends the microphone into it without a pause,
16 kHz 16-bit mono from PulseAudio's OpenSL ES source. Luna listens for her name there and sends back what
to do: play her answer, start music, turn the volume, stop. Music and answers play through mpv to the
phone's output, which Android sends on to the paired Bluetooth speaker.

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
from pathlib import Path
from typing import Any

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed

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


def set_media_volume(level: int) -> None:
    _run("termux-volume", "music", str(max(0, min(15, level))))


class Speaker:
    def __init__(self, url: str, token: str) -> None:
        self.url, self.token = url, token
        self.music = Music()
        self.speaking = False
        self.ws: ClientConnection | None = None
        self.replies: asyncio.Queue[bytes] = asyncio.Queue()
        self.battery: dict[str, Any] = {}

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
            sound = await self.replies.get()
            self.speaking = True
            await self.state()
            await self.music.volume(DUCKED)
            with tempfile.NamedTemporaryFile(suffix=".ogg", dir=PREFIX / "tmp", delete=False) as file:
                file.write(sound)
            try:
                process = await asyncio.create_subprocess_exec(
                    "mpv", "--no-video", "--really-quiet", "--ao=pulse", file.name,
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                )  # fmt: skip
                await process.wait()
            finally:
                os.unlink(file.name)
            if self.replies.empty():
                self.speaking = False
                await self.music.volume(FULL)
                await self.state()

    async def handle(self, message: dict[str, Any], sound: bytes | None) -> None:
        kind = message.get("type")
        if kind == "wake":
            await self.music.volume(DUCKED)
            await self.chime("wake")
        elif kind == "listen":
            await self.chime("listen")
        elif kind in ("idle", "error"):
            if kind == "error":
                await self.chime("error")
            if not self.speaking:
                await self.music.volume(FULL)
        elif kind == "play" and sound is not None:
            await self.replies.put(sound)
        elif kind == "music":
            await self.music.play(str(message.get("query") or ""))
            await self.state()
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

    async def titles(self) -> None:
        """What is playing, for «что играет»."""
        while True:
            if self.music.playing:
                title = await self.music.command("get_property", "media-title")
                if isinstance(title, str) and title != self.music.title and not title.startswith("ytdl://"):
                    self.music.title = title
                    await self.state()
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
                log.warning("the line to Luna is down: %s", type(exc).__name__)
            self.ws = None
            await asyncio.sleep(RETRY_SECONDS[min(attempt, len(RETRY_SECONDS) - 1)])
            attempt += 1

    async def run(self) -> None:
        await asyncio.gather(self.line(), self.microphone(), self.voice(), self.titles(), self.health())


def main() -> None:
    url = (CONFIG / "url").read_text().strip()
    token = (CONFIG / "token").read_text().strip()
    for tool in ("pulseaudio", "parec", "paplay", "mpv", "yt-dlp"):
        if shutil.which(tool) is None:
            log.warning("%s is not installed", tool)
    asyncio.run(Speaker(url, token).run())


if __name__ == "__main__":
    main()
