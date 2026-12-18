"""Server-Driven Native Component Template Descriptors (Stealth-Protected).

Zero hidden service names, slugs, endpoints, or tier definitions need to be hardcoded
inside the iOS binary. Every native screen is assembled dynamically from descriptors
returned here ONLY after passing the exact same fail-closed Stealth 404 guard.
"""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from ..config import ALL_TIERS, SERVICE_STATUS_META, TIER_META
from ..database import get_db
from ..dependencies import (
    CurrentIdentity,
    ensure_service_access,
    get_current_identity,
    require_admin_or_404,
)
from ..models import Service

router = APIRouter(prefix="/api/native", tags=["native"])

# Server-side SF Symbol mapping so the iOS binary never hardcodes hidden service slugs.
SLUG_SF_SYMBOLS: Dict[str, str] = {
    "pi-status-note": "list.clipboard.fill",
    "speedtest-node": "gauge.with.dots.needle.67percent",
    "gemini-relay": "sparkles",
    "smart-home-hub": "house.fill",
    "mac-ai-assistant": "cpu.fill",
    "family-recipes": "fork.knife",
    "music-stream": "music.note.list",
    "immich-photos": "photo.on.rectangle.angled",
    "cwam": "chart.line.uptrend.xyaxis",
    "gitea-git": "chevron.left.forwardslash.chevron.right",
    "mac-video-transcode": "film.stack",
    "vaultwarden": "lock.shield.fill",
    "wireguard-panel": "network.badge.shield.half.filled",
    "pi-power-console": "bolt.fill",
    "wechat-archive": "bubble.left.and.bubble.right.fill",
    "wxbot-scheduler": "message.badge.waveform.fill",
    "story-studio": "pencil.and.scribble",
    "novel-reader": "book.pages.fill",
    "midnight-cinema": "play.tv.fill",
    "secret-archive": "archivebox.fill",
}


def sf_symbol_for_slug(slug: str) -> str | None:
    return SLUG_SF_SYMBOLS.get(slug)


