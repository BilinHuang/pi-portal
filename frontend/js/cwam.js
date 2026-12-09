const cwamEl = name => document.getElementById("cwam-" + name);
const cwamTime = iso => new Date(iso).toLocaleString("zh-CN", {
  timeZone: "Australia/Sydney", hour12: false,
  month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit"
});
const make = (tag, className, text) => {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
};

function sameScore(a, b) {
  return String(a).trim() === String(b).trim() ||
    (Number.isFinite(Number(a)) && Number(a) === Number(b));
}

function formatIntervalLabel(minutes) {
  const m = Number(minutes) || 60;
  if (m === 1440) return "每天检查一次";
  if (m % 60 === 0) return m === 60 ? "每小时检查一次" : `每 ${m / 60} 小时检查一次`;
  return `每 ${m} 分钟检查一次`;
}

/* ---------- Chart ---------- */
let cwamHistory = [];

function drawCwam(rows = cwamHistory) {
  const canvas = cwamEl("chart");
  const width = canvas.clientWidth || 600, height = 150;
  const scale = window.devicePixelRatio || 1;
  canvas.width = width * scale;
  canvas.height = height * scale;
  const ctx = canvas.getContext("2d");
  ctx.scale(scale, scale);
  const points = rows.map(r => ({x: Date.parse(r.at), n: Number(r.value)}))
    .filter(p => Number.isFinite(p.n));
  if (!points.length) return;
  const styles = getComputedStyle(document.documentElement);
  const accent = styles.getPropertyValue("--accent").trim() || "#0071e3";
  const lowN = Math.min(...points.map(p => p.n)), highN = Math.max(...points.map(p => p.n));
  const start = points[0].x, span = points.at(-1).x - start;
  const top = 14, bottom = height - 14;
  const xy = p => ({
    x: 8 + (width - 16) * (span ? (p.x - start) / span : 1),
    y: highN === lowN ? height / 2 : bottom - (bottom - top) * (p.n - lowN) / (highN - lowN)
  });

  const path = new Path2D();
  points.map(xy).forEach((p, i, all) => {
    if (i === 0) path.moveTo(p.x, p.y);
    else path.lineTo(p.x, all[i - 1].y), path.lineTo(p.x, p.y);
  });
  const last = xy(points.at(-1)), first = xy(points[0]);

  const area = new Path2D(path);
  area.lineTo(last.x, height);
  area.lineTo(first.x, height);
  area.closePath();
  const gradient = ctx.createLinearGradient(0, top, 0, height);
  gradient.addColorStop(0, accent + "33");
  gradient.addColorStop(1, accent + "00");
  ctx.fillStyle = gradient;
  ctx.fill(area);

  ctx.strokeStyle = accent;
  ctx.lineWidth = 2;
  ctx.lineJoin = "round";
  ctx.stroke(path);

  ctx.fillStyle = accent;
  ctx.beginPath();
  ctx.arc(last.x, last.y, 4, 0, Math.PI * 2);
  ctx.fill();
}
window.addEventListener("resize", () => drawCwam());
matchMedia("(prefers-color-scheme: light)").addEventListener?.("change", () => drawCwam());

/* ---------- History ---------- */
async function loadCwam() {
  try {
    const res = await fetch("/api/v1/cwam", {cache: "no-store"});
    if (!res.ok) throw Error();
    const {history} = await res.json();
    cwamHistory = history;
    const last = history.at(-1);
    cwamEl("score").textContent = last?.value ?? "—";
    cwamEl("time").textContent = last ? "更新于 " + cwamTime(last.at) + "（悉尼）" : "暂无成功读数";

    const changes = cwamEl("changes"), records = cwamEl("records");
    changes.replaceChildren();
    records.replaceChildren();
    const groups = [];
    history.forEach((r, i) => {
      const prev = history[i - 1];
      if (!prev || !sameScore(prev.value, r.value)) {
        groups.push([]);
        if (prev) changes.prepend(changeRow(prev, r));
      }
      groups.at(-1).push(r);
    });
    if (!changes.children.length) changes.append(make("div", "list-row list-empty", "暂无变化"));

    for (const group of groups.reverse()) {
      const latest = group.at(-1);
      const details = make("details"), summary = make("summary"), main = make("span", "summary-main");
      main.append(make("strong", "", latest.value), make("span", "secondary", group.length + " 次 · " + cwamTime(latest.at)));
      summary.append(main);
      const rows = make("div", "detail-rows");
      for (const r of [...group].reverse()) {
        const line = make("div");
        line.append(make("span", "", cwamTime(r.at)), make("span", "", r.value));
        rows.append(line);
      }
      details.append(summary, rows);
      records.append(details);
    }
    drawCwam();
  } catch {
    cwamEl("status").textContent = "读取记录失败";
  }
}

