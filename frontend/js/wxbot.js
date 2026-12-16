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
  tasksById: new Map(),
  editingId: null,
  pollTimer: null,
  initialized: false,

  init() {
    if (this.initialized) return;
    this.initialized = true;

    const btnToggle = document.getElementById("btn-wxbot-toggle");
    const btnRefresh = document.getElementById("btn-wxbot-refresh");
    const btnNewTask = document.getElementById("btn-wxbot-new-task");
    const btnCancelEdit = document.getElementById("btn-wxbot-cancel-edit");
    const btnCancelFooter = document.getElementById("btn-wxbot-cancel-footer");
    const triggerSelect = document.getElementById("wxbot-task-trigger");
    const taskTypeSelect = document.getElementById("wxbot-task-type");
    const form = document.getElementById("form-wxbot-task");

    btnToggle?.addEventListener("click", () => this.handleToggle());
    btnRefresh?.addEventListener("click", () => this.refreshAll(true));
    btnNewTask?.addEventListener("click", () => this.handleNewTaskButton());
    btnCancelEdit?.addEventListener("click", () => this.cancelEdit());
    btnCancelFooter?.addEventListener("click", () => this.cancelEdit());
    triggerSelect?.addEventListener("change", () => this.syncTriggerInputs());
    taskTypeSelect?.addEventListener("change", () => this.syncTaskTypeInputs());
    form?.addEventListener("submit", (e) => this.handleSubmitTask(e));

    this.syncTriggerInputs();
    this.syncTaskTypeInputs();
    this.setDefaultDateTime();
  },

  toLocalDateTimeInputValue(dateObj) {
    const pad = (n) => String(n).padStart(2, "0");
    return `${dateObj.getFullYear()}-${pad(dateObj.getMonth() + 1)}-${pad(dateObj.getDate())}T${pad(dateObj.getHours())}:${pad(dateObj.getMinutes())}`;
  },

  setDefaultDateTime(force = false) {
    const dtInput = document.getElementById("wxbot-task-datetime");
    if (!dtInput) return;
    if (!force && dtInput.value) return;
    dtInput.value = this.toLocalDateTimeInputValue(new Date(Date.now() + 10 * 60 * 1000));
  },

  handleNewTaskButton() {
    const form = document.getElementById("form-wxbot-task");
    if (!form) return;
    if (this.editingId !== null) {
      this.resetForm();
      this.toggleForm(true);
      return;
    }
    this.toggleForm();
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
    } else if (this.editingId !== null) {
      this.resetForm();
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

  syncTaskTypeInputs() {
    const taskType = document.getElementById("wxbot-task-type")?.value || "text";
    const aiFields = document.getElementById("wxbot-ai-fields");
    const contentInput = document.getElementById("wxbot-task-content");
    const isAi = taskType === "ai_prompt";
    if (aiFields) {
      aiFields.classList.toggle("hidden", !isAi);
    }
    if (contentInput) {
      contentInput.placeholder = isAi
        ? "输入 AI 生成指令，如：播报今日澳元兑人民币汇率并附简要趋势..."
        : "输入到点推送内容...";
    }
  },

  resetForm() {
    this.editingId = null;
    const editIdInput = document.getElementById("wxbot-task-edit-id");
    const banner = document.getElementById("wxbot-form-banner");
    const cancelFooter = document.getElementById("btn-wxbot-cancel-footer");
    const submitBtn = document.getElementById("btn-wxbot-submit");
    const taskTypeEl = document.getElementById("wxbot-task-type");
    const triggerEl = document.getElementById("wxbot-task-trigger");
    const cronEl = document.getElementById("wxbot-task-cron");
    const roomEl = document.getElementById("wxbot-task-room");
    const contentEl = document.getElementById("wxbot-task-content");
    const formatEl = document.getElementById("wxbot-task-format");
    const sourcesEl = document.getElementById("wxbot-task-sources");
    const barkEl = document.getElementById("wxbot-task-bark");

    if (editIdInput) editIdInput.value = "";
    banner?.classList.add("hidden");
    cancelFooter?.classList.add("hidden");
    if (submitBtn) submitBtn.textContent = "添加任务";
    if (taskTypeEl) taskTypeEl.value = "text";
    if (triggerEl) triggerEl.value = "once";
    if (cronEl) cronEl.value = "";
    if (roomEl) roomEl.value = "";
    if (contentEl) contentEl.value = "";
    if (formatEl) formatEl.value = "";
    if (sourcesEl) sourcesEl.value = "";
    if (barkEl) barkEl.checked = true;

    this.setDefaultDateTime(true);
    this.syncTriggerInputs();
    this.syncTaskTypeInputs();
  },

  cancelEdit() {
    this.resetForm();
    this.toggleForm(false);
  },

  startEditTask(taskId) {
    const item = this.tasksById.get(Number(taskId));
    if (!item) {
      showToast("未找到该任务，请刷新重试");
      return;
    }

    this.editingId = item.id;
    const editIdInput = document.getElementById("wxbot-task-edit-id");
    const banner = document.getElementById("wxbot-form-banner");
    const bannerText = document.getElementById("wxbot-form-banner-text");
    const cancelFooter = document.getElementById("btn-wxbot-cancel-footer");
    const submitBtn = document.getElementById("btn-wxbot-submit");
    const taskTypeEl = document.getElementById("wxbot-task-type");
    const triggerEl = document.getElementById("wxbot-task-trigger");
    const dtEl = document.getElementById("wxbot-task-datetime");
    const cronEl = document.getElementById("wxbot-task-cron");
    const roomEl = document.getElementById("wxbot-task-room");
    const contentEl = document.getElementById("wxbot-task-content");
    const formatEl = document.getElementById("wxbot-task-format");
    const sourcesEl = document.getElementById("wxbot-task-sources");
    const barkEl = document.getElementById("wxbot-task-bark");

    if (editIdInput) editIdInput.value = String(item.id);
    if (bannerText) bannerText.textContent = `正在编辑任务 #${item.id}`;
    banner?.classList.remove("hidden");
    cancelFooter?.classList.remove("hidden");
    if (submitBtn) submitBtn.textContent = "保存修改";

    if (taskTypeEl) taskTypeEl.value = item.task_type === "ai_prompt" ? "ai_prompt" : "text";
    if (triggerEl) triggerEl.value = item.trigger_type === "cron" ? "cron" : "once";

    if (item.trigger_type === "cron") {
      if (cronEl) cronEl.value = item.run_at || "";
    } else if (dtEl) {
      const parsed = new Date(item.run_at || "");
      dtEl.value = Number.isNaN(parsed.getTime())
        ? (item.run_at || "").slice(0, 16)
        : this.toLocalDateTimeInputValue(parsed);
    }

    if (roomEl) roomEl.value = item.room_id || "";
    if (contentEl) contentEl.value = item.content || "";
    if (formatEl) formatEl.value = item.format_spec || "";
    if (sourcesEl) sourcesEl.value = item.sources || "";
    if (barkEl) barkEl.checked = Boolean(item.fallback_bark);

    this.syncTriggerInputs();
    this.syncTaskTypeInputs();
    this.toggleForm(true);

    document.getElementById("form-wxbot-task")?.scrollIntoView({
      behavior: "smooth",
      block: "nearest",
    });
    contentEl?.focus();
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
      this.tasksById.clear();
      items.forEach((item) => this.tasksById.set(Number(item.id), item));

      if (items.length === 0) {
        listEl.innerHTML = `<div class="wxbot-empty">暂无定时任务，点击「+ 新增任务」创建。</div>`;
        return;
      }
      listEl.innerHTML = items.map((item) => this.renderTaskRow(item)).join("");
    } catch (err) {
      listEl.innerHTML = `<div class="wxbot-empty">任务加载失败：${Dashboard.escapeHtml(err.message)}</div>`;
    }
  },

  formatCronHuman(expr) {
    const parts = String(expr || "").trim().split(/\s+/);
    if (parts.length !== 5) return `Cron: ${expr}`;
    const [min, hour, dom, mon, dow] = parts;
    const pad2 = (s) => s.padStart(2, "0");
    const isNum = (s) => /^\d+$/.test(s);

    if (min.startsWith("*/") && hour === "*" && dom === "*" && mon === "*" && dow === "*") {
      return `每 ${min.slice(2)} 分钟`;
    }
    if (isNum(min) && hour.startsWith("*/") && dom === "*" && mon === "*" && dow === "*") {
      return `每 ${hour.slice(2)} 小时 (:${pad2(min)})`;
    }
    if (isNum(min) && isNum(hour) && mon === "*") {
      const hhmm = `${pad2(hour)}:${pad2(min)}`;
      if (dom === "*" && dow === "*") return `每天 ${hhmm}`;
      if (dom === "*" && (dow === "1-5" || dow === "mon-fri")) return `工作日 ${hhmm}`;
      if (dom === "*" && (dow === "0,6" || dow === "6,0" || dow === "sat,sun")) return `周末 ${hhmm}`;
      if (dom === "*" && /^[0-7]$/.test(dow)) {
        const names = ["日", "一", "二", "三", "四", "五", "六", "日"];
        return `每周${names[Number(dow)]} ${hhmm}`;
      }
      if (isNum(dom) && dow === "*") return `每月 ${dom} 日 ${hhmm}`;
    }
    return `Cron: ${expr}`;
  },

  formatRunAt(item) {
    if (item.trigger_type === "cron") {
      const human = this.formatCronHuman(item.run_at);
      const rawHint = human.startsWith("Cron:") ? "" : item.run_at;
      return { primary: human, secondary: rawHint };
    }
    const raw = item.run_at || "";
    const parsed = new Date(raw);
    if (!Number.isNaN(parsed.getTime())) {
      const pad = (n) => String(n).padStart(2, "0");
      const hhmm = `${pad(parsed.getHours())}:${pad(parsed.getMinutes())}`;
      const now = new Date();
      const todayKey = `${now.getFullYear()}-${now.getMonth()}-${now.getDate()}`;
      const tomorrow = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1);
      const tomorrowKey = `${tomorrow.getFullYear()}-${tomorrow.getMonth()}-${tomorrow.getDate()}`;
      const itemKey = `${parsed.getFullYear()}-${parsed.getMonth()}-${parsed.getDate()}`;

      if (itemKey === todayKey) {
        return { primary: `今天 ${hhmm}`, secondary: `${parsed.getMonth() + 1}/${parsed.getDate()}` };
      }
      if (itemKey === tomorrowKey) {
        return { primary: `明天 ${hhmm}`, secondary: `${parsed.getMonth() + 1}/${parsed.getDate()}` };
      }
      return {
        primary: `${parsed.getFullYear()}-${pad(parsed.getMonth() + 1)}-${pad(parsed.getDate())} ${hhmm}`,
        secondary: "",
      };
    }
    return { primary: raw.replace("T", " ").slice(0, 16), secondary: "" };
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
    const timeInfo = this.formatRunAt(item);
    const channelText = item.room_id
      ? `${item.room_id}${item.fallback_bark ? " · Bark保底" : ""}`
      : "仅 Bark 推送";
    const typeTag = item.trigger_type === "cron" ? "周期" : "一次";
    const isAi = item.task_type === "ai_prompt";
    const kindBadge = isAi
      ? `<span class="wxbot-kind-pill wxbot-kind-ai">AI 生成</span>`
      : `<span class="wxbot-kind-pill wxbot-kind-text">纯文本</span>`;

    const aiMetaParts = [];
    if (isAi && item.format_spec) {
      aiMetaParts.push(`<span><strong>格式：</strong>${Dashboard.escapeHtml(item.format_spec)}</span>`);
    }
    if (isAi && item.sources) {
      aiMetaParts.push(`<span><strong>信源：</strong>${Dashboard.escapeHtml(item.sources)}</span>`);
    }
    const aiMetaHtml = aiMetaParts.length
      ? `<div class="wxbot-task-ai-meta">${aiMetaParts.join("")}</div>`
      : "";

    const secondaryHtml = timeInfo.secondary
      ? `<span class="wxbot-cron-raw">${Dashboard.escapeHtml(timeInfo.secondary)}</span>`
      : "";

    return `
      <div class="wxbot-task-row" data-task-id="${item.id}">
        <div class="wxbot-task-main">
          <div class="wxbot-task-meta">
            ${kindBadge}
            <span class="wxbot-type-pill">${typeTag}</span>
            <span class="wxbot-task-time">${Dashboard.escapeHtml(timeInfo.primary)}</span>
            ${secondaryHtml}
            <span class="wxbot-task-channel">${Dashboard.escapeHtml(channelText)}</span>
          </div>
          <div class="wxbot-task-content">${Dashboard.escapeHtml(item.content)}</div>
          ${aiMetaHtml}
        </div>
        <div class="wxbot-task-actions">
          ${this.renderStatusPill(item.status)}
          <button
            type="button"
            class="btn-action"
            onclick="WxBotPanel.startEditTask(${item.id})"
          >编辑</button>
          <button
            type="button"
            class="btn-danger-sm"
            onclick="WxBotPanel.handleDeleteTask(${item.id})"
          >删除</button>
        </div>
      </div>
    `;
  },

  async handleSubmitTask(event) {
    event.preventDefault();
    const task_type = document.getElementById("wxbot-task-type")?.value || "text";
    const trigger_type = document.getElementById("wxbot-task-trigger")?.value || "once";
    const dtVal = document.getElementById("wxbot-task-datetime")?.value?.trim() || "";
    const cronVal = document.getElementById("wxbot-task-cron")?.value?.trim() || "";
    const room_id = document.getElementById("wxbot-task-room")?.value?.trim() || "";
    const content = document.getElementById("wxbot-task-content")?.value?.trim() || "";
    const format_spec =
      task_type === "ai_prompt"
        ? document.getElementById("wxbot-task-format")?.value?.trim() || ""
        : "";
    const sources =
      task_type === "ai_prompt"
        ? document.getElementById("wxbot-task-sources")?.value?.trim() || ""
        : "";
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
      showToast("请填写时间与任务内容");
      return;
    }

    const payload = {
      trigger_type,
      run_at,
      room_id,
      task_type,
      content,
      format_spec,
      sources,
      fallback_bark,
    };

    try {
      if (this.editingId !== null) {
        await API.updateTask(this.editingId, payload);
        showToast(`任务 #${this.editingId} 已更新`);
      } else {
        await API.createTask(payload);
        showToast("定时任务已创建");
      }
      this.resetForm();
      this.toggleForm(false);
      await this.loadTasks();
    } catch (err) {
      showToast(err.message || "保存任务失败");
    }
  },

  async handleDeleteTask(taskId) {
    try {
      await API.deleteTask(taskId);
      if (this.editingId === Number(taskId)) {
        this.cancelEdit();
      }
      showToast("任务已删除");
      await this.loadTasks();
    } catch (err) {
      showToast(err.message || "删除失败");
    }
  },
};
