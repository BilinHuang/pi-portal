"""Offline SQLite WAL online backup, verification, and isolated recovery drill.

This module is strictly offline and operates only on caller-provided temporary
paths. It never touches the repository's real ``data/`` directory, media
directories, ``.env`` files, systemd units, or production update scripts.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from typing import Any, Callable, Mapping, Sequence


REPO_ROOT = Path(__file__).resolve().parent.parent.parent
REAL_DATA_DIR = (REPO_ROOT / "data").resolve()

REQUIRED_TABLES: tuple[str, ...] = (
    "users",
    "user_permissions",
    "activation_codes",
    "services",
    "scheduled_tasks",
    "notification_logs",
    "node_notes",
)

# Deterministic logical projection of core business tables for recovery comparison.
SNAPSHOT_QUERIES: dict[str, str] = {
    "users": (
        "SELECT id, username, role, user_tag, ai_daily_limit, ai_used_today, ai_rpm_limit "
        "FROM users ORDER BY id ASC"
    ),
    "user_permissions": (
        "SELECT id, user_id, session_token, unlocked_tier, unlocked_service_slug, source_code "
        "FROM user_permissions ORDER BY id ASC"
    ),
    "activation_codes": (
        "SELECT id, code, grant_tier, grant_service_slug, max_uses, used_count, is_active "
        "FROM activation_codes ORDER BY id ASC"
    ),
    "services": (
        "SELECT id, slug, name, tier, target_url, status, is_enabled "
        "FROM services ORDER BY id ASC"
    ),
    "scheduled_tasks": (
        "SELECT id, trigger_type, run_at, timezone, room_id, room_name, task_type, "
        "content, fallback_bark, status "
        "FROM scheduled_tasks ORDER BY id ASC"
    ),
    "notification_logs": (
        "SELECT id, source, level, title, body, dedup_key, channels_requested, "
        "delivery_results, status "
        "FROM notification_logs ORDER BY id ASC"
    ),
    "node_notes": (
        "SELECT id, title, content, category, priority, is_pinned, author "
        "FROM node_notes ORDER BY id ASC"
    ),
}


class RecoveryError(Exception):
    """Base error for offline SQLite backup and recovery drill."""


class RecoveryValidationError(RecoveryError):
    """Raised when a backup, restored database, or media directory fails checks."""


class UnsafeTargetError(RecoveryError):
    """Raised when a target path would overwrite a source DB or touch real data."""


@dataclass(frozen=True)
class DatabaseVerificationResult:
    db_path: str
    journal_mode: str
    quick_check: list[str]
    integrity_check: list[str]
    foreign_key_violations: list[tuple[Any, ...]]
    row_counts: dict[str, int]
    snapshot: dict[str, list[tuple[Any, ...]]]


@dataclass(frozen=True)
class MediaFileEntry:
    rel_path: str
    size: int
    sha256: str
    mtime_ns: int


@dataclass(frozen=True)
class RollbackDrillReport:
    verification_mode: str
    real_old_version_boot_verified: bool
    new_version_error: str
    backup_path: str
    restored_path: str
    restored_row_counts: dict[str, int]
    media_files_verified: int
    distinction_note: str


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _is_relative_to(path: Path, ancestor: Path) -> bool:
    try:
        path.resolve().relative_to(ancestor.resolve())
        return True
    except ValueError:
        return False


def assert_isolated_path(path: Path, label: str = "target") -> None:
    """Reject any path inside the repository's real data/ directory."""
    resolved = path.resolve()
    if _is_relative_to(resolved, REAL_DATA_DIR):
        raise UnsafeTargetError(
            f"Refusing to touch real repository data directory for {label}: {resolved}"
        )


def capture_media_manifest(media_dir: Path) -> dict[str, MediaFileEntry]:
    """Capture deterministic path/size/SHA-256/mtime metadata for all media files."""
    root = media_dir.resolve()
    if not root.exists() or not root.is_dir():
        raise RecoveryValidationError(f"Media directory does not exist: {root}")
    manifest: dict[str, MediaFileEntry] = {}
    for item in sorted(root.rglob("*")):
        if item.is_file():
            rel = item.relative_to(root).as_posix()
            stat = item.stat()
            manifest[rel] = MediaFileEntry(
                rel_path=rel,
                size=stat.st_size,
                sha256=sha256_file(item),
                mtime_ns=stat.st_mtime_ns,
            )
    return manifest


