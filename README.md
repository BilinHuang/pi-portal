# Pi 5 Stealth Portal

专为树莓派 5（Raspberry Pi 5）与本地节点打造的轻量级、高隐蔽性个人服务门户与工具工作站。

采用 **Python FastAPI + SQLite (WAL 模式) + 原生 ES6/CSS** 单进程架构，常驻内存低、零碎文件写入，天然适配树莓派 TF 卡长期运行，并提供面向 iOS / watchOS 客户端的服务端驱动原生接口。

---

## 核心特性概览

### 1. 隐形安全模型（Stealth RBAC / 404 伪装）
- **未授权完全隐形**：基于**权限分级**控制可见性，未解锁的分区与服务在前端 DOM 与 API 响应中彻底剔除，不留任何占位符。
- **全局 404 伪装**：越权访问任何受保护 API 或子应用路由时，统一返回与不存在路径完全一致的 `404 Not Found`，防止扫描探测。
- **服务四态实时管控**：管理员可在首页或后台一键切换任意服务的运行状态：
  - `active`（运行中）：正常开放跳转。
  - `disabled`（已关闭）、`offline`（暂不可用）、`wip`（待开发）：卡片自动置灰并拦截跳转。
- **认证与传输加固**：认证接口内置 IP 防爆破限流；生产部署脚本复用持久化签名密钥并默认开启安全 Cookie。

### 2. 身份认证、外观主题与多端适配
- **统一身份胶囊**：右上角常驻身份胶囊（访客 / 已授权访客 / 管理员），收拢激活码兑换、管理中心、外观设置、登录、注册与退出入口。
- **自定义问答验证注册**：校验题库支持外置配置，注册时按所选问题动态展开输入框，验证通过后自动授予对应的用户分组标签与初始权限分级；同时支持管理员签发 1 小时有效的免问答临时注册码。
- **多套外观与 Liquid Glass**：支持暗色玻璃拟态、Apple Web 风格及 **Liquid Glass** 外观与实时预览，适配 iOS 安全区与内嵌 WebView 导航栏。
- **服务端驱动原生 API (`/api/native`)**：为移动端客户端提供令牌认证、SF Symbols 图标映射与动态服务模板描述符；所有描述符均复用相同的 Stealth 404 鉴权，客户端无需硬编码隐藏服务清单。

### 3. 管理中心（Admin Panel）与 AI 配额架构
- **账户与权限管理**：支持管理员查看用户分组标签、调整权限分级、签发临时注册码与激活码（支持绑定权限分级或单个服务）以及重置密码。
- **AI 算力配额与频次限制**：内置按用户维度的每日调用上限（`ai_daily_limit`，`-1` 为无限）与每分钟请求频次（`ai_rpm_limit`），UTC 跨日自动清零重置。

### 4. 内置核心子应用

门户采用集中式子应用注册表（`backend/app/apps/registry.py`），统一管理路由挂载、页面渲染与默认服务元数据。

#### 🤖 AI 与文本创作
- **小说创作工坊 (`/apps/story-studio`)**：
  - **多密钥池轮询与故障切换 (`keys/*.key`)**：自动扫描 `keys/` 下的 `.key` 文件，支持自动轮询或指定单 Key，遇 `429` 限流或配额耗尽时无缝切换。
  - **三大创作模式 + 可编辑 System Prompt**：支持「结构化重写扩写」（JSON 分幕解构 $\to$ 逐幕扩写）、「剧情承接续写」（自动提炼前情 + 截取末尾上下文）与「灵感起草全篇」（3~5 幕递进大纲），切换模式自动加载默认 `System Prompt` 并支持页面修改与重置。
  - **深度推理与流式监控**：支持配置推理深度（`thinkingConfig`），自动过滤内部思考链并通过 SSE 实时流式输出，支持随时中止、一键复制及历史记录归档（`data/studio_outputs/`）。
- **Gemini 中转站 (`/apps/gemini-relay`)**：支持多轮对话与单轮直连，仅登录用户可用，支持按用户隔离的流式中断控制。
- **Mac 本地大模型 (`/apps/mac-ai-assistant`)**：对接局域网 Mac 节点的 Ollama 本地推理服务。

