# Pi 5 Stealth Portal

专为树莓派 5（Raspberry Pi 5）与本地节点打造的轻量级、高隐蔽性个人服务门户与创作工作站。

采用 **Python FastAPI + SQLite (WAL 模式) + 原生 ES6/CSS** 单进程架构，常驻内存低、零碎文件写入，天然适配树莓派 TF 卡长期运行。

---

## 核心特性概览

### 1. 隐形安全模型（Stealth RBAC / 404 伪装）
- **未授权完全隐形**：未解锁的分区（`6+`、`9+`、`12+`、`15+`、`18+`）与服务在前端 DOM 与 API 响应中彻底剔除，不留任何占位符。
- **全局 404 伪装**：越权访问任何受保护 API 或子应用路由时，统一返回与不存在路径完全一致的 `404 Not Found`，防止扫描探测。
- **服务四态实时管控**：管理员可在首页或后台一键切换任意服务的运行状态：
  - `active`（运行中）：正常开放跳转。
  - `disabled`（已关闭）、`offline`（暂不可用）、`wip`（待开发）：卡片自动置灰并拦截跳转。

### 2. 右上角统一身份胶囊与认证体系
- **单胶囊收拢交互**：右上角常驻身份胶囊（`👤 访客 ▾` / `🎟️ 已授权访客 ▾` / `👑 admin ▾`），点击展开下拉菜单（输入激活码、管理中心、登录、注册、退出登录）。
- **双下拉问答验证注册**：
  - **问题一（身份归属题）**：初中（`七宝二中` $\to$ 标记 `初中`）、高中（`交附嘉分/交嘉/绞架` $\to$ 标记 `高中`）、大学（`合工大/肥工/hfut/新南威尔士大学/unsw` $\to$ 标记 `大学`）、小名（`菜菜` $\to$ 标记 `家人`），选择问题后动态展开输入框，验证通过后自动授予对应圈层初始权限。
  - **问题二（生活细节题）**：常玩游戏（`都市天际线 / 原神 / 明日方舟(粥) / 狂热运输2`）或常做运动（`羽毛球`）。
- **1 小时临时注册码**：注册弹窗底部提供灰色小字入口「使用临时验证码注册」，管理员可在后台一键生成 1 小时有效的免问答注册码。

### 3. 管理中心（Admin Panel）与 AI 配额架构
- **账户与密码管理**：支持管理员查看用户所属分类标签（初中/高中/大学/家人）、切换显示明文密码（`👁️`）以及一键重置密码。
- **AI 算力配额与频次限制**：内置按用户维度的每日调用上限（`ai_daily_limit`，`-1` 为无限）与每分钟请求频次（`ai_rpm_limit`），UTC 跨日自动清零重置。

### 4. 内置核心子应用

#### ✍️ 小说创作工坊 (`/apps/story-studio`)
- **多密钥池自动轮询与故障切换 (`keys/*.key`)**：
  - 自动扫描项目根目录下 `keys/` 文件夹中的所有 `.key` 文件（如 `Gemini1.key`、`gemini2.key`）。
  - 支持在 UI 中选择「自动轮询与故障切换」或指定单个 Key；当某个 Key 触发 `429` 限流或配额耗尽时，自动无缝切换至下一个 Key 继续生成。
- **三大创作模式 + 自动加载/可编辑 System Prompt**：
  1. **错乱重写扩写**：阶段 1 解构剧情、主控方/承制方、器物介质、动作行迹与心理压迫点（JSON 分幕）$\to$ 阶段 2 逐幕深度扩写并流式拼接。
  2. **剧情承接续写**：长文自动提炼全局前情概括 + 截取末尾 2000 字即时物理场景，结合走向提示自然推演下一幕。
  3. **灵感起草全篇**：根据核心脑洞规划 3~5 幕递进大纲 $\to$ 逐幕累计前情并展开正文。
  - 切换模式时自动加载对应模式的默认 `System Prompt`（冷峻客观第三人称、器物触感与受力具象化、生理应激反馈、拒绝道德说教），支持在页面直接修改或一键恢复默认。