def verify_media_unchanged(
    before: Mapping[str, MediaFileEntry],
    media_dir: Path,
) -> dict[str, MediaFileEntry]:
    """Assert that every file in ``media_dir`` is bit-for-bit and metadata unchanged."""
    after = capture_media_manifest(media_dir)
    if set(before.keys()) != set(after.keys()):
        added = sorted(set(after.keys()) - set(before.keys()))
        removed = sorted(set(before.keys()) - set(after.keys()))
        raise RecoveryValidationError(
            f"Media directory file list changed (added={added}, removed={removed})"
        )
    for rel, old_entry in before.items():
        new_entry = after[rel]
        if old_entry != new_entry:
            raise RecoveryValidationError(
                f"Media file modified: {rel} (before={old_entry}, after={new_entry})"
            )
    return after


def extract_business_snapshot(
    conn: sqlite3.Connection,
    tables: Sequence[str] = REQUIRED_TABLES,
) -> dict[str, list[tuple[Any, ...]]]:
    """Extract ordered business rows from all required tables."""
    snapshot: dict[str, list[tuple[Any, ...]]] = {}
    for table in tables:
        query = SNAPSHOT_QUERIES.get(table)
        if query is None:
            query = f"SELECT * FROM {table}"
        snapshot[table] = [tuple(row) for row in conn.execute(query).fetchall()]
    return snapshot


def verify_database(
    db_path: Path,
    required_tables: Sequence[str] = REQUIRED_TABLES,
    expected_snapshot: Mapping[str, Sequence[tuple[Any, ...]]] | None = None,
    subset_match: bool = False,
) -> DatabaseVerificationResult:
    """Validate SQLite file structure, integrity, foreign keys, and business rows.

    Parameters
    ----------
    db_path:
        Path to the SQLite database file to inspect.
    required_tables:
        Table names that must exist in ``sqlite_master``.
    expected_snapshot:
        Optional expected rows per table.
    subset_match:
        When ``False`` (default), every table in ``expected_snapshot`` must
        match exactly. When ``True`` (for concurrent-write online backups),
        every expected baseline row must be present in the snapshot.
    """
    if not db_path.exists() or not db_path.is_file():
        raise RecoveryValidationError(f"Database file not found: {db_path}")
    if db_path.stat().st_size == 0:
        raise RecoveryValidationError(f"Database file is empty: {db_path}")

    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(str(db_path), timeout=15)
        conn.execute("PRAGMA busy_timeout=15000;")
        conn.execute("PRAGMA foreign_keys=ON;")

        journal_mode = str(conn.execute("PRAGMA journal_mode;").fetchone()[0]).lower()
        quick_check = [str(r[0]) for r in conn.execute("PRAGMA quick_check;").fetchall()]
        if quick_check != ["ok"]:
            raise RecoveryValidationError(f"PRAGMA quick_check failed: {quick_check}")

        integrity_check = [str(r[0]) for r in conn.execute("PRAGMA integrity_check;").fetchall()]
        if integrity_check != ["ok"]:
            raise RecoveryValidationError(f"PRAGMA integrity_check failed: {integrity_check}")

        existing_tables = {
            str(r[0])
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table';"
            ).fetchall()
        }
        missing = [t for t in required_tables if t not in existing_tables]
        if missing:
            raise RecoveryValidationError(f"Missing required tables: {missing}")

        fk_violations = [tuple(r) for r in conn.execute("PRAGMA foreign_key_check;").fetchall()]
        if fk_violations:
            raise RecoveryValidationError(
                f"PRAGMA foreign_key_check found {len(fk_violations)} violation(s): {fk_violations}"
            )

        snapshot = extract_business_snapshot(conn, tables=required_tables)
        row_counts = {table: len(rows) for table, rows in snapshot.items()}
    except sqlite3.DatabaseError as exc:
        raise RecoveryValidationError(f"SQLite error while verifying {db_path}: {exc}") from exc
    finally:
        if conn is not None:
            conn.close()

    if expected_snapshot is not None:
        for table, expected_rows in expected_snapshot.items():
            actual_rows = snapshot.get(table)
            if actual_rows is None:
                raise RecoveryValidationError(f"Expected table missing from snapshot: {table}")
            expected_list = [tuple(r) for r in expected_rows]
            if subset_match:
                actual_set = set(actual_rows)
                missing_rows = [r for r in expected_list if r not in actual_set]
                if missing_rows:
                    raise RecoveryValidationError(
                        f"Table '{table}' missing {len(missing_rows)} expected baseline row(s)"
                    )
            else:
                if actual_rows != expected_list:
                    raise RecoveryValidationError(
                        f"Table '{table}' mismatch: expected {len(expected_list)} row(s), "
                        f"got {len(actual_rows)} row(s)"
                    )

    return DatabaseVerificationResult(
        db_path=str(db_path),
        journal_mode=journal_mode,
        quick_check=quick_check,
        integrity_check=integrity_check,
        foreign_key_violations=fk_violations,
        row_counts=row_counts,
        snapshot=snapshot,
    )


