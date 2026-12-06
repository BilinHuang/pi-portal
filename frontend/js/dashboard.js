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
        this.applySavedSwitchState();
      } else {
        adminSwitchPanel?.classList.add("hidden");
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
              <span>${this.escapeHtml(svc.icon)}</span>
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
                class="btn-action"
                title="在当前分类内前移"
                onclick="Dashboard.setServicePlacement(${svc.id}, { direction: 'up' })"
              >↑</button>
              <button
                type="button"
                class="btn-action"
                title="在当前分类内后移"
                onclick="Dashboard.setServicePlacement(${svc.id}, { direction: 'down' })"
              >↓</button>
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
        <div class="service-icon">${this.escapeHtml(svc.icon)}</div>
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
