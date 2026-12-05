"""Configuration shared by the headed and scheduled entry points."""
import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv

HERE = Path(__file__).resolve().parent
DATA = HERE.parents[1] / "data" / "myplan_watcher"
TARGET = "https://myplan.unsw.edu.au/app/audit?student_username=z5643298"


@dataclass(frozen=True)
class Config:
    url: str
    headless: bool
    executable: str | None
    notify_url: str
    api_key: str
    change_bark_level: str = "critical"


def load() -> Config:
    load_dotenv(HERE / ".env", interpolate=False)
    mode = os.getenv("HEADLESS", "true").strip().lower()
    if mode not in {"true", "false"}:
        raise ValueError("HEADLESS 必须为 true 或 false")
    url = os.getenv("NOTIFY_URL", "http://127.0.0.1:8000/api/v1/notify")
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or parts.hostname not in {"127.0.0.1", "::1", "localhost"}:
        raise ValueError("NOTIFY_URL 必须指向本机回环地址")
    key = os.getenv("NOTIFY_API_KEY", "").strip()
    if not key:
        raise ValueError("请在 watcher 的 .env 中填写与后端一致的 NOTIFY_API_KEY")
    change_level = os.getenv("CWAM_CHANGE_BARK_LEVEL", "critical").strip()
    if change_level not in {"critical", "timeSensitive"}:
        raise ValueError("CWAM_CHANGE_BARK_LEVEL 必须为 critical 或 timeSensitive")
    return Config(os.getenv("MYPLAN_URL", TARGET), mode == "true",
                  os.getenv("CHROMIUM_EXECUTABLE_PATH") or None, url, key, change_level)