def _cleanup_sqlite_sidecars(db_path: Path) -> None:
    for suffix in ("-wal", "-shm"):
        sidecar = Path(f"{db_path}{suffix}")
        if sidecar.exists():
            sidecar.unlink()


def online_backup_sqlite(
    source_db: Path,
    backup_db: Path,
    *,
    pages: int = 8,
    sleep: float = 0.0,
    progress: Callable[[int, int, int], None] | None = None,
    required_tables: Sequence[str] = REQUIRED_TABLES,
) -> DatabaseVerificationResult:
    """Create a consistent backup using the SQLite Online Backup API.

    Writes to a staging file first, validates integrity and foreign keys, and
    atomically promotes the staging file to ``backup_db``.
    """
    assert_isolated_path(source_db, label="source_db")
    assert_isolated_path(backup_db, label="backup_db")
    if source_db.resolve() == backup_db.resolve():
        raise UnsafeTargetError("Backup destination must be distinct from source_db")
    if not source_db.exists():
        raise RecoveryValidationError(f"Source database does not exist: {source_db}")

    backup_db.parent.mkdir(parents=True, exist_ok=True)
    staging_db = backup_db.with_name(f".{backup_db.name}.staging.tmp")
    if staging_db.exists():
        staging_db.unlink()
    _cleanup_sqlite_sidecars(staging_db)

    src_conn: sqlite3.Connection | None = None
    dst_conn: sqlite3.Connection | None = None
    try:
        src_conn = sqlite3.connect(str(source_db), timeout=15)
        src_conn.execute("PRAGMA busy_timeout=15000;")
        src_conn.execute("PRAGMA query_only=ON;")

        dst_conn = sqlite3.connect(str(staging_db), timeout=15)
        src_conn.backup(dst_conn, pages=pages, sleep=sleep, progress=progress)
        dst_conn.commit()
    except sqlite3.DatabaseError as exc:
        raise RecoveryValidationError(f"Online backup failed: {exc}") from exc
    finally:
        if dst_conn is not None:
            dst_conn.close()
        if src_conn is not None:
            src_conn.close()

    try:
        verification = verify_database(staging_db, required_tables=required_tables)
        os.replace(staging_db, backup_db)
        _cleanup_sqlite_sidecars(staging_db)
        return DatabaseVerificationResult(
            db_path=str(backup_db),
            journal_mode=verification.journal_mode,
            quick_check=verification.quick_check,
            integrity_check=verification.integrity_check,
            foreign_key_violations=verification.foreign_key_violations,
            row_counts=verification.row_counts,
            snapshot=verification.snapshot,
        )
    except Exception:
        if staging_db.exists():
            staging_db.unlink()
        _cleanup_sqlite_sidecars(staging_db)
        raise