#### 📖 阅读、影音与个人数据
- **本地小说阅读 (`/apps/novel-reader`)**：三层目录结构导航（分卷目录 / 篇章与设定 / 章节正文），支持字号缩放、暗色/暖灰/OLED 三套主题、键盘左右键切章及基于 `localStorage` 的进度续读。
- **私有相册 (`/apps/immich-photos`)**：支持照片索引、后台扫描、缩略图/预览/原图与实况视频查看及上传。
- **微信聊天记录 (`/apps/wechat-archive`)**：只读检索归档 SQLite，支持按日期/关键词/发送人/类型筛选、多选与限期限次加密分享（详见下方独立章节）。
- **家庭菜谱 (`/apps/family-recipes`)**、**音乐串流 (`/apps/music-stream`)**、**私人影院 (`/apps/midnight-cinema`)**、**私密归档 (`/apps/secret-archive`)**。

#### 🛠️ 运维、网络与自动化
- **微信 Bot 后台 (`/apps/wxbot-scheduler`)**：支持按会话设置热情度、发散度、人设和回复规则，并与 Windows 微信机器人双向同步（见[聊天配置 API 契约](docs/PI_CHAT_CONFIG_API.md)）。同时提供 Windows 微信机器人状态监控、远程暂停/恢复与 APScheduler 定时任务中心，支持 `once` / `cron`、时区配置、纯文本与 `ai_prompt` 模板任务、在线编辑及 3 秒超时自动降级 Bark。
- **网络隧道 (`/apps/wireguard-panel`)**：Cloudflare 入口路由总览与双通道回程代理（sing-box）管理。
- **Pi 按需唤醒控制 (`/apps/pi-power-console`)**：管理 `systemd-socket-proxyd` 单元及各服务空闲自动下线时长（默认 `10m`）。
- **连接测速 (`/apps/speedtest-node`)**：纯内存流式测量时钟偏差（Clock Offset）、Ping RTT、网络抖动与上下行带宽，零 TF 卡写入损耗。
- **公告与便签 (`/apps/pi-status-note`)**：支持分类筛选、置顶高亮、关键词检索、一键复制与按权限控制的写保护。
- **指标观测 (`/apps/cwam`)**：周期性指标时间线查询、手动刷新与观测窗口管理。
- **其他工具**：密码金库（`/apps/vaultwarden`）、代码仓库镜像（`/apps/gitea-git`）、Mac 媒体转码队列（`/apps/mac-video-transcode`）、智能家居与局域网唤醒（`/apps/smart-home-hub`）。

---

## 项目目录结构

```text
portal/
├── backend/
│   ├── app/
│   │   ├── main.py              # FastAPI 入口、生命周期调度、路由注册与全局 404 伪装
│   │   ├── config.py            # 全局路径、密钥目录、小说目录与外置配置加载
│   │   ├── database.py          # SQLite WAL 引擎与零损自动 Schema 迁移
│   │   ├── models.py            # ORM 模型 (User, Service, Note, ScheduledTask 等)
│   │   ├── schemas.py           # Pydantic 数据契约
│   │   ├── security.py          # 密码哈希与签名 Cookie / 令牌编解码
│   │   ├── dependencies.py      # 身份解析、权限分级与隐形访问校验
│   │   ├── apps/                # 模块化内置子应用集合与 registry.py 注册表
│   │   ├── services/            # 通知中枢 (notify/)、定时任务调度器与 WxBot 客户端
│   │   └── routers/
│   │       ├── auth.py          # 登录、问答注册、临时码注册、激活码兑换与 IP 限流
│   │       ├── admin.py         # 用户与权限分级管理、临时码/激活码、AI 配额与服务管控
│   │       ├── native.py        # 移动端原生令牌与服务模板描述符 API
│   │       ├── studio.py        # 小说创作工坊 API、多 Key 轮询与 SSE 流式引擎
│   │       ├── relay.py         # Gemini 中转站多轮/单轮流式接口
│   │       ├── reader.py        # 本地三层小说阅读器目录树与章节读取 API
│   │       ├── notify.py        # Notification Hub 多通道即时推送与日志 API
│   │       ├── wxbot.py         # Windows 微信机器人状态与远程开关代理 API
│   │       ├── tasks.py         # APScheduler 定时任务 CRUD (含 ai_prompt 模板)
│   │       ├── cwam.py          # 指标观测时间线与窗口管理 API
│   │       ├── ai.py            # 用户级 AI 每日配额与频次管控接口
│   │       ├── speedtest.py     # 纯内存时钟偏差与上下行带宽测速接口
│   │       ├── notes.py         # 节点公告与便签 CRUD 接口
│   │       ├── services.py      # 服务矩阵过滤与内置子应用挂载路由
│   │       └── widgets.py       # 多时区时钟与系统遥测状态接口
│   ├── .env.example             # 环境变量模板
│   ├── requirements.txt         # Python 依赖清单
│   ├── seed_data.py             # 初始化默认账户、服务卡片与权限分级配置
│   └── tests/                   # 离线单元测试套件
├── frontend/
│   ├── index.html               # 门户主界面（身份胶囊、挂件、外观设置、管理弹窗）
│   ├── css/                     # 基础样式与主题样式表
│   └── js/                      # 前端模块 (api, auth, dashboard, appearance, liquid-glass 等)
├── keys/                        # Gemini API 密钥池目录 (keys/*.key 已被 Git 忽略)
│   ├── README.md                # 密钥存放说明
│   ├── key1.key                 # 主 API Key 文件
│   └── key2.key                 # 备用 API Key 文件
├── novels/                      # 本地三层小说库根目录 (可通过 PORTAL_NOVELS_DIR 自定义)
│   └── vol1/
│       ├── catalog.md
│       ├── guideline/
│       ├── ideas/
│       └── 示例篇章/
│           ├── 001_第一章.txt
│           └── 002_第二章.txt
├── data/                        # SQLite 数据库与运行存档 (Git 忽略)
└── scripts/
    ├── run_dev.sh               # macOS 本地开发一键启动脚本
    ├── deploy_pi.sh             # 树莓派 5 Systemd 生产环境首次部署脚本
    ├── update_pi.sh             # 树莓派一键拉取更新、迁移、重启与健康检查脚本
    └── pipeline_notify.py       # 部署/流水线结果推送脚本
```

