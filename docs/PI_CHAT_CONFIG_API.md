# 树莓派后台 ↔ Windows `wxbot` 聊天设定控制 API 契约

本文档定义「每会话独立热情度（`enthusiasm`）、发散度（`temperature`）、人设设定（`persona`）、**专属回复规则（`reply_rules`）** 与预留人物画像卡（`style_card`）」的**数据模型**、**双向 HTTP API 契约**及**微信聊天 `/` 命令同步约定**。
`wxbot`（Windows 侧）已按本契约完整实现，树莓派后台按本文档对接即可。

---

## 1. 架构与双向同步原则

- **主存储（Source of Truth）**：树莓派后端数据库（24 小时在线，电脑关机也可在后台查看/编辑）。
- **本地镜像（Windows）**：`d:\wxbot\data\chat_configs.json`（原子写入，聊天气泡处理时只读内存、零网络开销）。
- **统一鉴权**：所有双向接口复用现有环境变量 `BOT_API_TOKEN`：
  ```http
  Authorization: Bearer <BOT_API_TOKEN>
  Content-Type: application/json
  ```
- **三条同步链路**：
  1. **后台改 → 秒推 Windows（Pi Push）**：用户在树莓派后台修改并落库后，递增全局 `version`，立即异步 `POST http://<WIN_IP>:8765/chat-configs` 推给 `wxbot` 热生效。若 Windows 离线/超时，树莓派静默忽略即可，不回滚保存。
  2. **微信 `/` 命令改 → 异步回写树莓派（WeChat Write-back）**：用户在微信群内用 `/热情`、`/temp`、`/人设`、`/规则`、`/bot`、`/set` 修改参数后，`wxbot` 先立即更新内存并落盘本地镜像（记录 `dirty_rooms` 脏标记），同时异步调用 **`POST https://dashboard.yellowbilly.world/api/chat-configs`** 回写给树莓派主库。树莓派落库、递增 `version` 并返回新 `version` 后，`wxbot` 自动清除脏标记；若树莓派离线，脏标记会保护本地新值不被旧版定时拉取冲掉，待网络恢复自动重试回写。
  3. **启动拉取 + 5 分钟兜底（Win Pull）**：`wxbot` 启动及每 5 分钟先尝试补发未回写的 `dirty_rooms`，再调用 `GET https://dashboard.yellowbilly.world/api/chat-configs?since_version=<N>` 拉取最新配置（无变更返回 `304 Not Modified`）。

---

## 2. 会话配置字段规范

每个会话（`room_id`，如 `18805451417@chatroom` 或 `wxid_xxx`）支持以下字段，未填写的字段自动继承 `defaults`：

| 字段 | 类型 | 范围 / 枚举 | 默认值 | 说明 |
|---|---|---|---|---|
| `display_name` | `string` | 最长 120 字 | `""` | 仅展示用会话名称 |
| `enabled` | `boolean` | `true` / `false` | `true` | 单群软开关；`false` 时静默忽略普通消息（仅允许 `/bot on`、`/config`、`/set`） |
| `enthusiasm` | `integer` | `0` ~ `100` | `50` | **热情度/话痨度**（与 `temperature` 独立），联动路由积极度、冷却、每小时上限、保底连聊轮数与语气 |
| `temperature` | `number \| null` | `0.0` ~ `1.5` 或 `null` | `null` | **LLM 采样发散度**；`null` 表示默认 `0.7`（`fact_check` 事实纠错恒定锁 `0.4`） |
| `persona_preset` | `string` | 见 2.2 表 | `"default"` | 快捷人设预设模板 |
| `persona_prompt` | `string` | 最长 2000 字 | `""` | 自由文本人设（**怎么说话**，如“嘴毒损友、爱阴阳怪气吐槽，正经问题靠谱答”） |
| `reply_rules` | `string` | 最长 2000 字 | `""` | **群专属回复/触发规则（什么时候回复、什么时候闭嘴别打扰）**，同时注入 L1 意图路由（高优先级触发/静默边界）与 L2/L3 生成提示。示例：<br>• `吹水吐槽可以积极回复，聊工作和正事时不插嘴`<br>• `群里冷场重启话题时主动暖场接一句；有人撩妹聊得开心时干脆别打扰`<br>• `群里有人撩妹气氛很好时自然进来神助攻帮腔` |
| `style_card_id` | `string` | 最长 80 字 | `""` | **当前绑定的预设画像卡 ID**（如 `"yc"` / `"tyc"` / `"billy"`）。若后台只传 `style_card_id` 而省略 `style_card`，`wxbot` 会自动从本地画像卡库填充对应正文；传 `""` 则清空模仿模式 |
| `style_card` | `string \| object \| array \| null` | 文本 ≤4000 字 / JSON ≤6000 字 | `""` | **当前生效的人物画像卡内容**：支持纯文本或 JSON；用微信 `/你是yc` 切换时会自动写入 `style_card_id` 与 `style_card` 并回写树莓派 |
| `max_reply_chars` | `integer \| null` | `40` ~ `800` 或 `null` | `null` | 单群回复字数上限覆盖；`null` 沿用全局 `220` |
| `updated_at` | `string` | ISO8601 字符串 | `""` | 最近更新时间 |