def restore_sqlite_to_isolated_path(
    backup_db: Path,
    target_db: Path,
    *,
    source_db: Path | None = None,
    required_tables: Sequence[str] = REQUIRED_TABLES,
    expected_snapshot: Mapping[str, Sequence[tuple[Any, ...]]] | None = None,
    subset_match: bool = False,
) -> DatabaseVerificationResult:
    """Validate a backup and restore it into an independent temporary path.

    Guarantees:
    - Refuses to overwrite ``source_db``, ``backup_db``, or anything under real ``data/``.
    - Validates ``backup_db`` BEFORE touching ``target_db``.
    - Restores via SQLite Online Backup API into a staging file, enables WAL +
      ``foreign_keys=ON``, verifies the staged file, and atomically replaces
      ``target_db`` only after all checks pass.
    - On any failure, ``source_db`` and any existing ``target_db`` remain intact.
    """
    assert_isolated_path(target_db, label="target_db")
    if backup_db.resolve() == target_db.resolve():
        raise UnsafeTargetError("Restore target must be distinct from backup_db")
    if source_db is not None and source_db.resolve() == target_db.resolve():
        raise UnsafeTargetError(
            "Refusing to overwrite source_db directly; restore to an isolated path first"
        )

    # Pre-flight validation on the backup itself before touching target_db.
    verify_database(
        backup_db,
        required_tables=required_tables,
        expected_snapshot=expected_snapshot,
        subset_match=subset_match,
    )

    target_db.parent.mkdir(parents=True, exist_ok=True)
    staging_db = target_db.with_name(f".{target_db.name}.restore.tmp")
    if staging_db.exists():
        staging_db.unlink()
    _cleanup_sqlite_sidecars(staging_db)

    src_conn: sqlite3.Connection | None = None
    dst_conn: sqlite3.Connection | None = None
    try:
        src_conn = sqlite3.connect(str(backup_db), timeout=15)
        src_conn.execute("PRAGMA query_only=ON;")
        dst_conn = sqlite3.connect(str(staging_db), timeout=15)
        src_conn.backup(dst_conn)
        dst_conn.execute("PRAGMA journal_mode=WAL;")
        dst_conn.execute("PRAGMA foreign_keys=ON;")
        dst_conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        dst_conn.commit()
    except sqlite3.DatabaseError as exc:
        raise RecoveryValidationError(f"Restore copy failed: {exc}") from exc
    finally:
        if dst_conn is not None:
            dst_conn.close()
        if src_conn is not None:
            src_conn.close()

    try:
        # Remove temporary staging WAL/SHM after TRUNCATE checkpoint so the main
        # restored DB file is self-contained before atomic replace.
        _cleanup_sqlite_sidecars(staging_db)
        verified = verify_database(
            staging_db,
            required_tables=required_tables,
            expected_snapshot=expected_snapshot,
            subset_match=subset_match,
        )
        _cleanup_sqlite_sidecars(target_db)
        os.replace(staging_db, target_db)
        return DatabaseVerificationResult(
            db_path=str(target_db),
            journal_mode=verified.journal_mode,
            quick_check=verified.quick_check,
            integrity_check=verified.integrity_check,
            foreign_key_violations=verified.foreign_key_violations,
            row_counts=verified.row_counts,
            snapshot=verified.snapshot,
        )
    except Exception:
        if staging_db.exists():
            staging_db.unlink()
        _cleanup_sqlite_sidecars(staging_db)
        raise


def run_simulated_upgrade_failure_and_rollback(
    *,
    source_db: Path,
    backup_db: Path,
    restored_db: Path,
    media_dir: Path,
    new_version_boot: Callable[[Path], None],
    expected_snapshot: Mapping[str, Sequence[tuple[Any, ...]]],
) -> RollbackDrillReport:
    """Execute a simulated new-version startup failure and rollback to ``restored_db``.

    Explicitly marks the result as ``simulated_rollback`` (not real old-version
    Git checkout / systemd startup verification).
    """
    media_before = capture_media_manifest(media_dir)
    online_backup_sqlite(source_db, backup_db)

    # Simulate new-version startup failure against a separate throwaway copy so
    # source_db is never mutated or overwritten during the drill.
    failed_upgrade_db = restored_db.with_name("failed_upgrade_candidate.db")
    online_backup_sqlite(source_db, failed_upgrade_db)

    try:
        new_version_boot(failed_upgrade_db)
    except Exception as exc:
        failure_reason = str(exc)
    else:
        raise RecoveryValidationError(
            "Expected simulated new-version startup to fail, but it succeeded"
        )

    restored_check = restore_sqlite_to_isolated_path(
        backup_db,
        restored_db,
        source_db=source_db,
        expected_snapshot=expected_snapshot,
    )
    media_after = verify_media_unchanged(media_before, media_dir)

    return RollbackDrillReport(
        verification_mode="simulated_rollback",
        real_old_version_boot_verified=False,
        new_version_error=failure_reason,
        backup_path=str(backup_db),
        restored_path=str(restored_db),
        restored_row_counts=restored_check.row_counts,
        media_files_verified=len(media_after),
        distinction_note=(
            "Offline simulated rollback only: verifies online backup, failure isolation, "
            "isolated DB restore, and in-process router/data checks. Real old-version startup "
            "verification requires checking out the previous Git SHA in an isolated worktree "
            "or staging Pi directory and booting its real uvicorn/FastAPI process against the "
            "restored DB copy."
        ),
    )


