"""Database initialization & service registration script for Pi Stealth Portal.

Production mode (default):
- Applies schema creation and migrations
- Creates an initial admin account ONLY if no admin exists yet, using
  PORTAL_INIT_ADMIN_PASSWORD or a freshly generated random password
- Syncs built-in & modular service definitions from APP_REGISTRY
- Seeds sample notes only if the notes table is empty
- Never creates demo accounts or demo activation codes

Demo mode (`--demo` or `PORTAL_SEED_DEMO=1`):
- Additionally creates demo `guest_user` and sample activation codes for local testing

Cleanup helper (`--revoke-demo-codes`):
- Deactivates any known legacy demo activation codes on an existing instance
"""
from __future__ import annotations

import argparse
import os
import secrets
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

DEMO_ACTIVATION_CODES = [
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


def seed(include_demo: bool = False, revoke_demo_codes: bool = False) -> None:
    Base.metadata.create_all(bind=engine)
    ensure_schema_migrations()
    db = SessionLocal()

    try:
        # 1. Production-safe initial admin bootstrap (only if no admin exists)
        existing_admin = db.query(User).filter(User.role == "admin").first()
        if not existing_admin:
            admin_username = os.getenv("PORTAL_INIT_ADMIN_USER", "admin").strip() or "admin"
            env_pwd = os.getenv("PORTAL_INIT_ADMIN_PASSWORD", "").strip()
            generated = False
            if not env_pwd:
                env_pwd = secrets.token_urlsafe(16)
                generated = True
            db.add(
                User(
                    username=admin_username,
                    password_hash=hash_password(env_pwd),
                    role="admin",
                    user_tag="管理员",
                )
            )
            if generated:
                print(
                    f"[INIT] Created initial admin '{admin_username}' with one-time generated password: {env_pwd}\n"
                    "       Please sign in and change this password immediately."
                )
            else:
                print(f"[INIT] Created initial admin '{admin_username}' using PORTAL_INIT_ADMIN_PASSWORD.")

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
                if s_data["slug"] in ("story-studio", "novel-reader") and existing_svc.tier == "6+":
                    existing_svc.tier = "18+"
                    existing_svc.sort_order = s_data["sort_order"]

        # 3. Optional demo data (strictly opt-in via --demo / PORTAL_SEED_DEMO=1)
        demo_code_names = [c["code"] for c in DEMO_ACTIVATION_CODES]
        if include_demo:
            if not db.query(User).filter(User.username == "guest_user").first():
                demo_pwd = os.getenv("PORTAL_DEMO_USER_PASSWORD", "user123")
                db.add(
                    User(
                        username="guest_user",
                        password_hash=hash_password(demo_pwd),
                        role="user",
                        user_tag="测试",
                    )
                )
            for c_data in DEMO_ACTIVATION_CODES:
                if not db.query(ActivationCode).filter(ActivationCode.code == c_data["code"]).first():
                    db.add(ActivationCode(**c_data))
        else:
            active_demo_codes = (
                db.query(ActivationCode)
                .filter(ActivationCode.code.in_(demo_code_names), ActivationCode.is_active == True)
                .all()
            )
            if revoke_demo_codes and active_demo_codes:
                for ac in active_demo_codes:
                    ac.is_active = False
                print(f"[SECURITY] Revoked {len(active_demo_codes)} legacy demo activation code(s).")
            elif active_demo_codes:
                names = ", ".join(ac.code for ac in active_demo_codes)
                print(
                    f"[WARNING] Active demo activation codes detected in database: {names}\n"
                    "          Run with --revoke-demo-codes (or disable them in Admin Center) before exposing publicly."
                )

        # 4. Seed sample Notes only when empty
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
            ]
            db.add_all(sample_notes)

        db.commit()
        mode_label = "demo" if include_demo else "production"
        print(f"✅ 数据同步与服务注册完成（mode={mode_label}）！")
    finally:
        db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Initialize Pi Stealth Portal database")
    parser.add_argument(
        "--demo",
        action="store_true",
        default=os.getenv("PORTAL_SEED_DEMO", "").strip().lower() in ("1", "true", "yes"),
        help="Include demo user and demo activation codes (for local testing only)",
    )
    parser.add_argument(
        "--revoke-demo-codes",
        action="store_true",
        help="Deactivate any legacy demo activation codes already present in the database",
    )
    args = parser.parse_args()
    seed(include_demo=args.demo, revoke_demo_codes=args.revoke_demo_codes)