### 2.1 `enthusiasm`（热情度）分段行为参考（供前端滑块标注）
| 区间 | 标签 | 主动插话冷却 | 每小时主动上限 | 保底连聊轮数 | 活跃窗口 | 行为说明 |
|---|---|---:|---:|---:|---:|---|
| `0` | 潜水被动 | 关闭 | `0` | `0` | `0s` | 仅响应 `@Bilin`、永久规则及显式 `reply_rules` |
| `1–29` | 高冷克制 | 30 分钟 | `1` | `1` | `120s` | 极少插话，回复简短克制 |
| `30–65` | 正常自然 | 15 分钟 | `2` | `2` | `180s` | 默认平衡态（推荐默认 `50`） |
| `66–85` | 热情健谈 | 6 分钟 | `4` | `3` | `240s` | 积极接梗吐槽，语气更活泼 |
| `86–100` | 话痨显眼包 | 2 分钟 | `8` | `5` | `300s` | 爱凑热闹连聊，拆短句互动感强 |

### 2.2 `persona_preset` 可选值
| 值 | 中文名 | 效果说明 |
|---|---|---|
| `default` | 默认朋友 | 沿用系统默认靠谱朋友人设 |
| `sharp_tongue` | 嘴毒损友 | 毒舌损友吐槽风，问正经事仍靠谱作答 |
| `chill` | 高冷简短 | 冷静克制、惜字如金、直给结论 |
| `cheerful` | 捧场话痨 | 乐观热情、爱接梗捧场 |
| `assistant` | 冷静助手 | 客观专业、少开玩笑 |
| `custom` | 自定义 | 不叠加预设文本，完全由 `persona_prompt` / `style_card` 控制 |

---

## 3. 树莓派后端需实现的 2 个接口（供 Windows `wxbot` 调用）

默认基址由现有 `PI_API_BASE_URL` 自动将末尾 `/tasks` 替换为 `/chat-configs`（即 `https://dashboard.yellowbilly.world/api/chat-configs`），也支持通过环境变量 `PI_CHAT_CONFIGS_URL` 显式覆盖。

### 3.1 `GET /api/chat-configs` — 拉取最新全量配置（Pull）
- **Query 参数**：`since_version`（可选，整数）。
- **响应**：
  - 若树莓派主库 `version <= since_version`：返回 **`HTTP 304 Not Modified`**（空 body）。
  - 否则返回 **`HTTP 200 OK`**：
    ```json
    {
      "version": 12,
      "defaults": {
        "enabled": true,
        "enthusiasm": 50,
        "temperature": null,
        "persona_preset": "default",
        "persona_prompt": "",
        "reply_rules": "",
        "style_card": "",
        "max_reply_chars": null
      },
      "chats": {
        "18805451417@chatroom": {
          "display_name": "松江区睡觉集中营",
          "enabled": true,
          "enthusiasm": 80,
          "temperature": 0.85,
          "persona_preset": "sharp_tongue",
          "persona_prompt": "说话嘴毒、喜欢阴阳怪气损友吐槽，但真求助时给靠谱方案。",
          "reply_rules": "吹水吐槽时积极回复，聊正经工作时不插嘴；有人聊得很开心撩妹时别打扰",
          "style_card": "",
          "max_reply_chars": 200,
          "updated_at": "2026-12-18T20:25:00+11:00"
        }
      }
    }
    ```
  - *(兼容说明：`wxbot` 也兼容外层包 `{"ok": true, "data": { ... }}` 的返回格式。)*

### 3.2 `POST /api/chat-configs` — 接收微信 `/` 命令回写（WeChat Write-back）
当用户在微信聊天里通过 `/热情`、`/temp`、`/人设`、`/规则`、`/bot`、`/set`、`/重置设定` 修改参数时，`wxbot` 会异步向树莓派发起本请求，确保树莓派后台页面实时看到最新设定。