def _seed_standalone_drill_db(db_path: Path) -> None:
    """Create a minimal standalone WAL database matching Pi Portal core tables."""
    conn = sqlite3.connect(str(db_path), timeout=15)
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.executescript(
            """
            CREATE TABLE users (
                id INTEGER PRIMARY KEY,
                username VARCHAR(50) UNIQUE NOT NULL,
                password_hash VARCHAR(255) NOT NULL,
                role VARCHAR(20) NOT NULL DEFAULT 'user',
                user_tag VARCHAR(32) NOT NULL DEFAULT '普通',
                created_at DATETIME NOT NULL,
                ai_daily_limit INTEGER NOT NULL DEFAULT 50,
                ai_used_today INTEGER NOT NULL DEFAULT 0,
                ai_rpm_limit INTEGER NOT NULL DEFAULT 10,
                ai_last_reset DATETIME NOT NULL
            );
            CREATE TABLE user_permissions (
                id INTEGER PRIMARY KEY,
                user_id INTEGER REFERENCES users(id),
                session_token VARCHAR(64),
                unlocked_tier VARCHAR(10),
                unlocked_service_slug VARCHAR(64),
                source_code VARCHAR(64),
                created_at DATETIME NOT NULL
            );
            CREATE TABLE activation_codes (
                id INTEGER PRIMARY KEY,
                code VARCHAR(64) UNIQUE NOT NULL,
                description VARCHAR(200),
                grant_tier VARCHAR(64),
                grant_service_slug VARCHAR(64),
                max_uses INTEGER NOT NULL DEFAULT 1,
                used_count INTEGER NOT NULL DEFAULT 0,
                is_active BOOLEAN NOT NULL DEFAULT 1,
                created_at DATETIME NOT NULL
            );
            CREATE TABLE services (
                id INTEGER PRIMARY KEY,
                slug VARCHAR(64) UNIQUE NOT NULL,
                name VARCHAR(100) NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                icon VARCHAR(64) NOT NULL DEFAULT '⚡',
                tier VARCHAR(10) NOT NULL DEFAULT '6+',
                target_url VARCHAR(500) NOT NULL,
                open_in_new_tab BOOLEAN NOT NULL DEFAULT 1,
                sort_order INTEGER NOT NULL DEFAULT 0,
                status VARCHAR(20) NOT NULL DEFAULT 'active',
                is_enabled BOOLEAN NOT NULL DEFAULT 1,
                created_at DATETIME NOT NULL
            );
            CREATE TABLE scheduled_tasks (
                id INTEGER PRIMARY KEY,
                trigger_type VARCHAR(16) NOT NULL,
                run_at VARCHAR(64) NOT NULL,
                timezone VARCHAR(64) NOT NULL DEFAULT 'Australia/Sydney',
                room_id VARCHAR(128) DEFAULT '',
                room_name VARCHAR(200) DEFAULT '',
                task_type VARCHAR(24) NOT NULL DEFAULT 'text',
                content TEXT NOT NULL,
                format_spec TEXT DEFAULT '',
                sources TEXT DEFAULT '',
                fallback_bark BOOLEAN NOT NULL DEFAULT 1,
                status VARCHAR(32) NOT NULL DEFAULT 'PENDING',
                created_at DATETIME NOT NULL
            );
            CREATE TABLE notification_logs (
                id INTEGER PRIMARY KEY,
                source VARCHAR(128) NOT NULL,
                level VARCHAR(16) NOT NULL,
                title TEXT NOT NULL,
                body TEXT NOT NULL,
                dedup_key VARCHAR(256),
                channels_requested TEXT NOT NULL,
                delivery_results TEXT NOT NULL,
                status VARCHAR(16) NOT NULL,
                created_at DATETIME NOT NULL
            );
            CREATE TABLE node_notes (
                id INTEGER PRIMARY KEY,
                title VARCHAR(120) NOT NULL,
                content TEXT NOT NULL DEFAULT '',
                category VARCHAR(20) NOT NULL DEFAULT 'memo',
                priority VARCHAR(20) NOT NULL DEFAULT 'normal',
                is_pinned BOOLEAN NOT NULL DEFAULT 0,
                author VARCHAR(50) NOT NULL DEFAULT '节点管理员',
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL
            );
            """
        )
        ts = "2026-12-17 00:00:00"
        conn.execute(
            "INSERT INTO users VALUES (1, 'drill_admin', 'hash_a', 'admin', '管理员', ?, -1, 0, 60, ?)",
            (ts, ts),
        )
        conn.execute(
            "INSERT INTO users VALUES (2, 'drill_member', 'hash_b', 'user', '大学', ?, 50, 3, 10, ?)",
            (ts, ts),
        )
        conn.execute(
            "INSERT INTO user_permissions VALUES (1, 2, NULL, '<=12+', NULL, 'DRILL-CODE-1', ?)",
            (ts,),
        )
        conn.execute(
            "INSERT INTO activation_codes VALUES (1, 'DRILL-CODE-1', '演练码', '<=12+', NULL, 3, 1, 1, ?)",
            (ts,),
        )
        conn.execute(
            "INSERT INTO services VALUES (1, 'pi-status-note', '公告与便签', '演练服务', '📋', '6+', '/apps/pi-status-note', 0, 1, 'active', 1, ?)",
            (ts,),
        )
        conn.execute(
            "INSERT INTO scheduled_tasks VALUES (1, 'cron', '0 9 * * *', 'Australia/Sydney', 'room_1', '测试群', 'text', '早间演练提醒', '', '', 1, 'PENDING', ?)",
            (ts,),
        )
        conn.execute(
            "INSERT INTO notification_logs VALUES (1, 'drill', 'info', '演练标题', '演练正文', 'drill:1', '[\"bark\"]', '{\"bark\":{\"status\":\"sent\"}}', 'sent', ?)",
            (ts,),
        )
        conn.execute(
            "INSERT INTO node_notes VALUES (1, '演练便签', '离线恢复演练记录', 'memo', 'normal', 1, 'drill_admin', ?, ?)",
            (ts, ts),
        )
        conn.commit()
    finally:
        conn.close()


