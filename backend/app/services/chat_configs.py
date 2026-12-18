"""Per-chat configuration store, validation, and merge logic for Windows wxbot."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from ..models import ScheduledTask, WxBotChatConfig, WxBotConfigMeta

DEFAULT_CHAT_CONFIG: Dict[str, Any] = {
    "enabled": True,
    "enthusiasm": 50,
    "temperature": None,
    "persona_preset": "default",
    "persona_prompt": "",
    "reply_rules": "",
    "style_card_id": "",
    "style_card": "",
    "max_reply_chars": None,
}

CONFIG_FIELD_NAMES = tuple(DEFAULT_CHAT_CONFIG.keys())

PERSONA_PRESETS: Dict[str, Dict[str, str]] = {
    "default": {
        "label": "默认朋友",
        "description": "沿用系统默认靠谱朋友人设",
    },
    "sharp_tongue": {
        "label": "嘴毒损友",
        "description": "毒舌损友吐槽风，问正经事仍靠谱作答",
    },
    "chill": {
        "label": "高冷简短",
        "description": "冷静克制、惜字如金、直给结论",
    },
    "cheerful": {
        "label": "捧场话痨",
        "description": "乐观热情、爱接梗捧场",
    },
    "assistant": {
        "label": "冷静助手",
        "description": "客观专业、少开玩笑",
    },
    "custom": {
        "label": "自定义",
        "description": "不叠加预设文本，完全由 persona_prompt / style_card 控制",
    },
}

ENTHUSIASM_TIERS: List[Dict[str, Any]] = [
    {
        "min": 0,
        "max": 0,
        "label": "潜水被动",
        "cooldown": "关闭",
        "hourly_limit": 0,
        "streak": 0,
        "active_window": "0s",
        "description": "仅响应 @Bilin、永久规则及显式 reply_rules",
    },
    {
        "min": 1,
        "max": 29,
        "label": "高冷克制",
        "cooldown": "30 分钟",
        "hourly_limit": 1,
        "streak": 1,
        "active_window": "120s",
        "description": "极少插话，回复简短克制",
    },
    {
        "min": 30,
        "max": 65,
        "label": "正常自然",
        "cooldown": "15 分钟",
        "hourly_limit": 2,
        "streak": 2,
        "active_window": "180s",
        "description": "默认平衡态（推荐默认 50）",
    },
    {
        "min": 66,
        "max": 85,
        "label": "热情健谈",
        "cooldown": "6 分钟",
        "hourly_limit": 4,
        "streak": 3,
        "active_window": "240s",
        "description": "积极接梗吐槽，语气更活泼",
    },
    {
        "min": 86,
        "max": 100,
        "label": "话痨显眼包",
        "cooldown": "2 分钟",
        "hourly_limit": 8,
        "streak": 5,
        "active_window": "300s",
        "description": "爱凑热闹连聊，拆短句互动感强",
    },
]


def _utc_iso(dt: Optional[datetime]) -> str:
    if dt is None:
        return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


def infer_chat_type(room_id: str, hint: str = "") -> str:
    if hint in ("group", "private"):
        return hint
    return "group" if str(room_id or "").endswith("@chatroom") else "private"


def _load_json_dict(raw: Optional[str]) -> Dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError):
        return {}


def validate_config_fields(
    data: Dict[str, Any],
    *,
    allow_display_name: bool = True,
) -> Dict[str, Any]:
    """Validate and normalize chat config fields per PI_CHAT_CONFIG_API.md."""
    cleaned: Dict[str, Any] = {}

    if allow_display_name and "display_name" in data:
        val = data["display_name"]
        if val is None:
            val = ""
        if not isinstance(val, str):
            raise ValueError("display_name must be a string")
        val = val.strip()
        if len(val) > 120:
            raise ValueError("display_name must be at most 120 characters")
        cleaned["display_name"] = val

    if "enabled" in data:
        val = data["enabled"]
        if not isinstance(val, bool):
            raise ValueError("enabled must be a boolean")
        cleaned["enabled"] = val

    if "enthusiasm" in data:
        val = data["enthusiasm"]
        if isinstance(val, bool) or not isinstance(val, int):
            raise ValueError("enthusiasm must be an integer between 0 and 100")
        if val < 0 or val > 100:
            raise ValueError("enthusiasm must be between 0 and 100")
        cleaned["enthusiasm"] = val

    if "temperature" in data:
        val = data["temperature"]
        if val is None or val == "":
            cleaned["temperature"] = None
        elif isinstance(val, bool) or not isinstance(val, (int, float)):
            raise ValueError("temperature must be a number between 0.0 and 1.5 or null")
        else:
            fval = round(float(val), 4)
            if fval < 0.0 or fval > 1.5:
                raise ValueError("temperature must be between 0.0 and 1.5")
            cleaned["temperature"] = fval

    if "persona_preset" in data:
        val = data["persona_preset"]
        if not isinstance(val, str) or val.strip() not in PERSONA_PRESETS:
            allowed = ", ".join(PERSONA_PRESETS.keys())
            raise ValueError(f"persona_preset must be one of: {allowed}")
        cleaned["persona_preset"] = val.strip()

    if "persona_prompt" in data:
        val = data["persona_prompt"]
        if val is None:
            val = ""
        if not isinstance(val, str):
            raise ValueError("persona_prompt must be a string")
        if len(val) > 2000:
            raise ValueError("persona_prompt must be at most 2000 characters")
        cleaned["persona_prompt"] = val

    if "reply_rules" in data:
        val = data["reply_rules"]
        if val is None:
            val = ""
        if not isinstance(val, str):
            raise ValueError("reply_rules must be a string")
        if len(val) > 2000:
            raise ValueError("reply_rules must be at most 2000 characters")
        cleaned["reply_rules"] = val

    if "style_card_id" in data:
        val = data["style_card_id"]
        if val is None:
            val = ""
        if not isinstance(val, str):
            raise ValueError("style_card_id must be a string")
        val = val.strip()
        if len(val) > 80:
            raise ValueError("style_card_id must be at most 80 characters")
        cleaned["style_card_id"] = val

    if "style_card" in data:
        val = data["style_card"]
        if val is None:
            cleaned["style_card"] = ""
        elif isinstance(val, str):
            if len(val) > 4000:
                raise ValueError("style_card text must be at most 4000 characters")
            cleaned["style_card"] = val
        elif isinstance(val, (dict, list)):
            serialized = json.dumps(val, ensure_ascii=False)
            if len(serialized) > 6000:
                raise ValueError("style_card JSON must be at most 6000 characters")
            cleaned["style_card"] = val
        else:
            raise ValueError("style_card must be a string, object, array, or null")

    if "max_reply_chars" in data:
        val = data["max_reply_chars"]
        if val is None or val == "":
            cleaned["max_reply_chars"] = None
        elif isinstance(val, bool) or not isinstance(val, int):
            raise ValueError("max_reply_chars must be an integer between 40 and 800 or null")
        else:
            if val < 40 or val > 800:
                raise ValueError("max_reply_chars must be between 40 and 800")
            cleaned["max_reply_chars"] = val

    return cleaned


def get_or_create_meta(db: Session) -> WxBotConfigMeta:
    meta = db.query(WxBotConfigMeta).filter(WxBotConfigMeta.id == 1).first()
    if meta is None:
        meta = WxBotConfigMeta(
            id=1,
            version=1,
            defaults_json=json.dumps(DEFAULT_CHAT_CONFIG, ensure_ascii=False),
        )
        db.add(meta)
        db.commit()
        db.refresh(meta)
    return meta


def get_effective_defaults(meta: WxBotConfigMeta) -> Dict[str, Any]:
    stored = _load_json_dict(meta.defaults_json)
    merged = dict(DEFAULT_CHAT_CONFIG)
    for key in CONFIG_FIELD_NAMES:
        if key in stored:
            merged[key] = stored[key]
    return merged


def merge_room_config(
    defaults: Dict[str, Any],
    row: WxBotChatConfig,
) -> Dict[str, Any]:
    overrides = _load_json_dict(row.overrides_json)
    effective: Dict[str, Any] = {"display_name": row.display_name or ""}
    for key in CONFIG_FIELD_NAMES:
        effective[key] = overrides[key] if key in overrides else defaults[key]
    effective["updated_at"] = _utc_iso(row.updated_at)
    return effective


def build_pull_payload(db: Session) -> Dict[str, Any]:
    """Build the GET /api/chat-configs payload per Section 3.1."""
    meta = get_or_create_meta(db)
    defaults = get_effective_defaults(meta)
    rows = db.query(WxBotChatConfig).order_by(WxBotChatConfig.updated_at.desc()).all()
    chats: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        chats[row.room_id] = merge_room_config(defaults, row)
    return {
        "version": int(meta.version),
        "defaults": defaults,
        "chats": chats,
    }


def apply_room_update(
    db: Session,
    room_id: str,
    raw_fields: Dict[str, Any],
    *,
    reset: bool = False,
    chat_type: str = "",
) -> Tuple[int, Optional[Dict[str, Any]], Dict[str, Any]]:
    """Persist a single-room partial update or reset and bump global version.

    Returns (new_version, effective_config_or_none, push_payload_for_win).
    """
    rid = (room_id or "").strip()
    if not rid or len(rid) > 128:
        raise ValueError("room_id must be a non-empty string up to 128 characters")

    meta = get_or_create_meta(db)
    defaults = get_effective_defaults(meta)
    now = datetime.now(timezone.utc)

    if reset:
        row = db.query(WxBotChatConfig).filter(WxBotChatConfig.room_id == rid).first()
        if row is not None:
            db.delete(row)
        meta.version = int(meta.version) + 1
        meta.updated_at = now
        db.commit()
        db.refresh(meta)
        return int(meta.version), None, {"version": int(meta.version), "room_id": rid, "reset": True}

    validated = validate_config_fields(raw_fields, allow_display_name=True)
    if not validated:
        raise ValueError("No valid configuration fields provided")

    row = db.query(WxBotChatConfig).filter(WxBotChatConfig.room_id == rid).first()
    if row is None:
        row = WxBotChatConfig(
            room_id=rid,
            display_name=validated.get("display_name", ""),
            chat_type=infer_chat_type(rid, chat_type),
            overrides_json="{}",
            updated_at=now,
        )
        db.add(row)
    else:
        if "display_name" in validated:
            row.display_name = validated["display_name"]
        if chat_type in ("group", "private"):
            row.chat_type = chat_type
        elif not row.chat_type:
            row.chat_type = infer_chat_type(rid)

    overrides = _load_json_dict(row.overrides_json)
    prev_card_id = overrides.get("style_card_id", "")
    for key in CONFIG_FIELD_NAMES:
        if key in validated:
            overrides[key] = validated[key]
    # When style_card_id is explicitly changed or cleared without passing style_card,
    # clear stale local style_card text so wxbot can auto-fill or clear imitation mode.
    if "style_card_id" in validated and "style_card" not in validated:
        if validated["style_card_id"] == "":
            overrides["style_card"] = ""
        elif validated["style_card_id"] != prev_card_id:
            overrides.pop("style_card", None)
    row.overrides_json = json.dumps(overrides, ensure_ascii=False)
    row.updated_at = now

    meta.version = int(meta.version) + 1
    meta.updated_at = now
    db.commit()
    db.refresh(meta)
    db.refresh(row)

    effective = merge_room_config(defaults, row)
    push_payload: Dict[str, Any] = {"version": int(meta.version), "room_id": rid}
    push_payload.update(validated)
    return int(meta.version), effective, push_payload


def apply_defaults_update(
    db: Session,
    raw_fields: Dict[str, Any],
) -> Tuple[int, Dict[str, Any], Dict[str, Any]]:
    """Persist global defaults update and bump global version.

    Returns (new_version, updated_defaults, full_replace_payload_for_win).
    """
    validated = validate_config_fields(raw_fields, allow_display_name=False)
    if not validated:
        raise ValueError("No valid default fields provided")

    meta = get_or_create_meta(db)
    defaults = get_effective_defaults(meta)
    defaults.update(validated)

    now = datetime.now(timezone.utc)
    meta.defaults_json = json.dumps(defaults, ensure_ascii=False)
    meta.version = int(meta.version) + 1
    meta.updated_at = now
    db.commit()
    db.refresh(meta)

    full_payload = build_pull_payload(db)
    push_payload = {
        "mode": "replace",
        "version": full_payload["version"],
        "defaults": full_payload["defaults"],
        "chats": full_payload["chats"],
    }
    return int(meta.version), defaults, push_payload


def list_merged_chats(
    db: Session,
    live_chats: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """Merge live Windows /chats, Pi DB overrides, and known scheduled-task rooms."""
    meta = get_or_create_meta(db)
    defaults = get_effective_defaults(meta)

    db_rows = {
        row.room_id: row
        for row in db.query(WxBotChatConfig).all()
    }
    merged: Dict[str, Dict[str, Any]] = {}

    # 1. Start with live rooms reported by Windows wxbot
    for item in live_chats or []:
        if not isinstance(item, dict):
            continue
        rid = str(
            item.get("room_id")
            or item.get("chat_id")
            or item.get("wxid")
            or item.get("id")
            or ""
        ).strip()
        if not rid:
            continue
        row = db_rows.get(rid)
        live_name = str(item.get("display_name") or "").strip()
        ctype = infer_chat_type(rid, str(item.get("chat_type") or ""))
        if row is not None:
            overrides = _load_json_dict(row.overrides_json)
            eff = merge_room_config(defaults, row)
            if not eff.get("display_name") and live_name:
                eff["display_name"] = live_name
            display_name = row.display_name or live_name or rid
            has_override = bool(overrides)
        else:
            overrides = {}
            eff = {"display_name": live_name, **defaults, "updated_at": ""}
            display_name = live_name or rid
            has_override = False

        merged[rid] = {
            "room_id": rid,
            "chat_type": ctype,
            "display_name": display_name,
            "has_override": has_override,
            "online_in_wxbot": True,
            "overrides": overrides,
            "effective_config": {"room_id": rid, **eff},
        }

    # 2. Add any Pi DB configured rooms not present in live list (e.g., Windows offline)
    for rid, row in db_rows.items():
        rid_clean = str(rid or "").strip()
        if not rid_clean or rid_clean in merged:
            continue
        overrides = _load_json_dict(row.overrides_json)
        eff = merge_room_config(defaults, row)
        merged[rid_clean] = {
            "room_id": rid_clean,
            "chat_type": infer_chat_type(rid_clean, row.chat_type or ""),
            "display_name": row.display_name or rid_clean,
            "has_override": bool(overrides),
            "online_in_wxbot": False,
            "overrides": overrides,
            "effective_config": {"room_id": rid_clean, **eff},
        }

    # 3. Also surface rooms known from scheduled_tasks so user can configure them easily
    task_rooms = (
        db.query(ScheduledTask.room_id, ScheduledTask.room_name)
        .filter(ScheduledTask.room_id.isnot(None), ScheduledTask.room_id != "")
        .all()
    )
    for rid_raw, rname_raw in task_rooms:
        rid = (rid_raw or "").strip()
        rname = (rname_raw or "").strip()
        if not rid:
            continue
        if rid in merged:
            if merged[rid]["display_name"] == rid and rname:
                merged[rid]["display_name"] = rname
                merged[rid]["effective_config"]["display_name"] = rname
            continue
        merged[rid] = {
            "room_id": rid,
            "chat_type": infer_chat_type(rid),
            "display_name": rname or rid,
            "has_override": False,
            "online_in_wxbot": False,
            "overrides": {},
            "effective_config": {"room_id": rid, "display_name": rname, **defaults, "updated_at": ""},
        }

    # Sort: customized first, then online_in_wxbot, then groups before private, then display_name
    result = list(merged.values())
    result.sort(
        key=lambda c: (
            0 if c["has_override"] else 1,
            0 if c["online_in_wxbot"] else 1,
            0 if c["chat_type"] == "group" else 1,
            (c["display_name"] or c["room_id"]).lower(),
        )
    )
    return result
