/**
 * Authentication, Registration, 1h Invite, Capsule Menu, and Admin Panel Interactions
 */
let questionsLoaded = false;
let adminUsersCache = [];
let adminCodesCache = [];
let adminServicesCache = [];

function applySavedAppearance() {
  const style = localStorage.getItem("pi_portal_style") || "ios";
  const theme = localStorage.getItem("pi_portal_theme") || "auto";
  document.documentElement.dataset.style = style;
  document.documentElement.dataset.theme = theme;
  document.querySelectorAll("[data-style-opt]").forEach((btn) => {
    btn.classList.toggle("active-state-active", btn.dataset.styleOpt === style);
  });
  document.querySelectorAll("[data-theme-opt]").forEach((btn) => {
    btn.classList.toggle("active-state-active", btn.dataset.themeOpt === theme);
  });
  const isLg = style === "liquid-glass";
  document.getElementById("lg-settings-panel")?.classList.toggle("hidden", !isLg);
  document
    .querySelector("#modal-appearance .modal-card")
    ?.classList.toggle("modal-appearance-wide", isLg);
  if (isLg && typeof window.ensureLiquidGlassModule === "function") {
    window.ensureLiquidGlassModule();
  }
}

applySavedAppearance();

document.addEventListener("DOMContentLoaded", () => {
  applySavedAppearance();
  WorldClock.init();
  Dashboard.refreshAll();

  // Auto-hide top-nav on scroll down, reveal on scroll up
  const topNav = document.getElementById("top-nav");
  if (topNav) {
    let lastY = window.scrollY;
    window.addEventListener(
      "scroll",
      () => {
        const currentY = window.scrollY;
        const menuOpen = document.getElementById("user-menu-wrap")?.classList.contains("open");
        if (menuOpen || currentY <= 24) {
          topNav.classList.remove("nav-hidden");
        } else if (currentY > lastY + 8) {
          topNav.classList.add("nav-hidden");
        } else if (currentY < lastY - 8) {
          topNav.classList.remove("nav-hidden");
        }
        lastY = currentY;
      },
      { passive: true }
    );
  }

  // Support URL query activation ?code=XXXX
  const params = new URLSearchParams(window.location.search);
  const urlCode = params.get("code");
  if (urlCode) {
    window.history.replaceState({}, document.title, window.location.pathname);
    API.activateCode(urlCode)
      .then((res) => {
        showToast(res.message);
        Dashboard.refreshAll();
      })
      .catch((err) => showToast(err.message));
  }

  // Collapse/Expand Admin Switch Grid with localStorage persistence
  document.getElementById("btn-toggle-switch-grid")?.addEventListener("click", (e) => {
    const collapsed = document.getElementById("admin-switch-grid")?.classList.toggle("hidden");
    e.currentTarget.textContent = collapsed ? "展开" : "收起";
    localStorage.setItem("pi_admin_switch_collapsed", collapsed ? "1" : "0");
  });

  // Modal helpers
  const openModal = (id) => document.getElementById(id)?.classList.remove("hidden");
  const closeModal = (id) => document.getElementById(id)?.classList.add("hidden");

  document.querySelectorAll("[data-close]").forEach((btn) => {
    btn.addEventListener("click", () => closeModal(btn.getAttribute("data-close")));
  });

  // ==================== Top-Right User Capsule & Dropdown Menu ====================
  const capsuleBtn = document.getElementById("identity-capsule");
  const menuWrap = document.getElementById("user-menu-wrap");
  const dropdownMenu = document.getElementById("user-dropdown-menu");

  const closeDropdown = () => {
    dropdownMenu?.classList.add("hidden");
    menuWrap?.classList.remove("open");
    capsuleBtn?.setAttribute("aria-expanded", "false");
  };

  capsuleBtn?.addEventListener("click", (e) => {
    e.stopPropagation();
    const isHidden = dropdownMenu.classList.contains("hidden");
    if (isHidden) {
      dropdownMenu.classList.remove("hidden");
      menuWrap?.classList.add("open");
      capsuleBtn.setAttribute("aria-expanded", "true");
    } else {
      closeDropdown();
    }
  });

  document.addEventListener("click", (e) => {
    if (!menuWrap?.contains(e.target)) {
      closeDropdown();
    }
  });

  document.getElementById("menu-item-appearance")?.addEventListener("click", () => {
    closeDropdown();
    applySavedAppearance();
    openModal("modal-appearance");
    window.PiLiquidGlass?.refreshPreviewAndSliders?.();
  });

  // Seamless iOS App borderless WebShell bridge (shown only inside Portal iOS WKWebView)
  if (window.webkit?.messageHandlers?.portalNative) {
    document.getElementById("ios-shell-menu-group")?.classList.remove("hidden");
    document.getElementById("menu-item-ios-native")?.addEventListener("click", () => {
      closeDropdown();
      window.webkit.messageHandlers.portalNative.postMessage({ action: "switchNative" });
    });
    document.getElementById("menu-item-ios-settings")?.addEventListener("click", () => {
      closeDropdown();
      window.webkit.messageHandlers.portalNative.postMessage({ action: "openSettings" });
    });
  }

  document.querySelectorAll("[data-style-opt]").forEach((btn) => {
    btn.addEventListener("click", () => {
      localStorage.setItem("pi_portal_style", btn.dataset.styleOpt);
      applySavedAppearance();
      window.PiLiquidGlass?.refreshPreviewAndSliders?.();
    });
  });

  document.querySelectorAll("[data-theme-opt]").forEach((btn) => {
    btn.addEventListener("click", () => {
      localStorage.setItem("pi_portal_theme", btn.dataset.themeOpt);
      applySavedAppearance();
    });
  });

  document.getElementById("menu-item-activate")?.addEventListener("click", () => {
    closeDropdown();
    document.getElementById("activate-feedback")?.classList.add("hidden");
    openModal("modal-activate");
    document.getElementById("input-activation-code")?.focus();
  });

  document.getElementById("menu-item-admin")?.addEventListener("click", () => {
    closeDropdown();
    openModal("modal-admin");
    loadAdminData();
  });

  document.getElementById("menu-item-login")?.addEventListener("click", () => {
    closeDropdown();
    document.getElementById("login-feedback")?.classList.add("hidden");
    openModal("modal-login");
    document.getElementById("input-username")?.focus();
  });

  const handleOpenRegister = async () => {
    closeDropdown();
    closeModal("modal-login");
    document.getElementById("register-feedback")?.classList.add("hidden");
    openModal("modal-register");
    if (!questionsLoaded) {
      await initRegisterQuestions();
    }
    document.getElementById("reg-username")?.focus();
  };

  document.getElementById("menu-item-register")?.addEventListener("click", handleOpenRegister);
  document.getElementById("link-to-register")?.addEventListener("click", handleOpenRegister);

  document.getElementById("menu-item-logout")?.addEventListener("click", async () => {
    closeDropdown();
    await API.logout();
    showToast("已退出登录");
    await Dashboard.refreshAll();
  });

  // ==================== Registration Questions & Form ====================
  document.getElementById("reg-q1-select")?.addEventListener("change", (e) => {
    const wrap = document.getElementById("reg-q1-answer-wrap");
    const input = document.getElementById("reg-q1-answer");
    if (e.target.value) {
      wrap?.classList.remove("hidden");
      input?.focus();
    } else {
      wrap?.classList.add("hidden");
    }
  });

  document.getElementById("reg-q2-select")?.addEventListener("change", (e) => {
    const wrap = document.getElementById("reg-q2-answer-wrap");
    const input = document.getElementById("reg-q2-answer");
    if (e.target.value) {
      wrap?.classList.remove("hidden");
      input?.focus();
    } else {
      wrap?.classList.add("hidden");
    }
  });

  document.getElementById("btn-toggle-reg-invite")?.addEventListener("click", () => {
    const wrap = document.getElementById("reg-invite-input-wrap");
    wrap?.classList.toggle("hidden");
    if (!wrap?.classList.contains("hidden")) {
      document.getElementById("reg-invite-code")?.focus();
    }
  });

  document.getElementById("form-register")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const feedback = document.getElementById("register-feedback");
    const username = document.getElementById("reg-username").value.trim();
    const password = document.getElementById("reg-password").value;
    const q1_key = document.getElementById("reg-q1-select").value;
    const q1_answer = document.getElementById("reg-q1-answer").value.trim();
    const q2_key = document.getElementById("reg-q2-select").value;
    const q2_answer = document.getElementById("reg-q2-answer").value.trim();
    const invite_code = document.getElementById("reg-invite-code").value.trim();

    try {
      const res = await API.register({
        username,
        password,
        q1_key: q1_key || null,
        q1_answer: q1_answer || null,
        q2_key: q2_key || null,
        q2_answer: q2_answer || null,
        invite_code: invite_code || null,
      });
      closeModal("modal-register");
      document.getElementById("form-register").reset();
      document.getElementById("reg-q1-answer-wrap")?.classList.add("hidden");
      document.getElementById("reg-q2-answer-wrap")?.classList.add("hidden");
      document.getElementById("reg-invite-input-wrap")?.classList.add("hidden");
      showToast(`注册成功，欢迎 ${res.username}`);
      await Dashboard.refreshAll();
    } catch (err) {
      feedback.className = "form-feedback error";
      feedback.textContent = err.message;
      feedback.classList.remove("hidden");
    }
  });

  document.getElementById("btn-generate-invite")?.addEventListener("click", async () => {
    const tag = document.getElementById("invite-tag-select")?.value || "验证码";
    const tierMap = {
      初中: "6+",
      高中: "<=9+",
      大学: "<=12+",
      家人: "<=15+",
      验证码: "<=9+",
    };
    const grantTier = tierMap[tag] || "<=9+";
    try {
      const inv = await API.adminGenerateInvite(tag, grantTier);
      if (navigator.clipboard) {
        navigator.clipboard.writeText(inv.code).catch(() => {});
      }
      showToast(`已生成临时码: ${inv.code} (已复制)`);
      await loadAdminData();
    } catch (err) {
      showToast(err.message);
    }
  });

  document.getElementById("form-activate")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const input = document.getElementById("input-activation-code");
    const feedback = document.getElementById("activate-feedback");
    const code = input.value.trim();
    if (!code) return;

    try {
      const res = await API.activateCode(code);
      feedback.className = "form-feedback success";
      const remainText =
        res.remaining_uses === -1
          ? "无限次"
          : `剩余 ${res.remaining_uses} 次`;
      feedback.textContent = `${res.message} (${remainText})`;
      feedback.classList.remove("hidden");
      input.value = "";
      await Dashboard.refreshAll();
      setTimeout(() => closeModal("modal-activate"), 900);
      showToast(res.message);
    } catch (err) {
      feedback.className = "form-feedback error";
      feedback.textContent = err.message;
      feedback.classList.remove("hidden");
    }
  });

  document.getElementById("form-login")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const username = document.getElementById("input-username").value.trim();
    const password = document.getElementById("input-password").value;
    const feedback = document.getElementById("login-feedback");

    try {
      await API.login(username, password);
      closeModal("modal-login");
      document.getElementById("form-login").reset();
      showToast(`登录成功`);
      await Dashboard.refreshAll();
    } catch (err) {
      feedback.className = "form-feedback error";
      feedback.textContent = err.message;
      feedback.classList.remove("hidden");
    }
  });

  document.querySelectorAll(".admin-tab").forEach((tab) => {
    tab.addEventListener("click", () => {
      document.querySelectorAll(".admin-tab").forEach((t) => t.classList.remove("active"));
      document.querySelectorAll(".admin-tab-pane").forEach((p) => p.classList.add("hidden"));
      tab.classList.add("active");
      document.getElementById(tab.getAttribute("data-tab"))?.classList.remove("hidden");
    });
  });

  document.getElementById("form-create-user")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const username = document.getElementById("new-user-name").value.trim();
      const password = document.getElementById("new-user-pwd").value;
      const user_tag = document.getElementById("new-user-tag").value;
      const role = document.getElementById("new-user-role").value;
      const aiDaily = parseInt(document.getElementById("new-user-ai-daily").value, 10);
      const aiRpm = parseInt(document.getElementById("new-user-ai-rpm").value, 10);

      await API.adminCreateUser({
        username,
        password,
        role,
        user_tag,
        ai_daily_limit: aiDaily,
        ai_rpm_limit: aiRpm,
      });

      document.getElementById("form-create-user").reset();
      document.getElementById("new-user-ai-daily").value = "50";
      document.getElementById("new-user-ai-rpm").value = "10";
      showToast(`用户 [${username}] 已创建`);
      await loadAdminData();
    } catch (err) {
      showToast(err.message);
    }
  });

  document.getElementById("form-create-code")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await API.adminCreateCode({
        code: document.getElementById("new-code-str").value.trim(),
        grant_tier: document.getElementById("new-code-tier").value.trim() || null,
        grant_service_slug: document.getElementById("new-code-slug").value.trim() || null,
        max_uses: parseInt(document.getElementById("new-code-max").value, 10),
        description: document.getElementById("new-code-desc").value.trim(),
      });
      document.getElementById("form-create-code").reset();
      document.getElementById("new-code-max").value = "-1";
      showToast("激活码已创建");
      await loadAdminData();
    } catch (err) {
      showToast(err.message);
    }
  });

  document.getElementById("form-create-service")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const sortVal = parseInt(document.getElementById("new-svc-order")?.value || "1", 10);
      await API.adminCreateService({
        slug: document.getElementById("new-svc-slug").value.trim(),
        name: document.getElementById("new-svc-name").value.trim(),
        icon: document.getElementById("new-svc-icon").value.trim() || "⚡",
        tier: document.getElementById("new-svc-tier").value,
        status: document.getElementById("new-svc-status").value,
        target_url: document.getElementById("new-svc-url").value.trim(),
        description: document.getElementById("new-svc-desc").value.trim(),
        open_in_new_tab: true,
        sort_order: isNaN(sortVal) ? 1 : sortVal,
      });
      document.getElementById("form-create-service").reset();
      showToast("服务已添加");
      await loadAdminData();
      await Dashboard.refreshAll();
    } catch (err) {
      showToast(err.message);
    }
  });

  // Full-field Edit User submit
  document.getElementById("form-edit-user")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const userId = parseInt(document.getElementById("edit-user-id").value, 10);
    const payload = {
      username: document.getElementById("edit-user-name").value.trim(),
      user_tag: document.getElementById("edit-user-tag").value.trim() || "普通",
      role: document.getElementById("edit-user-role").value,
      ai_daily_limit: parseInt(document.getElementById("edit-user-ai-daily").value, 10),
      ai_rpm_limit: parseInt(document.getElementById("edit-user-ai-rpm").value, 10),
      ai_used_today: parseInt(document.getElementById("edit-user-ai-used").value, 10),
    };
    const newPwd = document.getElementById("edit-user-pwd").value;
    if (newPwd && newPwd.trim()) {
      payload.password = newPwd.trim();
    }
    try {
      await API.adminUpdateUser(userId, payload);
      closeModal("modal-edit-user");
      showToast("用户设置已更新");
      await loadAdminData();
    } catch (err) {
      showToast(err.message);
    }
  });

  // Full-field Edit Code submit
  document.getElementById("form-edit-code")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const codeId = parseInt(document.getElementById("edit-code-id").value, 10);
    const payload = {
      code: document.getElementById("edit-code-str").value.trim(),
      grant_tier: document.getElementById("edit-code-tier").value.trim(),
      grant_service_slug: document.getElementById("edit-code-slug").value.trim(),
      max_uses: parseInt(document.getElementById("edit-code-max").value, 10),
      is_active: document.getElementById("edit-code-active").value === "1",
      description: document.getElementById("edit-code-desc").value.trim(),
    };
    try {
      await API.adminUpdateCode(codeId, payload);
      closeModal("modal-edit-code");
      showToast("激活码已更新");
      await loadAdminData();
    } catch (err) {
      showToast(err.message);
    }
  });

  // Full-field Edit Service submit
  document.getElementById("form-edit-service")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const svcId = parseInt(document.getElementById("edit-svc-id").value, 10);
    const slugInput = document.getElementById("edit-svc-slug");
    const payload = {
      name: document.getElementById("edit-svc-name").value.trim(),
      icon: document.getElementById("edit-svc-icon").value.trim() || "⚡",
      tier: document.getElementById("edit-svc-tier").value,
      status: document.getElementById("edit-svc-status").value,
      sort_order: parseInt(document.getElementById("edit-svc-order").value, 10) || 0,
      target_url: document.getElementById("edit-svc-url").value.trim(),
      description: document.getElementById("edit-svc-desc").value.trim(),
      open_in_new_tab: document.getElementById("edit-svc-newtab").checked,
    };
    if (!slugInput.disabled) {
      payload.slug = slugInput.value.trim();
    }
    try {
      await API.adminUpdateService(svcId, payload);
      closeModal("modal-edit-service");
      showToast("服务设置已更新");
      await loadAdminData();
      await Dashboard.refreshAll();
    } catch (err) {
      showToast(err.message);
    }
  });
});

