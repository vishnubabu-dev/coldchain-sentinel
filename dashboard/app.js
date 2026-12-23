"use strict";
// Vanilla JS + canvas. No CDN, no build step.
// Live via WebSocket; falls back to REST polling if the socket drops.

const API = window.COLDCHAIN_API_BASE || "";
const readings = []; // {ts, temperature_c}
const MAX_POINTS = 300;
let polling = null;

const $ = (id) => document.getElementById(id);

function fmtTime(ts) {
  return new Date(ts * 1000).toLocaleTimeString();
}

function onReading(r) {
  readings.push(r);
  if (readings.length > MAX_POINTS) readings.shift();
  $("temp").textContent = r.temperature_c.toFixed(1) + " °C";
  $("temp").style.color = r.temperature_c >= 8 ? "var(--crit)" : r.temperature_c >= 6 ? "var(--warn)" : "";
  $("hum").textContent = r.humidity_pct.toFixed(0) + " %";
  $("door").textContent = r.door_open ? "OPEN" : "closed";
  $("device").textContent = r.device_id;
  $("lastSeen").textContent = "last reading " + fmtTime(r.ts);
  drawChart();
}

function drawChart() {
  const canvas = $("chart");
  const ctx = canvas.getContext("2d");
  const W = canvas.width, H = canvas.height, pad = 36;
  ctx.clearRect(0, 0, W, H);
  if (readings.length < 2) return;
  const temps = readings.map((r) => r.temperature_c);
  let lo = Math.min(0, ...temps), hi = Math.max(10, ...temps);
  const x = (i) => pad + (i / (MAX_POINTS - 1)) * (W - pad - 8);
  const y = (t) => H - pad - ((t - lo) / (hi - lo)) * (H - pad - 12);

  ctx.strokeStyle = "#22304d"; ctx.fillStyle = "#8fa3bf"; ctx.font = "11px system-ui";
  for (const t of [0, 4, 6, 8, 12]) {
    if (t < lo || t > hi) continue;
    ctx.beginPath(); ctx.moveTo(pad, y(t)); ctx.lineTo(W - 8, y(t)); ctx.stroke();
    ctx.fillText(t + "°C", 4, y(t) + 3);
  }
  // Food-safety thresholds.
  ctx.strokeStyle = "#f5b544"; ctx.setLineDash([5, 4]);
  ctx.beginPath(); ctx.moveTo(pad, y(6)); ctx.lineTo(W - 8, y(6)); ctx.stroke();
  ctx.strokeStyle = "#f0564f";
  ctx.beginPath(); ctx.moveTo(pad, y(8)); ctx.lineTo(W - 8, y(8)); ctx.stroke();
  ctx.setLineDash([]);

  ctx.strokeStyle = "#3ecf8e"; ctx.lineWidth = 2; ctx.beginPath();
  const offset = MAX_POINTS - readings.length;
  readings.forEach((r, i) => {
    const px = x(offset + i), py = y(r.temperature_c);
    i === 0 ? ctx.moveTo(px, py) : ctx.lineTo(px, py);
  });
  ctx.stroke(); ctx.lineWidth = 1;
}

async function loadAlerts() {
  const alerts = await (await fetch(API + "/alerts?limit=50")).json();
  const open = alerts.filter((a) => a.status !== "resolved").length;
  $("openAlerts").textContent = open;
  const list = $("alerts");
  if (!alerts.length) { list.innerHTML = '<li class="muted">No alerts yet.</li>'; return; }
  list.innerHTML = "";
  for (const a of alerts) {
    const li = document.createElement("li");
    li.className = a.severity + (a.status === "resolved" ? " resolved" : "");
    li.innerHTML = `<div class="msg"><strong>${a.alert_type}</strong> · ${a.message}
      <small>${a.device_id} · ${fmtTime(a.raised_at)} · status: ${a.status} · ×${a.occurrences}</small></div>`;
    if (a.status === "raised") {
      const b = document.createElement("button");
      b.textContent = "Acknowledge";
      b.onclick = () => act(a.id, "ack");
      li.appendChild(b);
    }
    if (a.status !== "resolved") {
      const b = document.createElement("button");
      b.textContent = "Resolve";
      b.onclick = () => act(a.id, "resolve");
      li.appendChild(b);
    }
    list.appendChild(li);
  }
}

async function act(id, action) {
  await fetch(`${API}/alerts/${id}/${action}`, { method: "POST" });
  loadAlerts();
}

async function pollOnce() {
  const rows = await (await fetch(API + "/readings?limit=300")).json();
  readings.length = 0;
  rows.forEach((r) => readings.push(r));
  if (rows.length) onReading(rows[rows.length - 1]);
  loadAlerts();
}

function startPolling() {
  if (polling) return;
  $("conn").textContent = "polling (REST fallback)";
  $("conn").classList.remove("live");
  polling = setInterval(() => pollOnce().catch(() => {}), 3000);
}

function connectWs() {
  const base = API || window.location.origin;
  const ws = new WebSocket(base.replace(/^http/, "ws") + "/ws/live");
  ws.onopen = () => {
    $("conn").textContent = "live (WebSocket)";
    $("conn").classList.add("live");
    if (polling) { clearInterval(polling); polling = null; }
  };
  ws.onmessage = (ev) => {
    const event = JSON.parse(ev.data);
    if (event.type === "reading") onReading(event.reading);
    if (event.type === "alert" || event.type === "alert_updated") loadAlerts();
  };
  ws.onclose = () => { startPolling(); setTimeout(connectWs, 5000); };
  ws.onerror = () => ws.close();
}

document.querySelectorAll("[data-fault]").forEach((btn) => {
  btn.onclick = async () => {
    const res = await fetch(API + "/demo/inject-fault", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ fault_type: btn.dataset.fault, duration_ticks: 120 }),
    });
    $("faultStatus").textContent = res.ok
      ? `Injected ${btn.dataset.fault} — watch temperature + alerts.`
      : "Demo mode is off on the API (start with DEMO_MODE=1).";
  };
});

pollOnce().catch(() => {});
connectWs();