function changeRow(prev, next) {
  const row = make("div", "list-row");
  const left = make("div");
  const values = make("div");
  values.append(make("span", "", prev.value + " → "), make("strong", "", next.value));
  const delta = Number(next.value) - Number(prev.value);
  if (Number.isFinite(delta)) {
    const tag = make("span", "score-delta " + (delta >= 0 ? "text-success" : "text-danger"),
      (delta >= 0 ? "+" : "") + Number(delta.toFixed(3)));
    values.append(tag);
  }
  left.append(values, make("div", "secondary", next.term ? "推测为 " + next.term : "学期待定"));
  row.append(left, make("span", "secondary", cwamTime(next.at)));
  return row;
}

cwamEl("refresh").onclick = async function () {
  this.disabled = true;
  cwamEl("status").textContent = "正在检查 myPlan…";
  try {
    const r = await fetch("/api/v1/cwam/refresh", {method: "POST", headers: {"X-Cwam-Refresh": "1"}});
    cwamEl("status").textContent = r.ok ? "检查完成" : (await r.json()).detail;
    await Promise.all([loadCwam(), loadSettings()]);
  } catch {
    cwamEl("status").textContent = "请求失败";
  } finally {
    this.disabled = false;
  }
};

/* ---------- Cadence frequency ---------- */
let savedIntervalMinutes = 60;

function updateCadenceFootnote(minutes, nextRunAt) {
  const note = document.getElementById("cadence-footnote");
  if (note) {
    const nextText = nextRunAt ? ` · 下次自动检查 ${cwamTime(nextRunAt)}` : " · 当前无启用窗口";
    note.textContent = `悉尼时间 · 起止日均包含在内 · 启用期间${formatIntervalLabel(minutes)}${nextText}`;
  }
}

async function loadSettings() {
  const sel = document.getElementById("cwam-interval");
  const customInput = document.getElementById("cwam-interval-custom");
  const saveBtn = document.getElementById("save-interval");
  if (!sel) return;

  const res = await fetch("/api/v1/cwam/settings", {cache: "no-store"});
  if (!res.ok) return;
  const data = await res.json();
  savedIntervalMinutes = Number(data.interval_minutes) || 60;
  updateCadenceFootnote(savedIntervalMinutes, data.next_run_at);

  const presetValues = [...sel.options].map(o => o.value).filter(v => v !== "custom");
  if (presetValues.includes(String(savedIntervalMinutes))) {
    sel.value = String(savedIntervalMinutes);
    customInput.classList.add("hidden");
  } else {
    sel.value = "custom";
    customInput.value = String(savedIntervalMinutes);
    customInput.classList.remove("hidden");
  }
  saveBtn.classList.add("hidden");
}

function initSettingsHandlers() {
  const sel = document.getElementById("cwam-interval");
  const customInput = document.getElementById("cwam-interval-custom");
  const saveBtn = document.getElementById("save-interval");
  const status = document.getElementById("window-status");
  if (!sel || !saveBtn) return;

  const currentSelection = () => {
    if (sel.value === "custom") return parseInt(customInput.value, 10);
    return parseInt(sel.value, 10);
  };

  const syncDirty = () => {
    const isCustom = sel.value === "custom";
    customInput.classList.toggle("hidden", !isCustom);
    const val = currentSelection();
    saveBtn.classList.toggle("hidden", val === savedIntervalMinutes);
  };

  sel.addEventListener("change", syncDirty);
  customInput.addEventListener("input", syncDirty);

  saveBtn.addEventListener("click", async () => {
    const val = currentSelection();
    if (!Number.isFinite(val) || val < 5 || val > 1440) {
      status.textContent = "频率需在 5 至 1440 分钟之间";
      return;
    }
    saveBtn.disabled = true;
    try {
      const res = await fetch("/api/v1/cwam/settings", {
        method: "PUT",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({interval_minutes: val}),
      });
      if (!res.ok) throw Error("频率保存失败");
      const out = await res.json();
      savedIntervalMinutes = out.interval_minutes;
      updateCadenceFootnote(savedIntervalMinutes, out.next_run_at);
      saveBtn.classList.add("hidden");
      status.textContent = `检查频率已更新：${formatIntervalLabel(savedIntervalMinutes)}`;
    } catch (err) {
      status.textContent = err.message;
    } finally {
      saveBtn.disabled = false;
    }
  });
}