async function initRegisterQuestions() {
  try {
    const data = await API.getRegisterQuestions();
    const s1 = document.getElementById("reg-q1-select");
    const s2 = document.getElementById("reg-q2-select");
    if (s1 && Array.isArray(data.identity_questions)) {
      s1.innerHTML =
        `<option value="">-- 选择问题一 --</option>` +
        data.identity_questions
          .map((q) => `<option value="${Dashboard.escapeHtml(q.key)}">${Dashboard.escapeHtml(q.prompt)}</option>`)
          .join("");
    }
    if (s2 && Array.isArray(data.life_questions)) {
      s2.innerHTML =
        `<option value="">-- 选择问题二 --</option>` +
        data.life_questions
          .map((q) => `<option value="${Dashboard.escapeHtml(q.key)}">${Dashboard.escapeHtml(q.prompt)}</option>`)
          .join("");
    }
    questionsLoaded = true;
  } catch (err) {
    console.error("Failed to load register questions:", err);
  }
}

function getCircleBadgeHtml(tag) {
  const map = {
    初中: "circle-junior",
    高中: "circle-senior",
    大学: "circle-uni",
    家人: "circle-family",
  };
  const cls = map[tag] || "circle-default";
  return `<span class="circle-badge ${cls}">${Dashboard.escapeHtml(tag || "普通")}</span>`;
}