def main() -> int:
    """Run a self-contained offline backup/restore/rollback drill in a temp directory."""
    with tempfile.TemporaryDirectory(prefix="pi_portal_recovery_drill_") as tmp:
        root = Path(tmp)
        source_db = root / "source" / "dashboard.db"
        backup_db = root / "backups" / "dashboard.backup.db"
        restored_db = root / "restored" / "dashboard.restored.db"
        media_dir = root / "media"
        source_db.parent.mkdir(parents=True, exist_ok=True)
        (media_dir / "studio_outputs").mkdir(parents=True, exist_ok=True)
        (media_dir / "studio_outputs" / "sample.txt").write_text("offline-media-sample\n", encoding="utf-8")

        _seed_standalone_drill_db(source_db)
        # Write an un-checkpointed WAL transaction before backup
        writer = sqlite3.connect(str(source_db), timeout=15)
        try:
            writer.execute("PRAGMA wal_autocheckpoint=0;")
            writer.execute("PRAGMA foreign_keys=ON;")
            writer.execute(
                "INSERT INTO node_notes VALUES (2, 'WAL未落盘记录', '仅提交到WAL', 'bulletin', 'high', 1, 'drill_admin', '2026-12-17 00:01:00', '2026-12-17 00:01:00')"
            )
            writer.commit()
            expected_snapshot = extract_business_snapshot(writer)
        finally:
            writer.close()

        def failing_new_version(candidate_db: Path) -> None:
            conn = sqlite3.connect(str(candidate_db))
            try:
                conn.execute("DROP TABLE services;")
                conn.commit()
            finally:
                conn.close()
            raise RuntimeError("simulated new-version startup failed after breaking migration")

        report = run_simulated_upgrade_failure_and_rollback(
            source_db=source_db,
            backup_db=backup_db,
            restored_db=restored_db,
            media_dir=media_dir,
            new_version_boot=failing_new_version,
            expected_snapshot=expected_snapshot,
        )
        print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
