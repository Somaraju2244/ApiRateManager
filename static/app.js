"use strict";
// The only JavaScript. Event-driven, like an interrupt: the server pushes changes over one
// open connection (/api/stream), and the page only works when something actually changed.

const ALGOS = ["fixed_window", "sliding_window", "token_bucket"];
const LABEL = { fixed_window: "Fixed Window", sliding_window: "Sliding Window", token_bucket: "Token Bucket" };
const SCROLL_MS = 500;     // while dots are on the timeline, move them along this often
const GAUGE_MS = 1000;     // while counters are still draining, re-read them this often
const state = { events: [], lastId: 0, offset: 0, inspect: null, policies: [], merchants: [], patterns: {},
                endpoints: {}, configVersion: null, timelineHasDots: false };

const $ = (sel) => document.querySelector(sel);

function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}

async function api(method, path, body) {
  const res = await fetch(path, {
    method,
    headers: body ? { "Content-Type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || res.statusText);
  return data;
}

// Run a button action; show any error instead of failing silently.
async function act(fn) {
  try {
    await fn();
    $("#message").textContent = "";
  } catch (e) {
    $("#message").textContent = e.message;
  }
}

const focus = () => ({ merchant: $("#merchant").value, endpoint: $("#endpoint").value });
const merchantById = (id) => state.merchants.find((m) => m.id === id);
const policyFor = (id, endpoint) =>
  state.policies.find((p) => p.tier === merchantById(id).tier && p.endpoint === endpoint);

// Most timestamps inside any window of `windowMs` (sorted input, two pointers).
function peak(times, windowMs) {
  let best = 0;
  for (let lo = 0, hi = 0; hi < times.length; hi++) {
    while (times[lo] <= times[hi] - windowMs) lo++;
    best = Math.max(best, hi - lo + 1);
  }
  return best;
}

// --- Config: policies, merchants, patterns ---------------------------------------------------

async function loadConfig() {
  [state.policies, state.merchants] = await Promise.all([api("GET", "/admin/policies"), api("GET", "/admin/merchants")]);
  renderPolicies();
  renderMerchants();
  for (const o of $("#merchant").options) o.textContent = `${merchantById(o.value).name} (${merchantById(o.value).tier})`;
}

function fillSelect(select, entries) {
  select.replaceChildren(...entries.map(([value, text]) => el("option", { value, textContent: text })));
}

function renderPolicies() {
  const endpoints = [...new Set(state.policies.map((p) => p.endpoint))];
  const tiers = [...new Set(state.policies.map((p) => p.tier))];
  const head = el("tr", {}, el("th", { textContent: "Tier" }), ...endpoints.map((e) => el("th", { textContent: e })));
  const rows = tiers.map((tier) =>
    el("tr", {}, el("th", { textContent: tier }),
      ...endpoints.map((endpoint) => el("td", {}, policyEditor(state.policies.find((p) => p.tier === tier && p.endpoint === endpoint))))));
  $("#policies").replaceChildren(el("thead", {}, head), el("tbody", {}, ...rows));
}

function policyEditor(p) {
  const algo = el("select", {});
  fillSelect(algo, ALGOS.map((a) => [a, LABEL[a]]));
  algo.value = p.algorithm;
  const limit = el("input", { type: "number", min: 1, value: p.limit, title: "limit" });
  const windowMs = el("input", { type: "number", min: 1, value: p.window_ms, title: "window (ms)" });
  const capacity = el("input", { type: "number", min: 1, value: p.capacity ?? "", placeholder: "burst", title: "capacity (token bucket)" });
  const showCapacity = () => (capacity.hidden = algo.value !== "token_bucket");
  algo.onchange = showCapacity;
  showCapacity();
  const save = el("button", { textContent: "Save" });
  save.onclick = () => act(async () => {
    const body = { algorithm: algo.value, limit: +limit.value, window_ms: +windowMs.value,
                   capacity: algo.value === "token_bucket" && capacity.value ? +capacity.value : null };
    await api("PUT", `/admin/policies/${p.tier}/${p.endpoint}`, body);
    await loadConfig();
  });
  return el("span", { className: "editor" }, algo, limit, "per", windowMs, "ms", capacity, save);
}

function renderMerchants() {
  const tiers = [...new Set(state.policies.map((p) => p.tier))];
  const rows = state.merchants.map((m) => {
    const tier = el("select", {});
    fillSelect(tier, tiers.map((t) => [t, t]));
    tier.value = m.tier;
    tier.onchange = () => act(async () => {
      await api("PUT", `/admin/merchants/${m.id}`, { tier: tier.value });
      await loadConfig();
    });
    return el("tr", {}, el("td", { textContent: m.name }), el("td", {}, tier), el("td", {}, el("code", { textContent: m.api_key })));
  });
  $("#merchants").replaceChildren(el("thead", {}, el("tr", {}, ...["Merchant", "Tier", "API key"].map((t) => el("th", { textContent: t })))),
    el("tbody", {}, ...rows));
}

// --- Traffic controls --------------------------------------------------------------------------------

function applyPatternDefaults() {
  const p = state.patterns[$("#pattern").value];
  $("#count").value = p.count;
  // A boundary attack must aim at the window of the policy it attacks.
  $("#interval").value = $("#pattern").value === "boundary_attack" ? policyFor(focus().merchant, focus().endpoint).window_ms : p.interval_ms;
  $("#about").textContent = p.about.replaceAll("`count`", "N").replaceAll("`interval_ms`", "interval").replace(/\s+/g, " ");
}

function renderRuns(runs) {
  $("#runs").replaceChildren(...runs.map((r) => {
    const stop = el("button", { textContent: "Stop" });
    stop.onclick = () => act(() => api("DELETE", `/api/traffic/${r.id}`));
    return el("li", {}, `${merchantById(r.merchant).name} · ${r.endpoint} · ${r.pattern} (${r.count} per ${r.interval_ms} ms) · sent ${r.sent}, blocked ${r.blocked}`, stop);
  }));
}

$("#start").onclick = () => act(async () => {
  await api("POST", "/api/traffic", { ...focus(), pattern: $("#pattern").value, count: +$("#count").value, interval_ms: +$("#interval").value });
});
$("#stop-all").onclick = () => act(() => api("DELETE", "/api/traffic"));
$("#send-one").onclick = () => act(async () => {
  // A real request from the browser, exactly what a merchant's server would send.
  const [method, path] = state.endpoints[focus().endpoint];
  await fetch(path, { method, headers: { "X-Api-Key": merchantById(focus().merchant).api_key } });
});
$("#pattern").onchange = applyPatternDefaults;
$("#endpoint").onchange = $("#merchant").onchange = () => {
  applyPatternDefaults();
  refreshGauges();
  scheduleDraw();
};
$("#reset").onclick = () => {
  if (!confirm("Reset the demo? This stops all traffic and restores the default policies and tiers.")) return;
  act(async () => {
    await api("POST", "/admin/reset");  // the stream then pushes "reset", the new config and runs
  });
};
$("#shadow").onchange = () => act(() => api("PUT", "/admin/shadow", { enabled: $("#shadow").checked }));

// --- Live view: events, gauges, timeline ---------------------------------------------------------------

function connect() {
  // One long-lived connection. The browser reconnects by itself (after 2 s) if it drops,
  // and tells the server the last event id it saw, so nothing is sent twice.
  const source = new EventSource("/api/stream");
  const on = (kind, handler) => source.addEventListener(kind, (m) => handler(JSON.parse(m.data)));
  on("events", onEvents);
  on("config", onConfig);
  on("runs", renderRuns);
  on("reset", () => {
    [state.events, state.lastId] = [[], 0];
    renderRecent();
    scheduleDraw();
  });
  source.onopen = () => {
    if ($("#message").textContent.startsWith("Server")) $("#message").textContent = "";
  };
  source.onerror = () => {
    $("#message").textContent = source.readyState === EventSource.CLOSED
      ? "Server refused the live connection (too many dashboards open?). Close other tabs and reload."
      : "Server unreachable, reconnecting…";
  };
}

function onEvents(events) {
  if (events[0].id <= state.lastId) state.events = []; // the server restarted
  state.events = state.events.concat(events).slice(-5000);
  state.lastId = events.at(-1).id;
  renderRecent();
  const { merchant, endpoint } = focus();
  if (events.some((e) => e.merchant === merchant && e.endpoint === endpoint)) {
    refreshGauges(200);
    scheduleDraw();
  }
}

async function onConfig({ version, shadow_mode }) {
  $("#shadow").checked = shadow_mode;
  if (version === state.configVersion) return;
  state.configVersion = version;  // a policy, tier or switch changed (here or anywhere): reload once
  await loadConfig();
  applyPatternDefaults();
  refreshGauges();
}

// The gauges need the limiter's internal numbers. Ask only when the selected merchant had
// activity, then once a second while the counters are still draining, and stop at rest.
let gaugeTimer = null, gaugeDue = Infinity;
function refreshGauges(delay = 0) {
  const due = Date.now() + delay;
  if (gaugeTimer && gaugeDue <= due) return; // an earlier refresh is already planned
  clearTimeout(gaugeTimer);
  [gaugeDue, gaugeTimer] = [due, setTimeout(loadGauges, delay)];
}

async function loadGauges() {
  [gaugeDue, gaugeTimer] = [Infinity, null];
  const { merchant, endpoint } = focus();
  try {
    state.inspect = await api("GET", `/api/inspect/${merchant}/${endpoint}`);
  } catch {
    return; // the stream's error handler already shows the banner
  }
  state.offset = state.inspect.now - Date.now(); // server clock vs browser clock
  renderGauges();
  scheduleDraw();
  if (!atRest(state.inspect)) refreshGauges(GAUGE_MS);
}

const capacityOf = (algo, policy) => (algo === policy.algorithm && policy.capacity ? policy.capacity : policy.limit);
// At rest: every algorithm would allow its full amount again, so nothing will change until a request comes.
const atRest = ({ policy, state: s }) => ALGOS.every((a) => s[a].remaining >= capacityOf(a, policy));

function renderRecent() {
  const mark = (ok) => (ok === undefined ? "" : ok ? "✓" : "✗");
  const rows = state.events.slice(-12).reverse().map((e) => el("tr", {},
    el("td", { textContent: new Date(e.t).toLocaleTimeString() }),
    el("td", { textContent: merchantById(e.merchant)?.name ?? e.merchant }),
    el("td", { textContent: e.endpoint }),
    el("td", { className: e.allowed ? "ok" : "no", textContent: `${e.allowed ? "allowed" : "429"} · ${LABEL[e.algorithm]}` }),
    el("td", { textContent: ALGOS.filter((a) => a in e.shadow).map((a) => `${LABEL[a].split(" ")[0]} ${mark(e.shadow[a])}`).join("  ") })));
  $("#recent").replaceChildren(...rows);
}

function renderGauges() {
  const { policy, state: algoState, now } = state.inspect;
  const W = policy.window_ms;
  $("#gauges").replaceChildren(...ALGOS.map((algo) => {
    const s = algoState[algo];
    let fill, text;
    if (algo === "fixed_window") {
      fill = s.count / policy.limit;
      text = `count ${s.count} of ${policy.limit} in this window`;
    } else if (algo === "sliding_window") {
      const estimate = (s.prev * (W - (now - s.start))) / W + s.curr; // prev weighted by how much of it is still inside
      fill = estimate / policy.limit;
      text = `previous ${s.prev}, current ${s.curr} → estimate ${estimate.toFixed(2)} of ${policy.limit}`;
    } else {
      const capacity = capacityOf(algo, policy);
      const tokens = s.credits / W; // 1 token = window_ms credits
      fill = tokens / capacity;
      text = `${tokens.toFixed(2)} of ${capacity} tokens left`;
    }
    return el("div", { className: `gauge${algo === policy.algorithm ? " enforced" : ""}` },
      el("strong", { textContent: LABEL[algo] }),
      el("div", { className: "bar" }, el("span", { style: `width:${Math.min(100, fill * 100)}%` })),
      el("small", { textContent: `${text} · ${s.remaining} more allowed now` }));
  }));
}

// Draw only when something changed (new events, new gauges, resize). While dots are on
// screen, a slow ticker moves them along; with nothing on screen, nothing runs.
let drawPending = false;
function scheduleDraw() {
  if (drawPending) return;
  drawPending = true;
  requestAnimationFrame(() => {
    drawPending = false;
    drawTimeline();
  });
}

function drawTimeline() {
  const canvas = $("#timeline");
  const ctx = canvas.getContext("2d");
  const w = canvas.clientWidth, h = canvas.clientHeight, dpr = window.devicePixelRatio || 1;
  if (canvas.width !== Math.round(w * dpr)) [canvas.width, canvas.height] = [Math.round(w * dpr), Math.round(h * dpr)];
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  const info = state.inspect;
  if (info) {
    const { merchant, endpoint } = focus();
    const W = info.policy.window_ms, span = Math.max(30_000, 3 * W);
    const now = Date.now() + state.offset, from = now - span, left = 190;
    const x = (t) => left + ((t - from) / span) * (w - left - 8);
    $("#timeline-title").textContent =
      `${merchantById(merchant)?.name} · ${endpoint} · limit ${info.policy.limit} per ${W / 1000} s · last ${span / 1000} s`;

    ctx.strokeStyle = "#c4cbd3";
    ctx.setLineDash([4, 4]);
    for (let t = Math.ceil(from / W) * W; t <= now; t += W) {
      ctx.beginPath(); ctx.moveTo(x(t), 0); ctx.lineTo(x(t), h); ctx.stroke();
    }
    ctx.setLineDash([]);

    const events = state.events.filter((e) => e.merchant === merchant && e.endpoint === endpoint && e.t >= from);
    state.timelineHasDots = events.length > 0;
    const rowH = h / ALGOS.length;
    ALGOS.forEach((algo, i) => {
      const base = rowH * (i + 1) - 12;
      const allowedTimes = [];
      let stackX = -99, stackWindow = null, level = 0;
      for (const e of events) {
        const ok = e.algorithm === algo ? e.allowed : e.shadow[algo];
        if (ok === undefined) continue; // shadow mode was off
        if (ok) allowedTimes.push(e.t);
        let px = x(e.t);
        const win = Math.floor(e.t / W);
        // Requests a few ms apart would overlap: stack them upwards so each one is visible.
        // A new window always starts a new stack, nudged right of the old one if needed,
        // so a burst on each side of an edge stays visibly split by the edge line.
        if (px - stackX < 6 && win === stackWindow) level = Math.min(level + 1, Math.floor((rowH - 24) / 7));
        else {
          if (px - stackX < 7) px = stackX + 7;
          [stackX, stackWindow, level] = [px, win, 0];
        }
        if (level) px = stackX;
        ctx.fillStyle = ok ? "#1a7f37" : "#cf222e";
        ctx.beginPath(); ctx.arc(px, base - level * 7, 3, 0, 2 * Math.PI); ctx.fill();
      }
      ctx.fillStyle = "#1f2328";
      ctx.font = `${algo === info.policy.algorithm ? "600 " : ""}13px system-ui, sans-serif`;
      ctx.fillText(`${LABEL[algo]}${algo === info.policy.algorithm ? " (enforced)" : " (shadow)"}`, 4, base - 16);
      ctx.fillStyle = "#656d76";
      ctx.font = "12px system-ui, sans-serif";
      // Threads can record events a millisecond out of order; peak() needs sorted times.
      ctx.fillText(`most allowed in any ${W / 1000} s: ${peak(allowedTimes.sort((a, b) => a - b), W)}`, 4, base);
    });
  }
}

// --- Benchmark ---------------------------------------------------------------------------------------

function table(headers, rows) {
  return el("table", {},
    el("thead", {}, el("tr", {}, ...headers.map((t) => el("th", { textContent: t })))),
    el("tbody", {}, ...rows.map((r) => el("tr", {}, ...r.map((c) => el("td", { textContent: c }))))));
}

$("#bench").onclick = () => act(async () => {
  const { boundary, saved } = await api("GET", "/api/benchmark");
  const out = [el("h3", { textContent: `Boundary burst, run now: ${boundary.requests} requests around one edge, limit ${boundary.limit} per ${boundary.window_ms / 1000} s` }),
    table(["Algorithm", "Admitted", "Most in any 10 s", "Excess", "Excess %"],
      boundary.rows.map((r) => [r.name, r.admitted, r.peak, r.excess, `${r.excess_pct}%`]))];
  if (saved?.live) {
    out.push(el("h3", { textContent: `Live, through this server over HTTP (median of ${saved.live.runs} runs, ${saved.live.requests_per_run} requests each)` }),
      table(["Algorithm", "Median excess", "Excess %"], Object.entries(saved.live.median_excess).map(([a, m]) => [LABEL[a], m, `${(m * 100) / saved.live.limit}%`])));
  }
  if (saved?.simulated) {
    const s = saved.simulated.status_bursts;
    out.push(el("h3", { textContent: `Honest status-check bursts (${s.requests} requests, same 1-per-second rate)` }),
      table(["Limiter", "Served"], Object.entries(s.served).map(([n, k]) => [n, `${k} (${Math.round((k * 100) / s.requests)}%)`])));
  }
  if (saved?.perf) {
    out.push(el("h3", { textContent: "Cost" }),
      table(["Algorithm", "Time per decision"], Object.entries(saved.perf.ns_per_decision).map(([n, ns]) => [n, `${(ns / 1000).toFixed(2)} µs`])),
      table(["Algorithm, limit", "Memory per client"], Object.entries(saved.perf.bytes_per_client).map(([n, b]) => [n, `${b.toLocaleString()} bytes`])));
  }
  $("#bench-out").replaceChildren(...out);
});

// --- Start ---------------------------------------------------------------------------------------------

act(async () => {
  const [traffic] = await Promise.all([api("GET", "/api/traffic"), loadConfig()]);
  state.patterns = traffic.patterns;
  state.endpoints = traffic.endpoints;
  fillSelect($("#merchant"), state.merchants.map((m) => [m.id, `${m.name} (${m.tier})`]));
  fillSelect($("#endpoint"), Object.keys(state.endpoints).map((e) => [e, e]));
  fillSelect($("#pattern"), Object.keys(state.patterns).map((p) => [p, p.replaceAll("_", " ")]));
  applyPatternDefaults();
  connect();
  refreshGauges();
  setInterval(() => { if (state.timelineHasDots && !document.hidden) scheduleDraw(); }, SCROLL_MS);
  addEventListener("resize", scheduleDraw);
  document.addEventListener("visibilitychange", scheduleDraw);
});
