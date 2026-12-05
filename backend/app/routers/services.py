"""Services discovery and Stealth 404 launch/redirect endpoints."""
from __future__ import annotations

from typing import Dict, List
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from ..config import ALL_TIERS, SERVICE_STATUS_META, TIER_META
from ..database import get_db
from ..dependencies import (
    CurrentIdentity,
    can_launch_service,
    can_view_service,
    get_current_identity,
)
from ..models import Service
from ..schemas import DashboardServicesResponse, ServiceCardSchema, TierGroupSchema

router = APIRouter(tags=["services"])


@router.get("/api/services", response_model=DashboardServicesResponse)
def list_visible_services(
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    """Return ONLY the categories and services that the current user/guest has unlocked."""
    all_services = (
        db.query(Service)
        .order_by(Service.sort_order.asc(), Service.id.asc())
        .all()
    )

    by_tier: Dict[str, List[ServiceCardSchema]] = {t: [] for t in ALL_TIERS}
    total_visible = 0

    for svc in all_services:
        if can_view_service(identity, svc):
            raw_status = getattr(svc, "status", "active") or "active"
            if raw_status not in SERVICE_STATUS_META:
                raw_status = "active"
            s_meta = SERVICE_STATUS_META[raw_status]

            card = ServiceCardSchema(
                id=svc.id,
                slug=svc.slug,
                name=svc.name,
                description=svc.description,
                icon=svc.icon,
                status=raw_status,
                status_label=s_meta["label"],
                status_badge_class=s_meta["badge_class"],
                is_available=bool(s_meta["is_available"]),
                launch_url=f"/go/{svc.slug}",
                target_url=svc.target_url,
                open_in_new_tab=svc.open_in_new_tab,
            )
            if svc.tier in by_tier:
                by_tier[svc.tier].append(card)
                total_visible += 1

    groups: List[TierGroupSchema] = []
    for idx, tier in enumerate(ALL_TIERS, start=1):
        cards = by_tier[tier]
        if not cards:
            continue
        meta = TIER_META.get(
            tier,
            {"label": "扩展服务", "subtitle": ""},
        )
        groups.append(
            TierGroupSchema(
                group_id=f"section-{idx}",
                label=meta["label"],
                subtitle=meta["subtitle"],
                services=cards,
            )
        )

    return DashboardServicesResponse(
        groups=groups,
        total_visible_services=total_visible,
    )


@router.get("/go/{slug}")
@router.get("/api/services/launch/{slug}")
def launch_service(
    slug: str,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    """Stealth launch gate: redirects only if authorized AND service status is 'active'."""
    service = db.query(Service).filter(Service.slug == slug).first()
    if not service or not can_launch_service(identity, service):
        raise HTTPException(status_code=404, detail="Not Found")

    return RedirectResponse(url=service.target_url, status_code=307)


def _render_notes_app(service: Service, identity: CurrentIdentity) -> str:
    """Render the Node Announcements & Scratchpad Notes web application."""
    return f"""<!DOCTYPE html>
<html lang="zh-CN" data-theme="auto">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{service.name} — Pi 5</title>
  <link rel="stylesheet" href="/static/css/style.css?v=3.0" />
  <style>
    .notes-head {{
      display: flex;
      align-items: flex-end;
      justify-content: space-between;
      flex-wrap: wrap;
      gap: 0.75rem 1rem;
      padding-top: 1.5rem;
      margin-bottom: 1.25rem;
    }}
    .notes-head .large-title {{
      margin-bottom: 0.15rem;
    }}
    .notes-subtitle {{
      font-size: 0.86rem;
      color: var(--text-muted);
    }}
    .notes-toolbar {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      flex-wrap: wrap;
      gap: 0.75rem;
      margin-bottom: 1.25rem;
    }}
    .filter-tabs {{
      display: inline-flex;
      flex-wrap: wrap;
      gap: 2px;
      background: var(--fill-soft);
      padding: 2px;
      border-radius: 9px;
    }}
    .tab-btn {{
      border: none;
      background: transparent;
      color: var(--text-main);
      font-size: 0.82rem;
      font-weight: 500;
      padding: 0.32rem 0.85rem;
      border-radius: 7px;
      cursor: pointer;
      transition: background 0.18s ease, box-shadow 0.18s ease;
    }}
    .tab-btn.active {{
      background: var(--seg-active);
      font-weight: 600;
      box-shadow: 0 1px 3px rgba(0, 0, 0, 0.12), 0 0 0 0.5px rgba(0, 0, 0, 0.04);
    }}
    .search-box {{
      background: var(--fill-soft);
      border: 1px solid transparent;
      border-radius: var(--radius-ctl);
      padding: 0.45rem 0.85rem;
      color: var(--text-main);
      font-size: 0.86rem;
      min-width: 220px;
      outline: none;
      transition: border-color 0.15s ease, box-shadow 0.15s ease, background 0.15s ease;
    }}
    .search-box::placeholder {{
      color: var(--text-faint);
    }}
    .search-box:focus {{
      background: var(--bg-card);
      border-color: var(--accent);
      box-shadow: 0 0 0 3px var(--accent-soft);
    }}
    .note-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(300px, 1fr));
      gap: 1rem;
    }}
    .note-card {{
      background: var(--bg-card);
      border-radius: var(--radius-card);
      box-shadow: var(--shadow-card);
      padding: 1.15rem 1.25rem;
      display: flex;
      flex-direction: column;
      justify-content: space-between;
      transition: transform 0.2s ease, box-shadow 0.2s ease;
    }}
    .note-card.pinned {{
      box-shadow: inset 0 0 0 1.5px var(--accent-soft), var(--shadow-card);
    }}
    .note-card:hover {{
      transform: translateY(-1px);
    }}
    .note-header {{
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      gap: 0.6rem;
      margin-bottom: 0.55rem;
    }}
    .note-title {{
      font-size: 1rem;
      font-weight: 600;
      color: var(--text-main);
      line-height: 1.35;
    }}
    .note-badges {{
      display: inline-flex;
      align-items: center;
      gap: 0.35rem;
      flex-shrink: 0;
    }}
    .note-badge {{
      display: inline-flex;
      align-items: center;
      font-size: 0.72rem;
      font-weight: 500;
      padding: 0.12rem 0.52rem;
      border-radius: 999px;
      white-space: nowrap;
    }}
    .badge-pin {{
      background: var(--accent-soft);
      color: var(--accent);
    }}
    .badge-bulletin {{
      background: rgba(255, 59, 48, 0.12);
      color: var(--danger);
    }}
    .badge-memo {{
      background: var(--accent-soft);
      color: var(--accent);
    }}
    .badge-todo {{
      background: rgba(52, 199, 89, 0.14);
      color: var(--success);
    }}
    .badge-code {{
      background: rgba(175, 82, 222, 0.14);
      color: #af52de;
    }}
    .note-body {{
      font-size: 0.88rem;
      color: var(--text-muted);
      white-space: pre-wrap;
      word-break: break-word;
      margin: 0.3rem 0 1rem;
      flex: 1;
      line-height: 1.58;
    }}
    .note-body.code-font {{
      font-family: ui-monospace, "SF Mono", Menlo, monospace;
      background: var(--bg-inset);
      color: var(--text-main);
      padding: 0.7rem 0.85rem;
      border-radius: var(--radius-ctl);
      font-size: 0.82rem;
    }}
    .note-footer {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      font-size: 0.76rem;
      color: var(--text-faint);
      border-top: 0.5px solid var(--separator);
      padding-top: 0.7rem;
      gap: 0.5rem;
      flex-wrap: wrap;
      font-variant-numeric: tabular-nums;
    }}
    .note-actions {{
      display: flex;
      gap: 0.3rem;
      flex-wrap: wrap;
    }}
    .notes-empty {{
      grid-column: 1 / -1;
      background: var(--bg-card);
      border-radius: var(--radius-card);
      box-shadow: var(--shadow-card);
      color: var(--text-muted);
      text-align: center;
      padding: 2.5rem 1rem;
      font-size: 0.9rem;
    }}
    .notes-textarea {{
      width: 100%;
      background: var(--fill-soft);
      border: 1px solid transparent;
      border-radius: var(--radius-ctl);
      padding: 0.65rem 0.75rem;
      color: var(--text-main);
      font-size: 0.9rem;
      line-height: 1.55;
      resize: vertical;
      outline: none;
      transition: border-color 0.15s ease, box-shadow 0.15s ease, background 0.15s ease;
    }}
    .notes-textarea:focus {{
      background: var(--bg-card);
      border-color: var(--accent);
      box-shadow: 0 0 0 3px var(--accent-soft);
    }}
    .pin-switch-row {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      padding: 0.55rem 0.75rem;
      background: var(--fill-soft);
      border-radius: var(--radius-ctl);
      margin-bottom: 1rem;
      font-size: 0.88rem;
    }}
    @media (max-width: 600px) {{
      .search-box {{ width: 100%; }}
    }}
  </style>
</head>
<body>
  <nav class="page-nav"><a class="back-link" href="/">Portal</a></nav>

  <main class="app-shell">
    <div class="notes-head">
      <div>
        <h1 class="large-title">{service.name}</h1>
        <p class="notes-subtitle">记录公告、备忘、待办与常用命令</p>
      </div>
      <button type="button" class="btn btn-accent" onclick="openNoteModal()">新建便签</button>
    </div>

    <div class="notes-toolbar">
      <div class="filter-tabs" role="tablist">
        <button type="button" class="tab-btn active" onclick="setFilter('all', this)">全部</button>
        <button type="button" class="tab-btn" onclick="setFilter('bulletin', this)">公告</button>
        <button type="button" class="tab-btn" onclick="setFilter('memo', this)">备忘</button>
        <button type="button" class="tab-btn" onclick="setFilter('todo', this)">待办</button>
        <button type="button" class="tab-btn" onclick="setFilter('code', this)">命令</button>
      </div>
      <input
        type="search"
        id="search-input"
        class="search-box"
        placeholder="搜索便签"
        oninput="loadNotes()"
      />
    </div>

    <div class="note-grid" id="note-grid">
      <div class="notes-empty">正在加载…</div>
    </div>
  </main>

  <!-- Create / Edit Note Modal -->
  <div class="modal-backdrop hidden" id="modal-note">
    <div class="modal-card">
      <div class="modal-header">
        <h3 id="modal-note-heading">新建便签</h3>
        <button type="button" class="modal-close" aria-label="关闭" onclick="closeNoteModal()">✕</button>
      </div>
      <form id="form-note">
        <input type="hidden" id="note-id" value="" />
        <div class="form-group">
          <label for="note-cat">分类</label>
          <select id="note-cat" class="reg-select">
            <option value="bulletin">公告</option>
            <option value="memo" selected>备忘</option>
            <option value="todo">待办</option>
            <option value="code">命令</option>
          </select>
        </div>
        <div class="form-group">
          <label for="note-title">标题</label>
          <input type="text" id="note-title" placeholder="输入标题" required />
        </div>
        <div class="form-group">
          <label for="note-content">正文内容</label>
          <textarea
            id="note-content"
            class="notes-textarea"
            rows="5"
            placeholder="输入内容…"
            required
          ></textarea>
        </div>
        <div class="pin-switch-row">
          <span>置顶显示</span>
          <label class="switch">
            <input type="checkbox" id="note-pinned" />
            <span></span>
          </label>
        </div>
        <div class="modal-actions">
          <button type="button" class="btn btn-ghost" onclick="closeNoteModal()">取消</button>
          <button type="submit" class="btn btn-accent">保存</button>
        </div>
      </form>
    </div>
  </div>

  <div class="toast hidden" id="toast"></div>

  <script>
    let currentFilter = "all";
    let cachedNotes = [];

    function showToast(msg) {{
      const t = document.getElementById("toast");
      t.textContent = msg;
      t.classList.remove("hidden");
      clearTimeout(window.__noteToast);
      window.__noteToast = setTimeout(() => t.classList.add("hidden"), 2600);
    }}

    function escapeHtml(str) {{
      return String(str || "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;");
    }}

    async function loadNotes() {{
      const q = document.getElementById("search-input")?.value.trim() || "";
      const url = `/api/notes?category=${{encodeURIComponent(currentFilter)}}&q=${{encodeURIComponent(q)}}`;
      const res = await fetch(url);
      cachedNotes = await res.json();
      const grid = document.getElementById("note-grid");

      if (!Array.isArray(cachedNotes) || cachedNotes.length === 0) {{
        grid.innerHTML = '<div class="notes-empty">暂无便签</div>';
        return;
      }}

      const catMap = {{
        bulletin: {{ label: "公告", cls: "badge-bulletin" }},
        memo: {{ label: "备忘", cls: "badge-memo" }},
        todo: {{ label: "待办", cls: "badge-todo" }},
        code: {{ label: "命令", cls: "badge-code" }},
      }};

      grid.innerHTML = cachedNotes
        .map((n) => {{
          const c = catMap[n.category] || catMap.memo;
          const pinBadge = n.is_pinned ? '<span class="note-badge badge-pin">置顶</span>' : "";
          const dt = n.updated_at
            ? new Date(n.updated_at).toLocaleString("zh-CN", {{
                month: "2-digit",
                day: "2-digit",
                hour: "2-digit",
                minute: "2-digit",
              }})
            : "";
          const bodyCls = n.category === "code" ? "note-body code-font" : "note-body";
          return `
            <div class="note-card ${{n.is_pinned ? "pinned" : ""}}">
              <div>
                <div class="note-header">
                  <span class="note-title">${{escapeHtml(n.title)}}</span>
                  <div class="note-badges">
                    ${{pinBadge}}
                    <span class="note-badge ${{c.cls}}">${{c.label}}</span>
                  </div>
                </div>
                <div class="${{bodyCls}}">${{escapeHtml(n.content)}}</div>
              </div>
              <div class="note-footer">
                <span>${{escapeHtml(n.author)}} · ${{dt}}</span>
                <div class="note-actions">
                  <button type="button" class="btn-action" onclick="copyNote(${{n.id}})">复制</button>
                  <button type="button" class="btn-action" onclick="editNote(${{n.id}})">编辑</button>
                  <button type="button" class="btn-action" onclick="togglePin(${{n.id}})">${{n.is_pinned ? "取消置顶" : "置顶"}}</button>
                  <button type="button" class="btn-action destructive" onclick="deleteNote(${{n.id}})">删除</button>
                </div>
              </div>
            </div>
          `;
        }})
        .join("");
    }}

    function copyNote(id) {{
      const item = cachedNotes.find((x) => x.id === id);
      if (!item) return;
      navigator.clipboard.writeText(item.content);
      showToast("已复制内容");
    }}

    function openNoteModal() {{
      document.getElementById("note-id").value = "";
      document.getElementById("modal-note-heading").textContent = "新建便签";
      document.getElementById("form-note").reset();
      document.getElementById("modal-note").classList.remove("hidden");
      document.getElementById("note-title").focus();
    }}

    function editNote(id) {{
      const item = cachedNotes.find((x) => x.id === id);
      if (!item) return;
      document.getElementById("note-id").value = String(item.id);
      document.getElementById("modal-note-heading").textContent = "编辑便签";
      document.getElementById("note-cat").value = item.category;
      document.getElementById("note-title").value = item.title;
      document.getElementById("note-content").value = item.content;
      document.getElementById("note-pinned").checked = Boolean(item.is_pinned);
      document.getElementById("modal-note").classList.remove("hidden");
    }}

    function closeNoteModal() {{
      document.getElementById("modal-note").classList.add("hidden");
    }}

    async function togglePin(id) {{
      await fetch(`/api/notes/${{id}}/pin`, {{ method: "PATCH" }});
      await loadNotes();
    }}

    async function deleteNote(id) {{
      if (!confirm("确定删除该便签吗？")) return;
      await fetch(`/api/notes/${{id}}`, {{ method: "DELETE" }});
      showToast("便签已删除");
      await loadNotes();
    }}

    function setFilter(cat, btn) {{
      currentFilter = cat;
      document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      loadNotes();
    }}

    document.getElementById("form-note").addEventListener("submit", async (e) => {{
      e.preventDefault();
      const noteId = document.getElementById("note-id").value.trim();
      const payload = {{
        title: document.getElementById("note-title").value.trim(),
        content: document.getElementById("note-content").value.trim(),
        category: document.getElementById("note-cat").value,
        is_pinned: document.getElementById("note-pinned").checked,
      }};

      if (noteId) {{
        await fetch(`/api/notes/${{noteId}}`, {{
          method: "PUT",
          headers: {{ "Content-Type": "application/json" }},
          body: JSON.stringify(payload),
        }});
        showToast("已更新");
      }} else {{
        await fetch("/api/notes", {{
          method: "POST",
          headers: {{ "Content-Type": "application/json" }},
          body: JSON.stringify(payload),
        }});
        showToast("已保存");
      }}

      closeNoteModal();
      await loadNotes();
    }});

    loadNotes();
  </script>
</body>
</html>"""


def _render_speedtest_app(service: Service, identity: CurrentIdentity) -> str:
    """Render the dedicated Server Time, Latency & Speedtest web app."""
    visitor = identity.user.username if identity.user else "访客"
    return f"""<!DOCTYPE html>
<html lang="zh-CN" data-theme="auto">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{service.name} — Pi 5</title>
  <link rel="stylesheet" href="/static/css/style.css?v=3.0" />
  <style>
    .st-subtitle {{
      font-size: 0.86rem;
      color: var(--text-muted);
      margin: -0.65rem 0 1.25rem;
    }}
    .st-grid {{
      display: grid;
      grid-template-columns: repeat(2, 1fr);
      gap: 0.9rem;
      margin: 1rem 0;
    }}
    @media (max-width: 520px) {{
      .st-grid {{ grid-template-columns: 1fr; }}
    }}
    .st-metric {{
      background: var(--bg-card);
      border-radius: var(--radius-card);
      box-shadow: var(--shadow-card);
      padding: 1.1rem 1.25rem;
    }}
    .st-metric-label {{
      font-size: 0.8rem;
      font-weight: 500;
      color: var(--text-muted);
      margin-bottom: 0.25rem;
    }}
    .st-metric-val {{
      font-size: 2rem;
      font-weight: 600;
      letter-spacing: -0.03em;
      font-variant-numeric: tabular-nums;
      color: var(--text-main);
    }}
    .st-metric-unit {{
      font-size: 0.84rem;
      font-weight: 500;
      color: var(--text-muted);
      margin-left: 0.25rem;
    }}
    .st-metric-sub {{
      font-size: 0.78rem;
      color: var(--text-faint);
      margin-top: 0.2rem;
      font-variant-numeric: tabular-nums;
    }}
    .st-samples {{
      display: flex;
      align-items: flex-end;
      gap: 4px;
      height: 60px;
      padding: 10px;
      background: var(--bg-inset);
      border-radius: 12px;
      margin-top: 0.65rem;
    }}
    .st-bar {{
      flex: 1;
      background: var(--accent);
      opacity: 0.8;
      border-radius: 4px 4px 1px 1px;
      min-height: 4px;
      transition: height 0.18s ease;
    }}
    .st-progress-track {{
      height: 4px;
      background: var(--fill-soft);
      border-radius: 999px;
      overflow: hidden;
      margin: 1rem 0 0.5rem;
    }}
    .st-progress-bar {{
      height: 100%;
      width: 0%;
      background: var(--accent);
      border-radius: 999px;
      transition: width 0.2s ease;
    }}
    .st-status-line {{
      font-size: 0.8rem;
      color: var(--text-muted);
      display: flex;
      justify-content: space-between;
      flex-wrap: wrap;
      gap: 0.5rem;
      font-variant-numeric: tabular-nums;
    }}
    .st-controls {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      flex-wrap: wrap;
      gap: 0.75rem;
      margin-top: 1.15rem;
      padding-top: 1rem;
      border-top: 0.5px solid var(--separator);
    }}
    .st-size-wrap {{
      display: flex;
      align-items: center;
      gap: 0.5rem;
      font-size: 0.84rem;
      color: var(--text-muted);
    }}
    .st-btn-row {{
      display: flex;
      gap: 0.5rem;
      flex-wrap: wrap;
    }}
  </style>
</head>
<body>
  <nav class="page-nav"><a class="back-link" href="/">Portal</a></nav>

  <main class="app-shell narrow">
    <h1 class="large-title">{service.name}</h1>
    <p class="st-subtitle">测试当前设备到服务器的时钟偏差、往返延迟与上下行速率</p>

    <div class="list-group">
      <div class="list-row">
        <span>服务器时间</span>
        <code id="srv-time-str">--:--:--.---</code>
      </div>
      <div class="list-row">
        <span>本机时间</span>
        <code id="loc-time-str">--:--:--.---</code>
      </div>
      <div class="list-row">
        <span>时钟偏差</span>
        <code id="clock-offset-str">测量中…</code>
      </div>
    </div>

    <div class="st-grid">
      <div class="st-metric">
        <div class="st-metric-label">往返延迟 (Ping)</div>
        <div>
          <span class="st-metric-val" id="val-ping">--</span>
          <span class="st-metric-unit">ms</span>
        </div>
        <div class="st-metric-sub" id="sub-ping">Min -- / Max -- ms</div>
      </div>

      <div class="st-metric">
        <div class="st-metric-label">网络抖动 (Jitter)</div>
        <div>
          <span class="st-metric-val" id="val-jitter">--</span>
          <span class="st-metric-unit">ms</span>
        </div>
        <div class="st-metric-sub" id="sub-jitter">采样波动</div>
      </div>

      <div class="st-metric">
        <div class="st-metric-label">下行速度 (Download)</div>
        <div>
          <span class="st-metric-val" id="val-dl">--</span>
          <span class="st-metric-unit">Mbps</span>
        </div>
        <div class="st-metric-sub" id="sub-dl">-- MB/s</div>
      </div>

      <div class="st-metric">
        <div class="st-metric-label">上行速度 (Upload)</div>
        <div>
          <span class="st-metric-val" id="val-ul">--</span>
          <span class="st-metric-unit">Mbps</span>
        </div>
        <div class="st-metric-sub" id="sub-ul">-- MB/s</div>
      </div>
    </div>

    <section class="card">
      <div class="eyebrow">延迟采样波形 (12次)</div>
      <div class="st-samples" id="ping-bars"></div>

      <div class="st-progress-track">
        <div class="st-progress-bar" id="st-progress"></div>
      </div>
      <div class="st-status-line">
        <span id="st-stage-text">准备就绪</span>
        <span>{visitor} · {identity.client_ip}</span>
      </div>

      <div class="st-controls">
        <div class="st-size-wrap">
          <label for="st-size">测速包大小</label>
          <select id="st-size" class="admin-select-sm">
            <option value="2">2 MB</option>
            <option value="4" selected>4 MB</option>
            <option value="8">8 MB</option>
            <option value="16">16 MB</option>
          </select>
        </div>
        <div class="st-btn-row">
          <button type="button" class="btn btn-outline" id="btn-ping-only">测延迟与时间</button>
          <button type="button" class="btn btn-accent" id="btn-full-test">开始测速</button>
        </div>
      </div>
    </section>
  </main>

  <script>
    const pingBarsEl = document.getElementById("ping-bars");
    const progressEl = document.getElementById("st-progress");
    const stageTextEl = document.getElementById("st-stage-text");
    let latestOffsetMs = 0;
    let isRunning = false;

    function fmtTimeMs(msEpoch) {{
      const d = new Date(msEpoch);
      const pad = (n, w = 2) => String(n).padStart(w, "0");
      return `${{pad(d.getHours())}}:${{pad(d.getMinutes())}}:${{pad(d.getSeconds())}}.${{pad(d.getMilliseconds(), 3)}}`;
    }}

    setInterval(() => {{
      const now = Date.now();
      document.getElementById("loc-time-str").textContent = fmtTimeMs(now);
      document.getElementById("srv-time-str").textContent = fmtTimeMs(now + latestOffsetMs);
    }}, 80);

    async function runPingPhase(samples = 12) {{
      pingBarsEl.innerHTML = "";
      const rtts = [];
      const offsets = [];

      for (let i = 0; i < samples; i++) {{
        stageTextEl.textContent = `测延迟中 (${{i + 1}}/${{samples}})…`;
        progressEl.style.width = `${{Math.round(((i + 1) / samples) * 35)}}%`;

        const t0 = performance.now();
        const wall0 = Date.now();
        const res = await fetch(`/api/speedtest/ping?_=${{wall0}}_${{i}}`, {{ cache: "no-store" }});
        const data = await res.json();
        const t2 = performance.now();
        const wall2 = Date.now();

        const rtt = Math.max(0.2, t2 - t0);
        const srvTs = data.server_ts_ms;
        const offset = srvTs - (wall0 + wall2) / 2;

        rtts.push(rtt);
        offsets.push(offset);
        latestOffsetMs = offsets.reduce((a, b) => a + b, 0) / offsets.length;

        const sign = latestOffsetMs >= 0 ? "+" : "";
        document.getElementById("clock-offset-str").textContent = `${{sign}}${{latestOffsetMs.toFixed(1)}} ms`;

        const avgRtt = rtts.reduce((a, b) => a + b, 0) / rtts.length;
        const minRtt = Math.min(...rtts);
        const maxRtt = Math.max(...rtts);
        document.getElementById("val-ping").textContent = avgRtt.toFixed(1);
        document.getElementById("sub-ping").textContent = `Min ${{minRtt.toFixed(1)}} / Max ${{maxRtt.toFixed(1)}} ms`;

        if (rtts.length > 1) {{
          let diffs = 0;
          for (let j = 1; j < rtts.length; j++) {{
            diffs += Math.abs(rtts[j] - rtts[j - 1]);
          }}
          const jitter = diffs / (rtts.length - 1);
          document.getElementById("val-jitter").textContent = jitter.toFixed(1);
        }} else {{
          document.getElementById("val-jitter").textContent = "0.0";
        }}

        const maxBar = Math.max(30, ...rtts);
        pingBarsEl.innerHTML = rtts
          .map((v) => {{
            const h = Math.max(10, Math.round((v / maxBar) * 100));
            return `<div class="st-bar" style="height:${{h}}%" title="${{v.toFixed(1)}} ms"></div>`;
          }})
          .join("");

        await new Promise((r) => setTimeout(r, 60));
      }}
    }}

    async function runDownloadPhase(sizeMb) {{
      stageTextEl.textContent = `测试下行带宽 (${{sizeMb}} MB)…`;
      progressEl.style.width = "50%";

      const t0 = performance.now();
      const response = await fetch(`/api/speedtest/download?size_mb=${{sizeMb}}&_=${{Date.now()}}`, {{
        cache: "no-store",
      }});
      const reader = response.body.getReader();
      let received = 0;
      const total = sizeMb * 1024 * 1024;

      while (true) {{
        const {{ done, value }} = await reader.read();
        if (done) break;
        received += value.byteLength;
        const elapsedSec = Math.max(0.001, (performance.now() - t0) / 1000);
        const mbps = (received * 8) / (elapsedSec * 1e6);
        const mbs = received / (elapsedSec * 1024 * 1024);
        document.getElementById("val-dl").textContent = mbps.toFixed(1);
        document.getElementById("sub-dl").textContent = `${{mbs.toFixed(2)}} MB/s`;
        progressEl.style.width = `${{35 + Math.round((received / total) * 35)}}%`;
      }}
    }}

    async function runUploadPhase(sizeMb) {{
      stageTextEl.textContent = `测试上行带宽 (${{sizeMb}} MB)…`;
      progressEl.style.width = "75%";

      const totalBytes = sizeMb * 1024 * 1024;
      const buffer = new Uint8Array(totalBytes);
      const t0 = performance.now();

      await fetch(`/api/speedtest/upload?_=${{Date.now()}}`, {{
        method: "POST",
        headers: {{ "Content-Type": "application/octet-stream" }},
        body: buffer,
      }});

      const elapsedSec = Math.max(0.001, (performance.now() - t0) / 1000);
      const mbps = (totalBytes * 8) / (elapsedSec * 1e6);
      const mbs = totalBytes / (elapsedSec * 1024 * 1024);
      document.getElementById("val-ul").textContent = mbps.toFixed(1);
      document.getElementById("sub-ul").textContent = `${{mbs.toFixed(2)}} MB/s`;
      progressEl.style.width = "100%";
    }}

    document.getElementById("btn-ping-only").addEventListener("click", async () => {{
      if (isRunning) return;
      isRunning = true;
      try {{
        await runPingPhase(12);
        progressEl.style.width = "100%";
        stageTextEl.textContent = "延迟与时间测试完成";
      }} catch (e) {{
        stageTextEl.textContent = `出错: ${{e.message}}`;
      }} finally {{
        isRunning = false;
      }}
    }});

    document.getElementById("btn-full-test").addEventListener("click", async () => {{
      if (isRunning) return;
      isRunning = true;
      const sizeMb = parseInt(document.getElementById("st-size").value, 10) || 4;
      try {{
        await runPingPhase(12);
        await runDownloadPhase(sizeMb);
        await runUploadPhase(sizeMb);
        stageTextEl.textContent = "测速完成";
      }} catch (e) {{
        stageTextEl.textContent = `中断: ${{e.message}}`;
      }} finally {{
        isRunning = false;
      }}
    }});

    runPingPhase(6).then(() => {{
      progressEl.style.width = "100%";
      stageTextEl.textContent = "已同步时间与延迟";
    }});
  </script>
</body>
</html>"""


@router.get("/apps/{slug}", response_class=HTMLResponse)
def builtin_mini_app(
    slug: str,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    """Built-in mini-application host page protected by the Stealth 404 guard."""
    service = db.query(Service).filter(Service.slug == slug).first()
    if not service or not can_launch_service(identity, service):
        raise HTTPException(status_code=404, detail="Not Found")

    if slug == "cwam":
        from pathlib import Path
        return Path(__file__).with_name("cwam.html").read_text(encoding="utf-8")
    if slug == "pi-status-note":
        return _render_notes_app(service, identity)
    if slug == "speedtest-node":
        return _render_speedtest_app(service, identity)
    if slug == "gemini-relay":
        from .relay import render_gemini_relay_app
        return render_gemini_relay_app(service, identity)
    if slug == "story-studio":
        from .studio import render_story_studio_app
        return render_story_studio_app(service, identity)
    if slug == "novel-reader":
        from .reader import render_novel_reader_app
        return render_novel_reader_app(service, identity)
    if slug == "mac-ai-assistant":
        from ..apps.mac_ai_assistant import render_page
        return render_page(service, identity)
    if slug == "smart-home-hub":
        from ..apps.smart_home_hub import render_page
        return render_page(service, identity)
    if slug == "family-recipes":
        from ..apps.family_recipes import render_page
        return render_page(service, identity)
    if slug == "music-stream":
        from ..apps.music_stream import render_page
        return render_page(service, identity)
    if slug == "immich-photos":
        from ..apps.immich_photos import render_page
        return render_page(service, identity)
    if slug == "mac-video-transcode":
        from ..apps.mac_video_transcode import render_page
        return render_page(service, identity)
    if slug == "gitea-git":
        from ..apps.gitea_git import render_page
        return render_page(service, identity)
    if slug == "vaultwarden":
        from ..apps.vaultwarden import render_page
        return render_page(service, identity)
    if slug == "wireguard-panel":
        from ..apps.wireguard_panel import render_page
        return render_page(service, identity)
    if slug == "midnight-cinema":
        from ..apps.midnight_cinema import render_page
        return render_page(service, identity)
    if slug == "secret-archive":
        from ..apps.secret_archive import render_page
        return render_page(service, identity)
    if slug == "pi-power-console":
        from ..apps.pi_power_console import render_page
        return render_page(service, identity)

    return f"""<!DOCTYPE html>
<html lang="zh-CN" data-theme="auto">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{service.name} — Pi 5</title>
  <link rel="stylesheet" href="/static/css/style.css?v=3.0" />
</head>
<body>
  <nav class="page-nav"><a class="back-link" href="/">Portal</a></nav>

  <main class="app-shell narrow">
    <h1 class="large-title">{service.name}</h1>

    <section class="card" id="mini-app-workspace" data-slug="{service.slug}">
      <p class="subapp-desc" style="margin-top:0;">{service.description}</p>
      <div class="list-group">
        <div class="list-row">
          <span>标识</span>
          <code>{service.slug}</code>
        </div>
        <div class="list-row">
          <span>状态</span>
          <span class="status-tag status-tag-active">运行中</span>
        </div>
        <div class="list-row">
          <span>路径</span>
          <code>/apps/{service.slug}</code>
        </div>
      </div>
    </section>
  </main>
</body>
</html>"""
