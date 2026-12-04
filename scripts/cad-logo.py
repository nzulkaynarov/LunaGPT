#!/usr/bin/env python3
"""Fetch Luna's profile picture from Telegram as the logo of the printed CAD pages.

The picture stays on this host (next to FreeCAD and Blender), not in the repository; the CAD worker
draws it in the header of every page and falls back to a drawn crescent when it is absent.

    uv run python scripts/cad-logo.py          # reads LUNA_TELEGRAM_BOT_TOKEN from .env
"""

import io
import os
import sys
from pathlib import Path

import httpx
from PIL import Image

from lunagpt.config import settings

SIZE_PX = 256
TARGET = Path(os.environ.get("CAD_RUNTIME_DIR", "/data/luna-cad/runtime")) / "brand" / "logo.png"


def main() -> int:
    token = settings.luna_telegram_bot_token
    if not token:
        print("error: LUNA_TELEGRAM_BOT_TOKEN is not set", file=sys.stderr)
        return 1
    api = f"https://api.telegram.org/bot{token}"
    try:
        with httpx.Client(timeout=30) as client:
            me = client.get(f"{api}/getMe").raise_for_status().json()["result"]
            photos = client.get(f"{api}/getUserProfilePhotos", params={"user_id": me["id"], "limit": 1})
            sizes = photos.raise_for_status().json()["result"]["photos"]
            if not sizes:
                print("error: the bot has no profile picture", file=sys.stderr)
                return 1
            largest = max(sizes[0], key=lambda s: s["width"])
            path = client.get(f"{api}/getFile", params={"file_id": largest["file_id"]}).raise_for_status().json()
            data = client.get(f"https://api.telegram.org/file/bot{token}/{path['result']['file_path']}")
            data.raise_for_status()
    except httpx.HTTPError as exc:  # the message of an HTTP error carries the URL, and the URL the token
        print(f"error: Telegram did not answer ({type(exc).__name__})", file=sys.stderr)
        return 1
    image = Image.open(io.BytesIO(data.content)).convert("RGB").resize((SIZE_PX, SIZE_PX), Image.Resampling.LANCZOS)
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    image.save(TARGET, "PNG")
    print(f"saved {TARGET} ({SIZE_PX}x{SIZE_PX})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