- **请求 Body（单群局部更新）**：
  ```json
  {
    "room_id": "18805451417@chatroom",
    "source": "wechat_cmd",
    "display_name": "松江区睡觉集中营",
    "enthusiasm": 85,
    "reply_rules": "吹水可以回复，聊工作正事不插嘴"
  }
  ```
- **请求 Body（单群重置回默认）**：
  ```json
  {
    "room_id": "18805451417@chatroom",
    "source": "wechat_cmd",
    "reset": true
  }
  ```
- **树莓派处理逻辑**：
  1. 校验 `Authorization: Bearer <BOT_API_TOKEN>`；
  2. 对 `chats[room_id]` 做局部字段 merge（`reset: true` 则删除该群覆盖记录）；
  3. 递增全局 `version` 并落盘树莓派数据库；
  4. **注意防回环**：既然 `source == "wechat_cmd"` 是 `wxbot` 自己推过来的，树莓派落库后**不需要**再反向推送回 Windows `:8765`；
  5. 返回 **`HTTP 200 OK`**（带最新 `version`）：
     ```json
     {
       "ok": true,
       "version": 13,
       "room_id": "18805451417@chatroom"
     }
     ```

---

## 4. Windows `wxbot` 已暴露的控制接口（端口 `:8765`，供树莓派后台调用）

### 4.1 `GET /chats` — 获取当前监听会话列表及生效配置
用于树莓派后台渲染群聊/私聊管理列表，免去手抄 `@chatroom`。
```json
{
  "ok": true,
  "version": 13,
  "chats": [
    {
      "room_id": "18805451417@chatroom",
      "chat_type": "group",
      "display_name": "松江区睡觉集中营",
      "has_override": true,
      "effective_config": {
        "room_id": "18805451417@chatroom",
        "display_name": "松江区睡觉集中营",
        "enabled": true,
        "enthusiasm": 85,
        "temperature": 0.85,
        "persona_preset": "sharp_tongue",
        "persona_prompt": "说话嘴毒...",
        "reply_rules": "吹水可以回复，聊工作正事不插嘴",
        "style_card": "",
        "max_reply_chars": 200,
        "updated_at": "2026-12-18T20:25:00"
      }
    }
  ]
}
```

### 4.2 `GET /chat-configs` — 查看本地镜像与内置预设
返回 `version`、`defaults`、`chats`、`presets`（各预设中文名与描述）、`last_sync_at`、`last_sync_source`。

### 4.3 `POST /chat-configs` — 树莓派保存后即时热推
支持 4 种形态（均会立即热生效并原子落盘 `data/chat_configs.json`）：
1. **单群局部更新**：`{"version": 14, "room_id": "18805451417@chatroom", "enthusiasm": 80, "temperature": 0.9, "persona_preset": "sharp_tongue", "persona_prompt": "...", "reply_rules": "...", "style_card": "..."}`
2. **重置单群覆盖**：`{"version": 15, "room_id": "18805451417@chatroom", "reset": true}`
3. **全量替换同步**：`{"mode": "replace", "version": 16, "defaults": {...}, "chats": {...}}`
4. **触发反向拉取**：`{"action": "pull", "force": true}`

- 成功返回 `200 OK`；字段校验失败返回 `400 Bad Request`（`{"ok": false, "error": "..."}`）。

### 4.4 `GET /status`（向后兼容增强）
新增只读字段 `chat_config_version`，便于树莓派巡检比对版本号：
```json
{
  "enabled": true,
  "game_mode": false,
  "uptime_s": 3621,
  "chat_config_version": 14
}
```

---

## 5. 微信聊天内 `/` 快捷调参命令一览（已内置，修改自动回写树莓派）

