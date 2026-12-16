"""Global configuration for Pi Stealth Portal."""
from __future__ import annotations

import os
import secrets
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent.parent
load_dotenv(BASE_DIR / "backend" / ".env", override=False)
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "dashboard.db"
FRONTEND_DIR = BASE_DIR / "frontend"

# Notification Hub. Process environment takes precedence over backend/.env.
NOTIFY_API_KEY = os.getenv("NOTIFY_API_KEY", "").strip()
NOTIFY_ROUTES = {
    level: [name.strip() for name in os.getenv(variable, default).split(",") if name.strip()]
    for level, variable, default in (
        ("info", "NOTIFY_CHANNELS_INFO", "wxpusher"),
        ("warning", "NOTIFY_CHANNELS_WARNING", "wxpusher"),
        ("critical", "NOTIFY_CHANNELS_CRITICAL", "wxpusher,bark"),
    )
}
WXPUSHER_APP_TOKEN = os.getenv("WXPUSHER_APP_TOKEN", "").strip()
WXPUSHER_UID = os.getenv("WXPUSHER_UID", "").strip()
WECOM_API_BASE_URL = os.getenv("WECOM_API_BASE_URL", "https://qyapi.weixin.qq.com").strip().rstrip("/")
WECOM_CORP_ID = os.getenv("WECOM_CORP_ID", "").strip()
WECOM_CORP_SECRET = os.getenv("WECOM_CORP_SECRET", "").strip()
WECOM_AGENT_ID = os.getenv("WECOM_AGENT_ID", "").strip()
WECOM_TO_USER = os.getenv("WECOM_TO_USER", "").strip()
BARK_BASE_URL = os.getenv("BARK_BASE_URL", "https://api.day.app").strip().rstrip("/")
BARK_DEVICE_KEY = os.getenv("BARK_DEVICE_KEY", "").strip()
BARK_SOUND = os.getenv("BARK_SOUND", "").strip()
WIN_WX_RELAY_URL = os.getenv("WIN_WX_RELAY_URL", "").strip()
WIN_WX_RELAY_TOKEN = os.getenv("WIN_WX_RELAY_TOKEN", "").strip()

# Windows WeChat Bot remote control & scheduled push endpoint
WIN_BOT_URL = os.getenv("WIN_BOT_URL", "").strip().rstrip("/")
BOT_API_TOKEN = os.getenv("BOT_API_TOKEN", "").strip()

# Gemini API Keys directory (supports Gemini1.key, gemini2.key, *.key)
KEYS_DIR = Path(os.getenv("PORTAL_KEYS_DIR", str(BASE_DIR / "keys")))

# Local 3-Tier Novel Reader root directory (Epoch -> Story/Meta -> Chapters)
NOVELS_DIR = Path(os.getenv("PORTAL_NOVELS_DIR", str(BASE_DIR / "novels")))

# Story Studio generated outputs directory
STUDIO_OUTPUT_DIR = DATA_DIR / "studio_outputs"
STUDIO_INPUT_DIR = DATA_DIR / "studio_inputs"

def _load_or_create_secret_key() -> str:
    env_key = os.getenv("DASHBOARD_SECRET_KEY", "").strip()
    if env_key:
        return env_key
    key_file = DATA_DIR / ".secret_key"
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if key_file.exists():
        existing = key_file.read_text(encoding="utf-8").strip()
        if len(existing) >= 32:
            return existing
    generated = secrets.token_hex(32)
    key_file.write_text(generated + "\n", encoding="utf-8")
    try:
        os.chmod(key_file, 0o600)
    except OSError:
        pass
    return generated


SECRET_KEY = _load_or_create_secret_key()
COOKIE_SECURE = os.getenv("PORTAL_COOKIE_SECURE", "").strip().lower() in ("1", "true", "yes")

SESSION_COOKIE_NAME = "pi_dash_session"
GUEST_COOKIE_NAME = "pi_dash_guest"
COOKIE_MAX_AGE = 60 * 60 * 24 * 30  # 30 days

# Internal permission tiers
ALL_TIERS = ["6+", "9+", "12+", "15+", "18+"]

# Public baseline tiers
DEFAULT_PUBLIC_TIERS = ["6+"]