---

## 快速上手与配置说明

### 1. 启动本地开发环境 (macOS)
```bash
cd /path/to/portal
./scripts/run_dev.sh
```
脚本会自动创建 `.venv`、使用 `python3 -m pip` 安装依赖、执行 `seed_data.py` 同步数据库及表结构迁移，并在 `http://127.0.0.1:8000` 启动热重载服务。

如需在可信局域网内用 iPhone 调试，先停止原来的开发服务，再运行 `PORTAL_DEV_HOST=0.0.0.0 ./scripts/run_dev.sh`。这会在所有 IPv4 接口上开放 HTTP 8000 端口。用 `scutil --get LocalHostName` 查看 Mac 的 Bonjour 主机名，在同一 Wi-Fi 下用 `http://<主机名>.local:8000` 连接，并允许 App 访问本地网络。

### 2. 树莓派生产部署与一键更新
- 首次部署运行 `./scripts/deploy_pi.sh` 创建 systemd 服务并生成持久化签名密钥。
- 日常更新运行 `./scripts/update_pi.sh`，脚本会自动完成 `git pull`、依赖更新、执行 `seed_data.py --revoke-demo-codes` 同步迁移并清理演示凭据、重启 `pi-dashboard` 服务、执行本机 HTTP 健康检查并推送部署结果。

### 3. 配置 Gemini 多密钥池 (`keys/`)
在 `keys/` 目录下编辑或新建任意 `.key` 文件（如 `key1.key`、`key2.key`），直接填入你的 Gemini API Key 字符串：
```text
AIzaSyYourActualGeminiApiKeyStringHere
```
- 支持放入多个 `.key` 文件，创作工坊与中转站会自动加载并支持轮询与 `429` 故障切换。
- `keys/*.key` 已配置在 `.gitignore` 中，不会上传至 Git 仓库。

### 4. 挂载本地三层小说目录 (`novels/`)
- **方式 A**：将分卷文件夹复制或软链接到项目下的 `novels/` 目录中：
  ```bash
  ln -s /path/to/novels/* /path/to/portal/novels/
  ```
- **方式 B**：启动时通过环境变量 `PORTAL_NOVELS_DIR` 直接指向小说总目录：
  ```bash
  PORTAL_NOVELS_DIR="/path/to/novels" ./scripts/run_dev.sh
  ```

---

## Notification Hub 推送中枢