async function loadAdminData() {
  try {
    const [users, invites, codes, services] = await Promise.all([
      API.adminListUsers(),
      API.adminListInvites(),
      API.adminListCodes(),
      API.adminListServices(),
    ]);
    adminUsersCache = users;
    adminCodesCache = codes;
    adminServicesCache = services;

    // 0. Render 1-Hour Registration Invites Strip
    const invList = document.getElementById("admin-invites-list");
    if (invList) {
      if (invites.length === 0) {
        invList.innerHTML = "";
      } else {
        invList.innerHTML = invites
          .map((inv) => {
            const expTime = new Date(inv.expires_at).toLocaleTimeString("zh-CN", {
              hour: "2-digit",
              minute: "2-digit",
            });
            let stateBadge = `<span class="text-success">${expTime} 到期</span>`;
            if (inv.is_used) {
              stateBadge = `<span class="text-muted">已用 (${Dashboard.escapeHtml(inv.used_by || "")})</span>`;
            } else if (inv.is_expired) {
              stateBadge = `<span class="text-danger">已过期</span>`;
            }
            return `
              <div class="invite-pill ${inv.is_used || inv.is_expired ? "expired" : ""}">
                <code><strong>${Dashboard.escapeHtml(inv.code)}</strong></code>
                <span>[${Dashboard.escapeHtml(inv.user_tag)}]</span>
                ${stateBadge}
                <button class="btn-action" onclick="copyText('${Dashboard.escapeHtml(inv.code)}')">复制</button>
                <button class="btn-action btn-icon-sm destructive" aria-label="删除" onclick="removeInvite(${inv.id})">${Dashboard.uiIcon("close")}</button>
              </div>
            `;
          })
          .join("");
      }
    }

    // 1. Users, Passwords & AI Quota Table
    const usersBody = document.getElementById("admin-users-tbody");
    if (usersBody) {
      usersBody.innerHTML = users
        .map((u) => {
          const isUnlimited = u.ai_daily_limit === -1 || u.role === "admin";
          const quotaText = isUnlimited
            ? `无限 (${u.ai_used_today} 次)`
            : `${u.ai_used_today} / ${u.ai_daily_limit} 次`;
          const roleBadge =
            u.role === "admin"
              ? `<span class="circle-badge circle-admin">管理员</span>`
              : `<span class="text-muted">用户</span>`;

          return `
            <tr>
              <td><strong>${Dashboard.escapeHtml(u.username)}</strong></td>
              <td>${getCircleBadgeHtml(u.user_tag)}</td>
              <td>${roleBadge}</td>
              <td><code>${quotaText}</code></td>
              <td><code>${u.ai_rpm_limit} /分</code></td>
              <td>
                <div class="row-actions">
                  <button class="btn-action" onclick="openEditUserModal(${u.id})">设置</button>
                  ${
                    u.role !== "admin"
                      ? `<button class="btn-danger-sm" onclick="removeUser(${u.id}, '${Dashboard.escapeHtml(u.username)}')">删除</button>`
                      : ""
                  }
                </div>
              </td>
            </tr>
          `;
        })
        .join("");
    }

    // 2. Codes Table
    const codesBody = document.getElementById("admin-codes-tbody");
    if (codesBody) {
      codesBody.innerHTML = codes
        .map(
          (c) => `
        <tr>
          <td><code>${Dashboard.escapeHtml(c.code)}</code></td>
          <td>${Dashboard.escapeHtml(c.grant_tier || "-")}</td>
          <td>${Dashboard.escapeHtml(c.grant_service_slug || "-")}</td>
          <td>${c.used_count} / ${c.max_uses === -1 ? "无限" : c.max_uses}</td>
          <td>${Dashboard.escapeHtml(c.description || "")}</td>
          <td>
            <div class="row-actions">
              <button class="btn-action" onclick="openEditCodeModal(${c.id})">设置</button>
              <button class="btn-danger-sm" onclick="removeCode(${c.id})">删除</button>
            </div>
          </td>
        </tr>
      `
        )
        .join("");
    }

    // 3. Services Table (with full-field edit modal + quick inline controls)
    const svcBody = document.getElementById("admin-services-tbody");
    if (svcBody) {
      svcBody.innerHTML = services
        .map(
          (s) => `
        <tr>
          <td>
            <select
              onchange="Dashboard.setServicePlacement(${s.id}, { tier: this.value })"
              class="cell-select"
            >
              <option value="6+" ${s.tier === "6+" ? "selected" : ""}>公共基础 (6+)</option>
              <option value="9+" ${s.tier === "9+" ? "selected" : ""}>家庭共享 (9+)</option>
              <option value="12+" ${s.tier === "12+" ? "selected" : ""}>云端开发 (12+)</option>
              <option value="15+" ${s.tier === "15+" ? "selected" : ""}>核心网络 (15+)</option>
              <option value="18+" ${s.tier === "18+" ? "selected" : ""}>私密专区 (18+)</option>
            </select>
          </td>
          <td>
            <div class="row-actions">
              <button class="btn-action btn-icon-sm" title="前移" aria-label="前移" onclick="Dashboard.setServicePlacement(${s.id}, { direction: 'up' })">${Dashboard.uiIcon("up")}</button>
              <input
                type="number"
                value="${s.sort_order}"
                min="0"
                max="999"
                onchange="Dashboard.setServicePlacement(${s.id}, { sort_order: parseInt(this.value, 10) || 0 })"
                class="cell-num"
              />
              <button class="btn-action btn-icon-sm" title="后移" aria-label="后移" onclick="Dashboard.setServicePlacement(${s.id}, { direction: 'down' })">${Dashboard.uiIcon("down")}</button>
            </div>
          </td>
          <td><span class="svc-table-cell"><span class="svc-inline-icon">${Dashboard.renderIcon(s.icon, s.slug)}</span><span>${Dashboard.escapeHtml(s.name)}</span></span></td>
          <td><code>${Dashboard.escapeHtml(s.slug)}</code></td>
          <td>
            <select
              onchange="Dashboard.setServiceStatus(${s.id}, this.value)"
              class="cell-select"
            >
              <option value="active" ${s.status === "active" ? "selected" : ""}>运行中</option>
              <option value="standby" ${s.status === "standby" ? "selected" : ""}>待机</option>
              <option value="disabled" ${s.status === "disabled" ? "selected" : ""}>已关闭</option>
              <option value="offline" ${s.status === "offline" ? "selected" : ""}>暂不可用</option>
              <option value="wip" ${s.status === "wip" ? "selected" : ""}>待开发</option>
            </select>
          </td>
          <td><code>${Dashboard.escapeHtml(s.target_url)}</code></td>
          <td>
            <div class="row-actions">
              <button class="btn-action" onclick="openEditServiceModal(${s.id})">设置</button>
              <button class="btn-danger-sm" onclick="removeService(${s.id})">删除</button>
            </div>
          </td>
        </tr>
      `
        )
        .join("");
    }
  } catch (err) {
    showToast(err.message);
  }
}

