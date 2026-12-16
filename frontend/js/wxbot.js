/**
 * WxBot Remote Control & Scheduled Tasks Dashboard Card
 */
const WxBotPanel = {
  state: {
    online: false,
    enabled: false,
    game_mode: false,
    busy: false,
  },
  pollTimer: null,
  initialized: false,

  init() {
    if (this.initialized) return;
    this.initialized = true;

    const btnToggle = document.getElementById("btn-wxbot-toggle");
    const btnRefresh = document.getElementById("btn-wxbot-refresh");
    const btnNewTask = document.getElementById("btn-wxbot-new-task");
    const triggerSelect = document.getElementById("wxbot-task-trigger");
    const form = document.getElementById("form-wxbot-task");

    btnToggle?.addEventListener("click", () => this.handleToggle());
    btnRefresh?.addEventListener("click", () => this.refreshAll(true));
    btnNewTask?.addEventListener("click", () => this.toggleForm());
    triggerSelect?.addEventListener("change", () => this.syncTriggerInputs());
    form?.addEventListener("submit", (e) => this.handleCreateTask(e));

    this.syncTriggerInputs();
    this.setDefaultDateTime();
  },

  setDefaultDateTime() {
    const dtInput = document.getElementById("wxbot-task-datetime");
    if (!dtInput || dtInput.value) return;
    const d = new Date(Date.now() + 10 * 60 * 1000);
    const pad = (n) => String(n).padStart(2, "0");
    dtInput.value = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
  },

  toggleForm(forceOpen) {
    const form = document.getElementById("form-wxbot-task");
    const btn = document.getElementById("btn-wxbot-new-task");
    if (!form) return;
    const willShow =
      typeof forceOpen === "boolean" ? forceOpen : form.classList.contains("hidden");
    form.classList.toggle("hidden", !willShow);
    if (btn) btn.textContent = willShow ? "收起表单" : "+ 新增任务";
    if (willShow) {
      this.setDefaultDateTime();
    }
  },

  syncTriggerInputs() {
    const trigger = document.getElementById("wxbot-task-trigger")?.value || "once";
    const dtInput = document.getElementById("wxbot-task-datetime");
    const cronInput = document.getElementById("wxbot-task-cron");
    if (dtInput) {
      dtInput.classList.toggle("hidden", trigger !== "once");
      dtInput.required = trigger === "once";
    }
    if (cronInput) {
      cronInput.classList.toggle("hidden", trigger !== "cron");
      cronInput.required = trigger === "cron";
    }
  },

  startPolling() {
    this.stopPolling();
    this.pollTimer = setInterval(() => {
      if (Dashboard.isAdmin && !document.hidden) {
        this.refreshStatus();
      }
    }, 30000);
  },

  stopPolling() {
    if (this.pollTimer) {
      clearInterval(this.pollTimer);
      this.pollTimer = null;
    }
  },

  async refreshAll(showFeedback = false) {
    this.init();
    if (!Dashboard.isAdmin) {
      this.stopPolling();
      return;
    }
    this.startPolling();
    await Promise.all([this.refreshStatus(), this.loadTasks()]);
    if (showFeedback) {
      showToast("WxBot 状态与任务已刷新");
    }
  },

  async refreshStatus() {
    try {
      const data = await API.getWxBotStatus();
      this.state.online = Boolean(data.online);
      this.state.enabled = Boolean(data.enabled);
      this.state.game_mode = Boolean(data.game_mode);
    } catch (_) {
      this.state.online = false;
      this.state.enabled = false;
      this.state.game_mode = false;
    }
    this.renderStatus();
  },

  renderStatus() {
    const badge = document.getElementById("wxbot-status-badge");
    const btnToggle = document.getElementById("btn-wxbot-toggle");
    if (!badge || !btnToggle) return;

    badge.className = "wxbot-status-badge";
    if (!this.state.online) {
      badge.classList.add("wxbot-badge-offline");
      badge.textContent = "离线";
      btnToggle.disabled = true;
      btnToggle.textContent = "暂停 / 恢复";
      btnToggle.className = "btn btn-outline wxbot-btn-sm";
      return;
    }

    if (this.state.game_mode) {
      badge.classList.add("wxbot-badge-game");
      badge.textContent = "游戏静默中";
    } else if (this.state.enabled) {
      badge.classList.add("wxbot-badge-running");
      badge.textContent = "在线运行";
    } else {
      badge.classList.add("wxbot-badge-paused");
      badge.textContent = "已暂停";
    }

    btnToggle.disabled = this.state.busy;
    if (this.state.enabled) {
      btnToggle.textContent = "暂停";
      btnToggle.className = "btn btn-outline wxbot-btn-sm";
    } else {
      btnToggle.textContent = "恢复";
      btnToggle.className = "btn btn-accent wxbot-btn-sm";
    }
  },

  async handleToggle() {
    if (!this.state.online || this.state.busy) return;
    const nextEnabled = !this.state.enabled;
    this.state.busy = true;
    this.renderStatus();
    try {
      const res = await API.toggleWxBot(nextEnabled);
      this.state.online = Boolean(res.online);
      this.state.enabled = Boolean(res.enabled);
      if (typeof res.game_mode === "boolean") {
        this.state.game_mode = res.game_mode;
      }
      showToast(this.state.enabled ? "WxBot 已恢复运行" : "WxBot 已暂停");
    } catch (err) {
      showToast(err.message || "切换失败，请检查 WxBot 连接");
      await this.refreshStatus();
    } finally {
      this.state.busy = false;
      this.renderStatus();
    }
  },

  async loadTasks() {
    const listEl = document.getElementById("wxbot-tasks-list");
    if (!listEl) return;
    try {
      const data = await API.listTasks(50);
      const items = data.items || [];
      if (items.length === 0) {
        listEl.innerHTML = `<div class="wxbot-empty">暂无定时任务，点击「+ 新增任务」创建。</div>`;
        return;
      }
      listEl.innerHTML = items.map((item) => this.renderTaskRow(item)).join("");
    } catch (err) {
      listEl.innerHTML = `<div class="wxbot-empty">任务加载失败：${Dashboard.escapeHtml(err.message)}</div>`;
    }
  },

  formatRunAt(item) {
    if (item.trigger_type === "cron") {
      return `Cron: ${item.run_at}`;
    }
    const raw = item.run_at || "";
    const parsed = new Date(raw);
    if (!Number.isNaN(parsed.getTime())) {
      const pad = (n) => String(n).padStart(2, "0");
      return `${parsed.getFullYear()}-${pad(parsed.getMonth() + 1)}-${pad(parsed.getDate())} ${pad(parsed.getHours())}:${pad(parsed.getMinutes())}`;
    }
    return raw.replace("T", " ").slice(0, 16);
  },

  renderStatusPill(status) {
    const map = {
      PENDING: { label: "待执行", cls: "wxbot-task-pending" },
      SENT_WECHAT: { label: "微信已发", cls: "wxbot-task-wechat" },
      FALLBACK_BARK: { label: "Bark 兜底", cls: "wxbot-task-bark" },
      FAILED: { label: "发送失败", cls: "wxbot-task-failed" },
    };
    const meta = map[status] || { label: status || "未知", cls: "wxbot-task-pending" };
    return `<span class="wxbot-task-status ${meta.cls}">${Dashboard.escapeHtml(meta.label)}</span>`;
  },

  renderTaskRow(item) {
    const timeText = this.formatRunAt(item);
    const channelText = item.room_id
      ? `${item.room_id}${item.fallback_bark ? " · Bark保底" : ""}`
      : "仅 Bark 推送";
    const typeTag = item.trigger_type === "cron" ? "周期" : "一次";

    return `
      <div class="wxbot-task-row" data-task-id="${item.id}">
        <div class="wxbot-task-main">
          <div class="wxbot-task-meta">
            <span class="wxbot-type-pill">${typeTag}</span>
            <span class="wxbot-task-time">${Dashboard.escapeHtml(timeText)}</span>
            <span class="wxbot-task-channel">${Dashboard.escapeHtml(channelText)}</span>
          </div>
          <div class="wxbot-task-content">${Dashboard.escapeHtml(item.content)}</div>
        </div>
        <div class="wxbot-task-actions">
          ${this.renderStatusPill(item.status)}
          <button
            type="button"
            class="btn-danger-sm"
            onclick="WxBotPanel.handleDeleteTask(${item.id})"
          >删除</button>
        </div>
      </div>
    `;
  },

  async handleCreateTask(event) {
    event.preventDefault();
    const trigger_type = document.getElementById("wxbot-task-trigger")?.value || "once";
    const dtVal = document.getElementById("wxbot-task-datetime")?.value?.trim() || "";
    const cronVal = document.getElementById("wxbot-task-cron")?.value?.trim() || "";
    const room_id = document.getElementById("wxbot-task-room")?.value?.trim() || "";
    const content = document.getElementById("wxbot-task-content")?.value?.trim() || "";
    const fallback_bark = Boolean(document.getElementById("wxbot-task-bark")?.checked);

    let run_at = cronVal;
    if (trigger_type === "once") {
      if (!dtVal) {
        showToast("请选择执行时间");
        return;
      }
      const parsed = new Date(dtVal);
      run_at = Number.isNaN(parsed.getTime()) ? dtVal : parsed.toISOString();
    }

    if (!run_at || !content) {
      showToast("请填写时间与推送内容");
      return;
    }

    try {
      await API.createTask({
        trigger_type,
        run_at,
        room_id,
        content,
        fallback_bark,
      });
      showToast("定时任务已创建");
      const contentInput = document.getElementById("wxbot-task-content");
      if (contentInput) contentInput.value = "";
      this.toggleForm(false);
      await this.loadTasks();
    } catch (err) {
      showToast(err.message || "创建任务失败");
    }
  },

  async handleDeleteTask(taskId) {
    try {
      await API.deleteTask(taskId);
      showToast("任务已删除");
      await this.loadTasks();
    } catch (err) {
      showToast(err.message || "删除失败");
    }
  },
};
