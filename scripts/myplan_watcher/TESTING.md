# myPlan Watcher 离线回归测试说明

本模块测试完全离线运行，不登录 UNSW SSO、不启动真实 Chromium、不读取生产 `.env` 或浏览器 Profile，也不触碰 systemd 服务。所有用例均基于临时目录、合成 XHR/Fetch 响应与零端口 `urllib` 传输替身。

## Linux CI 依赖

在 Ubuntu（如 `ubuntu-latest`）+ Python 3.12 环境中，只需安装 Python 包依赖：

```bash
python -m pip install -r scripts/myplan_watcher/requirements.txt
```

- **无需**执行 `playwright install chromium` 或 `playwright install-deps`：离线测试仅导入 `playwright.async_api` 的异常类型（`Error`、`TimeoutError`），不拉起浏览器二进制。
- 系统时区数据库：标准 Ubuntu runner 自带 `tzdata`（若在极简容器中运行且缺少 `Australia/Sydney`，安装 `tzdata` 即可）。
- 文件锁测试依赖 POSIX `fcntl.flock`（Linux / macOS 均原生支持）。

## 运行命令

在仓库根目录执行：

```bash
python -m compileall -q scripts/myplan_watcher
python -m unittest discover -s scripts/myplan_watcher/tests -v
```

CI 验收建议与主工作流一致，同时校验实际发现的测试数量大于 0（禁止静默跳过或 0 用例通过）：

```bash
python -m unittest discover -s scripts/myplan_watcher/tests -v 2>&1 | tee "$RUNNER_TEMP/watcher-tests.log"
count=$(awk '/^Ran [0-9]+ tests? in / {n=$2} END {print n+0}' "$RUNNER_TEMP/watcher-tests.log")
test "$count" -gt 0
```

如需在本机连同后端回归一起复现（使用独立 Python 3.12 虚拟环境）：

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r backend/requirements.txt -r scripts/myplan_watcher/requirements.txt
.venv/bin/python -m unittest discover -s scripts/myplan_watcher/tests -v
.venv/bin/python -m unittest discover -s backend/tests -v
```

## 建议的 GitHub Actions 触发路径

供集成工作流在 `pull_request` / `push` 上按路径拆分为独立 `watcher-tests` job（或与 `checks` 并行执行）：

```yaml
paths:
  - 'scripts/myplan_watcher/**'
  - 'backend/app/routers/notify.py'
  - 'backend/app/services/notify*'
  - '.github/workflows/ci.yml'
```

- 仅修改 `scripts/myplan_watcher/**` 或通知中枢契约相关文件时即可触发本任务；`workflow_dispatch` 与主分支全量校验建议始终包含本任务。
- 无需注入 `BARK_DEVICE_KEY` 或任何生产密钥。

## 回归覆盖范围

| 场景 | 测试文件 | 覆盖要点 |
| --- | --- | --- |
| 首次读取 | `tests/test_offline_regression.py`、`tests/test_watcher.py` | 合成 `getauditinfo` JSON 写入 `state.json`、`history` 记录 `term`、仅发静默心跳而不误发变动告警 |
| 相同结果不重复推送 | `tests/test_offline_regression.py`、`tests/test_watcher.py` | 数值与等价数字字符串（如 `83.5` / `"83.50"` / `" 83.500 "`）及带空白非数字文本均不重复触发变动告警 |
| 分数变动 | `tests/test_offline_regression.py`、`tests/test_watcher.py` | 上升正差值、下降负差值、非数字互转无差值、`critical`/`timeSensitive` 级别、先落盘后推送且重放不重复 |
| 登录失效与恢复 | `tests/test_offline_regression.py`、`tests/test_watcher.py` | 页面/接口 401/403、跳转 SSO、超时/导航错误停留在 SSO、伪造域名不误判、6h 冷却、失败计数归零及恢复通知 |
| 字段缺失与异常 | `tests/test_offline_regression.py`、`tests/test_watcher.py` | 缺键、多键、空/纯空白、`NaN`/`Inf`、容器/布尔/`None`，保留旧基线值并发送 `cwam` 字段告警 |
| 请求超时与传输 | `tests/test_offline_regression.py`、`tests/test_watcher.py` | 抓包超时携带 `last_issue`、`net::ERR_TIMED_OUT` 映射、30s 冷重启重试一次（二次成功恢复 / 人工模式不重试）、零端口 `urllib` 传输替身拒绝 302 重定向与非法状态、401 中止 / 503 跳过 / 超时保留队列 |
| 状态恢复与配置 | `tests/test_offline_regression.py`、`tests/test_watcher.py` | 进程重启恢复、旧 `last_heartbeat_date` 与旧心跳迁移、原子写盘失败回滚、`cadence` 损坏 JSON 与字段回退链、`.env` 与回环地址校验 |
| 文件锁 | `tests/test_offline_regression.py`、`tests/test_watcher.py` | 同进程与跨子进程 `fcntl.flock` 互斥、`watcher.run` 返回退出码 `75` 且不启动抓包、锁释放与异常退出后可恢复 |
| 退避、冷却与节拍 | `tests/test_offline_regression.py`、`tests/test_cadence.py` | 连续失败 3 次阈值、4h 冷却与成功清零、守护进程随机抖动与 `Busy` 跳过、`cadence` 5–1440 分钟钳制、60s 抖动容忍及窗口边界 |