window.openEditUserModal = function (userId) {
  const u = adminUsersCache.find((item) => item.id === userId);
  if (!u) return;
  document.getElementById("edit-user-id").value = String(u.id);
  document.getElementById("edit-user-name").value = u.username || "";
  document.getElementById("edit-user-pwd").value = "";
  document.getElementById("edit-user-tag").value = u.user_tag || "普通";
  document.getElementById("edit-user-role").value = u.role || "user";
  document.getElementById("edit-user-ai-daily").value = String(u.ai_daily_limit);
  document.getElementById("edit-user-ai-rpm").value = String(u.ai_rpm_limit);
  document.getElementById("edit-user-ai-used").value = String(u.ai_used_today);
  document.getElementById("modal-edit-user")?.classList.remove("hidden");
};

window.openEditCodeModal = function (codeId) {
  const c = adminCodesCache.find((item) => item.id === codeId);
  if (!c) return;
  document.getElementById("edit-code-id").value = String(c.id);
  document.getElementById("edit-code-str").value = c.code || "";
  document.getElementById("edit-code-tier").value = c.grant_tier || "";
  document.getElementById("edit-code-slug").value = c.grant_service_slug || "";
  document.getElementById("edit-code-max").value = String(c.max_uses);
  document.getElementById("edit-code-active").value = c.is_active ? "1" : "0";
  document.getElementById("edit-code-desc").value = c.description || "";
  document.getElementById("modal-edit-code")?.classList.remove("hidden");
};

