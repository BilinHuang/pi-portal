# Pi Portal 的手机通知和 CI 验收计划

## 启用手机通知

手机安装 Bark 并允许通知。两端独立向 Bark 发 HTTPS 请求，无需开放树莓派端口或把 Portal 的中枢密钥交给 GitHub。直发不会写入 Portal 的推送日志。

| 位置 | 必填 | 可选 |
| --- | --- | --- |
| GitHub 仓库 Settings → Secrets and variables → Actions | Repository secret `BARK_DEVICE_KEY` | Repository variable `BARK_BASE_URL` |
| 树莓派仓库的 `backend/.env` | `BARK_DEVICE_KEY` | `BARK_BASE_URL` |

默认使用 `https://api.day.app`。自建地址只填可信的 HTTPS 服务根地址，不含设备密钥、查询参数或 /push。GitHub 托管 runner 必须能访问该地址。树莓派复用现有 python-dotenv 和虚拟环境，进程变量优先。如果虚拟环境损坏且无法加载 dotenv，只有导出的环境变量可用。服务使用非默认端口时，更新时也要指定同一个 PORT。

- 工作流合入 main 后，在 Actions → Portal CI → Run workflow 选择 main，预期收到一条包含短 SHA、测试数量的静默通知，点击进入本次运行。PR 只跑检查。失败消息使用时效性级别，并显示失败阶段。强制取消、runner 不可用或工作流本身无法解析时无法保证送达。
- 树莓派首次使用先拉取包含新版脚本的代码，再执行 `bash scripts/update_pi.sh`。后续仍然手动运行该脚本。成功须通过 systemd 状态和本机 /api/v1/notify/health 响应结构检查。失败显示当前工作区 HEAD、失败步骤和耗时。拉取失败时 HEAD 仍可能是旧版本。
- 可在树莓派仓库根目录运行下面的独立测试。它会发送一条真实提醒，不会更新代码或重启服务。

```bash
.venv/bin/python scripts/pipeline_notify.py deploy success "$(git rev-parse --short HEAD)" "推送联调（未部署）"
```

发送器退出码 0 表示 Bark 服务已受理，1 表示未确认，2 表示缺密钥或参数有误。CI 和更新脚本只警告，不改变原检查结果。手机实际展示还受 iOS 设置影响。当前没有自动部署、自动回滚或强制合并限制。手动更新仍拉取远端最新代码，可能与此前通过检查的提交不同。

## 已实现的基线

main 推送、面向 main 的 PR 和手动运行均使用 Ubuntu 与 Python 3.12。检查任务限时 10 分钟。通知单独执行，只有 main 的推送或手动运行才将 Bark 密钥交给发送步骤。检查不依赖真实手机、微信账号或生产数据库。

| 检查 | 通过条件 |
| --- | --- |
| 依赖与语法 | 安装 backend/requirements.txt 成功，backend 和 scripts 可编译，更新脚本通过 bash -n，frontend/js 下的 JS 可按模块解析 |
| 后端 unittest | 自动发现至少一项，失败或异常均阻止检查通过。数量包含跳过项，具体结果看日志 |
| 现有业务回归 | Native 鉴权和兑换、推送路由和冷却、定时任务恢复及旧表迁移、WxBot 离线回退 |
| 手机推送 | 成功消息和链接、失败阶段、无密钥、超时脱敏、业务错误和重定向拒绝 |

本地复现时使用干净的临时检出和独立虚拟环境，在仓库根目录执行工作流中的命令。后端入口为 `python -m unittest discover -s backend/tests -v`。检查失败时先修能复现问题的最小用例，保留该用例作为回归测试。

## 已集成的回归测试

基础检查覆盖 01 空库双初始化与启动、02 历史库迁移、03 登录与权限矩阵、04 兑换码并发与重复兑换、05 部署脚本故障注入、06 通知回退和 07 调度器时区。部署用临时替身验证，不操作真实树莓派。

08 Watcher 在独立的 watcher 任务中运行，超时 5 分钟。main 推送和手动运行都执行。PR 比较合并提交与第一父提交，涉及 backend、scripts/myplan_watcher、scripts/pipeline_notify.py 或工作流时执行，无法判断时也执行。其他 PR 在任务摘要中说明跳过。无需安装浏览器或配置真实账号。详见 [TESTING.md](../scripts/myplan_watcher/TESTING.md)。

```bash
python -m pip install -r scripts/myplan_watcher/requirements.txt
python -m unittest discover -s scripts/myplan_watcher/tests -v
```

11 [浏览器测试](../tests/e2e/README.md) 独立安装 Chromium，运行四个视口的登录、兑换、阅读与退出流程及四项测试保护机制自检，限时 12 分钟。main 推送和手动运行均执行。PR 仅在前端、后端、浏览器测试、Watcher 或工作流发生变化时执行。

13 [SQLite 恢复演练](../tests/recovery/README.md) 通过 Actions → Portal CI → Run workflow 手动触发，限时 5 分钟。只验证合成数据的备份与恢复，不会回滚生产系统。

main 的通知等待所有本次应运行的任务结束后统一发送，任一失败都报失败。仅当每个必需任务都成功且报告非零测试数时通知成功。推送 ci/integration 本身不触发此工作流。

## 后续测试清单

下面列的是新增或扩展目标。每条用例使用临时目录和合成数据，外部服务用 HTTPX MockTransport 或本地替身。启动测试隔离整个数据目录，禁用真实调度与推送，禁止读取生产 .env、真实微信记录和浏览器会话。

| 优先级 | 场景与操作 | 验收条件 |
| --- | --- | --- |
| P1 | 微信归档合入后生成同秒消息、缺失媒体、撤销分享、跨会话请求 | 翻页无漏项或重复，失效链接不可读，媒体不可越权，路径不能逃出归档根目录 |
| P2 | 夜间生成 10 万条消息，采集首屏、深分页、搜索耗时与查询计划 | 先在固定环境建立基准，跟踪中位数与 P95，超出基准 30% 先告警，树莓派单独实测 |
| P2 | 树莓派隔离目录演练备份和恢复，模拟新版启动失败 | 用 SQLite 在线备份恢复到临时库并核对数据，旧版重新可用，媒体目录保持不变 |

## 发布顺序

1. 先补齐 P0，持续记录执行时间，常规检查目标 3 分钟以内。以 checks 为合并检查候选，通知结果不参与判定。
2. P1 拆为独立任务。按相关目录变更触发，公共鉴权或数据库变更跑全套。失败只保存脱敏日志和合成数据截图。
3. P2 按夜间或手动触发。完成恢复演练后再把部署改为指定已通过 CI 的 SHA，增加部署互斥和数据库备份。遇到不兼容迁移先停止写入并人工核对，避免直接恢复旧库覆盖新数据。
