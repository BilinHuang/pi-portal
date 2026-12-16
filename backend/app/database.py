"""SQLite database setup with WAL mode optimized for Raspberry Pi TF cards."""
from __future__ import annotations

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import declarative_base, sessionmaker

from .config import DATA_DIR, DB_PATH

# Ensure data directory exists
DATA_DIR.mkdir(parents=True, exist_ok=True)

SQLALCHEMY_DATABASE_URL = f"sqlite:///{DB_PATH}"

engine = create_engine(
    SQLALCHEMY_DATABASE_URL,
    connect_args={"check_same_thread": False, "timeout": 15},
)


@event.listens_for(engine, "connect")
def _set_sqlite_pragma(dbapi_connection, connection_record):
    """Optimize SQLite for SD/TF card longevity and low memory footprint."""
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL;")
    cursor.execute("PRAGMA synchronous=NORMAL;")
    cursor.execute("PRAGMA temp_store=MEMORY;")
    cursor.execute("PRAGMA cache_size=-8000;")
    cursor.execute("PRAGMA foreign_keys=ON;")
    cursor.close()


SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


def ensure_schema_migrations():
    """Ensure newly added columns exist in an existing SQLite DB without data loss."""
    with engine.begin() as conn:
        # 1. Services table migrations
        svc_rows = conn.execute(text("PRAGMA table_info(services);")).fetchall()
        if svc_rows:
            col_names = {r[1] for r in svc_rows}
            if "status" not in col_names:
                conn.execute(
                    text(
                        "ALTER TABLE services ADD COLUMN status VARCHAR(20) NOT NULL DEFAULT 'active';"
                    )
                )

        # 2. Users table migrations for Password Inspection, User Tag & AI Quotas
        user_rows = conn.execute(text("PRAGMA table_info(users);")).fetchall()
        if user_rows:
            user_cols = {r[1] for r in user_rows}
            if "password_plain" in user_cols:
                conn.execute(
                    text(
                        "UPDATE users SET password_plain = '' WHERE password_plain IS NOT NULL AND password_plain != '';"
                    )
                )
            if "user_tag" not in user_cols:
                conn.execute(
                    text(
                        "ALTER TABLE users ADD COLUMN user_tag VARCHAR(32) NOT NULL DEFAULT '普通';"
                    )
                )
            if "ai_daily_limit" not in user_cols:
                conn.execute(
                    text(
                        "ALTER TABLE users ADD COLUMN ai_daily_limit INTEGER NOT NULL DEFAULT 50;"
                    )
                )
            if "ai_used_today" not in user_cols:
                conn.execute(
                    text(
                        "ALTER TABLE users ADD COLUMN ai_used_today INTEGER NOT NULL DEFAULT 0;"
                    )
                )
            if "ai_rpm_limit" not in user_cols:
                conn.execute(
                    text(
                        "ALTER TABLE users ADD COLUMN ai_rpm_limit INTEGER NOT NULL DEFAULT 10;"
                    )
                )
            if "ai_last_reset" not in user_cols:
                conn.execute(
                    text(
                        "ALTER TABLE users ADD COLUMN ai_last_reset DATETIME DEFAULT '1970-01-01 00:00:00';"
                    )
                )

        # 3. Scheduled tasks table migrations for AI prompt templates, sources, room_name & timezone
        task_rows = conn.execute(text("PRAGMA table_info(scheduled_tasks);")).fetchall()
        if task_rows:
            task_cols = {r[1] for r in task_rows}
            if "task_type" not in task_cols:
                conn.execute(
                    text(
                        "ALTER TABLE scheduled_tasks ADD COLUMN task_type VARCHAR(24) NOT NULL DEFAULT 'text';"
                    )
                )
            if "format_spec" not in task_cols:
                conn.execute(
                    text(
                        "ALTER TABLE scheduled_tasks ADD COLUMN format_spec TEXT NOT NULL DEFAULT '';"
                    )
                )
            if "sources" not in task_cols:
                conn.execute(
                    text(
                        "ALTER TABLE scheduled_tasks ADD COLUMN sources TEXT NOT NULL DEFAULT '';"
                    )
                )
            if "room_name" not in task_cols:
                conn.execute(
                    text(
                        "ALTER TABLE scheduled_tasks ADD COLUMN room_name VARCHAR(200) NOT NULL DEFAULT '';"
                    )
                )
            if "timezone" not in task_cols:
                conn.execute(
                    text(
                        "ALTER TABLE scheduled_tasks ADD COLUMN timezone VARCHAR(64) NOT NULL DEFAULT 'Australia/Sydney';"
                    )
                )
            conn.execute(
                text(
                    "UPDATE scheduled_tasks SET room_name = 'Billy' "
                    "WHERE room_id = 'wxid_8zh3cya18qsx12' AND (room_name IS NULL OR room_name = '');"
                )
            )


def get_db():
    """FastAPI dependency that yields a database session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
