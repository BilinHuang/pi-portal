"""Centralized registry for modular built-in mini-applications.

Adding a new app only requires registering one AppSpec entry here — FastAPI router
mounting (main.py), page rendering dispatch (routers/services.py), and default
service seed metadata (seed_data.py) all consume this single source of truth.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple

from fastapi import APIRouter

from ..dependencies import CurrentIdentity
from ..models import Service
from . import (
    family_recipes,
    gitea_git,
    immich_photos,
    mac_ai_assistant,
    mac_video_transcode,
    midnight_cinema,
    music_stream,
    pi_power_console,
    secret_archive,
    smart_home_hub,
    vaultwarden,
    wireguard_panel,
    wechat_archive,
    wxbot_scheduler,
)


@dataclass(frozen=True)
class AppSpec:
    slug: str
    name: str
    description: str
    icon: str
    tier: str
    status: str
    sort_order: int
    open_in_new_tab: bool
    router: APIRouter
    render_page: Callable[[Service, CurrentIdentity], str]

    def to_seed_dict(self) -> Dict[str, object]:
        return {
            "slug": self.slug,
            "name": self.name,
            "description": self.description,
            "icon": self.icon,
            "tier": self.tier,
            "target_url": f"/apps/{self.slug}",
            "open_in_new_tab": self.open_in_new_tab,
            "status": self.status,
            "sort_order": self.sort_order,
        }


APP_REGISTRY: Tuple[AppSpec, ...] = (
    AppSpec(
        slug="wechat-archive", name="微信聊天记录", description="搜索、阅读和分享归档消息。",
        icon="💬", tier="18+", status="active", sort_order=6, open_in_new_tab=False,
        router=wechat_archive.router, render_page=wechat_archive.render_page,
    ),
    AppSpec(
        slug="mac-ai-assistant",
        name="Mac 本地大模型",
        description="挂载于 Mac 节点的 Ollama 本地推理服务。",
        icon="🧠",
        tier="6+",
        status="offline",
        sort_order=4,
        open_in_new_tab=False,
        router=mac_ai_assistant.router,
        render_page=mac_ai_assistant.render_page,
    ),
    AppSpec(
        slug="smart-home-hub",
        name="智能家居",
        description="传感器监控与自动化规则编排。",
        icon="🏡",
        tier="6+",
        status="wip",
        sort_order=5,
        open_in_new_tab=False,
        router=smart_home_hub.router,
        render_page=smart_home_hub.render_page,
    ),
    AppSpec(
        slug="family-recipes",
        name="家庭菜谱",
        description="日常采购清单与菜谱归档。",
        icon="🍲",
        tier="9+",
        status="active",
        sort_order=1,
        open_in_new_tab=False,
        router=family_recipes.router,
        render_page=family_recipes.render_page,
    ),
    AppSpec(
        slug="music-stream",
        name="音乐串流",
        description="Navidrome 无损音乐服务器。",
        icon="🎵",
        tier="9+",
        status="disabled",
        sort_order=2,
        open_in_new_tab=True,
        router=music_stream.router,
        render_page=music_stream.render_page,
    ),
    AppSpec(
        slug="immich-photos",
        name="私有相册",
        description="手机照片自动备份与时间线检索。",
        icon="🖼️",
        tier="12+",
        status="active",
        sort_order=1,
        open_in_new_tab=True,
        router=immich_photos.router,
        render_page=immich_photos.render_page,
    ),
    AppSpec(
        slug="mac-video-transcode",
        name="Mac 媒体转码",
        description="调用 Mac 硬件编码器处理视频转码任务。",
        icon="🎞️",
        tier="12+",
        status="offline",
        sort_order=2,
        open_in_new_tab=True,
        router=mac_video_transcode.router,
        render_page=mac_video_transcode.render_page,
    ),
    AppSpec(
        slug="gitea-git",
        name="代码仓库",
        description="轻量 Git 代码托管与 CI 节点。",
        icon="🦊",
        tier="12+",
        status="wip",
        sort_order=3,
        open_in_new_tab=True,
        router=gitea_git.router,
        render_page=gitea_git.render_page,
    ),
    AppSpec(
        slug="vaultwarden",
        name="密码金库",
        description="个人密码管理与双重验证。",
        icon="🔐",
        tier="15+",
        status="active",
        sort_order=1,
        open_in_new_tab=True,
        router=vaultwarden.router,
        render_page=vaultwarden.render_page,
    ),
    AppSpec(
        slug="wireguard-panel",
        name="网络隧道",
        description="Cloudflare 入口总览与悉尼家宽双通道回程代理（sing-box）。",
        icon="🛡️",
        tier="15+",
        status="active",
        sort_order=2,
        open_in_new_tab=False,
        router=wireguard_panel.router,
        render_page=wireguard_panel.render_page,
    ),
    AppSpec(
        slug="pi-power-console",
        name="Pi 按需唤醒控制",
        description="配置各服务空闲自动下线时长（默认 10m）与 systemd-socket-proxyd 单元。",
        icon="⚡",
        tier="15+",
        status="active",
        sort_order=4,
        open_in_new_tab=False,
        router=pi_power_console.router,
        render_page=pi_power_console.render_page,
    ),
    AppSpec(
        slug="wxbot-scheduler",
        name="微信 Bot 后台",
        description="Windows 微信机器人总控台：会话热情度/人设/回复规则同步、全局开关与 AI 定时推送调度。",
        icon="🤖",
        tier="15+",
        status="active",
        sort_order=5,
        open_in_new_tab=False,
        router=wxbot_scheduler.router,
        render_page=wxbot_scheduler.render_page,
    ),
    AppSpec(
        slug="midnight-cinema",
        name="私人影院",
        description="私人 4K 流媒体库。",
        icon="🎬",
        tier="18+",
        status="active",
        sort_order=3,
        open_in_new_tab=True,
        router=midnight_cinema.router,
        render_page=midnight_cinema.render_page,
    ),
    AppSpec(
        slug="secret-archive",
        name="私密归档",
        description="受限访问的加密文档与离线归档仓。",
        icon="🗄️",
        tier="18+",
        status="offline",
        sort_order=4,
        open_in_new_tab=True,
        router=secret_archive.router,
        render_page=secret_archive.render_page,
    ),
)

APP_REGISTRY_BY_SLUG: Dict[str, AppSpec] = {spec.slug: spec for spec in APP_REGISTRY}


def get_app_routers() -> List[APIRouter]:
    return [spec.router for spec in APP_REGISTRY]


def get_app_renderer(slug: str) -> Optional[Callable[[Service, CurrentIdentity], str]]:
    spec = APP_REGISTRY_BY_SLUG.get(slug)
    return spec.render_page if spec else None


def get_app_seed_services() -> List[Dict[str, object]]:
    return [spec.to_seed_dict() for spec in APP_REGISTRY]