在仓库根目录运行 `cp -n backend/.env.example backend/.env`，填写 `NOTIFY_API_KEY` 和至少一个通道的凭据（支持 WxPusher、企业微信自建应用、Bark 及 Windows 转发通道）。可用 `openssl rand -hex 32` 生成中枢密钥。开发服务和树莓派服务都会在后端启动时读取该文件，进程环境变量优先。Git 同步代码后，树莓派上的 `backend/.env` 需在本机填写。安装更新后的 `backend/requirements.txt` 并重启后端即可自动建表。

| 级别 | 默认通道 | 环境变量 |
| --- | --- | --- |
| `info` | WxPusher | `NOTIFY_CHANNELS_INFO` |
| `warning` | WxPusher | `NOTIFY_CHANNELS_WARNING` |
| `critical` | WxPusher、Bark（时效性通知） | `NOTIFY_CHANNELS_CRITICAL` |

通道名用英文逗号分隔。需要 Windows 转发时可设置 `NOTIFY_CHANNELS_CRITICAL=wxpusher,bark,win_wx_relay`。转发端接收带 Bearer Token 的 JSON，字段为 `title`、`body`、`level`、`source`，成功接收后返回 2xx。发送请求也可用 `channels` 数组指定通道，空数组使用默认路由。

Bark 接受可选字段 `bark_level`（`passive`、`active`、`timeSensitive`、`critical`）、`bark_id`、`bark_sound`、`bark_group`、`bark_url`、`bark_is_archive` 和 `bark_call`。中枢的 info、warning、critical 分别默认映射为 passive、active、timeSensitive。默认分组为 `{source}-info` 或 `{source}-alert`。相同 `bark_id` 可更新通知中心中的旧消息。iPhone 需为 Bark 开启重要警告权限才能在静音时收到响铃。[Bark 参数说明](https://github.com/Finb/Bark/blob/master/docs/en-us/params.md)

### 真实联调

在调用端设置与服务端相同的 `NOTIFY_API_KEY`。以下地址适用于在后端所在机器执行，在局域网其他设备上调用时改为树莓派地址。

```bash
HUB=http://127.0.0.1:8000/api/v1/notify
curl -sS "$HUB/health"

# 连续执行两次。第一次至少一个通道成功后，60 秒内第二次返回 suppressed。
curl -sS -X POST "$HUB" \
  -H "Authorization: Bearer $NOTIFY_API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"source":"demo-watcher","title":"树莓派推送联调","body":"检查推送通道提醒","level":"critical","dedup_key":"demo-watcher:smoke","cooldown_sec":60}'

curl -sS -H "X-Notify-Key: $NOTIFY_API_KEY" "$HUB/logs?page=1&page_size=10"
```

`health` 公开返回配置完整的通道名称。日志支持中枢密钥或现有管理员会话，按记录 ID 倒序分页。发送接口只接受中枢密钥。各通道并发投递，每次尝试最多 5 秒，失败重试一次。HTTP 200 时可查看 `status` 区分全部受理（`sent`）、部分受理（`partial`）和冷却拦截（`suppressed`）。默认路由会跳过配置不完整的通道。所有目标均不可用时返回 HTTP 503，上游全部投递失败时返回 HTTP 502，两者均返回 `log_id`、`error` 和通道明细。

冷却从同一 `dedup_key` 最近一次 `sent` 或 `partial` 开始计算，跨来源生效。不同脚本可使用带来源前缀的键。通道超时重试时，如果上游已接收第一次请求但响应丢失，终端可能收到两次提醒。

在仓库根目录运行离线验收测试。测试使用临时 SQLite WAL 数据库和 HTTPX 模拟响应。

```bash
.venv/bin/python -m unittest discover -s backend/tests -v
```

## WxBot 控制与定时推送

即时发送走上面的 `/api/v1/notify`。定时提醒已整合为独立子应用 `/apps/wxbot-scheduler`，底层接口为 `/api/tasks` 与 `/api/wxbot/*`，可通过管理员会话在页面内可视化管理（支持行内编辑与人类可读调度展示），也可通过 `BOT_API_TOKEN` 从脚本调用。定时任务直接调用 Windows 微信机器人或 Bark，不走中枢的通道路由、冷却和日志。

### Token 存放与权限

Pi 上在仓库根目录执行以下命令。已有配置会保留，升级时手动补齐缺少的变量。

```bash
cp -n backend/.env.example backend/.env
chmod 600 backend/.env
.venv/bin/python -m pip install -r backend/requirements.txt
```

| 配置 | 存放位置与用途 |
| --- | --- |
| `BOT_API_TOKEN` | Pi 的 `backend/.env`、需要管理任务的脚本环境和 Windows 机器人服务端使用同一个值。持有者能读取、修改和删除所有任务、创建任务及开关机器人。 |
| `WIN_BOT_URL` | Pi 上填写机器人服务根地址，例如 `https://bot.example.com`，不附加 `/send`。 |
| `BARK_DEVICE_KEY`、`BARK_BASE_URL` | Pi 上配置 Bark 设备密钥和服务地址，默认地址为 `https://api.day.app`。即时和定时推送共用。 |
| `NOTIFY_API_KEY` | Pi 和即时推送脚本共享，独立于 `BOT_API_TOKEN`。 |
| `WXPUSHER_APP_TOKEN`、`WXPUSHER_UID` | Pi 上配置即时推送的 WxPusher 凭据和接收人。 |
| `WECOM_*` | 可选的企业微信自建应用凭据（`WECOM_CORP_ID`、`WECOM_CORP_SECRET`、`WECOM_AGENT_ID`、`WECOM_TO_USER`）。 |
| `WIN_WX_RELAY_URL`、`WIN_WX_RELAY_TOKEN` | 仅用于即时推送的 Windows 转发通道，填在 Pi 上，接收端校验对应令牌。 |

分别用 `openssl rand -hex 32` 生成两个独立的 API 密钥。后端启动时读取明文 `backend/.env`，同名进程环境变量优先。该文件已被 Git 忽略。只在示例文件中保留占位符，别把真实值写进前端、URL、任务正文或 Git。调用端从密钥管理器注入所需变量即可。跨机器传输使用 HTTPS。轮换时同步更新相关服务和脚本，重启后端。

`BOT_API_TOKEN` 留空时，Portal 只接受管理员会话，向 Windows 发请求也不会附带令牌。配置后，Pi 会向 `WIN_BOT_URL` 的所有接口发送同一个 Bearer 令牌，请确认目标可信。

### 调用示例

先在脚本环境中设置 `BOT_API_TOKEN`。以下示例查询状态、创建每天 09:00 的 Bark 提醒并列出任务。

```bash
API=http://127.0.0.1:8000/api
AUTH="Authorization: Bearer ${BOT_API_TOKEN:?请先设置 BOT_API_TOKEN}"
curl -sS -H "$AUTH" "$API/wxbot/status"
curl -sS -H "$AUTH" -H 'Content-Type: application/json' "$API/tasks" \
  -d '{"trigger_type":"cron","run_at":"0 9 * * *","timezone":"UTC","content":"查看今日日程"}'
curl -sS -H "$AUTH" "$API/tasks?limit=20"
```

一次性微信提醒及 `ai_prompt` 模板任务示例（同时支持 `PUT`/`PATCH /api/tasks/{id}` 在线编辑）：

```bash
curl -sS -H "X-Bot-Token: $BOT_API_TOKEN" -H 'Content-Type: application/json' "$API/tasks" \
  -d '{"trigger_type":"once","run_at":"2030-01-15T09:00:00Z","room_id":"YOUR_ROOM_ID","room_name":"示例群组","task_type":"text","content":"会议还有十分钟开始","fallback_bark":true}'

# 更新已有任务（支持 PUT 或 PATCH）
# curl -sS -X PATCH -H "$AUTH" -H 'Content-Type: application/json' "$API/tasks/123" \
#   -d '{"task_type":"ai_prompt","content":"汇总今日要点","format_spec":"条列式","sources":["source-a"]}'
# 删除任务（同步取消后续调度）
# curl -sS -X DELETE -H "$AUTH" "$API/tasks/123"
# 暂停机器人，恢复时改为 true
# curl -sS -H "$AUTH" -H 'Content-Type: application/json' "$API/wxbot/toggle" -d '{"enabled":false}'
```

- 创建成功返回 HTTP 201。检查 `id` 和 `next_run_time`，创建成功只表示任务已保存。鉴权失败返回 401，时间格式错误返回 422。
- `once` 接受 ISO 8601 时间；`cron` 为五段式（分、时、日、月、星期），星期一为 0。支持通过 `timezone` 字段显式指定 IANA 时区，跨夏令时切换时按指定时区计算。
- `task_type` 支持 `text`（直发文本）与 `ai_prompt`（附带 `format_spec`、`sources` 交由上游生成并发送）。
- 有 `room_id` 时先向 Windows 端发送请求，超时（3 秒）、未配置或请求失败时默认改发 Bark，微信响应迟到可能导致两端都收到。省略或留空 `room_id` 时直接发 Bark。两种 Bark 投递成功都记为 `FALLBACK_BARK`。若关闭 `fallback_bark` 且没有房间，任务执行时会直接记为 `FAILED`。
- Windows 还需实现 `GET /status` 和 `POST /control`（接收 `enabled` 布尔值）。上游不可用时，Portal 状态查询返回 `{"online":false}`，开关请求返回 503。
- 任务正文和最近状态保存在 `data/dashboard.db`，重启会自动加载待执行的一次性任务和所有周期任务。调度器在进程内运行，建议只启动一个后端 worker，避免重复发送。

## 账号初始化与激活码

首次启动时由 `backend/seed_data.py` 初始化默认账号、基础服务与权限分级配置；生产环境更新脚本会自动清理历史演示凭据，部署前请在管理中心修改默认密码。激活码可在管理中心按需创建，支持绑定指定权限分级或单个服务，并设置使用次数上限。

## 微信聊天记录（wechat-archive）

重启 Portal 时会自动注册服务，网页入口为 `/apps/wechat-archive`。管理员默认可用。其他人需要在管理中心创建的单服务激活码，权限分级留空，服务 slug 填 `wechat-archive`。按 Portal 现有规则，登录用户和持有效访客凭证的人都能兑换。仅解锁常规权限分级不会自动获得此服务。兑换后可读取、下载和分享整个账号内的会话，请只向可信的人发码。

### 归档部署

默认读取 `portal/data/wx_archive/archive.db`，媒体放在同级的 `media/<chat_id>/images/`、`videos/` 和 `voices/`。可先只复制数据库和部分媒体。保持原始相对路径和文件名，网页对缺少的文件显示占位。仅支持一个归档源。请使用已经完成导出并关闭写入的 SQLite 副本，确保 WAL 内容已合并，不要在线覆盖仍在读取的数据库。

迁至 NVMe 时，在 Portal 的 systemd 服务中设置以下环境变量，路径替换为实际挂载目录。执行 daemon-reload 后重启 Portal，并确保服务用户可以读归档目录、写 Portal 的 data 目录。

```ini
[Service]
Environment=WX_ARCHIVE_DIR=/mnt/nvme/wx_archive
```

归档通过 SQLite 只读连接查询，不自动创建或改写索引。使用导出程序提供的 chats、messages、meta 和 messages_fts，排序按 create_time、sort_seq、id。三字及以上的关键词在 meta.fts_tokenizer 为 trigram 时使用 FTS5，短词在会话内匹配。部署环境的 SQLite 需要支持 JSON 函数，使用 trigram 索引时还需要对应的 FTS5 支持。头像使用昵称首字。图片、WAV 和 MP4 直接读取，不做转码。

### 查询与分享

打开会话，点「查找」按日期、关键词、发送人或类型筛选。搜索结果可跳转上下文。开启多选后可逐条勾选、选已加载的两条之间或选全部筛选结果。单次分享最多 5000 条。修改筛选条件会清空选择。日期按客户端时区计算，包含开始日和结束日。

分享由 `data/wx_links.sqlite` 保存消息 ID、行摘要、访问规则及短期访问凭证，不复制正文和媒体。链接仅生成时可复制。访问路径 `/wx-share/<token>` 及 `/api/wechat/s/<token>/...` 需经同一站点代理，使用 HTTPS，避免在代理日志记录带令牌的路径。默认 7 天、不限次数，可选密码、到期和次数。每次成功打开扣一次，授权阅读会话最长一小时。创建者可在「我的分享」撤销，管理员可管理全部。关闭服务也会阻止分享访问。

分享按行摘要校验，原消息删除、变更或重新编号后，相关页面可能无法继续读取。媒体文件内容不单独校验，避免复用路径覆盖为无关文件。隐藏昵称同时隐藏引用摘要，无法自动清除正文、图片和语音中的个人信息。撤销不能收回已保存的副本。

后端验证命令为 `.venv/bin/python -m unittest discover -s backend/tests`。测试只生成临时归档。