| 命令 | 别名 | 示例与说明 |
|---|---|---|
| `/config` | `/cfg`, `/settings`, `/设定` | 查看当前聊天的开关、热情度、发散度、预设、人设与回复规则 |
| `/热情 <0~100>` | `/enthusiasm`, `/warmth` | `/热情 80`（0=潜水，50=正常，80+=热情话痨） |
| `/temp <0~1.5\|default>` | `/temperature`, `/温度` | `/temp 0.9` 或 `/temp default` |
| `/人设 <预设或描述\|清空>` | `/persona` | `/人设 嘴毒`、`/人设 毒舌损友但正经事靠谱`、`/人设 清空` |
| `/规则 <描述\|+追加\|清空>` | `/rule`, `/replyrule` | `/规则 吹水回复，聊工作不插嘴`、`/规则 + 冷场时暖场`、`/规则 清空` |
| `/你是<名字>` | `/模仿<名>`, `/扮演<名>`, `/mimic <名>` | `/你是yc`（新）、`/你是tyc`（早）、`/你是billy`（自动写入 `style_card_id` + `style_card` 并回写树莓派） |
| `/画像卡` | `/cards`, `/你是` | 查看当前已收录的全部预设画像卡与可用别名 |
| `/做回自己` | `/退出扮演`, `/退出模仿`, `/你是默认` | 清空当前聊天的 `style_card_id` 与 `style_card` 并回写树莓派 |
| `/bot <on\|off>` | `/开关 <开\|关>` | 开关当前聊天的机器人回复（关闭后仍可发 `/bot on` 重新开启） |
| `/set <项> <值>` | — | 万能合并写法：`/set enthusiasm 70`、`/set rule ...`、`/set max_chars 180`、`/set reset` |
| `/重置设定` | `/resetconfig` | 一键清空当前聊天独立覆盖，恢复继承 `defaults` |

---

## 6. 群记忆查询与管理接口（Windows `:8765`，供树莓派后台访问）

所有接口复用同一鉴权头 `Authorization: Bearer <BOT_API_TOKEN>`，直接读写 `d:\wxbot\data\group_memories\<room_id>.json`（线程安全 + 原子落盘，修改即刻热生效，无需重启 `wxbot`）。

### 6.1 `GET /memories` — 获取全部会话的记忆摘要列表
返回所有当前监听的会话（以及本地存在记忆文件的历史会话）的摘要，方便树莓派后台渲染侧边栏或列表：
```json
{
  "ok": true,
  "memories": [
    {
      "room_id": "18805451417@chatroom",
      "display_name": "松江区睡觉集中营",
      "chat_type": "group",
      "monitored": true,
      "rules_count": 1,
      "profiles_count": 2,
      "has_summary": true,
      "summary_preview": "群聊摘要：近期Billy和🍎交流频繁...",
      "messages_since_summary": 82,
      "pending_lines_count": 82,
      "last_summary_at": "2026-12-17 18:10:00",
      "updated_at": "2026-12-18 19:27:55"
    }
  ]
}
```

### 6.2 `GET /memories/<room_id>`（或 `GET /memories?room_id=<room_id>`）— 获取单群完整记忆
- **Query 参数**：`include_pending=1`（可选，默认 `0` 不返回冗长的待压缩原始对话流水 `pending_summary_lines`）。
- **响应 `200 OK`**：
```json
{
  "ok": true,
  "memory": {
    "room_id": "18805451417@chatroom",
    "display_name": "松江区睡觉集中营",
    "chat_type": "group",
    "persistent_rules": [
      "看到食物照片时自动估算热量"
    ],
    "member_profiles": {
      "wxid_2xo2bghjz89122": {
        "nick": "🍎",
        "traits": ["近期身体不适"],
        "updated_at": "2026-12-17 16:18:56"
      },
      "wxid_8zh3cya18qsx12": {
        "nick": "Billy",
        "traits": ["健身爱好者"],
        "updated_at": "2026-12-17 16:49:29"
      }
    },
    "rolling_summary": "群聊摘要：...",
    "messages_since_summary": 82,
    "pending_lines_count": 82,
    "last_summary_at": "2026-12-17 18:10:00",
    "updated_at": "2026-12-18 19:27:55"
  }
}
```

### 6.3 `POST /memories/<room_id>`（或 `POST /memories` 在 body 传 `room_id`）— 修改或清理单群记忆
支持整页表单保存或细粒度单条增删改（均返回 `200 OK` 与更新后的完整 `memory` 对象；校验失败返回 `400 Bad Request`）：

1. **整页表单覆盖保存（`action: "replace"`，或省略 `action` 直接传要改的字段）**：
   ```json
   {
     "action": "replace",
     "persistent_rules": ["看到食物照片估算热量", "不要叫🍎苹果，叫她yc"],
     "member_profiles": {
       "wxid_8zh3cya18qsx12": { "nick": "Billy", "traits": ["健身爱好者", "悉尼"] }
     },
     "rolling_summary": "群聊摘要：..."
   }
   ```
   *(注：只传了哪些顶层字段就更新哪些，未传的区块保持原样。)*