def _build_descriptor(service: Service, identity: CurrentIdentity) -> Dict[str, Any]:
    """Assemble a generic native UI template descriptor for an authorized service."""
    slug = service.slug
    base: Dict[str, Any] = {
        "slug": service.slug,
        "title": service.name,
        "subtitle": service.description,
        "icon": service.icon,
        "sf_symbol": sf_symbol_for_slug(service.slug),
        "web_url": service.target_url,
    }

    if slug == "pi-status-note":
        return {
            **base,
            "template": "board_list",
            "endpoints": {
                "list": "/api/notes",
                "create": "/api/notes",
                "item": "/api/notes/{id}",
                "pin": "/api/notes/{id}/pin",
            },
            "config": {
                "create_label": "新建便签",
                "search_placeholder": "搜索便签",
                "can_write": identity.is_authenticated,
                "can_pin": identity.is_admin,
                "can_bulletin": identity.is_admin,
                "categories": [
                    {"key": "all", "label": "全部"},
                    {"key": "bulletin", "label": "公告"},
                    {"key": "memo", "label": "备忘"},
                    {"key": "todo", "label": "待办"},
                    {"key": "code", "label": "命令"},
                ],
            },
        }

    if slug == "speedtest-node":
        return {
            **base,
            "template": "network_probe",
            "endpoints": {
                "ping": "/api/speedtest/ping",
                "download": "/api/speedtest/download",
                "upload": "/api/speedtest/upload",
            },
            "config": {
                "sizes_mb": [2, 4, 8, 16],
                "default_size_mb": 4,
                "ping_samples": 12,
            },
        }

    if slug == "gemini-relay":
        return {
            **base,
            "template": "stream_chat",
            "endpoints": {
                "meta": "/api/relay/meta",
                "stream": "/api/relay/stream",
                "stop": "/api/relay/stop",
            },
            "config": {
                "requires_auth": True,
                "modes": [
                    {"key": "chat", "label": "多轮对话"},
                    {"key": "single", "label": "单轮直连"},
                ],
                "input_placeholder": "输入消息内容…",
            },
        }

    if slug == "novel-reader":
        return {
            **base,
            "template": "doc_tree_reader",
            "endpoints": {
                "tree": "/api/reader/tree",
                "content": "/api/reader/content",
            },
            "config": {
                "tier_labels": ["卷", "篇章", "章节"],
                "meta_section_label": "设定与大纲",
                "root_files_label": "卷级文档",
                "themes": ["dark", "warm", "oled"],
            },
        }

    if slug == "story-studio":
        return {
            **base,
            "template": "stream_workspace",
            "endpoints": {
                "meta": "/api/studio/meta",
                "events": "/api/studio/events",
                "stop": "/api/studio/stop",
                "output_item": "/api/studio/outputs/{filename}",
            },
            "config": {
                "effort_options": [
                    {"key": "low", "label": "Low"},
                    {"key": "medium", "label": "Medium"},
                    {"key": "high", "label": "High"},
                ],
                "default_effort": "high",
                "modes": [
                    {
                        "key": "rewrite",
                        "label": "错乱重写扩写",
                        "endpoint": "/api/studio/start_rewrite",
                        "primary_field": "text",
                        "primary_label": "待重写粗稿",
                        "primary_placeholder": "粘贴待解构重写的原始文本…",
                        "secondary_field": None,
                        "secondary_label": None,
                        "secondary_placeholder": None,
                    },
                    {
                        "key": "continue",
                        "label": "剧情承接续写",
                        "endpoint": "/api/studio/start_continue",
                        "primary_field": "context",
                        "primary_label": "前文内容",
                        "primary_placeholder": "粘贴已有前文…",
                        "secondary_field": "direction",
                        "secondary_label": "走向提示（可选）",
                        "secondary_placeholder": "期望的下一幕发展方向…",
                    },
                    {
                        "key": "idea",
                        "label": "灵感起草全篇",
                        "endpoint": "/api/studio/start_idea",
                        "primary_field": "idea",
                        "primary_label": "核心脑洞 / 梗概",
                        "primary_placeholder": "输入核心设定与冲突梗概…",
                        "secondary_field": None,
                        "secondary_label": None,
                        "secondary_placeholder": None,
                    },
                ],
            },
        }

    if slug == "music-stream":
        return {
            **base,
            "template": "audio_library",
            "endpoints": {
                "library": "/api/music/library",
                "stream": "/api/music/stream",
            },
            "config": {
                "all_playlist_label": "全部歌单",
                "search_placeholder": "搜索曲目或歌单",
            },
        }

    if slug == "cwam":
        return {
            **base,
            "template": "metric_timeline",
            "endpoints": {
                "observations": "/api/v1/cwam",
                "refresh": "/api/v1/cwam/refresh",
                "settings": "/api/v1/cwam/settings",
                "windows": "/api/v1/cwam/windows",
                "window_item": "/api/v1/cwam/windows/{id}",
            },
            "config": {
                "refresh_header_name": "X-CWAM-Refresh",
                "refresh_header_value": "1",
                "metric_label": "CWAM",
                "cadence_unit": "分钟",
                "timezone": "Australia/Sydney",
                "timezone_label": "悉尼时间",
                "window_term_placeholder": "学期（如 26T3）",
                "window_footer_hint": "轻点可修改学期与起止日期。",
            },
        }

    if slug == "immich-photos":
        return {
            **base,
            "template": "media_gallery",
            "endpoints": {
                "list": "/api/photos",
                "thumb": "/api/photos/{id}/thumb",
                "preview": "/api/photos/{id}/preview",
                "original": "/api/photos/{id}/original",
                "live_video": "/api/photos/{id}/live-video",
                "upload": "/api/photos/upload",
                "item": "/api/photos/{id}",
                "scan": "/api/photos/scan",
            },
            "config": {
                "supports_upload": True,
                "supports_delete": identity.is_admin,
                "web_fallback": True,
            },
        }

    if slug == "family-recipes":
        return {
            **base,
            "template": "recipes_board",
            "endpoints": {
                "data": "/api/recipes/data",
                "recipes": "/api/recipes",
                "recipe_item": "/api/recipes/{id}",
                "merge_shopping": "/api/recipes/merge-shopping",
                "shopping": "/api/recipes/shopping",
                "shopping_item": "/api/recipes/shopping/{id}",
                "clear_done": "/api/recipes/shopping/clear-done",
            },
            "config": {
                "categories": ["家常菜", "汤羹", "主食", "快手菜", "甜品"],
                "web_fallback": True,
            },
        }

    if slug == "mac-ai-assistant":
        return {
            **base,
            "template": "local_llm_chat",
            "endpoints": {
                "status": "/api/mac-ai/status",
                "config": "/api/mac-ai/config",
                "chat": "/api/mac-ai/chat",
            },
            "config": {
                "input_placeholder": "输入消息发送到本地模型…",
                "can_configure": identity.is_admin,
            },
        }

    if slug == "smart-home-hub":
        return {
            **base,
            "template": "iot_hub",
            "endpoints": {
                "state": "/api/smarthome/state",
                "probe": "/api/smarthome/lan/probe",
                "lan": "/api/smarthome/lan",
                "lan_item": "/api/smarthome/lan/{id}",
                "lan_wol": "/api/smarthome/lan/{id}/wol",
            },
            "config": {
                "can_manage": identity.is_admin,
            },
        }

    if slug == "mac-video-transcode":
        return {
            **base,
            "template": "job_queue_worker",
            "endpoints": {
                "state": "/api/transcode/state",
                "config": "/api/transcode/config",
                "jobs": "/api/transcode/jobs",
                "job_item": "/api/transcode/jobs/{id}",
                "job_download": "/api/transcode/jobs/{id}/download",
                "upload": "/api/transcode/upload",
                "photo_sync_trigger": "/api/transcode/photo-sync/trigger",
            },
            "config": {
                "can_configure": identity.is_admin,
                "default_preset": "mov_hevc_vt",
                "copy_command_toast": "已复制转码命令",
                "web_fallback": True,
            },
        }

    if slug == "gitea-git":
        return {
            **base,
            "template": "git_mirror_console",
            "endpoints": {
                "state": "/api/git/state",
                "config": "/api/git/config",
                "mirrors": "/api/git/mirrors",
                "mirror_sync": "/api/git/mirrors/{id}/sync",
                "mirror_item": "/api/git/mirrors/{id}",
            },
            "config": {
                "can_manage": identity.is_admin,
            },
        }

    if slug == "vaultwarden":
        return {
            **base,
            "template": "vault_console",
            "endpoints": {
                "state": "/api/vault/state",
                "config": "/api/vault/config",
                "hardening": "/api/vault/hardening",
                "backup": "/api/vault/backup",
            },
            "config": {
                "can_manage": identity.is_admin,
            },
        }

    if slug == "wireguard-panel":
        return {
            **base,
            "template": "tunnel_proxy_console",
            "endpoints": {
                "overview": "/api/tunnel/overview",
                "routes": "/api/tunnel/routes",
                "route_item": "/api/tunnel/routes/{id}",
                "cf_config": "/api/tunnel/cf/config",
                "cf_sync": "/api/tunnel/cf/sync",
                "cf_push": "/api/tunnel/cf/push",
                "proxy": "/api/tunnel/proxy",
                "proxy_config": "/api/tunnel/proxy/config",
                "direct_start": "/api/tunnel/proxy/direct/start",
                "direct_stop": "/api/tunnel/proxy/direct/stop",
                "rotate_credentials": "/api/tunnel/proxy/rotate-credentials",
                "rotate_token": "/api/tunnel/proxy/rotate-token",
                "export_units": "/api/tunnel/proxy/export-units",
            },
            "config": {
                "can_manage": identity.is_admin,
                "web_fallback": True,
            },
        }

    if slug == "pi-power-console":
        return {
            **base,
            "template": "power_console",
            "endpoints": {
                "state": "/api/pi-power/state",
                "global": "/api/pi-power/global",
                "service_item": "/api/pi-power/services/{id}",
                "service_units": "/api/pi-power/services/{id}/units",
                "generate_units": "/api/pi-power/generate-units",
                "wake": "/api/pi-power/wake/{id}",
            },
            "config": {
                "idle_presets": ["5m", "10m", "15m", "30m", "1h"],
            },
        }

    if slug == "wechat-archive":
        return {**base, "template": "wechat_archive",
                "endpoints": {"chats": "/api/wechat/chats", "messages": "/api/wechat/messages"},
                "config": {"web_fallback": True}}

    if slug == "wxbot-scheduler":
        return {
            **base,
            "template": "wxbot_scheduler",
            "endpoints": {
                "status": "/api/wxbot/status",
                "toggle": "/api/wxbot/toggle",
                "chats": "/api/wxbot/chats",
                "chat_configs": "/api/chat-configs",
                "sync": "/api/wxbot/chat-configs/sync",
                "memories": "/api/wxbot/memories",
                "memory_item": "/api/wxbot/memories/{room_id}",
                "style_cards": "/api/wxbot/style-cards",
                "style_card_item": "/api/wxbot/style-cards/{card_id}",
                "tasks": "/api/tasks",
                "task_item": "/api/tasks/{id}",
            },
            "config": {
                "can_manage": identity.is_admin,
                "default_timezone": "Australia/Sydney",
                "web_fallback": True,
            },
        }

    if slug == "midnight-cinema":
        return {
            **base,
            "template": "video_library",
            "endpoints": {
                "library": "/api/cinema/library",
                "stream": "/api/cinema/stream",
                "subtitle": "/api/cinema/subtitle",
                "progress": "/api/cinema/progress",
            },
            "config": {
                "search_placeholder": "搜索影片或分类",
                "web_fallback": True,
            },
        }

    if slug == "secret-archive":
        return {
            **base,
            "template": "file_vault",
            "endpoints": {
                "browse": "/api/archive/browse",
                "preview": "/api/archive/preview",
                "file": "/api/archive/file",
                "folder": "/api/archive/folder",
                "upload": "/api/archive/upload",
                "tags": "/api/archive/tags",
            },
            "config": {
                "search_placeholder": "搜索文件名、标签或正文",
                "web_fallback": True,
            },
        }

    return {
        **base,
        "template": "web_container",
        "endpoints": {
            "page": service.target_url,
        },
        "config": {
            "open_external": bool(
                service.target_url.startswith(("http://", "https://"))
                and service.open_in_new_tab
            ),
        },
    }