- **默认 High 深度推理与流式监控**：
  - 默认开启 `High` 推理深度（`thinkingConfig`）与全类别 `BLOCK_NONE`，自动过滤内部思考链，仅将正文通过 SSE 实时流式输出到屏幕，支持随时点击「立即停止」、一键复制全文及历史生成记录回看（自动归档于 `data/studio_outputs/`）。

#### 📖 本地小说阅读 (`/apps/novel-reader`)
- **三层目录结构导航**：
  - **第一层（卷 / Epoch）**：读取 `novels/` 根目录下的卷文件夹（如 `epoch1` ~ `epoch6`）。
  - **第二层（篇章与设定）**：自动区分卷内的**故事篇章文件夹**（如 `双生共振实验`）、**设定/大纲文件夹**（如 `guideline`、`ideas`）以及**卷级文档**（如 `catalog.md`、`naming_convention.md`）。
  - **第三层（章节正文）**：按自然序号排列章节文件（如 `001_对向X轴的齿轮死锁.txt`、`002_第一记反冲的互害破冰.txt`）。
- **沉浸式阅读体验**：支持字号缩放（`A- / A+`）、三套主题（默认暗色 / 暖灰护眼 / 纯黑 OLED）、键盘左右方向键切章，以及基于 `localStorage` 的上次阅读进度记忆与一键续读。

#### 🚀 连接测速 (`/apps/speedtest-node`)
- 纯内存流式测量本机与服务器之间的 **NTP 级时钟偏差（Clock Offset）**、**往返延迟（Ping RTT）**、**网络抖动（Jitter 12 次采样波形）** 与 **上下行带宽（Download / Upload Mbps）**，全程不落盘，零 TF 卡写入损耗。

#### 📋 公告与便签 (`/apps/pi-status-note`)
- 支持公告、备忘、待办与常用运维命令的增删改查、置顶高亮、分类筛选、关键词即时检索与一键复制。

---

## 项目目录结构

```text
portal/
├── backend/
│   ├── app/
│   │   ├── main.py              # FastAPI 入口、路由注册与全局 404 伪装
│   │   ├── config.py            # 全局路径、密钥目录、小说目录与注册题库配置
│   │   ├── database.py          # SQLite WAL 引擎与零损自动 Schema 迁移
│   │   ├── models.py            # ORM 模型 (User, RegistrationInvite, ActivationCode, Service, Note)
│   │   ├── schemas.py           # Pydantic 数据契约
│   │   ├── security.py          # 密码哈希与签名 Cookie 编解码
│   │   ├── dependencies.py      # 身份解析与隐形权限校验
│   │   └── routers/
│   │       ├── auth.py          # 登录、问答验证注册、临时码注册、激活码兑换
│   │       ├── admin.py         # 用户/密码查看改密、1h临时码生成、AI配额、服务管理
│   │       ├── studio.py        # 小说创作工坊 API、多 Key 轮询与 Gemini SSE 流式引擎
│   │       ├── reader.py        # 本地三层小说阅读器目录树与章节读取 API
│   │       ├── ai.py            # 用户级 AI 每日配额与频次管控接口
│   │       ├── speedtest.py     # 纯内存时钟偏差与上下行带宽测速接口
│   │       ├── notes.py         # 节点公告与便签 CRUD 接口
│   │       ├── services.py      # 服务矩阵过滤与内置子应用挂载路由
│   │       └── widgets.py       # 多时区时钟与系统遥测状态接口
│   ├── requirements.txt         # Python 依赖清单
│   └── seed_data.py             # 初始化默认账户、服务卡片、激活码与示例便签
├── frontend/
│   ├── index.html               # 门户主界面（统一身份胶囊、时钟挂件、管理弹窗）
│   ├── css/style.css            # 暗色玻璃拟态样式表
│   └── js/                      # 前端交互脚本 (api.js, clock.js, dashboard.js, auth.js)
├── keys/                        # Gemini API 密钥池目录 (keys/*.key 已被 Git 忽略)
│   ├── README.md                # 密钥存放说明
│   ├── Gemini1.key              # 主 API Key 文件
│   └── gemini2.key              # 备用 API Key 文件
├── novels/                      # 本地三层小说库根目录 (可通过 PORTAL_NOVELS_DIR 自定义)
│   └── epoch6/
│       ├── catalog.md
│       ├── naming_convention.md
│       ├── guideline/
│       ├── ideas/
│       └── 双生共振实验/
│           ├── 001_对向X轴的齿轮死锁.txt
│           └── 002_第一记反冲的互害破冰.txt
├── data/                        # SQLite 数据库与创作工坊生成存档 (Git 忽略)
└── scripts/
    ├── run_dev.sh               # macOS 本地开发一键启动脚本 (python3 -m pip)
    └── deploy_pi.sh             # 树莓派 5 Systemd 生产环境部署脚本
```

