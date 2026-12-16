PRAGMA foreign_keys=ON;

CREATE TABLE users (
    id INTEGER PRIMARY KEY,
    username VARCHAR(50) NOT NULL UNIQUE,
    password_hash VARCHAR(255) NOT NULL,
    password_plain VARCHAR(255),
    role VARCHAR(20) NOT NULL DEFAULT 'user',
    created_at DATETIME NOT NULL
);

CREATE TABLE services (
    id INTEGER PRIMARY KEY,
    slug VARCHAR(64) NOT NULL UNIQUE,
    name VARCHAR(100) NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    icon VARCHAR(64) NOT NULL DEFAULT '⚡',
    tier VARCHAR(10) NOT NULL DEFAULT '6+',
    target_url VARCHAR(500) NOT NULL,
    open_in_new_tab BOOLEAN NOT NULL DEFAULT 1,
    sort_order INTEGER NOT NULL DEFAULT 0,
    is_enabled BOOLEAN NOT NULL DEFAULT 1,
    created_at DATETIME NOT NULL
);

CREATE TABLE activation_codes (
    id INTEGER PRIMARY KEY,
    code VARCHAR(64) NOT NULL UNIQUE,
    description VARCHAR(200) DEFAULT '',
    grant_tier VARCHAR(64),
    grant_service_slug VARCHAR(64),
    max_uses INTEGER NOT NULL DEFAULT 1,
    used_count INTEGER NOT NULL DEFAULT 0,
    is_active BOOLEAN NOT NULL DEFAULT 1,
    created_at DATETIME NOT NULL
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

CREATE TABLE scheduled_tasks (
    id INTEGER PRIMARY KEY,
    trigger_type VARCHAR(16) NOT NULL,
    run_at VARCHAR(64) NOT NULL,
    room_id VARCHAR(128),
    content TEXT NOT NULL,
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

INSERT INTO users (id, username, password_hash, password_plain, role, created_at) VALUES
    (1, 'admin', 'pbkdf2_sha256$200000$89bb805b7eaa3781a61cb3f313420a47$11732a24d35e873063f916f112fbad053581f9a6e82f6ec248ea800f8f0a012a', 'admin123', 'admin', '2026-01-10 08:00:00'),
    (2, 'secadmin', 'pbkdf2_sha256$200000$fc854482320bc54781951a8de9798d2a$04700fa6d0eeb5b83ed2103c2d94ddb18864fbe021de01bb93ec84223773d711', 'CustomAdmin!2026', 'admin', '2026-01-11 09:00:00'),
    (3, 'alice', 'pbkdf2_sha256$200000$c7f52793dfe7b16f993a4dbbd6520a58$3a8003847b91d9760aa6ed03978d3b54ed4395b76d2b32c8cd4abd47a3748af4', 'AlicePass!2026', 'user', '2026-02-01 10:30:00'),
    (4, 'bob', 'pbkdf2_sha256$200000$4951193eae76d6903a34fc71811ecf7d$5bf4cc4499de104a4970cc2580f6bd4ce193db7707280dc06b204a2b11ef7ef3', '', 'user', '2026-02-02 11:45:00');

INSERT INTO services (id, slug, name, description, icon, tier, target_url, open_in_new_tab, sort_order, is_enabled, created_at) VALUES
    (1, 'pi-status-note', '旧便签名称', 'old desc', '📝', '6+', '/apps/pi-status-note', 0, 1, 1, '2026-01-10 08:00:00'),
    (2, 'story-studio', '小说创作工坊', 'old studio', '✍️', '6+', '/apps/story-studio', 0, 9, 1, '2026-01-10 08:00:00'),
    (3, 'novel-reader', '本地小说阅读', 'old reader', '📖', '6+', '/apps/novel-reader', 0, 10, 1, '2026-01-10 08:00:00'),
    (4, 'music-stream', '音乐串流', 'old music', '🎵', '9+', '/apps/music-stream', 1, 2, 0, '2026-01-15 12:00:00');

INSERT INTO activation_codes (id, code, description, grant_tier, grant_service_slug, max_uses, used_count, is_active, created_at) VALUES
    (1, 'PASS-18-UNLIMITED', 'demo 18+', '*', NULL, -1, 2, 1, '2026-01-10 08:00:00'),
    (2, 'PASS-12-ONETIME', 'demo 12+', '<=12+', NULL, 1, 1, 1, '2026-01-10 08:00:00'),
    (3, 'FAMILY-USED-2026', 'normal used code', '<=9+', NULL, 1, 1, 1, '2026-02-01 10:35:00'),
    (4, 'FRIEND-CINEMA-VIP', 'normal service code', NULL, 'midnight-cinema', 5, 2, 1, '2026-02-02 12:00:00');

INSERT INTO user_permissions (id, user_id, session_token, unlocked_tier, unlocked_service_slug, source_code, created_at) VALUES
    (1, 3, NULL, '<=9+', NULL, 'FAMILY-USED-2026', '2026-02-01 10:36:00'),
    (2, 3, NULL, '18+', NULL, 'PASS-18-UNLIMITED', '2026-02-01 10:40:00'),
    (3, 4, NULL, NULL, 'midnight-cinema', 'FRIEND-CINEMA-VIP', '2026-02-02 12:05:00'),
    (4, NULL, 'legacy-guest-token-001', '<=12+', NULL, 'PASS-12-ONETIME', '2026-02-03 14:00:00');

INSERT INTO scheduled_tasks (id, trigger_type, run_at, room_id, content, fallback_bark, status, created_at) VALUES
    (1, 'cron', '0 9 * * *', 'wxid_8zh3cya18qsx12', '每日早报', 1, 'PENDING', '2026-02-10 08:00:00'),
    (2, 'cron', '30 21 * * *', 'family@chatroom', '禁用中的提醒', 1, 'DISABLED', '2026-02-11 09:00:00'),
    (3, 'once', '2026-02-12T18:00:00+11:00', 'vip@chatroom', '已发送的历史任务', 0, 'SENT_WECHAT', '2026-02-12 07:00:00');

INSERT INTO notification_logs (id, source, level, title, body, dedup_key, channels_requested, delivery_results, status, created_at) VALUES
    (1, 'myplan-watcher', 'critical', '历史告警', '成绩单更新', 'myplan:1', '["wxpusher","bark"]', '{"wxpusher":"ok","bark":"ok"}', 'sent', '2026-02-15 03:00:00'),
    (2, 'deploy', 'info', '历史部署', '完成重启', 'deploy:1', '["bark"]', '{"bark":"ok"}', 'sent', '2026-02-16 04:00:00');

INSERT INTO node_notes (id, title, content, category, priority, is_pinned, author, created_at, updated_at) VALUES
    (1, '旧节点备忘', '保留的管理员便签', 'memo', 'normal', 1, 'secadmin', '2026-01-20 10:00:00', '2026-01-20 10:00:00');
