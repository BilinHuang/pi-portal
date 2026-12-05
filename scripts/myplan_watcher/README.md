# UNSW myPlan c_gpa 监控

服务每小时启动一次 Chromium，打开配置的审计页，从 XHR / Fetch 的 `getauditinfo` 响应中提取唯一的 `c_gpa`，然后关闭浏览器。两个入口共用同一台机器上的 `portal/data/myplan_watcher/profile/`。请在最终运行服务的树莓派上完成一次人工登录。

## macOS 本地调试

从 `portal` 仓库根目录执行。以下示例使用 Python 3.12，服务源码要求 Python 3.10 或以上。Mac 端需要受当前 Playwright 版本支持的系统。[Playwright 系统要求](https://playwright.dev/python/docs/intro#system-requirements)

```sh
cd scripts/myplan_watcher
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m playwright install chromium
umask 077
cp -n .env.example .env
```

在本目录的 `.env` 中填写与后端一致的 `NOTIFY_API_KEY`。如果开发后端尚未启动，可从仓库根目录运行 `./scripts/run_dev.sh`。推送渠道在后端配置，各告警级别由后端路由。[Portal 推送中枢配置](../../README.md#notification-hub-推送中枢)

```sh
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python manual_login.py
.venv/bin/python watcher.py --once
```

在弹出的窗口中完成 UNSW SSO 和 MFA，出现提示时可选择 **Stay signed in**。人工登录会持续监听，在终端显示有效值及 JSON 路径后退出。若已登录但页面没有再次请求审计数据，可在同一窗口刷新。人工登录成功也会保存观测值并刷新心跳。随后运行的 `--once` 使用已保存的 Profile。

## 树莓派 Ubuntu ARM64

以下命令以 `pi` 用户在 Ubuntu 24.04 ARM64 上执行。Playwright 提供对应的 Chromium，浏览器缓存应归运行服务的用户所有。系统依赖安装使用 sudo。[Playwright 浏览器安装说明](https://playwright.dev/python/docs/browsers#install-system-dependencies)

```sh
cd /home/pi/Documents/WebApp/portal/scripts/myplan_watcher
sudo apt update
sudo apt install -y python3-venv tzdata
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
sudo .venv/bin/python -m playwright install-deps chromium
.venv/bin/python -m playwright install chromium
umask 077
cp -n .env.example .env
```

在树莓派的 watcher `.env` 中填写密钥。若使用系统 Chromium，可通过 `command -v chromium` 确认绝对路径，在 `.env` 中将 `CHROMIUM_EXECUTABLE_PATH` 设为该路径。Ubuntu 提供的系统安装方式为 `sudo snap install chromium`。使用这个选项时可跳过 Playwright 浏览器下载，并用下方人工登录和单次检查验证系统浏览器与驱动的兼容性。[Ubuntu Chromium 安装说明](https://snapcraft.io/install/chromium/ubuntu)

在 **pi 用户的桌面或 VNC 终端** 中运行以下命令。已部署的服务如果正占用 Profile，可先运行 `sudo systemctl stop myplan-watcher`。

```sh
cd /home/pi/Documents/WebApp/portal/scripts/myplan_watcher
.venv/bin/python manual_login.py
.venv/bin/python watcher.py --once
```

### 安装 systemd 服务

```sh
cd /home/pi/Documents/WebApp/portal/scripts/myplan_watcher
sudo install -m 0644 myplan-watcher.service /etc/systemd/system/myplan-watcher.service
sudo systemctl daemon-reload
sudo systemctl enable --now myplan-watcher
systemctl status myplan-watcher --no-pager
journalctl -u myplan-watcher -f
```

服务启动时立即检查，之后两次检查的开始时间相隔 60 分钟，加上或减去随机的 3 至 5 分钟。一次检查共用 45 秒的页面导航与响应等待期限。超时后先关闭 Chromium，等待 30 秒，再冷启动重试一次。两次尝试合计为一轮。补登或修改 `.env` 后执行 `sudo systemctl restart myplan-watcher` 即可立即检查。

## 配置和推送契约

| 环境变量 | 默认值或用途 |
| --- | --- |
| `MYPLAN_URL` | `https://myplan.unsw.edu.au/app/audit?student_username=z5643298` |
| `HEADLESS` | `true`。可设为 `false` 调试。人工登录始终显示窗口 |
| `CHROMIUM_EXECUTABLE_PATH` | 留空使用 Playwright 配套 Chromium |
| `NOTIFY_URL` | `http://127.0.0.1:8000/api/v1/notify`。部署时修改过后端端口的，相应调整此值 |
| `CWAM_CHANGE_BARK_LEVEL` | CWAM 变动默认为 `critical`，也可设为 `timeSensitive` |
| `NOTIFY_API_KEY` | 与后端配置相同的密钥，通过 `X-Notify-Key` 请求头发送 |

进程环境变量优先于本目录的 `.env`。每次 POST 发送 `source="myplan-watcher"`、`level`、`title` 和 `body`，按事件附上 `dedup_key` 和 `cooldown_sec`。后端也接受 Bearer 鉴权。可用 `curl -fsS http://127.0.0.1:8000/api/v1/notify/health` 检查已配置的渠道。[后端路由](../../backend/app/routers/notify.py) · [后端配置](../../backend/app/config.py)

| 事件 | 通知与状态 |
| --- | --- |
| 每次有效值（含首次） | 原子保存原始 `c_gpa` 和 JSON 路径，以悉尼时间刷新静默心跳 `❤️HH:MM(cwam: 值)`。固定 ID 为 `myplan-heartbeat`，每次更新均可投递 |
| 数值变化 | 先保存本次值和待发事件，再发送独立的 CWAM 紧急告警和最新心跳。数值与等价数字字符串视为相同。告警显示新旧值、差值（可计算时）及悉尼检测时间 |
| 字段缺失、多键或值无效 | 立即发送字段告警，保留上次有效值 |
| 登录过期 | `timeSensitive` 提示 VNC 补登，冷却 6 小时。恢复时发 `passive` 通知并刷新心跳 |
| 非鉴权连续失败至少 3 轮 | `active` 告警，冷却 4 小时 |

## 状态与排查

`portal/data/myplan_watcher/state.json` 原子保存最近成功值、路径、检查和成功时间、鉴权状态及连续失败次数。待发送事件及冷却时间也随状态保存。推送失败时后续检查会尝试补发，待发心跳会合并为最新一次。后端返回 `partial` 表示部分渠道已送达，可按日志 ID 核查。若进程恰在服务端投递成功与本地落盘之间终止，重启后可能重复投递。

- `--once` 返回 0 表示检查和推送均成功，1 表示检查失败或仍有待发事件，75 表示另一个进程持锁。守护进程空闲时释放锁，有头补登和定时检查可以共用同一 Profile。
- `AUTH_EXPIRED` 来自审计页面或审计接口。日志中“推送返回 HTTP 401”指向本机推送密钥，应检查两个服务的 `NOTIFY_API_KEY`。
- 查看字段异常时可直接按日志中的 JSON 路径定位。Profile、锁、状态及 `.env` 已加入 Git 忽略规则。诊断日志仅记录有关字段的路径和匹配数量，不写入完整审计响应。
