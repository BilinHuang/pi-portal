"""Database seeding script for Pi Stealth Portal.

Creates or updates:
- Default users: `admin` (`admin123`) and `guest_user` (`user123`)
- Pre-configured services including Story Studio (`story-studio`) and 3-Tier Novel Reader (`novel-reader`) under `18+`
- Pre-configured activation codes
- Default sample announcements & notes for 'pi-status-note'
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.app.apps.registry import get_app_seed_services
from backend.app.config import AVAILABLE_SERVICE_STATUSES
from backend.app.database import Base, SessionLocal, engine, ensure_schema_migrations
from backend.app.models import ActivationCode, Note, Service, User
from backend.app.security import hash_password


def seed():
    Base.metadata.create_all(bind=engine)
    ensure_schema_migrations()
    db = SessionLocal()

    try:
        # 1. Seed Users
        users_data = [
            ("admin", "admin123", "admin", "管理员"),
            ("guest_user", "user123", "user", "测试"),
        ]
        for username, pwd, role, tag in users_data:
            existing_user = db.query(User).filter(User.username == username).first()
            if not existing_user:
                db.add(
                    User(
                        username=username,
                        password_hash=hash_password(pwd),
                        password_plain=pwd,
                        role=role,
                        user_tag=tag,
                    )
                )
            else:
                if not getattr(existing_user, "password_plain", None):
                    existing_user.password_plain = pwd
                if getattr(existing_user, "user_tag", "普通") in (None, "", "普通"):
                    existing_user.user_tag = tag

        # 2. Seed core built-in services + modular apps from centralized APP_REGISTRY
        services_data = [
            {
                "slug": "pi-status-note",
                "name": "公告与便签",
                "description": "运行公告、备忘录与常用命令速记。",
                "icon": "📋",
                "tier": "6+",
                "target_url": "/apps/pi-status-note",
                "open_in_new_tab": False,
                "status": "active",
                "sort_order": 1,
            },
            {
                "slug": "speedtest-node",
                "name": "连接测速",
                "description": "服务器时钟偏差、往返延迟与上下行速率。",
                "icon": "🚀",
                "tier": "6+",
                "target_url": "/apps/speedtest-node",
                "open_in_new_tab": False,
                "status": "active",
                "sort_order": 2,
            },
            {
                "slug": "gemini-relay",
                "name": "Gemini中转站",
                "description": "自定义系统提示词，支持多密钥轮询的多轮对话与单轮直连。",
                "icon": "✨",
                "tier": "6+",
                "target_url": "/apps/gemini-relay",
                "open_in_new_tab": False,
                "status": "active",
                "sort_order": 3,
            },
            {
                "slug": "cwam",
                "name": "CWAM 追踪",
                "description": "成绩变化与考试检查窗口",
                "icon": "📈",
                "tier": "15+",
                "target_url": "/apps/cwam",
                "open_in_new_tab": False,
                "status": "active",
                "sort_order": 3,
            },
            {
                "slug": "story-studio",
                "name": "小说创作工坊",
                "description": "Gemini 多密钥流式扩写、剧情承接续写与灵感全篇创作。",
                "icon": "✍️",
                "tier": "18+",
                "target_url": "/apps/story-studio",
                "open_in_new_tab": False,
                "status": "active",
                "sort_order": 1,
            },
            {
                "slug": "novel-reader",
                "name": "本地小说阅读",
                "description": "三层目录结构（Epoch / 篇章设定 / 章节正文）沉浸式阅读器。",
                "icon": "📖",
                "tier": "18+",
                "target_url": "/apps/novel-reader",
                "open_in_new_tab": False,
                "status": "active",
                "sort_order": 2,
            },
            *get_app_seed_services(),
        ]

        for s_data in services_data:
            existing_svc = (
                db.query(Service).filter(Service.slug == s_data["slug"]).first()
            )
            if not existing_svc:
                db.add(
                    Service(
                        **s_data,
                        is_enabled=(s_data["status"] in AVAILABLE_SERVICE_STATUSES),
                    )
                )
            else:
                existing_svc.icon = s_data["icon"]
                existing_svc.name = s_data["name"]
                existing_svc.description = s_data["description"]
                # Ensure story-studio and novel-reader are migrated to 18+ if they were previously in 6+
                if s_data["slug"] in ("story-studio", "novel-reader") and existing_svc.tier == "6+":
                    existing_svc.tier = "18+"
                    existing_svc.sort_order = s_data["sort_order"]

        # 3. Seed Activation Codes
        codes_data = [
            {
                "code": "PASS-18-UNLIMITED",
                "description": "全功能通行码（解锁全部分区）",
                "grant_tier": "*",
                "grant_service_slug": None,
                "max_uses": -1,
            },
            {
                "code": "ONLY-18-INFINITE",
                "description": "私密专区激活码",
                "grant_tier": "18+",
                "grant_service_slug": None,
                "max_uses": -1,
            },
            {
                "code": "PASS-15-LIMIT3",
                "description": "限用 3 次：日常、云端与核心网络",
                "grant_tier": "<=15+",
                "grant_service_slug": None,
                "max_uses": 3,
            },
            {
                "code": "PASS-12-ONETIME",
                "description": "单次激活码：日常与云端开发",
                "grant_tier": "<=12+",
                "grant_service_slug": None,
                "max_uses": 1,
            },
            {
                "code": "PASS-APP-SECRET",
                "description": "限用 5 次：仅解锁『私人影院』",
                "grant_tier": None,
                "grant_service_slug": "midnight-cinema",
                "max_uses": 5,
            },
        ]

        for c_data in codes_data:
            existing_code = (
                db.query(ActivationCode)
                .filter(ActivationCode.code == c_data["code"])
                .first()
            )
            if not existing_code:
                db.add(ActivationCode(**c_data))

        # 4. Seed sample Notes
        if db.query(Note).count() == 0:
            sample_notes = [
                Note(
                    title="树莓派节点运行说明",
                    content="节点运行于 SQLite WAL 模式与 Systemd 守护进程。\n公网访问近期将切换至 Cloudflare Tunnel。",
                    category="bulletin",
                    priority="info",
                    is_pinned=True,
                    author="admin",
                ),
                Note(
                    title="常用运维命令",
                    content="sudo systemctl status pi-dashboard\ncd ~/Documents/WebApp/portal && git pull",
                    category="code",
                    priority="normal",
                    is_pinned=True,
                    author="admin",
                ),
                Note(
                    title="近期待办",
                    content="1. 配置 Cloudflare Tunnel 域名绑定\n2. 调试内网测速模块稳定性",
                    category="todo",
                    priority="normal",
                    is_pinned=False,
                    author="admin",
                ),
            ]
            db.add_all(sample_notes)

        db.commit()
        print("✅ 数据同步与服务注册完成！")
    finally:
        db.close()


if __name__ == "__main__":
    seed()