/* ---------- Date helpers (plain YYYY-MM-DD strings, no time zones) ---------- */
const pad = n => String(n).padStart(2, "0");
const isoOf = d => d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate());
const dateOf = iso => {
  const [y, m, d] = iso.split("-").map(Number);
  return new Date(y, m - 1, d);
};
const sydneyToday = () => new Intl.DateTimeFormat("en-CA", {timeZone: "Australia/Sydney"}).format(new Date());
const prettyDate = iso => dateOf(iso).toLocaleDateString("zh-CN", {year: "numeric", month: "long", day: "numeric"});

/* ---------- Calendar popover ---------- */
let openPicker = null;

function closePicker() {
  if (!openPicker) return;
  openPicker.pop.remove();
  openPicker.buttons.forEach(b => b.setAttribute("aria-expanded", "false"));
  openPicker = null;
}

document.addEventListener("click", e => {
  if (openPicker && !openPicker.pop.contains(e.target) && !openPicker.buttons.includes(e.target)) closePicker();
});
document.addEventListener("keydown", e => {
  if (e.key === "Escape" && openPicker) {
    const button = openPicker.buttons[openPicker.field === "start" ? 0 : 1];
    closePicker();
    button.focus();
  }
});

function showPicker(row, range, field, buttons, onChange) {
  const wasOpen = openPicker && openPicker.row === row && openPicker.field === field;
  closePicker();
  if (wasOpen) return;

  const anchor = range[field].value || range.start.value || sydneyToday();
  let view = dateOf(anchor);
  view.setDate(1);

  const pop = make("div", "cal-pop");
  pop.setAttribute("role", "dialog");
  pop.setAttribute("aria-label", "选择日期");
  const head = make("div", "cal-head"), title = make("span", "cal-title"), nav = make("div", "cal-nav");
  const prev = make("button", "", "‹"), next = make("button", "", "›");
  prev.type = next.type = "button";
  prev.setAttribute("aria-label", "上个月");
  next.setAttribute("aria-label", "下个月");
  nav.append(prev, next);
  head.append(title, nav);
  const grid = make("div", "cal-grid");
  const foot = make("div", "cal-foot"), hint = make("span"), todayBtn = make("button", "btn-action", "今天");
  todayBtn.type = "button";
  foot.append(hint, todayBtn);
  pop.append(head, grid, foot);
  pop.addEventListener("click", e => e.stopPropagation());

  const state = {row, pop, buttons, field};

  function render() {
    title.textContent = view.getFullYear() + "年" + (view.getMonth() + 1) + "月";
    hint.textContent = state.field === "start" ? "选择开始日期" : "选择结束日期";
    buttons.forEach((b, i) => b.setAttribute("aria-expanded", String((i === 0) === (state.field === "start"))));
    grid.replaceChildren(...["一", "二", "三", "四", "五", "六", "日"].map(d => make("span", "cal-dow", d)));
    const offset = (view.getDay() + 6) % 7;
    const today = sydneyToday(), start = range.start.value, end = range.end.value;
    for (let i = 0; i < 42; i++) {
      const day = new Date(view.getFullYear(), view.getMonth(), 1 - offset + i);
      const iso = isoOf(day);
      const cell = make("button", "cal-day");
      cell.type = "button";
      cell.append(make("span", "", day.getDate()));
      cell.setAttribute("aria-label", prettyDate(iso));
      if (day.getMonth() !== view.getMonth()) cell.classList.add("outside");
      if (iso === today) cell.classList.add("today");
      if (iso === start) cell.classList.add("range-start");
      if (iso === end) cell.classList.add("range-end");
      if (start && end && iso > start && iso < end) cell.classList.add("in-range");
      cell.onclick = () => pick(iso);
      grid.append(cell);
    }
  }

  function pick(iso) {
    if (state.field === "start") {
      range.start.value = iso;
      if (range.end.value && range.end.value < iso) range.end.value = "";
      state.field = "end";
      onChange();
      render();
    } else if (range.start.value && iso < range.start.value) {
      range.start.value = iso;
      onChange();
      render();
    } else {
      range.end.value = iso;
      if (!range.start.value) range.start.value = iso;
      onChange();
      closePicker();
    }
  }

  prev.onclick = () => { view.setMonth(view.getMonth() - 1); render(); };
  next.onclick = () => { view.setMonth(view.getMonth() + 1); render(); };
  todayBtn.onclick = () => { view = dateOf(sydneyToday()); view.setDate(1); render(); };

  render();
  row.append(pop);
  openPicker = state;
}

