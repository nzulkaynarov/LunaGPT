#!/data/data/com.termux/files/usr/bin/bash
# Install or update the speaker on the phone (Termux). Run from the folder with agent.py:
#
#   LUNA_SPEAKER_URL=ws://<luna-host>:8765/speaker LUNA_SPEAKER_TOKEN=... bash install.sh
#
# The token is written to ~/.config/luna-speaker/token (only this user can read it) and never printed.
# A second run updates agent.py and face.html and keeps the token unless a new one is given.
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
APP=$HOME/luna-speaker
CONFIG=$HOME/.config/luna-speaker
SERVICE=$PREFIX/var/service/luna-speaker

pkg install -y pulseaudio sox mpv termux-services termux-api >/dev/null
pip install --quiet --upgrade websockets yt-dlp

mkdir -p "$APP/sounds" "$CONFIG"
chmod 700 "$CONFIG"
cp "$HERE/agent.py" "$HERE/face.html" "$APP/"
if [ -n "${LUNA_SPEAKER_URL:-}" ]; then printf '%s\n' "$LUNA_SPEAKER_URL" >"$CONFIG/url"; fi
if [ -n "${LUNA_SPEAKER_TOKEN:-}" ]; then
  (umask 077 && printf '%s\n' "$LUNA_SPEAKER_TOKEN" >"$CONFIG/token")
fi
[ -s "$CONFIG/url" ] && [ -s "$CONFIG/token" ] || { echo "error: give LUNA_SPEAKER_URL and LUNA_SPEAKER_TOKEN" >&2; exit 1; }

# Short soft chimes: heard («Луна»), listening (only the name was said), and could not do it.
sox -n -r 48000 -c 1 "$APP/sounds/wake.wav" synth 0.09 sine 660 synth 0.09 sine 880 : synth 0.12 sine 990 fade 0 0.12 0.08 vol 0.35
sox -n -r 48000 -c 1 "$APP/sounds/listen.wav" synth 0.15 sine 880 fade 0 0.15 0.1 vol 0.35
sox -n -r 48000 -c 1 "$APP/sounds/error.wav" synth 0.12 sine 440 : synth 0.18 sine 330 fade 0 0.18 0.12 vol 0.35

# The service: termux-services keeps it running and starts it again when it falls.
mkdir -p "$SERVICE/log"
cat >"$SERVICE/run" <<EOF
#!/data/data/com.termux/files/usr/bin/sh
exec python -u $APP/agent.py 2>&1
EOF
cat >"$SERVICE/log/run" <<EOF
#!/data/data/com.termux/files/usr/bin/sh
mkdir -p $PREFIX/var/log/sv/luna-speaker
exec svlogd -tt $PREFIX/var/log/sv/luna-speaker
EOF
chmod +x "$SERVICE/run" "$SERVICE/log/run"

# On boot: no sleep, SSH, and the services.
BOOT=$HOME/.termux/boot/start-server.sh
mkdir -p "$(dirname "$BOOT")"
cat >"$BOOT" <<EOF
#!/data/data/com.termux/files/usr/bin/sh
termux-wake-lock
sshd
. $PREFIX/etc/profile.d/start-services.sh
EOF
chmod +x "$BOOT"

# shellcheck disable=SC1091
. "$PREFIX/etc/profile.d/start-services.sh" || true
sv-enable luna-speaker 2>/dev/null || true
sv restart luna-speaker 2>/dev/null || true
echo "luna-speaker installed"
