const cwamEl = name => document.getElementById("cwam-" + name);
const cwamTime = iso => new Date(iso).toLocaleString("zh-CN", {
  timeZone: "Australia/Sydney", hour12: false
});

function sameScore(a, b) {
  return String(a).trim() === String(b).trim() ||
    (Number.isFinite(Number(a)) && Number(a) === Number(b));
}

function drawCwam(rows) {
  const canvas = cwamEl("chart");
  const width = canvas.clientWidth || 600;
  const scale = window.devicePixelRatio || 1;
  canvas.width = width * scale;
  canvas.height = 150 * scale;
  const ctx = canvas.getContext("2d");
  ctx.scale(scale, scale);
  const scores = rows.map(r => Number(r.value)).filter(Number.isFinite);
  if (!scores.length) return;
  const low = Math.min(...scores), high = Math.max(...scores);
  const start = Date.parse(rows[0].at), span = Date.parse(rows.at(-1).at) - start;
  ctx.strokeStyle = ctx.fillStyle = "#34bca4";
  ctx.lineWidth = 2;
  let previous;
  rows.forEach(r => {
    const n = Number(r.value);
    if (!Number.isFinite(n)) { previous = null; return; }
    const x = 10 + (width - 20) * (Date.parse(r.at) - start) / (span || 1);
    const y = high === low ? 75 : 130 - 105 * (n-low)/(high-low);
    if (previous) {
      ctx.beginPath(); ctx.moveTo(previous.x, previous.y);
      ctx.lineTo(x, previous.y); ctx.lineTo(x, y); ctx.stroke();
    }
    ctx.beginPath(); ctx.arc(x, y, 3, 0, Math.PI*2); ctx.fill();
    previous = {x, y};
  });
}

async function loadCwam() {
  try {
    const res = await fetch("/api/v1/cwam", {cache:"no-store"});
    if (!res.ok) throw Error();
    const {history} = await res.json();
    const last = history.at(-1);
    cwamEl("score").textContent = last?.value ?? "—";
    cwamEl("time").textContent = last ? "最近更新 · " + cwamTime(last.at) + "（悉尼）" : "暂无成功读数";
    const changes = cwamEl("changes"), records = cwamEl("records");
    changes.replaceChildren(); records.replaceChildren();
    const groups = [];
    history.forEach((r, i) => {
      const prev = history[i-1];
      if (!prev || !sameScore(prev.value, r.value)) {
        groups.push([]);
        if (prev) {
          const line = document.createElement("p");
          line.textContent = cwamTime(prev.at) + " · " + prev.value + " → " +
            cwamTime(r.at) + " · " + r.value + "（" + (r.term ? "按首次发现时间推测 " + r.term : "学期待定") + "）";
          changes.prepend(line);
        }
      }
      groups.at(-1).push(r);
    });
    for (const group of groups.reverse()) {
      const details = document.createElement("details"), label = document.createElement("summary");
      label.textContent = group.at(-1).value + " · " + group.length + " 次检测 · " + cwamTime(group.at(-1).at);
      details.append(label);
      for (const r of group.reverse()) {
        const line = document.createElement("div");
        line.textContent = cwamTime(r.at) + " · " + r.value;
        details.append(line);
      }
      records.append(details);
    }
    drawCwam(history);
  } catch { cwamEl("status").textContent = "读取记录失败"; }
}
cwamEl("refresh").onclick = async function () {
  this.disabled = true;
  cwamEl("status").textContent = "正在检查 myPlan…";
  try {
    const r = await fetch("/api/v1/cwam/refresh", {method:"POST", headers:{"X-Cwam-Refresh":"1"}});
    cwamEl("status").textContent = r.ok ? "更新完成" : (await r.json()).detail;
    await loadCwam();
  } catch { cwamEl("status").textContent = "请求失败"; }
  finally { this.disabled = false; }
};