---

## 快速上手与配置说明

### 1. 启动本地开发环境 (macOS)
```bash
cd /Users/bilinhuang/Documents/WebApp/Pi/portal
./scripts/run_dev.sh
```
脚本会自动创建 `.venv`、使用 `python3 -m pip` 安装依赖、执行 `seed_data.py` 同步数据库及表结构迁移，并在 `http://127.0.0.1:8000` 启动热重载服务。

### 2. 配置 Gemini 多密钥池 (`keys/`)
在 `keys/` 目录下编辑或新建任意 `.key` 文件（如 `Gemini1.key`、`gemini2.key`），直接填入你的 Gemini API Key 字符串：
```text
AIzaSyYourActualGeminiApiKeyStringHere
```
- 支持放入多个 `.key` 文件，创作工坊会自动加载并支持轮询与 `429` 故障切换。
- `keys/*.key` 已配置在 `.gitignore` 中，不会上传至 Git 仓库。

### 3. 挂载本地三层小说目录 (`novels/`)
- **方式 A**：直接将你的 `epoch1` ~ `epoch6` 文件夹复制或软链接到项目下的 `novels/` 目录中：
  ```bash
  ln -s /path/to/G_S/epoch* /Users/bilinhuang/Documents/WebApp/Pi/portal/novels/
  ```
- **方式 B**：启动时通过环境变量 `PORTAL_NOVELS_DIR` 直接指向你的小说总目录：
  ```bash
  PORTAL_NOVELS_DIR="/path/to/G_S" ./scripts/run_dev.sh
  ```

---

## Notification Hub 推送中枢

在仓库根目录运行 `cp -n backend/.env.example backend/.env`，填写 `NOTIFY_API_KEY` 和至少一个通道的凭据。可用 `openssl rand -hex 32` 生成中枢密钥。开发服务和树莓派服务都会在后端启动时读取该文件，进程环境变量优先。Git 同步代码后，树莓派上的 `backend/.env` 需在本机填写。安装更新后的 `backend/requirements.txt` 并重启后端即可自动建表。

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
  -d '{"source":"myplan-watcher","title":"树莓派推送联调","body":"检查微信与手表提醒","level":"critical","dedup_key":"myplan-watcher:smoke","cooldown_sec":60}'

curl -sS -H "X-Notify-Key: $NOTIFY_API_KEY" "$HUB/logs?page=1&page_size=10"
```

`health` 公开返回配置完整的通道名称。日志支持中枢密钥或现有管理员会话，按记录 ID 倒序分页。发送接口只接受中枢密钥。各通道并发投递，每次尝试最多 5 秒，失败重试一次。HTTP 200 时可查看 `status` 区分全部受理（`sent`）、部分受理（`partial`）和冷却拦截（`suppressed`）。默认路由会跳过配置不完整的通道。所有目标均不可用时返回 HTTP 503，上游全部投递失败时返回 HTTP 502，两者均返回 `log_id`、`error` 和通道明细。

冷却从同一 `dedup_key` 最近一次 `sent` 或 `partial` 开始计算，跨来源生效。不同脚本可使用带来源前缀的键。通道超时重试时，如果上游已接收第一次请求但响应丢失，终端可能收到两次提醒。

在仓库根目录运行离线验收测试。测试使用临时 SQLite WAL 数据库和 HTTPX 模拟响应。

```bash
.venv/bin/python -m unittest discover -s backend/tests -v
```

## WxBot 控制与定时推送

即时发送走上面的 `/api/v1/notify`。定时提醒走 `/api/tasks`，可在 Dashboard 用管理员会话操作，也可以从脚本调用。定时任务直接调用 Windows 微信机器人或 Bark，不走中枢的通道路由、冷却和日志。请通过任务列表查结果。

### Token 存放与权限

Pi 上在仓库根目录执行以下命令。已有配置会保留，升级时手动补齐缺少的变量。

```bash
cp -n backend/.env.example backend/.env
chmod 600 backend/.env
.venv/bin/python -m pip install -r backend/requirements.txt
```

| 配置 | 存放位置与用途 |
| --- | --- |
| `BOT_API_TOKEN` | Pi 的 `backend/.env`、需要管理任务的脚本环境和 Windows 机器人服务端使用同一个值。持有者能读取和删除所有任务、创建任务及开关机器人。 |
| `WIN_BOT_URL` | Pi 上填写机器人服务根地址，例如 `https://bot.example.com`，不附加 `/send`。 |
| `BARK_DEVICE_KEY`、`BARK_BASE_URL` | Pi 上配置 Bark 设备密钥和服务地址，默认地址为 `https://api.day.app`。即时和定时推送共用。 |
| `NOTIFY_API_KEY` | Pi 和即时推送脚本共享，独立于 `BOT_API_TOKEN`。 |
| `WXPUSHER_APP_TOKEN`、`WXPUSHER_UID` | Pi 上配置即时推送的 WxPusher 凭据和接收人。 |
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
  -d '{"trigger_type":"cron","run_at":"0 9 * * *","content":"查看今日日程"}'