/* ---------- Check windows ---------- */
function editWindow(row = {term: "", start: "", end: "", enabled: true}) {
  const form = make("form", "window-row");
  form.innerHTML =
    '<div class="window-head">' +
      '<input class="window-term" name="term" maxlength="64" placeholder="学期名称" required aria-label="学期">' +
      '<div class="window-row-actions">' +
        '<label class="switch" title="启用"><input type="checkbox" name="enabled" aria-label="启用"><span></span></label>' +
        '<button class="btn btn-accent save" type="submit">保存</button>' +
      '</div>' +
    '</div>' +
    '<input type="hidden" name="start"><input type="hidden" name="end">' +
    '<div class="window-dates">' +
      '<div class="date-field-item"><span class="date-field-label">开始</span><button type="button" class="date-field" data-field="start" aria-haspopup="dialog" aria-expanded="false"></button></div>' +
      '<span class="text-muted date-sep">–</span>' +
      '<div class="date-field-item"><span class="date-field-label">结束</span><button type="button" class="date-field" data-field="end" aria-haspopup="dialog" aria-expanded="false"></button></div>' +
    '</div>';
  for (const name of ["term", "start", "end"]) form.elements[name].value = row[name] || "";
  form.elements.enabled.checked = !!row.enabled;

  const save = form.querySelector(".save");
  const buttons = [...form.querySelectorAll(".date-field")];
  const range = {start: form.elements.start, end: form.elements.end};
  const setDirty = dirty => save.classList.toggle("hidden", !dirty && !!row.id);
  const paint = () => buttons.forEach(b => {
    const value = range[b.dataset.field].value;
    b.textContent = value ? prettyDate(value) : (b.dataset.field === "start" ? "开始日期" : "结束日期");
    b.classList.toggle("placeholder", !value);
  });
  const changed = () => { paint(); setDirty(true); };
  buttons.forEach(b => b.onclick = () => showPicker(form, range, b.dataset.field, buttons, changed));
  form.addEventListener("input", () => setDirty(true));
  paint();
  setDirty(false);

  form.onsubmit = async e => {
    e.preventDefault();
    const status = document.querySelector("#window-status");
    if (!range.start.value || !range.end.value) {
      status.textContent = "请选择开始和结束日期";
      showPicker(form, range, range.start.value ? "end" : "start", buttons, changed);
      return;
    }
    closePicker();
    save.disabled = true;
    try {
      const data = Object.fromEntries(new FormData(form));
      data.enabled = form.elements.enabled.checked;
      const res = await fetch("/api/v1/cwam/windows" + (row.id ? "/" + row.id : ""), {
        method: row.id ? "PUT" : "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(data)
      });
      if (!res.ok) throw Error("保存失败，请检查日期和权限");
      const out = await res.json();
      updateCadenceFootnote(savedIntervalMinutes, out.next_run_at);
      status.textContent = "窗口已保存";
      await loadWindows();
    } catch (err) {
      status.textContent = err.message;
    } finally {
      save.disabled = false;
    }
  };
  document.querySelector("#window-list").append(form);
  return form;
}

async function loadWindows() {
  const response = await fetch("/api/v1/cwam/windows");
  if (!response.ok) throw Error("读取窗口失败");
  const rows = await response.json();
  closePicker();
  document.querySelector("#window-list").replaceChildren();
  rows.forEach(r => editWindow(r));
}

document.querySelector("#add-window").onclick = () => editWindow().elements.term.focus();
initSettingsHandlers();
loadSettings().catch(() => {});
loadWindows().catch(err => document.querySelector("#window-status").textContent = err.message);
loadCwam();