@router.get("/descriptor/{slug}")
def get_native_service_descriptor(
    slug: str,
    response: Response,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    """Return the server-driven native UI template descriptor for an authorized service (or Stealth 404)."""
    service = ensure_service_access(slug, identity, db)
    response.headers["Cache-Control"] = "no-store"
    return _build_descriptor(service, identity)


@router.get("/admin-schema")
def get_native_admin_schema(
    response: Response,
    identity: CurrentIdentity = Depends(require_admin_or_404),
):
    """Return admin metadata (tiers, statuses, tags, endpoints) strictly for admin accounts."""
    response.headers["Cache-Control"] = "no-store"
    tiers = [
        {
            "key": t,
            "label": f"{TIER_META.get(t, {}).get('label', t)} ({t})",
            "subtitle": TIER_META.get(t, {}).get("subtitle", ""),
        }
        for t in ALL_TIERS
    ]
    statuses = [
        {"key": k, "label": v["label"]}
        for k, v in SERVICE_STATUS_META.items()
    ]
    return {
        "tiers": tiers,
        "statuses": statuses,
        "user_tags": ["初中", "高中", "大学", "家人", "普通", "验证码"],
        "invite_tier_map": {
            "初中": "6+",
            "高中": "<=9+",
            "大学": "<=12+",
            "家人": "<=15+",
            "验证码": "<=9+",
        },
        "endpoints": {
            "users": "/api/admin/users",
            "invites": "/api/admin/invites",
            "codes": "/api/admin/codes",
            "services": "/api/admin/services",
        },
    }
