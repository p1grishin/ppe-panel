from __future__ import annotations

import os
import secrets
from contextlib import suppress
from pathlib import Path

from dotenv import load_dotenv

BASE = Path(__file__).resolve().parent.parent
load_dotenv(BASE / ".env", override=False)
DATA_DIR = Path(os.getenv("PPE_DATA_DIR", str(BASE / "data"))).resolve()
STATIC_DIR = BASE / "static"
TEMPLATE_DIR = BASE / "templates"
MAX_AUDIO_BYTES = 256 * 1024 * 1024
AUDIO_EXTENSIONS = {".mp3", ".wav", ".ogg", ".m4a", ".aac", ".flac"}


def get_secret(data_dir: Path) -> str:
    value = os.getenv("PPE_SECRET_KEY", "").strip()
    if value and value not in {"change-this-secret-key-for-your-project", "change-me"}:
        return value
    path = data_dir / ".session-key"
    if path.exists():
        return path.read_text(encoding="utf-8").strip()
    data_dir.mkdir(parents=True, exist_ok=True)
    value = secrets.token_urlsafe(48)
    try:
        with path.open("x", encoding="utf-8") as f:
            f.write(value)
        with suppress(OSError): path.chmod(0o600)
    except FileExistsError:
        value = path.read_text(encoding="utf-8").strip()
    return value