curl -sS -H "$AUTH" "$API/tasks?limit=20"
```

一次性微信提醒请把时间换成未来时刻，并替换目标房间 ID。以下示例也展示了另一种鉴权头。

```bash
curl -sS -H "X-Bot-Token: $BOT_API_TOKEN" -H 'Content-Type: application/json' "$API/tasks" \
  -d '{"trigger_type":"once","run_at":"2030-01-15T09:00:00+11:00","room_id":"YOUR_ROOM_ID","content":"会议还有十分钟开始","fallback_bark":true}'

# 按需执行。用创建响应中的 id 替换 123，删除会同时移除记录并取消后续调度。
# curl -sS -X DELETE -H "$AUTH" "$API/tasks/123"
# 暂停机器人，恢复时改为 true
# curl -sS -H "$AUTH" -H 'Content-Type: application/json' "$API/wxbot/toggle" -d '{"enabled":false}'
```

- 创建成功返回 HTTP 201。检查 `id` 和 `next_run_time`，创建成功只表示任务已保存。鉴权失败返回 401，时间格式错误返回 422。
- `once` 接受 ISO 8601 时间。无时区时使用服务器本地时间。`cron` 为五段式（分、时、日、月、星期），星期一为 0。当前实现取注册时服务器的 UTC 偏移，跨悉尼夏令时切换后请核对下次执行时间。
- 有 `room_id` 时先向 Windows 的 `POST /send` 发送 `room_id` 和 `content`，仅 HTTP 200 视为成功。超时（3 秒）、未配置或请求失败时默认改发 Bark，微信响应迟到可能导致两端都收到。省略或留空 `room_id` 时直接发 Bark。两种 Bark 投递成功都记为 `FALLBACK_BARK`。若关闭 `fallback_bark` 且没有房间，任务执行时会直接记为 `FAILED`。
- Windows 还需实现 `GET /status` 和 `POST /control`（接收 `enabled` 布尔值）。上游不可用时，Portal 状态查询返回 `{"online":false}`，开关请求返回 503。
- 任务正文和最近状态保存在 `data/dashboard.db`，状态包括 `PENDING`、`SENT_WECHAT`、`FALLBACK_BARK` 和 `FAILED`。重启会加载待执行的一次性任务和所有周期任务。调度器在进程内运行，建议只启动一个后端 worker，避免重复发送。

## 预置账号与激活码

- **管理员账号**：`admin` / `admin123`（拥有全部权限与管理中心入口）
- **测试普通账号**：`guest_user` / `user123`
- **预置激活码**：
  - `PASS-18-UNLIMITED`：无限次解锁全部分区
  - `ONLY-18-INFINITE`：无限次解锁私密专区
  - `PASS-15-LIMIT3`：限用 3 次，解锁核心网络及以下分区
  - `PASS-12-ONETIME`：单次有效，解锁云端开发及以下分区