# Category labels and subtitles
TIER_META = {
    "6+": {
        "label": "公共基础",
        "subtitle": "基础工具与节点状态",
    },
    "9+": {
        "label": "家庭共享",
        "subtitle": "共享媒体与生活工具",
    },
    "12+": {
        "label": "云端开发",
        "subtitle": "个人相册与代码仓库",
    },
    "15+": {
        "label": "核心网络",
        "subtitle": "密码金库与网络隧道",
    },
    "18+": {
        "label": "私密专区",
        "subtitle": "受限访问与私人归档",
    },
}

# Service operational status metadata
SERVICE_STATUS_META = {
    "active": {
        "label": "运行中",
        "badge_class": "status-tag-active",
        "is_available": True,
    },
    "standby": {
        "label": "待机（按需唤醒）",
        "badge_class": "status-tag-standby",
        "is_available": True,
    },
    "disabled": {
        "label": "已关闭",
        "badge_class": "status-tag-disabled",
        "is_available": False,
    },
    "offline": {
        "label": "暂不可用",
        "badge_class": "status-tag-offline",
        "is_available": False,
    },
    "wip": {
        "label": "待开发",
        "badge_class": "status-tag-wip",
        "is_available": False,
    },
}

AVAILABLE_SERVICE_STATUSES = {
    status_key
    for status_key, meta in SERVICE_STATUS_META.items()
    if meta.get("is_available")
}

# Node authentication & security boundaries
PHOTO_SYNC_TOKEN = os.getenv("PORTAL_PHOTO_SYNC_TOKEN", "").strip()
PHOTO_NODE_ROOTS_RAW = os.getenv("PORTAL_PHOTO_NODE_ROOTS", "").strip()
MAC_WORKER_TOKEN = os.getenv("MAC_WORKER_TOKEN", "").strip()
MAC_AI_ALLOWED_HOSTS = [
    h.strip().lower()
    for h in os.getenv("MAC_AI_ALLOWED_HOSTS", "").split(",")
    if h.strip()
]
MAX_TRANSCODE_UPLOAD_BYTES = int(os.getenv("PORTAL_TRANSCODE_MAX_UPLOAD_MB", "512")) * 1024 * 1024

DEFAULT_TIMEZONES = [
    {"id": "shanghai", "city": "上海", "country": "CN", "tz": "Asia/Shanghai"},
    {"id": "tokyo", "city": "东京", "country": "JP", "tz": "Asia/Tokyo"},
    {"id": "sydney", "city": "悉尼", "country": "AU", "tz": "Australia/Sydney"},
]

# Registration Security Questions (answers loaded from gitignored data/registration_answers.json or PORTAL_REG_ANSWERS_JSON)
def _load_external_reg_answers() -> dict:
    import json

    raw = os.getenv("PORTAL_REG_ANSWERS_JSON", "").strip()
    if raw:
        try:
            loaded = json.loads(raw)
            if isinstance(loaded, dict):
                return loaded
        except Exception:
            pass
    ans_file = DATA_DIR / "registration_answers.json"
    if ans_file.exists():
        try:
            loaded = json.loads(ans_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                return loaded
        except Exception:
            pass
    return {}


_EXTERNAL_REG_ANSWERS = _load_external_reg_answers()

REGISTRATION_IDENTITY_QUESTIONS = {
    "junior_high": {
        "prompt": "我初中是在哪所学校？",
        "answers": list(_EXTERNAL_REG_ANSWERS.get("identity", {}).get("junior_high", [])),
        "user_tag": "初中",
        "grant_tier": "6+",
    },
    "senior_high": {
        "prompt": "我高中是在哪所学校？",
        "answers": list(_EXTERNAL_REG_ANSWERS.get("identity", {}).get("senior_high", [])),
        "user_tag": "高中",
        "grant_tier": "<=9+",
    },
    "university": {
        "prompt": "我大学是在哪所学校？",
        "answers": list(_EXTERNAL_REG_ANSWERS.get("identity", {}).get("university", [])),
        "user_tag": "大学",
        "grant_tier": "<=12+",
    },
    "nickname": {
        "prompt": "家里人或发小叫我什么小名？",
        "answers": list(_EXTERNAL_REG_ANSWERS.get("identity", {}).get("nickname", [])),
        "user_tag": "家人",
        "grant_tier": "<=15+",
    },
}

REGISTRATION_LIFE_QUESTIONS = {
    "game": {
        "prompt": "说出一款我常玩的游戏",
        "answers": list(_EXTERNAL_REG_ANSWERS.get("life", {}).get("game", [])),
    },
    "sport": {
        "prompt": "我常做什么球类运动？",
        "answers": list(_EXTERNAL_REG_ANSWERS.get("life", {}).get("sport", [])),
    },
}