window.openEditServiceModal = function (serviceId) {
  const s = adminServicesCache.find((item) => item.id === serviceId);
  if (!s) return;
  document.getElementById("edit-svc-id").value = String(s.id);
  document.getElementById("edit-svc-name").value = s.name || "";
  document.getElementById("edit-svc-icon").value = s.icon || "⚡";
  const slugInput = document.getElementById("edit-svc-slug");
  slugInput.value = s.slug || "";
  slugInput.disabled = Boolean(s.is_builtin);
  slugInput.title = s.is_builtin ? "内置服务标识已锁定，不可修改" : "";
  document.getElementById("edit-svc-tier").value = s.tier || "6+";
  document.getElementById("edit-svc-status").value = s.status || "active";
  document.getElementById("edit-svc-order").value = String(s.sort_order ?? 1);
  document.getElementById("edit-svc-url").value = s.target_url || "";
  document.getElementById("edit-svc-desc").value = s.description || "";
  document.getElementById("edit-svc-newtab").checked = Boolean(s.open_in_new_tab);
  document.getElementById("modal-edit-service")?.classList.remove("hidden");
};

window.toggleShowPwd = function (userId) {
  const el = document.getElementById(`pwd-mask-${userId}`);
  if (!el) return;
  const isShown = el.getAttribute("data-shown") === "1";
  if (isShown) {
    el.textContent = "••••••";
    el.setAttribute("data-shown", "0");
  } else {
    el.textContent = el.getAttribute("data-plain") || "";
    el.setAttribute("data-shown", "1");
  }
};

window.copyText = function (txt) {
  if (navigator.clipboard) {
    navigator.clipboard.writeText(txt);
    showToast(`已复制: ${txt}`);
  }
};

window.removeInvite = async function (inviteId) {
  await API.adminDeleteInvite(inviteId);
  await loadAdminData();
};

window.removeUser = async function (userId, username) {
  if (!confirm(`确定删除用户 [${username}] 吗？`)) return;
  try {
    await API.adminDeleteUser(userId);
    showToast(`用户 [${username}] 已删除`);
    await loadAdminData();
  } catch (err) {
    showToast(err.message);
  }
};

window.removeCode = async function (id) {
  await API.adminDeleteCode(id);
  showToast("已删除激活码");
  await loadAdminData();
};

window.removeService = async function (id) {
  await API.adminDeleteService(id);
  showToast("已删除服务");
  await loadAdminData();
  await Dashboard.refreshAll();
};
