# SQLite 备份与恢复离线演练 (`tests/recovery`)

本目录包含 Pi Portal「13 SQLite 备份和恢复演练」的离线演练脚本与 `unittest` 验证套件，全程使用临时目录、合成数据、假凭据和 HTTPX 替身，不触碰真实 `data/`、真实媒体目录、`.env`、密钥、`systemd` 或生产更新脚本。

## 运行方式

在仓库根目录使用独立的 Python 3.12 虚拟环境执行：

```bash
# 运行完整恢复演练测试套件
.venv/bin/python -m unittest discover -s tests/recovery -v

# 运行独立离线演练脚本（输出 JSON 演练报告）
.venv/bin/python tests/recovery/drill.py
```

## 覆盖场景与校验项

1. **WAL 未 checkpoint 的已提交数据**：禁用 `wal_autocheckpoint` 并持有读快照，确保新提交的账号、权限、任务、日志停留在 `dashboard.db-wal` 中（并反向证明直接复制主库文件会丢失这部分提交），使用 SQLite 在线备份 API（`sqlite3.Connection.backup`）完整捕获并恢复到独立临时路径。
2. **备份期间并发读写**：在在线备份分片执行期间并发运行读线程与写线程，验证不发生锁死、不破坏源库，备份恢复后通过完整性与外键检查且包含备份前全部基线数据。
3. **新版启动失败与模拟回退**：升级前先执行在线备份，在独立候选副本上模拟不兼容迁移导致启动失败，随后将升级前备份恢复到独立临时路径，挂载隔离的 FastAPI 路由（`auth`、`services`、`tasks`、`notify`）与 `TaskSchedulerService`，通过 HTTPX 校验健康检查、账号登录、权限边界、定时任务恢复与推送日志。
4. **损坏备份与不覆盖源库保护**：分别模拟文件头/页损坏、外键约束破坏、缺失核心表和备份文件不存在，验证恢复直接失败并报错，源库、已有目标文件和媒体目录均保持原样，且不残留 `.tmp` 临时文件。
5. **媒体目录完整性与防越界保护**：演练前后比对合成媒体目录的文件路径、大小、SHA-256 与修改时间；拒绝将恢复目标指向源库、备份文件本身或仓库真实 `data/` 目录。

## 模拟回退 vs. 真实旧版本启动验证的区别

| 维度 | 离线模拟回退（本演练已覆盖） | 真实旧版本启动验证（需单独执行） |
| --- | --- | --- |
| 执行环境 | 本地临时目录 + 当前分支代码 + 隔离 FastAPI 路由与 HTTPX 替身 | 独立 `git worktree` 或树莓派隔离目录，检出真实的旧版本 Git SHA |
| 验证内容 | SQLite 在线备份、WAL 一致性、外键与业务表核对、失败不覆盖源库、隔离路由与调度器加载恢复库 | 真实旧版本 `backend.app.main` / `uvicorn` 进程启动、旧版依赖与前端资源加载、真实端口健康检查 |
| 边界与前提 | 不执行 `git checkout`、不操作 `systemd`、不修改 `scripts/update_pi.sh` | 必须在确认无不兼容新数据覆盖风险后，在隔离目录中人工核对再决定是否切换生产 |

演练脚本输出的报告会明确标记 `verification_mode: "simulated_rollback"` 与 `real_old_version_boot_verified: false`，避免将离线模拟回退误判为真实旧版本启动验证。