2. **单条增删永久规则**：
   - 新增：`{"action": "add_rule", "rule_text": "不要叫🍎苹果，叫她yc"}`
   - 删除（按 1-based 编号或文本）：`{"action": "remove_rule", "index": 1}` 或 `{"action": "remove_rule", "rule_text": "不要叫🍎苹果"}`
   - 整表替换：`{"action": "set_rules", "rules": ["规则1", "规则2"]}`

3. **成员画像管理**：
   - 新增/更新成员：`{"action": "upsert_profile", "wxid": "wxid_2xo2bghjz89122", "nick": "yc", "traits": ["备考JLPT"]}`（也可传单条 `"trait": "喜欢饭团"` 追加）
   - 删除单条印象：`{"action": "remove_trait", "wxid": "wxid_2xo2bghjz89122", "trait": "近期身体不适"}`
   - 删除整个成员画像：`{"action": "delete_profile", "wxid": "wxid_2xo2bghjz89122"}`

4. **滚动摘要与清理**：
   - 修改/清空摘要：`{"action": "set_summary", "summary": "..."}`（传空串 `""` 即清空）
   - 清空待压缩队列：`{"action": "clear_pending"}`
   - 清空该群全部记忆：`{"action": "clear_all"}`

---

## 7. 预设人物画像卡库接口（Windows `:8765`，免手动复制同步到树莓派）

Windows `wxbot` 本地维护 `d:\wxbot\data\style_cards\registry.json`（已自动预置 `yc`、`tyc`、`billy` 三张蒸馏卡，后续放进 `data/style_cards/` 的新 `.txt` 卡也会自动发现注册）。树莓派后台通过以下接口即可直接拉取、编辑和管理画像卡库，**无需人工复制粘贴文件**：

### 7.1 `GET /style-cards` — 拉取全部预设画像卡
- **Query 参数**：`include_json=1`（可选，默认 `0` 返回纯文本 `style_card_text` 与元数据；设为 `1` 同时返回结构化 `style_card_json`）。
- **响应 `200 OK`**：
  ```json
  {
    "ok": true,
    "cards": [
      {
        "id": "yc",
        "name": "yc（松江群时期）",
        "aliases": ["yc", "🍎", "苹果", "yc后", "现在yc", "松江yc"],
        "description": "2022/5/21 建群后的 yc：极短多气泡、零句号、深夜活跃、自嘲发疯又硬撑",
        "source_profile_id": "yc_after_20220521",
        "style_card_text": "【角色语气与行为风格指南：yc】...",
        "has_json": true,
        "updated_at": "2026-12-18 23:05:00"
      }
    ]
  }
  ```

### 7.2 `GET /style-cards/<card_id>` — 获取单张画像卡完整内容
- **响应 `200 OK`**：`{"ok": true, "card": { ...含 style_card_text 与 style_card_json... }}`；不存在返回 `404`。

### 7.3 `POST /style-cards`（或 `POST /style-cards/<card_id>`）— 新增 / 更新 / 删除预设画像卡
- **新增或更新（`action: "upsert"`，默认）**：
  ```json
  {
    "action": "upsert",
    "id": "yc",
    "name": "yc（松江群时期）",
    "aliases": ["yc", "tyc", "🍎"],
    "description": "2022/5/21 建群后的 yc",
    "style_card_text": "【角色语气与行为风格指南：yc】...",
    "style_card_json": { "profile_label": "..." }
  }
  ```
  *(注：也兼容直接传 `style_card` 字段；传完后立即写入 `registry.json` 并热生效，群内发 `/你是yc` 即刻可用。)*
- **删除（`action: "delete"`）**：
  ```json
  { "action": "delete", "id": "custom_test" }
  ```

### 7.4 树莓派后台推荐交互流
1. 后台加载页面时调用 `GET :8765/style-cards`（可顺便缓存到树莓派本地库，Windows 关机也能看）；
2. 在单个群的设置页里提供一个「模仿人物卡」下拉框（选项来自画像卡库 + `不模仿(默认)`）；
3. 用户选了 `yc` 点保存时，树莓派存入该群的 `style_card_id: "yc"`（和 `style_card: card.style_card_text`），并按第 4.3 节 `POST :8765/chat-configs` 推给 `wxbot`；
4. 反过来，用户在微信群里发 `/你是yc` 时，`wxbot` 会自动把 `{"room_id": "...", "source": "wechat_cmd", "style_card_id": "yc", "style_card": "..."}` 回写给树莓派 `POST /api/chat-configs`，两边状态完全同步。


