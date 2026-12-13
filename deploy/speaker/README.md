# The speaker in the room

An old Android phone in Termux with a Bluetooth speaker paired to it. People talk to it as «Луна, …»;
the phone only hears and plays, Luna on the home server does the rest.

```
phone (Termux)                                   luna-assistant (home server)
  mic ─ PulseAudio sles source ─ parec 16k ──ws──▶ /speaker :8765 (bearer token)
                                                    Vosk small-ru: «Луна» at the start of a phrase
                                                    webrtcvad: end of the request
                                                    transcription through the gateway
                                                    commands (music, volume, timer) or Luna's chat
  mpv ◀── answer (ogg) / music / control ───────ws─ as the member «Колонка» (adult, id −101)
   └─▶ Bluetooth speaker
```

- The speaker is a member with a negative id. What Luna sends it never reaches Telegram: a request middleware
  (`src/lunagpt/speaker/relay.py`) keeps it and it is voiced on the phone. A reminder rings aloud.
- Its model calls spend their own gateway key (`SPEAKER_GATEWAY_KEY`), not the family's.
- Its city for the weather is the owner's until it has its own.

- The words said many times a day («стоп», «тише», «громче», «пауза», «дальше») are in the Vosk grammar: a
  request made only of them is carried out at once, with no transcription.
- The phone's screen is Luna's face (`face.html`, served by the agent on the phone only, port 8377): the clock,
  the weather, the next timer, that she is listening or thinking, what she heard and what she says. A tap stops
  her voice. The first tap also keeps the screen from going dark. In a dark room only a dim clock is left.
- The phone's battery and whether the speaker is on the line go to HomeSec in Luna's heartbeat; the owner sees
  them in «🖥 Сервер» and is told of a hot battery, a fallen charger or a silent speaker.

## Server

`.env`: `SPEAKER_TOKEN` (any long random string) and `SPEAKER_GATEWAY_KEY` (a gateway key with the
luna-assistant models). With `SPEAKER_TOKEN` empty the speaker is off.

The Vosk model, once (about 45 MB):

```
mkdir -p /data/luna-speaker && cd /data/luna-speaker
curl -LO https://alphacephei.com/vosk/models/vosk-model-small-ru-0.22.zip && unzip vosk-model-small-ru-0.22.zip
```

`docker-compose.override.yml` publishes 8765 on the LAN address only.

## Phone

Termux, Termux:API and Termux:Boot from F-Droid; Termux allowed the microphone; battery optimisation off for
all three; the Bluetooth speaker paired and the phone on a charger. Then from this folder:

```
scp agent.py face.html install.sh luna-speaker:luna-speaker-src/
ssh luna-speaker 'cd luna-speaker-src && LUNA_SPEAKER_URL=ws://<server>:8765/speaker LUNA_SPEAKER_TOKEN=... bash install.sh'
```

The agent runs as a termux-services service (`sv status luna-speaker`, log in
`$PREFIX/var/log/sv/luna-speaker/current`) and is started on boot. A second install keeps the token.
