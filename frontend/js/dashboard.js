/**
 * Dashboard Service Matrix & Feature Switch Renderer
 */
const Dashboard = {
  isAdmin: false,

  tierOptions: [
    { key: "6+", label: "公共基础 (6+)" },
    { key: "9+", label: "家庭共享 (9+)" },
    { key: "12+", label: "云端开发 (12+)" },
    { key: "15+", label: "核心网络 (15+)" },
    { key: "18+", label: "私密专区 (18+)" },
  ],

  async refreshAll() {
    await this.loadIdentity();
    const tasks = [this.loadServices()];
    if (this.isAdmin) {
      tasks.push(this.loadAdminSwitchPanel());
      if (typeof WxBotPanel !== "undefined") {
        tasks.push(WxBotPanel.refreshAll());
      }
    }
    await Promise.all(tasks);
  },

  async loadIdentity() {
    try {
      const auth = await API.getMe();
      this.isAdmin = auth.role === "admin";

      const nameEl = document.getElementById("identity-name");
      const avatarEl = document.getElementById("capsule-avatar");
      const menuItemAdmin = document.getElementById("menu-item-admin");
      const menuItemLogin = document.getElementById("menu-item-login");
      const menuItemRegister = document.getElementById("menu-item-register");
      const menuItemLogout = document.getElementById("menu-item-logout");
      const adminSwitchPanel = document.getElementById("admin-switch-panel");
      const wxbotPanel = document.getElementById("wxbot-panel");
      const footerIp = document.getElementById("footer-ip");

      if (footerIp && auth.client_ip) {
        footerIp.textContent = `IP: ${auth.client_ip}`;
      }

      if (auth.is_authenticated) {
        if (nameEl) nameEl.textContent = auth.username;
        if (avatarEl) avatarEl.textContent = (auth.username || "?").slice(0, 1).toUpperCase();
        menuItemLogin?.classList.add("hidden");
        menuItemRegister?.classList.add("hidden");
        menuItemLogout?.classList.remove("hidden");
        menuItemAdmin?.classList.toggle("hidden", auth.role !== "admin");
      } else if (auth.is_guest_activated) {
        if (nameEl) nameEl.textContent = "已授权访客";
        if (avatarEl) avatarEl.textContent = "客";
        menuItemLogin?.classList.remove("hidden");
        menuItemRegister?.classList.remove("hidden");
        menuItemLogout?.classList.remove("hidden");
        menuItemAdmin?.classList.add("hidden");
      } else {
        if (nameEl) nameEl.textContent = "访客";
        if (avatarEl) avatarEl.textContent = "访";
        menuItemLogin?.classList.remove("hidden");
        menuItemRegister?.classList.remove("hidden");
        menuItemLogout?.classList.add("hidden");
        menuItemAdmin?.classList.add("hidden");
      }

      if (this.isAdmin) {
        adminSwitchPanel?.classList.remove("hidden");
        wxbotPanel?.classList.remove("hidden");
        this.applySavedSwitchState();
      } else {
        adminSwitchPanel?.classList.add("hidden");
        wxbotPanel?.classList.add("hidden");
        if (typeof WxBotPanel !== "undefined") {
          WxBotPanel.stopPolling();
        }
      }
    } catch (err) {
      console.error("Failed to load identity:", err);
    }
  },

  applySavedSwitchState() {
    const collapsed = localStorage.getItem("pi_admin_switch_collapsed") === "1";
    const grid = document.getElementById("admin-switch-grid");
    const btn = document.getElementById("btn-toggle-switch-grid");
    if (grid) grid.classList.toggle("hidden", collapsed);
    if (btn) btn.textContent = collapsed ? "展开" : "收起";
  },

  async loadAdminSwitchPanel() {
    const grid = document.getElementById("admin-switch-grid");
    if (!grid || !this.isAdmin) return;

    try {
      const services = await API.adminListServices();
      const states = [
        { key: "active", label: "运行中" },
        { key: "standby", label: "待机" },
        { key: "disabled", label: "已关闭" },
        { key: "offline", label: "离线" },
        { key: "wip", label: "待开发" },
      ];

      grid.innerHTML = services
        .map(
          (svc) => `
        <div class="switch-item">
          <div class="switch-item-top">
            <span class="switch-item-name">
              <span class="svc-inline-icon">${this.renderIcon(svc.icon, svc.slug)}</span>
              <span>${this.escapeHtml(svc.name)}</span>
            </span>
            <div class="switch-item-controls">
              <select
                title="调整所属分级"
                onchange="Dashboard.setServicePlacement(${svc.id}, { tier: this.value })"
                class="cell-select"
              >
                ${this.tierOptions
                  .map(
                    (t) =>
                      `<option value="${t.key}" ${svc.tier === t.key ? "selected" : ""}>${t.label}</option>`
                  )
                  .join("")}
              </select>
              <button
                type="button"
                class="btn-action btn-icon-sm"
                title="在当前分类内前移"
                aria-label="前移"
                onclick="Dashboard.setServicePlacement(${svc.id}, { direction: 'up' })"
              >${this.uiIcon("up")}</button>
              <button
                type="button"
                class="btn-action btn-icon-sm"
                title="在当前分类内后移"
                aria-label="后移"
                onclick="Dashboard.setServicePlacement(${svc.id}, { direction: 'down' })"
              >${this.uiIcon("down")}</button>
            </div>
          </div>
          <div class="state-segmented">
            ${states
              .map(
                (st) => `
              <button
                type="button"
                class="state-btn ${svc.status === st.key ? `active-state-${st.key}` : ""}"
                onclick="Dashboard.setServiceStatus(${svc.id}, '${st.key}')"
              >
                ${st.label}
              </button>
            `
              )
              .join("")}
          </div>
        </div>
      `
        )
        .join("");
    } catch (err) {
      console.error("Failed to load admin switch panel:", err);
    }
  },

  async setServiceStatus(serviceId, newStatus) {
    try {
      const res = await API.adminUpdateServiceStatus(serviceId, newStatus);
      showToast(`状态已切换: ${res.status_label}`);
      await Promise.all([
        this.loadAdminSwitchPanel(),
        this.loadServices(),
      ]);
      if (typeof loadAdminData === "function") {
        const adminModal = document.getElementById("modal-admin");
        if (adminModal && !adminModal.classList.contains("hidden")) {
          await loadAdminData();
        }
      }
    } catch (err) {
      showToast(err.message);
    }
  },

  async setServicePlacement(serviceId, payload) {
    try {
      const res = await API.adminUpdateServicePlacement(serviceId, payload);
      showToast(`已更新位置: ${res.category_label} (排序 #${res.sort_order})`);
      await Promise.all([
        this.loadAdminSwitchPanel(),
        this.loadServices(),
      ]);
      if (typeof loadAdminData === "function") {
        const adminModal = document.getElementById("modal-admin");
        if (adminModal && !adminModal.classList.contains("hidden")) {
          await loadAdminData();
        }
      }
    } catch (err) {
      showToast(err.message);
    }
  },

  async loadServices() {
    const container = document.getElementById("services-container");
    if (!container) return;

    try {
      const data = await API.getServices();
      const groups = data.groups || [];

      if (groups.length === 0) {
        container.innerHTML = "";
        return;
      }

      container.innerHTML = groups
        .map(
          (group) => `
        <section class="tier-section" data-group="${this.escapeHtml(group.group_id)}">
          <div class="tier-header">
            <h2 class="tier-title">${this.escapeHtml(group.label)}</h2>
            <span class="tier-subtitle">${this.escapeHtml(group.subtitle)}</span>
          </div>
          <div class="service-grid">
            ${group.services.map((svc) => this.renderServiceCard(svc)).join("")}
          </div>
        </section>
      `
        )
        .join("");
    } catch (err) {
      console.error("Failed to load services:", err);
    }
  },

  renderServiceCard(svc) {
    const isAvailable = Boolean(svc.is_available);
    const unavailableClass = isAvailable ? "" : "service-card-unavailable";
    const hrefAttr = isAvailable
      ? `href="${this.escapeHtml(svc.launch_url)}" ${
          svc.open_in_new_tab ? 'target="_blank" rel="noopener noreferrer"' : ""
        }`
      : `href="javascript:void(0)" onclick="Dashboard.notifyUnavailable('${this.escapeHtml(
          svc.name
        )}', '${this.escapeHtml(svc.status_label)}')"`;

    return `
      <a class="service-card ${unavailableClass}" ${hrefAttr}>
        <div class="service-icon">${this.renderIcon(svc.icon, svc.slug)}</div>
        <div class="service-info">
          <div class="service-title-row">
            <span class="service-name">${this.escapeHtml(svc.name)}</span>
            <span class="status-tag ${this.escapeHtml(svc.status_badge_class)}">
              ${this.escapeHtml(svc.status_label)}
            </span>
          </div>
          <p class="service-desc">${this.escapeHtml(svc.description)}</p>
        </div>
      </a>
    `;
  },

  uiIcon(kind) {
    if (kind === "up") {
      return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 19V5"/><path d="m6 11 6-6 6 6"/></svg>`;
    }
    if (kind === "down") {
      return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 5v14"/><path d="m18 13-6 6-6-6"/></svg>`;
    }
    if (kind === "close") {
      return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></svg>`;
    }
    return "";
  },

  /**
   * Renders crisp Apple SF-Symbol-inspired vector SVG icons so icons render
   * identically across desktop browsers, mobile Safari, WKWebView, and Xcode Previews
   * without relying on platform Emoji font availability.
   */
  renderIcon(rawIcon, slug) {
    const SVG_PATHS = {
      clipboard: `<rect x="5" y="4" width="14" height="17" rx="2.5"/><path d="M9 4.5a1.5 1.5 0 0 1 1.5-1.5h3A1.5 1.5 0 0 1 15 4.5v1H9v-1Z"/><path d="M9 10h6M9 14h6M9 18h4"/>`,
      gauge: `<path d="M12 15.5a1.75 1.75 0 1 0 0-3.5 1.75 1.75 0 0 0 0 3.5Z"/><path d="m13.3 12.5 3.7-3.7"/><path d="M4.8 18.2a9 9 0 1 1 14.4 0"/>`,
      sparkles: `<path d="m12 3 1.9 4.8L18.7 9.7l-4.8 1.9L12 16.4l-1.9-4.8-4.8-1.9 4.8-1.9L12 3Z"/><path d="m18.5 15.5.8 2 2 .8-2 .8-.8 2-.8-2-2-.8 2-.8.8-2Z"/><path d="m5.5 15 .7 1.6 1.6.7-1.6.7-.7 1.6-.7-1.6-1.6-.7 1.6-.7.7-1.6Z"/>`,
      home: `<path d="m3 10.5 9-7.5 9 7.5"/><path d="M5.5 9v10.2a1.3 1.3 0 0 0 1.3 1.3h10.4a1.3 1.3 0 0 0 1.3-1.3V9"/><path d="M9.8 20.5v-5.8h4.4v5.8"/>`,
      chip: `<rect x="6.5" y="6.5" width="11" height="11" rx="2.2"/><rect x="9.5" y="9.5" width="5" height="5" rx="0.8"/><path d="M9.5 3.5v3M14.5 3.5v3M9.5 17.5v3M14.5 17.5v3M3.5 9.5h3M3.5 14.5h3M17.5 9.5h3M17.5 14.5h3"/>`,
      recipes: `<path d="M4.5 11.5h15v3.2a5.8 5.8 0 0 1-5.8 5.8h-3.4a5.8 5.8 0 0 1-5.8-5.8v-3.2Z"/><path d="M3 11.5h18"/><path d="M8.5 7.5c0-1.2.9-1.8.9-3M12 7.5c0-1.2.9-1.8.9-3M15.5 7.5c0-1.2.9-1.8.9-3"/>`,
      music: `<path d="M9 18V6.2l10-2v11.8"/><circle cx="6.5" cy="18" r="2.5"/><circle cx="16.5" cy="16" r="2.5"/>`,
      photos: `<rect x="3.5" y="4.5" width="17" height="15" rx="2.6"/><circle cx="8.8" cy="9.5" r="1.6"/><path d="m4.2 17 5.2-5 3.6 3.5 2.7-2.6 4.1 4.1"/>`,
      chart: `<path d="M4 19.5h16"/><path d="m5.5 15.5 4.2-4.2 3.2 2.8 5.6-6.1"/><path d="M14.8 8h3.7v3.7"/>`,
      code: `<circle cx="6.5" cy="6.5" r="2"/><circle cx="6.5" cy="17.5" r="2"/><circle cx="17.5" cy="8.5" r="2"/><path d="M6.5 8.5v7"/><path d="M17.5 10.5c0 3.5-3 4.5-7 4.5H6.5"/>`,
      film: `<rect x="3.5" y="4.5" width="17" height="15" rx="2.4"/><path d="M7.5 4.5v15M16.5 4.5v15M3.5 9.5h4M3.5 14.5h4M16.5 9.5h4M16.5 14.5h4"/>`,
      vault: `<path d="M12 3.2 5 6.3v5.4c0 4.6 3 7.9 7 9.1 4-1.2 7-4.5 7-9.1V6.3l-7-3.1Z"/><circle cx="12" cy="11.2" r="1.6"/><path d="M12 12.8v2.7"/>`,
      tunnel: `<circle cx="10.5" cy="11.5" r="7"/><path d="M3.6 11.5h13.8M10.5 4.6c2 2.1 2 11.7 0 13.8M10.5 4.6c-2 2.1-2 11.7 0 13.8"/><path d="M17.5 13.2 14.3 14.6v2.5c0 2.1 1.4 3.6 3.2 4.2 1.8-.6 3.2-2.1 3.2-4.2v-2.5l-3.2-1.4Z"/>`,
      bolt: `<path d="M13.2 3 5.8 13.2h5.5L10.8 21l7.4-10.2h-5.5L13.2 3Z"/>`,
      pen: `<path d="M12 19.5h7.5"/><path d="M16.2 4.3a2.1 2.1 0 0 1 3 3L8 18.5l-4 1 1-4L16.2 4.3Z"/>`,
      book: `<path d="M12 6.2C10.2 5 7.4 4.6 4.5 5v13.2c2.9-.4 5.7 0 7.5 1.3 1.8-1.3 4.6-1.7 7.5-1.3V5c-2.9-.4-5.7 0-7.5 1.2Z"/><path d="M12 6.2v13.3"/>`,
      cinema: `<rect x="3.5" y="5" width="17" height="14" rx="2.5"/><path d="m10.2 9.3 5.3 2.7-5.3 2.7V9.3Z"/>`,
      archive: `<rect x="3.5" y="4.5" width="17" height="4.5" rx="1.4"/><path d="M5 9v9.2a1.8 1.8 0 0 0 1.8 1.8h10.4a1.8 1.8 0 0 0 1.8-1.8V9"/><path d="M10 13h4"/>`,
      grid: `<rect x="4" y="4" width="6.5" height="6.5" rx="1.8"/><rect x="13.5" y="4" width="6.5" height="6.5" rx="1.8"/><rect x="4" y="13.5" width="6.5" height="6.5" rx="1.8"/><rect x="13.5" y="13.5" width="6.5" height="6.5" rx="1.8"/>`,
    };

    const SLUG_MAP = {
      "pi-status-note": "clipboard",
      "speedtest-node": "gauge",
      "gemini-relay": "sparkles",
      "smart-home-hub": "home",
      "mac-ai-assistant": "chip",
      "family-recipes": "recipes",
      "music-stream": "music",
      "immich-photos": "photos",
      cwam: "chart",
      "gitea-git": "code",
      "mac-video-transcode": "film",
      vaultwarden: "vault",
      "wireguard-panel": "tunnel",
      "pi-power-console": "bolt",
      "story-studio": "pen",
      "novel-reader": "book",
      "midnight-cinema": "cinema",
      "secret-archive": "archive",
    };

    const cleanIcon = String(rawIcon || "").replace(/\uFE0F/g, "").trim();
    const EMOJI_MAP = {
      "📋": "clipboard",
      "📝": "clipboard",
      "🚀": "gauge",
      "📡": "gauge",
      "✨": "sparkles",
      "🤖": "sparkles",
      "💬": "sparkles",
      "🏡": "home",
      "🏠": "home",
      "🧠": "chip",
      "🖥️": "chip",
      "🍲": "recipes",
      "🍳": "recipes",
      "🎵": "music",
      "🎧": "music",
      "🖼️": "photos",
      "📷": "photos",
      "📈": "chart",
      "📊": "chart",
      "🦊": "code",
      "💻": "code",
      "🎞️": "film",
      "🎞": "film",
      "🔐": "vault",
      "🔒": "vault",
      "🔑": "vault",
      "🛡️": "tunnel",
      "🛡": "tunnel",
      "🌐": "tunnel",
      "☁️": "tunnel",
      "⚡": "bolt",
      "🔌": "bolt",
      "✍️": "pen",
      "✍": "pen",
      "✒️": "pen",
      "📖": "book",
      "📚": "book",
      "🎬": "cinema",
      "📺": "cinema",
      "🗄️": "archive",
      "🗄": "archive",
      "📁": "archive",
    };

    const key =
      EMOJI_MAP[rawIcon] ||
      EMOJI_MAP[cleanIcon] ||
      SLUG_MAP[slug] ||
      (SVG_PATHS[cleanIcon] ? cleanIcon : null);

    if (key && SVG_PATHS[key]) {
      return `<svg class="portal-svg-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${SVG_PATHS[key]}</svg>`;
    }

    // If user entered a plain ASCII/CJK short monogram (no surrogate/emoji range), show monogram; otherwise clean app-grid SVG
    if (cleanIcon && cleanIcon.length <= 2 && /^[\u0021-\u007E\u4E00-\u9FFF]+$/.test(cleanIcon)) {
      return `<span class="portal-monogram-icon">${this.escapeHtml(cleanIcon)}</span>`;
    }

    return `<svg class="portal-svg-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${SVG_PATHS.grid}</svg>`;
  },

  notifyUnavailable(name, statusLabel) {
    showToast(`「${name}」当前${statusLabel}，暂无法访问`);
  },

  escapeHtml(str) {
    if (!str) return "";
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  },
};
