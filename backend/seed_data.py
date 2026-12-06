"""Database initialization & service registration script for Pi Stealth Portal.

Production mode (default — used by deploy_pi.sh and update_pi.sh):
- Applies schema creation and migrations
- Creates an initial admin account ONLY if no admin exists yet, using
  PORTAL_INIT_ADMIN_PASSWORD or a freshly generated random password
- Rotates any legacy admin account still using the hardcoded default password
  ('admin123'), while preserving passwords users have already changed
- Deactivates any legacy demo activation codes AND revokes PermissionGrant rows
  previously redeemed from those demo codes (preserving all non-demo grants)
- Syncs built-in & modular service definitions from APP_REGISTRY
- Seeds sample notes only if the notes table is empty

Demo mode (`--demo` or `PORTAL_SEED_DEMO=1`):
- Additionally creates demo `guest_user` and sample activation codes for local testing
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
from backend.app.models import ActivationCode, Note, PermissionGrant, Service, User
from backend.app.security import hash_password, verify_password

LEGACY_DEFAULT_ADMIN_PASSWORDS = ("admin123",)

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


def _resolve_bootstrap_admin_password() -> tuple[str, bool]:
    env_pwd = os.getenv("PORTAL_INIT_ADMIN_PASSWORD", "").strip()
    if env_pwd:
        return env_pwd, False
    return secrets.token_urlsafe(16), True


def seed(include_demo: bool = False, revoke_demo_codes: bool = True) -> None:
    Base.metadata.create_all(bind=engine)
    ensure_schema_migrations()
    db = SessionLocal()

    try:
        # 1. Production-safe initial admin bootstrap & legacy default password rotation
        admins = db.query(User).filter(User.role == "admin").all()
        if not admins:
            admin_username = os.getenv("PORTAL_INIT_ADMIN_USER", "admin").strip() or "admin"
            init_pwd, generated = _resolve_bootstrap_admin_password()
            db.add(
                User(
                    username=admin_username,
                    password_hash=hash_password(init_pwd),
                    role="admin",
                    user_tag="管理员",
                )
            )
            if generated:
                print(
                    f"[INIT] Created initial admin '{admin_username}' with one-time generated password: {init_pwd}\n"
                    "       Please sign in and change this password immediately."
                )
            else:
                print(f"[INIT] Created initial admin '{admin_username}' using PORTAL_INIT_ADMIN_PASSWORD.")
        elif not include_demo:
            for admin_user in admins:
                if any(verify_password(legacy, admin_user.password_hash) for legacy in LEGACY_DEFAULT_ADMIN_PASSWORDS):
                    new_pwd, generated = _resolve_bootstrap_admin_password()
                    admin_user.password_hash = hash_password(new_pwd)
                    if generated:
                        print(
                            f"[SECURITY] Rotated legacy default password for admin '{admin_user.username}' -> {new_pwd}\n"
                            "           Please sign in with this one-time password and update it."
                        )
                    else:
                        print(
                            f"[SECURITY] Rotated legacy default password for admin '{admin_user.username}' "
                            "using PORTAL_INIT_ADMIN_PASSWORD."
                        )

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

        # 3. Demo data (strictly opt-in) vs. Production cleanup (default)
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
        elif revoke_demo_codes:
            active_demo_codes = (
                db.query(ActivationCode)
                .filter(ActivationCode.code.in_(demo_code_names), ActivationCode.is_active == True)
                .all()
            )
            for ac in active_demo_codes:
                ac.is_active = False

            revoked_grants = (
                db.query(PermissionGrant)
                .filter(PermissionGrant.source_code.in_(demo_code_names))
                .delete(synchronize_session=False)
            )
            if active_demo_codes or revoked_grants:
                print(
                    f"[SECURITY] Disabled {len(active_demo_codes)} legacy demo activation code(s) "
                    f"and revoked {revoked_grants} demo-redeemed permission grant(s)."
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
        default=True,
        help="Deactivate legacy demo activation codes and revoke their permission grants (default in production)",
    )
    args = parser.parse_args()
    seed(include_demo=args.demo, revoke_demo_codes=not args.demo and args.revoke_demo_codes)
