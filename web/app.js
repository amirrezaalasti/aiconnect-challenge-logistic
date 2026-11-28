/* Showcase front end: controls -> POST /api/run -> map, night replay, KPI deltas, drill-downs. */
"use strict";
const $ = (s) => document.querySelector(s);
const DAYS = ["Tue", "Wed", "Thu", "Fri", "Sat"];
const COLORS = { EDC_Start_Hub: "#2a78d6", HUB_01: "#1baf7a", HUB_02: "#eb6834" };
const fmt = (v, d = 0) => (v == null || isNaN(v)) ? "–" : Number(v).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const hhmm = (t) => { const m = Math.round(t + 1080) % 1440; return String(Math.floor(m / 60)).padStart(2, "0") + ":" + String(m % 60).padStart(2, "0"); };

const state = {
  meta: null, res: null, day: "Tue", sel: null, branch: null, geo: new Map(), tab: "decisions", playing: false, lastPreset: "Baseline",
  api: true,                                                // false on the published site: presets and road geometry are static files
  draft: { branches: {}, hubs: {}, removed: new Set() },   // point edits not yet (or already) sent to the solver
  editing: null,                                            // { kind: "branch" | "hub", id } open in the editor
  mode: null,                                               // "place" (add a test branch) | "pick" (move the edited point)
  resEdits: "",                                             // edits payload the current result was solved with
};
const coord = {};                                           // node -> [lat, lon] of the network the current result used

/* ---------------- parameter help ---------------- */
const TIPS = {
  presets: "One-click scenarios from the pitch. Each sets the controls below and runs the solver. Point edits stay in place.",
  demand: "Multiplies every branch's weekly glass volume (<code>avg_load_week_syn</code>). <b>1.0</b> = the data pack, <b>1.3</b> = 30% more units. Timing and appointment shares stay the same.",
  hub: "<b>All hubs</b>: tours may start at the EDC or at HUB_01 / HUB_02, which are supplied by linehaul from the EDC. Every useful hub subset is solved and the best plan wins. <b>EDC only</b>: every tour starts at the EDC.",
  play: "Lets eligible branches (<code>service_lead_extension_allowed</code> = True) drop at most one weekly delivery day when the routing saving clears the tolerance. Packets of the removed day move to the next feasible appointment.",
  choice: "<b>Optimiser picks</b>: every delivery day of each eligible branch is a candidate. <b>Test day only</b>: only the test day below may be removed.",
  testDay: "The one weekday tried for removal when <b>Test day only</b> is selected.",
  objective: "Which day goes, among the days whose saving clears the tolerance. <b>Least waiting</b>: the day that adds the fewest unit-days of waiting. <b>Largest saving</b>: the day that saves the most euros.",
  tol: "Minimum weekly routing saving (EUR) a branch must bring before one of its delivery days is removed (<code>comparison_tolerance_eur</code>). Measured on the reference routes.",
  assumptions: "Readings of rules the brief leaves open. Every run logs them in the Assumptions tab and the exported workbook.",
  mode: "How rules R005/R006 are read. <b>R005</b>: every packet arrives at least one delivery day before its appointment. <b>R006</b>: packets with a 1-day lead may arrive by 08:00 on the appointment day itself.",
  tt: "Multiplies every driving time in the road matrix. The matrix is free-flow and tours run overnight, so <b>×1.00</b> is the base; higher values test robustness to traffic. Distances and km cost do not change.",
  trim: "When a hub's load is at most 12 units over a whole number of 38-slot trucks, the cheapest hub deliveries move to another origin and the day is re-solved. Kept only if service is unchanged and cost falls.",
  quick: "Solver exploration level 4 instead of 5: about 40% faster for roughly +0.04% cost.",
  points: "Add test branches, or move and change data-pack branches and hubs, then press <b>Run scenario</b>. Changed points get fresh road distances (openrouteservice, or a straight-line estimate calibrated on the real matrix when offline). With default controls the KPIs compare the edited network with the original one; with other controls, with the baseline of the edited network.",
  changedOnly: "Fade tours that also exist in the reference plan, so the re-planned tours stand out.",
  rulesOn: "Live rule check for the selected delivery day. It follows the replay clock: each rule shows its current value against its limit, turns amber when tight and red when violated, and names the binding vehicle. Vehicles on the map get an amber or red ring as they approach or break a limit. Opens automatically when you press ▶.",
  roadGeo: "Draw tours along real roads (openrouteservice directions, cached). Off: straight lines between stops.",
  replay: "Night replay. Press ▶ or drag the slider: vans leave the EDC at 20:00, hub tours leave once the linehaul has arrived and been transferred, breaks show as pauses, and every tour returns to its origin.",
  pid: "Name of the test branch: letters, digits, <code>_</code> or <code>-</code>. It must not match an existing branch or hub.",
  pos: "Latitude and longitude in decimal degrees. Drag the purple marker, press <b>Pick on map</b>, or type the values.",
  vol: "<code>avg_load_week_syn</code>: average glass units this branch needs per week, before the demand scale. Data-pack branches range from {vol_min} to {vol_max} (median {vol_median}).",
  truck: "<code>truck_access</code>: a TRUCK may deliver here. Off = van only.",
  eligible: "<code>service_lead_extension_allowed</code>: the delivery-day playground may remove one of this branch's delivery days.",
  days: "<code>baseline_delivery_days</code>: weekdays the branch receives glass (arrival 00:00–08:00). Must lie inside the R004 calendar.",
  template: "Appointment-day shares, urgency (lead-time) mix and EDC ready time are copied from this data-pack branch. <b>Nearest</b> picks the closest one to the current position.",
  transfer: "<code>transfer_minutes</code>: handling time at the hub between unloading the linehaul and the first last-mile departure.",
  hubpos: "Moving a hub or the EDC changes every linehaul and every tour that starts there. Drag the purple marker, press <b>Pick on map</b>, or type the values.",
};
const KPI_TIPS = {
  modeled_cost_eur: "Weekly cost of all tours: EUR per km times km driven, plus EUR per charged stop, for last-mile and linehaul tours.",
  units_delivered: "Glass volume units delivered to branches over the week.",
  units_via_hubs: "Units sent from the EDC to a hub by linehaul and delivered from the hub.",
  distance_km: "Kilometres driven over the week, return legs included.",
  tour_count: "Tours over the week, last-mile and linehaul.",
  vans_required_peak_day: "Van tours on the busiest delivery day: the van fleet the plan needs.",
  on_time_share: "Share of volume that arrives by its deadline (08:00 on the required delivery day).",
  affected_volume: "Units whose appointment moves later because a delivery day was removed.",
  average_added_wait_days: "Average extra waiting per affected unit, in days.",
};
function tipText(key) { return (TIPS[key] || "").replace(/\{(\w+)\}/g, (_, k) => fmt(state.meta?.limits?.[k], 2)); }
function help(key, label) { return `<button type="button" class="info" data-tip="${esc(tipText(key))}" aria-label="About ${esc(label || key)}">i</button>`; }
function hydrateHelp(root = document) {
  root.querySelectorAll("i[data-help]").forEach((el) => {
    const label = (el.closest("label,.ctl,.eyebrow,.lab")?.textContent || "this setting").trim();
    el.outerHTML = help(el.dataset.help, label);
  });
}
let tipFor = null;
function showTip(el) {
  const html = el.dataset.tip, t = $("#tip");
  if (!html) return;
  t.innerHTML = html; t.hidden = false; tipFor = el; el.setAttribute("aria-describedby", "tip");
  const r = el.getBoundingClientRect(), w = t.offsetWidth, h = t.offsetHeight;
  const x = Math.min(Math.max(8, r.left + r.width / 2 - w / 2), innerWidth - w - 8);
  let y = r.bottom + 8;
  if (y + h > innerHeight - 8) y = r.top - h - 8;
  t.style.left = x + "px"; t.style.top = Math.max(8, y) + "px";
}
function hideTip() { if (tipFor) tipFor.removeAttribute("aria-describedby"); tipFor = null; $("#tip").hidden = true; }
function wireTips() {
  const target = (e) => e.target.closest?.("[data-tip]");
  document.addEventListener("mouseover", (e) => { const el = target(e); if (el && el !== tipFor) showTip(el); });
  document.addEventListener("mouseout", (e) => { const el = target(e); if (el && !el.contains(e.relatedTarget) && document.activeElement !== el) hideTip(); });
  document.addEventListener("focusin", (e) => { const el = target(e); if (el) showTip(el); });
  document.addEventListener("focusout", (e) => { if (target(e)) hideTip(); });
  // An info button inside a <label> must not toggle the label's checkbox.
  document.addEventListener("click", (e) => { const el = e.target.closest?.(".info"); if (el) { e.preventDefault(); e.stopPropagation(); showTip(el); } }, true);
  document.addEventListener("scroll", hideTip, true);
}

const PRESETS = [
  ["Baseline", {}],
  ["Drop a day", { delivery_day_playground: true, day_choice: "best", removal_objective: "service" }],
  ["Wednesday test", { delivery_day_playground: true, day_choice: "test_day", test_delivery_day: "Wed" }],
  ["EDC only", { hub_mode: "EDC_ONLY" }],
  ["Demand +30%", { demand_scale: 1.3 }],
  ["Demand −30%", { demand_scale: 0.7 }],
  ["Traffic +15%", {}, { travel_time_factor: 1.15 }],
  ["R006 reading", {}, { short_notice_mode: "R006" }],
];
const PRESET_FILE = {
  "Baseline": "/static/presets/baseline.json",
  "Drop a day": "/static/presets/drop-a-day.json",
  "Wednesday test": "/static/presets/wednesday.json",
  "EDC only": "/static/presets/edc-only.json",
  "Demand +30%": "/static/presets/demand-up.json",
  "Demand −30%": "/static/presets/demand-down.json",
  "Traffic +15%": "/static/presets/traffic.json",
  "R006 reading": "/static/presets/r006.json",
};

/* ---------------- controls ---------------- */
function segValue(id) { return document.querySelector(`#${id} button[aria-pressed="true"]`).dataset.v; }
function setSeg(id, v) { document.querySelectorAll(`#${id} button`).forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.v === v))); }
function wireSeg(id, cb) { document.querySelectorAll(`#${id} button`).forEach((b) => b.addEventListener("click", () => { setSeg(id, b.dataset.v); cb && cb(b.dataset.v); })); }

function readControls() {
  return {
    controls: {
      run_id: "SHOWCASE", demand_scale: +$("#demand").value, hub_mode: segValue("hubSeg"),
      delivery_day_playground: $("#play").checked, day_choice: segValue("choiceSeg"),
      test_delivery_day: $("#testDay").value, removal_objective: segValue("objSeg"),
      comparison_tolerance_eur: +$("#tol").value,
    },
    assumptions: {
      short_notice_mode: segValue("modeSeg"), packet_assignment: "level", travel_time_factor: +$("#tt").value,
      linehaul_trim: $("#trim").checked, exploration_level: $("#quick").checked ? 4 : 5,
      improve_seconds: $("#quick").checked ? 0 : 5,
    },
  };
}
function applyControls(c = {}, a = {}) {
  const d = state.meta.controls;
  $("#demand").value = c.demand_scale ?? d.demand_scale;
  setSeg("hubSeg", c.hub_mode ?? "ALL_ACTIVE");
  $("#play").checked = c.delivery_day_playground ?? false;
  setSeg("choiceSeg", c.day_choice ?? "best");
  $("#testDay").value = c.test_delivery_day ?? d.test_delivery_day;
  setSeg("objSeg", c.removal_objective ?? "service");
  $("#tol").value = c.comparison_tolerance_eur ?? d.comparison_tolerance_eur;
  setSeg("modeSeg", a.short_notice_mode ?? "R005");
  $("#tt").value = a.travel_time_factor ?? 1;
  syncOutputs();
}
function syncOutputs() {
  $("#demandOut").textContent = (+$("#demand").value).toFixed(1);
  $("#tolOut").textContent = "€" + $("#tol").value;
  $("#ttOut").textContent = "×" + (+$("#tt").value).toFixed(2);
  $("#playOpts").classList.toggle("off", !$("#play").checked);
  $("#modeHint").textContent = segValue("modeSeg") === "R005"
    ? "Every packet arrives one delivery day before its appointment."
    : "Short-notice (1-day lead) packets may arrive 08:00 on the appointment day.";
}

/* ---------------- map ---------------- */
let map, routeLayer, branchLayer, vehicleLayer, editLayer;
function initMap() {
  // Leaflet focuses the map on mousedown; without preventScroll that scrolls .main mid-click and shifts the click position.
  L.Map.Keyboard.prototype._onMouseDown = function () { if (!this._focused) this._map._container.focus({ preventScroll: true }); };
  map = L.map("map", { zoomControl: true, preferCanvas: true }).setView([52.6, 8.4], 7);
  L.tileLayer("https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Light_Gray_Base/MapServer/tile/{z}/{y}/{x}", {
    attribution: "Tiles © Esri — Esri, HERE, Garmin, © OpenStreetMap contributors", maxZoom: 13,
  }).addTo(map);
  routeLayer = L.layerGroup().addTo(map);
  branchLayer = L.layerGroup().addTo(map);
  vehicleLayer = L.layerGroup().addTo(map);
  editLayer = L.layerGroup().addTo(map);
  map.on("click", onMapClick);
  new ResizeObserver(() => map.invalidateSize({ pan: false })).observe($("#map"));
  for (const b of state.meta.branches) coord[b.id] = [b.lat, b.lon];
  for (const h of state.meta.hubs) coord[h.id] = [h.lat, h.lon];
  const bounds = L.latLngBounds(Object.values(coord));
  map.fitBounds(bounds.pad(0.04));
  $("#legend").innerHTML = `
    <div><i style="background:${COLORS.EDC_Start_Hub}"></i>EDC tours</div>
    <div><i style="background:${COLORS.HUB_02}"></i>HUB_02 tours</div>
    <div><i style="background:${COLORS.HUB_01}"></i>HUB_01 tours</div>
    <div><i style="background:var(--lh);height:3px;border-top:1px dashed #fff"></i>Linehaul to hub</div>
    <div><b class="dot" style="background:#3b4348"></b>Truck access · <b class="dot" style="background:#9aa3a7"></b>van only</div>
    <div><b class="dot" style="background:#fff;box-shadow:0 0 0 2px var(--bad)"></b>Delivery day removed</div>
    <div><b class="dot" style="background:#9aa3a7;box-shadow:0 0 0 2px #6a35c9"></b>Test point · <b class="dot" style="background:#9aa3a7;box-shadow:0 0 0 2px #c98500"></b>changed</div>`;
}

function drawBranches() {
  branchLayer.clearLayers();
  const res = state.res;
  for (const b of draftBranches()) {
    const info = res?.branches[b.id] || {};
    const removed = !!info.removed, st = b.status, out = st === "removed";
    const ring = st === "added" ? "#6a35c9" : (st === "moved" || st === "edited") ? "#c98500" : out ? "#80878a" : removed ? "#d03b3b" : "#ffffff";
    const m = L.circleMarker([b.lat, b.lon], {
      radius: 3 + Math.sqrt(Math.max(b.vol, 0.01)) * 2.2, weight: (st && !out) || removed ? 3 : out ? 2 : 1, color: ring,
      dashArray: out ? "3 3" : null, fillColor: b.truck ? "#3b4348" : "#9aa3a7", fillOpacity: out ? 0.15 : 0.95,
    });
    const units = info.units ? info.units[state.day] : 0;
    m.bindTooltip(`<b>${esc(b.id)}</b>${st ? ` · <i>${st}</i>` : ""} · ${fmt(b.vol, 2)} u/week<br>${info.units ? `${state.day}: ${fmt(units, 2)} u delivered` : "not in the last run"}${removed ? `<br><b>${info.removed} removed</b>` : ""}`);
    m.on("click", (e) => { L.DomEvent.stopPropagation(e); onPointClick("branch", b.id, e); });
    m.addTo(branchLayer);
  }
  for (const h of draftHubs()) {
    const ring = h.status ? "#c98500" : "#13181b";
    L.marker([h.lat, h.lon], {
      icon: L.divIcon({ className: "", html: `<div style="width:16px;height:16px;transform:rotate(45deg);background:${h.edc ? "#13181b" : "#fff"};border:3px solid ${ring};cursor:pointer"></div>`, iconSize: [16, 16], iconAnchor: [8, 8] }),
      keyboard: true, title: `${h.edc ? "EDC" : h.id}: click to move or change`,
    }).bindTooltip((h.edc ? "EDC (source)" : h.id) + (h.status ? ` · ${h.status}` : ""), { permanent: true, direction: "right", offset: [10, 0] })
      .on("click", (e) => { L.DomEvent.stopPropagation(e); onPointClick("hub", h.id, e); }).addTo(branchLayer);
  }
}

function tourColor(t) { return t.kind === "LINEHAUL" ? "#13181b" : (COLORS[t.origin] || "#777"); }
function dayTours() { return (state.res?.tours || []).filter((t) => t.day === state.day); }

function straightPath(t) { return t.stops.filter((s) => s.kind !== "BREAK").map((s) => coord[s.node]); }

function drawRoutes() {
  routeLayer.clearLayers();
  const changedOnly = $("#changedOnly").checked;
  for (const t of dayTours()) {
    const path = state.geo.get(geoKey(t))?.path || straightPath(t);
    const faded = (changedOnly && !t.changed && t.kind === "LASTMILE") || (state.sel && state.sel !== t.id);
    const line = L.polyline(path, {
      color: tourColor(t), weight: state.sel === t.id ? 6 : (t.kind === "LINEHAUL" ? 4 : (t.changed ? 4 : 2.6)),
      opacity: faded ? 0.15 : 0.9, dashArray: t.kind === "LINEHAUL" ? "8 6" : null,
    });
    line.bindTooltip(`${t.id} · ${t.vehicle} · ${t.stops_n} stops · ${fmt(t.units, 2)} u · ${fmt(t.km)} km · €${fmt(t.cost)}`, { sticky: true });
    line.on("click", (e) => { L.DomEvent.stopPropagation(e); if (state.mode) onMapClick(e); else selectTour(t.id); });
    line.addTo(routeLayer);
  }
  updateVehicles();
}

const geoNodes = (t) => t.stops.filter((s) => s.kind !== "BREAK").map((s) => s.node);
const geoKey = (t) => geoNodes(t).map((n) => `${n}@${coord[n][0].toFixed(5)},${coord[n][1].toFixed(5)}`).join(">");
let geoQueue = Promise.resolve();
function dedupeNodes(nodes) {
  const idx = [];
  for (const n of nodes) if (!idx.length || idx[idx.length - 1] !== n) idx.push(n);
  return idx;
}
async function sha16(text) {
  const buf = await crypto.subtle.digest("SHA-1", new TextEncoder().encode(text));
  return [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("").slice(0, 16);
}
async function staticGeometry(nodes) {
  const text = JSON.stringify(dedupeNodes(nodes)).replace(/,/g, ", ");
  const r = await fetch(`/static/geom/${await sha16(text)}.json`);
  return r.ok ? r.json() : null;
}
function loadGeometry() {
  if (!$("#roadGeo").checked || !state.meta.geometry) return;
  const todo = dayTours().filter((t) => !state.geo.has(geoKey(t)));
  for (const t of todo) {
    const k = geoKey(t);
    state.geo.set(k, null);
    const nodes = geoNodes(t), points = nodes.map((n) => coord[n]);
    geoQueue = geoQueue.then(async () => {
      let g = null;
      if (state.api) {
        try {
          const r = await fetch("/api/geometry", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ nodes, points }) });
          if (r.ok) g = await r.json();
        } catch (_) { /* published site has no solver; cached geometry is next */ }
      }
      if (!g || !g.road) g = await staticGeometry(nodes);
      state.geo.set(k, g && g.road ? g : null);
      if (t.day === state.day) drawRoutesThrottled();
    }).catch(() => state.geo.delete(k));
  }
}
let drawTimer = null;
function drawRoutesThrottled() { clearTimeout(drawTimer); drawTimer = setTimeout(drawRoutes, 250); }

/* ---------------- night replay ---------------- */
function pathWithStops(t) {
  // Map each non-break stop onto the drawn path so vehicles move along the road geometry.
  const path = state.geo.get(geoKey(t))?.path || straightPath(t);
  const stops = t.stops.filter((s) => s.kind !== "BREAK");
  const idx = [];
  let from = 0;
  for (let i = 0; i < stops.length; i++) {
    const p = coord[stops[i].node];
    if (i === stops.length - 1) { idx.push(path.length - 1); break; }
    let best = from, bd = Infinity;
    for (let j = from; j < path.length; j++) {
      const d = (path[j][0] - p[0]) ** 2 + (path[j][1] - p[1]) ** 2;
      if (d < bd) { bd = d; best = j; }
      if (bd < 1e-8) break;
    }
    idx.push(best); from = best;
  }
  return { path, stops, idx };
}
function along(path, i0, i1, f) {
  if (i1 <= i0) return path[i0];
  let total = 0; const seg = [];
  for (let j = i0; j < i1; j++) { const d = Math.hypot(path[j + 1][0] - path[j][0], path[j + 1][1] - path[j][1]); seg.push(d); total += d; }
  let target = total * f;
  for (let j = 0; j < seg.length; j++) {
    if (target <= seg[j]) { const g = seg[j] ? target / seg[j] : 0; const a = path[i0 + j], b = path[i0 + j + 1]; return [a[0] + (b[0] - a[0]) * g, a[1] + (b[1] - a[1]) * g]; }
    target -= seg[j];
  }
  return path[i1];
}
function position(t, now) {
  const { path, stops, idx } = pathWithStops(t);
  if (now < stops[0].t1 || now > stops[stops.length - 1].t0) return null;
  // breaks: freeze between arrival and departure of the break row
  for (const s of t.stops) if (s.kind === "BREAK" && now >= s.t0 && now <= s.t1) return { pause: true, ...posBetween(now, s.t0) };
  return posBetween(now);
  function posBetween(tt) {
    for (let i = 0; i < stops.length - 1; i++) {
      const a = stops[i], b = stops[i + 1];
      if (tt >= a.t0 && tt <= a.t1) return { ll: coord[a.node] };
      if (tt > a.t1 && tt < b.t0) {
        const brk = t.stops.filter((s) => s.kind === "BREAK" && s.t0 >= a.t1 && s.t1 <= b.t0).reduce((x, s) => x + (Math.min(tt, s.t1) > s.t0 ? Math.min(tt, s.t1) - s.t0 : 0), 0);
        const brkAll = t.stops.filter((s) => s.kind === "BREAK" && s.t0 >= a.t1 && s.t1 <= b.t0).reduce((x, s) => x + (s.t1 - s.t0), 0);
        const f = Math.min(1, Math.max(0, (tt - a.t1 - brk) / Math.max(1e-6, b.t0 - a.t1 - brkAll)));
        return { ll: along(path, idx[i], idx[i + 1], f) };
      }
    }
    return { ll: coord[stops[stops.length - 1].node] };
  }
}
const ACT = { drive: "driving", break: "on break", wait: "waiting for the delivery window", unload: "unloading", idle: "", waiting: "", returned: "" };
function updateVehicles() {
  vehicleLayer.clearLayers();
  const now = +$("#clock").value;
  $("#clockOut").textContent = `${hhmm(now)} · ${now < 360 ? "evening before " + state.day : state.day}`;
  if (!state.res) return;
  // Needs the per-leg data and rules from the current server; an older server still gets the plain replay.
  const live = state.meta.rules && dayTours().every((t) => t.legs) ? liveRules(now) : null, R = state.meta.rules;
  for (const t of dayTours()) {
    const p = position(t, now);
    if (!p) continue;
    if (!live) { L.circleMarker(p.ll, { radius: t.vehicle === "TRUCK" ? 8 : 6, color: "#fff", weight: 2, fillColor: tourColor(t), fillOpacity: 1 }).bindTooltip(t.id).addTo(vehicleLayer); continue; }
    const s = live.st.get(t.id), f = live.flag[t.id];
    L.circleMarker(p.ll, { radius: t.vehicle === "TRUCK" ? 8 : 6, color: f === "bad" ? "#d03b3b" : f === "near" ? "#f0a400" : "#fff",
      weight: f ? 3 : 2, fillColor: tourColor(t), fillOpacity: 1 })
      .bindTooltip(`<b>${t.id}</b>${ACT[s.act] ? " · " + ACT[s.act] : ""}<br>driving ${fmt(s.cont)}/${R.max_continuous_drive} min in a row · ${fmt(s.drive)}/${R.max_daily_drive} min today${s.loadTxt ? `<br>load ${s.loadTxt} (${fmt(s.load * 100)}%)` : ""}`)
      .on("click", () => selectTour(t.id)).addTo(vehicleLayer);
  }
  if (!$("#rules").hidden) {
    if (live) updateRulesPanel(live, now);
    else $("#rulesFoot").textContent = "Restart server.py to enable the live rule check.";
  }
}
let raf = null, lastTs = 0;
function togglePlay() {
  state.playing = !state.playing;
  $("#playBtn").textContent = state.playing ? "❚❚" : "▶";
  $("#playBtn").setAttribute("aria-label", state.playing ? "Pause night replay" : "Play night replay");
  if (state.playing) setRulesPanel(true);                    // the live rule check follows the replay
  if (state.playing) { if (+$("#clock").value >= 960) $("#clock").value = 120; lastTs = 0; raf = requestAnimationFrame(tick); }
  else cancelAnimationFrame(raf);
}
function tick(ts) {
  if (!state.playing) return;
  if (lastTs) { const c = $("#clock"); const v = +c.value + (ts - lastTs) / 1000 * 40; c.value = Math.min(960, v); updateVehicles(); if (v >= 960) { togglePlay(); return; } }
  lastTs = ts; raf = requestAnimationFrame(tick);
}

/* ---------------- live rule check (follows the night replay clock) ---------------- */
// Replay time t = minutes after 18:00 on the evening before the delivery day (120 = 20:00, 840 = 08:00).
const segCache = new WeakMap();
/** A tour as a sequence of drive / break / wait / unload segments, rebuilt from its stops and leg driving minutes. */
function timeline(t) {
  if (segCache.has(t)) return segCache.get(t);
  const S = t.stops.filter((s) => s.kind !== "BREAK"), B = t.stops.filter((s) => s.kind === "BREAK"), segs = [];
  for (let i = 0; i < S.length - 1; i++) {
    const a = S[i].t1, b = S[i + 1].t0, leg = t.legs?.[i] || [b - a, 0, 0];
    let cur = a, rem = leg[0];
    for (const x of B.filter((x) => x.t0 >= a - 0.05 && x.t1 <= b + 0.05)) {
      if (x.t0 > cur) { segs.push({ k: "drive", a: cur, b: x.t0, leg: i }); rem -= x.t0 - cur; }
      segs.push({ k: "break", a: x.t0, b: x.t1, leg: i }); cur = x.t1;
    }
    const end = Math.min(b, cur + Math.max(0, rem));
    if (end > cur) segs.push({ k: "drive", a: cur, b: end, leg: i });
    if (b > end + 0.05) segs.push({ k: "wait", a: end, b, leg: i });
    if (S[i + 1].t1 > S[i + 1].t0) segs.push({ k: "unload", a: S[i + 1].t0, b: S[i + 1].t1, leg: i });
  }
  const out = { segs, S, start: S[0].t1, end: S[S.length - 1].t0 };
  segCache.set(t, out);
  return out;
}
function tourState(t, now) {
  const T = timeline(t), brk = state.meta.rules.break_duration;
  let drive = 0, cont = 0, maxCont = 0, act = now < T.start ? "waiting" : now >= T.end ? "returned" : "idle", leg = -1;
  for (const s of T.segs) {
    if (s.a >= now) break;
    const dur = Math.min(now, s.b) - s.a;
    if (s.k === "drive") { drive += dur; cont += dur; maxCont = Math.max(maxCont, cont); }
    else if ((s.k === "break" && now >= s.b) || (s.k === "wait" && dur >= brk - 1e-6)) cont = 0;
    if (now < s.b) { act = s.k; leg = s.leg; }
  }
  if (act === "idle" && T.segs.length) { act = "drive"; leg = 0; }     // exactly at departure: loaded, leaving
  const l = leg >= 0 ? t.legs?.[leg] : null;
  const load = l ? (t.slot ? l[2] : l[1]) / t.cap : 0;
  return { act, drive, cont, maxCont, load, loadTxt: l ? (t.slot ? `${l[2]}/${t.cap} slots` : `${fmt(l[1], 2)}/${t.cap} u`) : "" };
}
const RULES = [
  ["ready", "R001", "Freight readiness", "EDC tours may not leave before the freight is ready (default_edc_ready_time, 20:00). Hub tours may not leave before the linehaul has been unloaded and transferred (transfer_minutes)."],
  ["cap", "CAP", "Vehicle capacity", "Load on board never exceeds capacity: VAN in volume units, TRUCK in Supplainer slots. The bar shows the fullest vehicle on the road right now."],
  ["cont", "R009/R010", "Driving & breaks", "A driver may drive at most max_continuous_drive minutes in a row, then needs a break of break_duration minutes (waiting that long also counts). The bar shows the longest current stretch."],
  ["daily", "R011", "Daily driving limit", "Total driving per tour, return leg included, stays within max_daily_drive minutes. The bar shows the tour that has driven the most so far."],
  ["dwell", "R008", "Unload dwell", "Every charged stop (branch delivery or hub unload) takes unload_minutes."],
  ["cutoff", "R003", "Branch arrival by 08:00", "Glass must reach the branch by branch_delivery_cutoff (08:00) on the delivery day. The bar shows deliveries made so far."],
  ["truck", "ACCESS", "Truck access", "A TRUCK may only deliver to branches with truck_access = True."],
  ["ret", "R012", "Return to origin", "Every tour ends back at the EDC or hub it started from."],
  ["staff", "R013", "One driver per vehicle", "No double staffing: each vehicle on the road has exactly one driver, which is why the break rule applies."],
];
const LABEL = { ok: "OK", near: "Tight", bad: "Violated", idle: "Waiting", note: "Info" };   // not "info": that class is the ⓘ button
function liveRules(now) {
  const R = state.meta.rules, tours = dayTours(), cutT = R.branch_delivery_cutoff + 360, readyT = R.default_edc_ready_time - 1080;
  const net = state.res.network || state.meta, truckOk = {}, transfer = {};
  for (const b of net.branches) truckOk[b.id] = b.truck;
  for (const h of net.hubs) transfer[h.id] = h.transfer;
  const hubReady = {};
  for (const t of tours) if (t.kind === "LINEHAUL") for (const s of t.stops) if (s.kind === "HUB_UNLOAD") hubReady[s.node] = Math.max(hubReady[s.node] ?? -1e9, s.t1 + (transfer[s.node] || 0));
  const st = new Map(tours.map((t) => [t.id, tourState(t, now)]));
  const on = tours.filter((t) => !["waiting", "returned"].includes(st.get(t.id).act));
  const argmax = (arr, f) => arr.reduce((m, x) => (m === null || f(x) > f(m) ? x : m), null);
  const rows = {}, flag = {};                       // flag: tour id -> "near" | "bad" (vehicle marker ring)
  const mark = (id, lvl) => { if (flag[id] !== "bad") flag[id] = lvl; };
  // R001 + hub transfer timing
  const dep = tours.filter((t) => timeline(t).start <= now);
  const early = dep.filter((t) => { const s = timeline(t).start; return t.origin in hubReady && t.kind === "LASTMILE" ? s < hubReady[t.origin] - 0.5 : s < readyT - 0.5; });
  early.forEach((t) => mark(t.id, "bad"));
  rows.ready = { s: early.length ? "bad" : dep.length ? "ok" : "idle", v: `${dep.length}/${tours.length} tours departed${early.length ? ` · ${early.length} too early` : ""}`, p: dep.length / Math.max(1, tours.length), who: early[0]?.id };
  // capacity
  const full = argmax(on, (t) => st.get(t.id).load), fl = full ? st.get(full.id).load : 0;
  on.forEach((t) => { const x = st.get(t.id).load; if (x > 1 + 1e-6) mark(t.id, "bad"); });
  rows.cap = { s: !full ? "idle" : fl > 1 + 1e-6 ? "bad" : fl >= 0.95 ? "near" : "ok", v: full ? `fullest ${fmt(fl * 100)}% (${st.get(full.id).loadTxt})` : "no vehicle on the road", p: fl, who: full?.id };
  // R009/R010
  const maxc = R.max_continuous_drive, lc = argmax(on, (t) => st.get(t.id).cont), cv = lc ? st.get(lc.id).cont : 0;
  const brokeC = tours.filter((t) => st.get(t.id).maxCont > maxc + 0.1), onBreak = on.filter((t) => st.get(t.id).act === "break").length;
  brokeC.forEach((t) => mark(t.id, "bad"));
  on.forEach((t) => { if (st.get(t.id).cont >= 0.9 * maxc) mark(t.id, "near"); });
  rows.cont = { s: brokeC.length ? "bad" : !lc ? "idle" : cv >= 0.9 * maxc ? "near" : "ok", v: lc ? `${fmt(cv)} / ${maxc} min in a row · ${onBreak} on break` : `limit ${maxc} min, then ${R.break_duration} min break`, p: cv / maxc, who: brokeC[0]?.id || lc?.id };
  // R011
  const maxd = R.max_daily_drive, ld = argmax(dep, (t) => st.get(t.id).drive), dv = ld ? st.get(ld.id).drive : 0;
  const brokeD = dep.filter((t) => st.get(t.id).drive > maxd + 0.1);
  brokeD.forEach((t) => mark(t.id, "bad"));
  on.forEach((t) => { if (st.get(t.id).drive >= 0.9 * maxd) mark(t.id, "near"); });
  rows.daily = { s: brokeD.length ? "bad" : !ld ? "idle" : dv >= 0.9 * maxd ? "near" : "ok", v: ld ? `most driving ${fmt(dv)} / ${maxd} min` : `limit ${maxd} min per tour`, p: dv / maxd, who: brokeD[0]?.id || ld?.id };
  // R008, R003, truck access (over stops reached so far)
  let reached = 0, total = 0, late = [], badDwell = [], badTruck = [], unloading = 0, lastArr = null;
  for (const t of tours) {
    if (st.get(t.id).act === "unload") unloading++;
    for (const s of t.stops) {
      if (s.kind !== "DELIVERY" && s.kind !== "HUB_UNLOAD") continue;
      if (s.kind === "DELIVERY") total++;
      if (s.t0 > now) continue;
      if (now >= s.t1 && s.t1 - s.t0 < R.unload_minutes - 0.15) badDwell.push(t.id);
      if (s.kind !== "DELIVERY") continue;
      reached++; lastArr = Math.max(lastArr ?? -1e9, s.t0);
      if (s.t0 > cutT + 0.05) late.push(t);
      if (t.vehicle === "TRUCK" && truckOk[s.node] === false) badTruck.push(t.id);
    }
  }
  [...badDwell, ...badTruck].forEach((id) => mark(id, "bad"));
  late.forEach((t) => mark(t.id, "bad"));
  rows.dwell = { s: badDwell.length ? "bad" : reached || unloading ? "ok" : "idle", v: `${unloading} unloading now · ${R.unload_minutes} min per stop`, who: badDwell[0] };
  rows.cutoff = { s: late.length ? "bad" : reached ? "ok" : "idle", p: reached / Math.max(1, total), who: late[0]?.id,
    v: `${reached}/${total} deliveries made${late.length ? ` · ${late.length} late${late.every((t) => t.late) ? " (reported)" : ""}` : ""}${lastArr !== null ? ` · last ${hhmm(lastArr)}` : ""}` };
  rows.truck = { s: badTruck.length ? "bad" : reached ? "ok" : "idle", v: `${badTruck.length} truck stops at van-only branches`, who: badTruck[0] };
  // R012
  const back = tours.filter((t) => st.get(t.id).act === "returned").length;
  const wrong = tours.filter((t) => { const S = timeline(t).S; return S[S.length - 1].node !== t.origin; });
  const later = tours.filter((t) => timeline(t).end > 960).length;
  rows.ret = { s: wrong.length ? "bad" : back ? "ok" : "idle", p: back / Math.max(1, tours.length), who: wrong[0]?.id,
    v: `${back}/${tours.length} back at origin${later ? ` · ${later} return after ${hhmm(960)}` : ""}` };
  rows.staff = { s: on.length ? "note" : "idle", v: `${on.length} vehicles on the road · ${on.length} drivers` };
  return { rows, flag, st };
}
function buildRulesPanel() {
  $("#rulesBody").innerHTML = RULES.map(([k, id, name, tip]) => `<div class="rule idle" id="rule-${k}">
      <div class="rt"><span class="rid">${id}</span><span class="rn">${name}</span>
        <button type="button" class="info" data-tip="${esc(tip)}" aria-label="About ${esc(name)}">i</button><span class="rs">Waiting</span></div>
      <div class="rv"><span class="txt"></span> <button type="button" class="linkbtn who" hidden></button></div>
      ${["dwell", "truck", "staff"].includes(k) ? "" : '<div class="bar"><i></i></div>'}</div>`).join("");
  document.querySelectorAll("#rulesBody .who").forEach((b) => b.addEventListener("click", () => { if (state.sel !== b.dataset.id) selectTour(b.dataset.id); }));
}
function updateRulesPanel(live, now) {
  $("#rulesClock").textContent = `${state.day} · ${hhmm(now)}`;
  let bad = 0;
  for (const [k] of RULES) {
    const r = live.rows[k], el = $("#rule-" + k);
    if (r.s === "bad") bad++;
    if (el.dataset.s !== r.s) { el.className = "rule " + r.s; el.dataset.s = r.s; el.querySelector(".rs").textContent = LABEL[r.s]; }
    el.querySelector(".txt").textContent = r.v;
    const who = el.querySelector(".who");
    who.hidden = !r.who; if (r.who && who.dataset.id !== r.who) { who.dataset.id = r.who; who.textContent = r.who; }
    const bar = el.querySelector(".bar i");
    if (bar) bar.style.width = Math.min(100, Math.max(0, (r.p || 0) * 100)) + "%";
  }
  const checks = state.res.checks, fails = checks.filter((c) => c.status === "FAIL").length;
  $("#rulesFoot").innerHTML = `${bad ? `<b class="bad">${bad} rule${bad > 1 ? "s" : ""} violated right now</b>` : '<span class="ok">No rule violated so far tonight</span>'}
    · whole-week checker ${checks.length - fails}/${checks.length} <button type="button" class="linkbtn" id="toChecker">details</button>`;
  $("#toChecker").onclick = () => { state.tab = "checks"; renderTab(); $(".tabs").scrollIntoView({ behavior: "smooth", block: "start" }); };
}
function setRulesPanel(on) { $("#rulesOn").checked = on; $("#rules").hidden = !on; if (on && state.res) updateVehicles(); }

/* ---------------- KPIs ---------------- */
function kpis() {
  const s = state.res.summary, b = state.res.baseline, base = state.res.is_baseline;
  const vs = state.res.reference === "original network" ? "vs original network" : "vs baseline";
  const items = [
    ["Modelled cost / week", "modeled_cost_eur", (v) => "€" + fmt(v), true],
    ["Units delivered", "units_delivered", (v) => fmt(v, 1), false],
    ["via hubs", "units_via_hubs", (v) => fmt(v, 1), null],
    ["Distance", "distance_km", (v) => fmt(v) + " km", true],
    ["Tours", "tour_count", (v) => fmt(v), true],
    ["Vans (peak day)", "vans_required_peak_day", (v) => fmt(v), true],
    ["On time", "on_time_share", (v) => fmt(v * 100, 1) + "%", false],
    ["Affected volume", "affected_volume", (v) => `${fmt(v, 2)} u`, true],
    ["Added wait", "average_added_wait_days", (v) => `${fmt(v, 2)} d`, true],
  ];
  $("#kpis").innerHTML = items.map(([l, k, f, lowerBetter]) => {
    const v = s[k], d = v - b[k];
    let cls = "", txt = "baseline";
    if (!base) {
      txt = (d > 0 ? "+" : "") + (Math.abs(d) < 1 && k !== "tour_count" ? fmt(d, k === "on_time_share" ? 4 : 2) : fmt(d)) + " " + vs;
      if (lowerBetter !== null && Math.abs(d) > 1e-9) cls = (d < 0) === lowerBetter ? "good" : "bad";
      if (k === "modeled_cost_eur" && b[k]) txt += ` (${(d / b[k] * 100).toFixed(1)}%)`;
    }
    return `<div class="kpi" tabindex="0" data-tip="${esc(KPI_TIPS[k] || "")}"><span class="l">${l}</span><span class="v">${f(v)}</span><span class="d ${cls}">${txt}</span></div>`;
  }).join("");
}

/* ---------------- drawer ---------------- */
function tourList() {
  if (state.editing) { state.editing = null; editLayer.clearLayers(); drawBranches(); }
  const ts = dayTours().slice().sort((a, b) => (a.kind > b.kind ? -1 : a.kind < b.kind ? 1 : b.cost - a.cost));
  const lm = ts.filter((t) => t.kind === "LASTMILE");
  const dp = state.res.day_plans.find((d) => d.delivery_day === state.day) || {};
  $("#drawer").innerHTML = `<div class="head"><h2>${state.day} · ${lm.length} delivery tours</h2>
    <span class="muted">${fmt(dp.units_delivered, 1)} units delivered · hubs: ${esc(dp.hubs_used)} · €${fmt(dp.cost_eur)}</span>
    ${dp.optimisation_note ? `<span class="tag" style="margin:0;align-self:flex-start">${esc(dp.optimisation_note)}</span>` : ""}</div>` +
    ts.map((t) => `<div class="tour ${state.sel === t.id ? "sel" : ""}" data-id="${t.id}">
      <span class="bar" style="background:${tourColor(t)}"></span>
      <div><div class="t">${t.id}${t.changed ? '<span class="tag chg">changed</span>' : ""}${t.late ? '<span class="tag late">late</span>' : ""}</div>
      <div class="m">${t.vehicle} · ${t.stops_n} stop${t.stops_n === 1 ? "" : "s"} · ${fmt(t.units, 2)} u · ${fmt(t.km)} km · ${fmt(t.util * 100)}% full</div></div>
      <div class="c">€${fmt(t.cost)}</div></div>`).join("");
  document.querySelectorAll(".tour").forEach((el) => el.addEventListener("click", () => selectTour(el.dataset.id)));
}
function selectTour(id) {
  if (state.editing) { state.editing = null; editLayer.clearLayers(); drawBranches(); }
  state.sel = state.sel === id ? null : id;
  drawRoutes();
  if (!state.sel) return tourList();
  const t = state.res.tours.find((x) => x.id === id);
  const W = 340, x = (v) => 10 + (Math.min(Math.max(v, 120), 960) - 120) / 840 * (W - 20);
  const segs = [];
  for (let i = 0; i < t.stops.length - 1; i++) segs.push(`<line x1="${x(t.stops[i].t1)}" x2="${x(t.stops[i + 1].t0)}" y1="22" y2="22" stroke="${tourColor(t)}" stroke-width="4"/>`);
  const marks = t.stops.map((s) => s.kind === "BREAK"
    ? `<rect x="${x(s.t0)}" y="14" width="${Math.max(2, x(s.t1) - x(s.t0))}" height="16" fill="#c98500"/>`
    : `<rect x="${x(s.t0) - 1}" y="12" width="${Math.max(3, x(s.t1) - x(s.t0))}" height="20" fill="#13181b"/>`).join("");
  const ticks = [120, 240, 360, 480, 600, 720, 840, 960].map((v) => `<text x="${x(v)}" y="48" font-size="9" text-anchor="middle" fill="#80878a">${hhmm(v)}</text>`).join("");
  $("#drawer").innerHTML = `<div class="head"><button class="back" id="back">← all ${state.day} tours</button><h2>${t.id}</h2>
    <span class="muted">${t.vehicle} from ${t.origin} · ${t.stops_n} charged stops · ${fmt(t.units, 2)} units · ${fmt(t.km, 1)} km · ${fmt(t.drive)} min driving · €${fmt(t.cost, 2)}</span></div>
    <div class="detail"><svg viewBox="0 0 ${W} 54" width="100%" role="img" aria-label="Tour timeline">
      <line x1="${x(840)}" x2="${x(840)}" y1="4" y2="36" stroke="#d03b3b" stroke-dasharray="3 2"/><text x="${x(840) + 3}" y="9" font-size="9" fill="#d03b3b">08:00 cutoff</text>
      ${segs.join("")}${marks}${ticks}</svg>
      <table><thead><tr><th>#</th><th>Stop</th><th>Arrive</th><th>Leave</th><th style="text-align:right">Units</th></tr></thead><tbody>
      ${t.stops.map((s, i) => `<tr><td>${i + 1}</td><td>${s.kind === "BREAK" ? "<i>45-min break</i>" : esc(s.node)}${s.kind === "HUB_UNLOAD" ? " (hub)" : ""}</td><td class="mono">${s.arr}</td><td class="mono">${s.dep}</td><td class="n">${s.units ? fmt(s.units, 3) : ""}</td></tr>`).join("")}
      </tbody></table></div>`;
  $("#back").addEventListener("click", () => selectTour(id));
  const pts = straightPath(t);
  map.fitBounds(L.latLngBounds(pts).pad(0.25));
}
function showBranch(id) {
  const b = draftBranches().find((x) => x.id === id), info = state.res?.branches[id];
  if (!b) return;
  if (!info || b.status) return showEditor("branch", id);      // not solved yet, or has pending changes
  if (state.editing) { state.editing = null; editLayer.clearLayers(); drawBranches(); }
  const visits = state.res.tours.filter((t) => t.stops.some((s) => s.node === id));
  $("#drawer").innerHTML = `<div class="head"><button class="back" id="back">← tours</button><h2>${esc(id)}</h2>
    <span class="muted">${fmt(b.vol, 2)} units/week · ${b.truck ? "truck access" : "van only"} · ${b.eligible ? "may drop one weekday" : "keeps all delivery days"}</span>
    <button type="button" class="btn line" id="editPt" style="align-self:flex-start;margin-top:4px">Move or change this branch</button></div>
    <div class="detail"><table><thead><tr><th>Day</th><th style="text-align:right">Units</th><th>Tour</th><th>Arrival</th></tr></thead><tbody>
    ${DAYS.map((d) => { const t = visits.find((v) => v.day === d && v.kind === "LASTMILE"); const s = t?.stops.find((x) => x.node === id);
      return `<tr><td>${d}${info.removed === d ? ' <span class="tag late">removed</span>' : ""}</td><td class="n">${fmt(info.units[d], 3)}</td><td class="mono">${t ? t.id : "–"}</td><td class="mono">${s ? s.arr : ""}</td></tr>`; }).join("")}
    </tbody></table>
    <p><b>Decision:</b> ${esc(info.reason)}</p>
    ${info.affected ? `<p><b>Affected:</b> ${fmt(info.affected, 4)} units moved to a later appointment (${fmt(info.wait, 4)} unit-days).</p>` : ""}</div>`;
  $("#back").addEventListener("click", tourList);
  $("#editPt").addEventListener("click", () => showEditor("branch", id));
  map.panTo([b.lat, b.lon]);
}

/* ---------------- tabs ---------------- */
const TABS = [
  ["decisions", "Delivery-day decisions"], ["days", "Day plans & units"], ["unserved", "Late & unserved"],
  ["checks", "Checker"], ["compare", "Compare with baseline"], ["edits", "Point edits"], ["assumptions", "Assumptions"],
];
function table(cols, rows) {
  return `<table><thead><tr>${cols.map((c) => `<th${c[2] ? ' style="text-align:right"' : ""}>${c[1]}</th>`).join("")}</tr></thead><tbody>${rows.map((r) => `<tr>${cols.map((c) => `<td${c[2] ? ' class="n"' : ""}>${c[2] ? c[2](r[c[0]]) : esc(r[c[0]])}</td>`).join("")}</tr>`).join("")}</tbody></table>`;
}
function renderTab() {
  const r = state.res;
  $("#tabbar").innerHTML = TABS.map(([k, l]) => `<button role="tab" aria-selected="${state.tab === k}" data-k="${k}">${l}</button>`).join("");
  document.querySelectorAll("#tabbar button").forEach((b) => b.addEventListener("click", () => { state.tab = b.dataset.k; renderTab(); }));
  let html = "";
  if (state.tab === "decisions") {
    const rows = Object.entries(r.branches).filter(([, v]) => v.removed || /best saving|Kept: removing/.test(v.reason)).map(([id, v]) => ({ id, ...v }));
    html = rows.length ? table([["id", "Branch"], ["removed", "Removed"], ["affected", "Affected u", (v) => fmt(v, 4)], ["wait", "Unit-days", (v) => fmt(v, 4)], ["reason", "Reason"]], rows)
      : `<p class="muted" style="padding:12px">Turn on the delivery-day playground to see which eligible branches drop a weekday and why.</p>`;
  } else if (state.tab === "days") {
    const hubCols = Object.keys(r.day_plans[0] || {}).filter((k) => k.startsWith("units_via_")).map((k) => [k, k.replace("units_via_", "via "), (v) => fmt(v, 1)]);
    html = table([["delivery_day", "Day"], ["hubs_used", "Hubs"], ["units_delivered", "Units", (v) => fmt(v, 1)], ["units_from_edc", "from EDC", (v) => fmt(v, 1)], ...hubCols,
      ["linehaul_trucks", "LH trucks", (v) => fmt(v)], ["lastmile_tours", "Tours", (v) => fmt(v)], ["vans", "Vans", (v) => fmt(v)], ["cost_eur", "Cost €", (v) => fmt(v)], ["method", "Method"], ["optimisation_note", "Optimisation"]], r.day_plans);
  } else if (state.tab === "unserved") {
    html = r.unserved.length ? table([["delivery_day", "Day"], ["branch_id", "Branch"], ["status", "Status"], ["volume", "Units", (v) => fmt(v, 3)], ["reason", "Reason"]], r.unserved)
      : `<p class="ok" style="padding:12px">Every unit is delivered on time.</p>`;
  } else if (state.tab === "checks") {
    html = table([["check", "Rule"], ["status", "Status"], ["violations", "Violations", (v) => fmt(v)], ["detail", "Detail"]], r.checks);
  } else if (state.tab === "compare") {
    const keys = ["modeled_cost_eur", "distance_cost_eur", "stop_cost_eur", "linehaul_cost_eur", "units_delivered", "units_via_hubs", "units_from_edc_direct", "linehaul_truck_trips", "distance_km", "empty_km", "tour_count", "average_leg_utilization", "on_time_share", "late_volume", "unserved_volume", "affected_volume", "average_added_wait_days", "removed_delivery_days", "vans_required_peak_day", "runtime_seconds"];
    const refName = r.reference === "original network" ? "Original network" : "Baseline";
    html = table([["k", "KPI"], ["b", refName, (v) => typeof v === "number" ? fmt(v, 2) : esc(v)], ["s", "Scenario", (v) => typeof v === "number" ? fmt(v, 2) : esc(v)], ["d", "Δ", (v) => v == null ? "" : (v > 0 ? "+" : "") + fmt(v, 2)]],
      keys.map((k) => ({ k, b: r.baseline[k], s: r.summary[k], d: typeof r.summary[k] === "number" ? r.summary[k] - r.baseline[k] : null })));
  } else if (state.tab === "edits") {
    html = r.edits?.length ? table([["point", "Point"], ["type", "Type"], ["change", "Change"], ["detail", "Detail"]], r.edits)
      : `<p class="muted" style="padding:12px">This run uses the data-pack network as supplied. Use <b>Network points</b> in the side panel to add test branches or move and change branches and hubs.</p>`;
  } else {
    html = table([["parameter", "Parameter"], ["value", "Value"], ["meaning", "Meaning"]], r.assumptions);
  }
  $("#tabbody").innerHTML = html;
}

/* ---------------- network points (add / move / change / remove) ---------------- */
const ID_RE = /^[A-Za-z0-9_-]{1,24}$/;
const near = (a, b) => Math.abs(a - b) < 1e-7;
const metaBranch = (id) => state.meta.branches.find((b) => b.id === id);
const metaHub = (id) => state.meta.hubs.find((h) => h.id === id);
const r5 = (v) => Math.round(v * 1e5) / 1e5;
function km(a, b) {
  const p = Math.PI / 180, h = Math.sin((b[0] - a[0]) * p / 2) ** 2 + Math.cos(a[0] * p) * Math.cos(b[0] * p) * Math.sin((b[1] - a[1]) * p / 2) ** 2;
  return 12742 * Math.asin(Math.sqrt(h));
}
function nearestBranches(lat, lon) {
  return state.meta.branches.map((b) => ({ id: b.id, truck: b.truck, d: km([lat, lon], [b.lat, b.lon]) })).sort((a, b) => a.d - b.d);
}

function branchStatus(id) {
  if (state.draft.removed.has(id)) return "removed";
  const d = state.draft.branches[id];
  if (!d) return "";
  if (d.new) return "added";
  const m = metaBranch(id);
  if (!near(d.lat, m.lat) || !near(d.lon, m.lon)) return "moved";
  return (near(d.vol, m.vol) && d.truck === m.truck && d.eligible === m.eligible && d.days.join() === m.days.join()) ? "" : "edited";
}
function hubStatus(id) {
  const d = state.draft.hubs[id];
  if (!d) return "";
  const m = metaHub(id);
  if (!near(d.lat, m.lat) || !near(d.lon, m.lon)) return "moved";
  return d.transfer === m.transfer ? "" : "edited";
}
function draftBranches() {
  const out = state.meta.branches.map((b) => ({ ...b, ...(state.draft.branches[b.id] || {}), status: branchStatus(b.id) }));
  for (const d of Object.values(state.draft.branches)) if (d.new) out.push({ ...d, status: "added" });
  return out;
}
function draftHubs() { return state.meta.hubs.map((h) => ({ ...h, ...(state.draft.hubs[h.id] || {}), status: hubStatus(h.id) })); }
function draftPoint(kind, id) { return (kind === "hub" ? draftHubs() : draftBranches()).find((p) => p.id === id); }
function ensureDraft(kind, id) {
  if (kind === "hub") {
    if (!state.draft.hubs[id]) { const m = metaHub(id); state.draft.hubs[id] = { id, lat: m.lat, lon: m.lon, transfer: m.transfer }; }
    return state.draft.hubs[id];
  }
  if (!state.draft.branches[id]) { const m = metaBranch(id); state.draft.branches[id] = { id, lat: m.lat, lon: m.lon, vol: m.vol, truck: m.truck, eligible: m.eligible, days: [...m.days] }; }
  return state.draft.branches[id];
}
function prune() {
  for (const id of Object.keys(state.draft.branches)) if (!state.draft.branches[id].new && !branchStatus(id)) delete state.draft.branches[id];
  for (const id of Object.keys(state.draft.hubs)) if (!hubStatus(id)) delete state.draft.hubs[id];
}
/** Edits for the solver: only fields that differ from the data pack, sorted so the payload is stable. */
function editsPayload() {
  prune();
  const branches = [], hubs = [];
  for (const d of Object.values(state.draft.branches)) {
    if (state.draft.removed.has(d.id)) continue;
    if (d.new) {
      branches.push({ id: d.id, new: true, lat: d.lat, lon: d.lon, avg_load_week_syn: d.vol, truck_access: d.truck,
        service_lead_extension_allowed: d.eligible, delivery_days: d.days, template: d.template || "" });
      continue;
    }
    const m = metaBranch(d.id), x = { id: d.id };
    if (!near(d.lat, m.lat) || !near(d.lon, m.lon)) { x.lat = d.lat; x.lon = d.lon; }
    if (!near(d.vol, m.vol)) x.avg_load_week_syn = d.vol;
    if (d.truck !== m.truck) x.truck_access = d.truck;
    if (d.eligible !== m.eligible) x.service_lead_extension_allowed = d.eligible;
    if (d.days.join() !== m.days.join()) x.delivery_days = d.days;
    branches.push(x);
  }
  for (const d of Object.values(state.draft.hubs)) {
    const m = metaHub(d.id), x = { id: d.id };
    if (!near(d.lat, m.lat) || !near(d.lon, m.lon)) { x.lat = d.lat; x.lon = d.lon; }
    if (d.transfer !== m.transfer) x.transfer_minutes = d.transfer;
    hubs.push(x);
  }
  const byId = (a, b) => (a.id < b.id ? -1 : 1);
  return { branches: branches.sort(byId), hubs: hubs.sort(byId), removed: [...state.draft.removed].sort() };
}
const hasEdits = (e) => e.branches.length || e.hubs.length || e.removed.length;

function setMode(m) {
  state.mode = m;
  $(".mapwrap").classList.toggle("placing", !!m);
  $("#addPoint").setAttribute("aria-pressed", String(m === "place"));
  $("#fPick")?.setAttribute("aria-pressed", String(m === "pick"));
  const msg = m === "place" ? "Click the map where the test branch should go."
    : m === "pick" ? `Click the map to set the new position of ${state.editing.id}.` : "";
  $("#pointsHint").textContent = msg ? msg + " Esc cancels." : "Click a branch or hub on the map to move or change it.";
  $("#mapHintText").textContent = msg; $("#mapHint").hidden = !msg;
}
function inArea(lat, lon) {
  const L_ = state.meta.limits;
  return lat >= L_.lat[0] && lat <= L_.lat[1] && lon >= L_.lon[0] && lon <= L_.lon[1];
}
function onMapClick(e) {
  if (!state.mode || e.originalEvent?._gridHandled) return;
  if (e.originalEvent) e.originalEvent._gridHandled = true;      // one click never places two points
  // On a marker Leaflet reports the marker's centre; use the cursor position instead.
  const { lat, lng } = e.originalEvent ? map.mouseEventToLatLng(e.originalEvent) : e.latlng;
  if (!inArea(lat, lng)) { $("#pointsHint").textContent = "That spot is outside the supported area. Pick a spot nearer the network."; return; }
  if (state.mode === "place") addPointAt(lat, lng);
  else if (state.mode === "pick") setPos(lat, lng);
  setMode(null);
}
function addPointAt(lat, lon) {
  const newCount = Object.values(state.draft.branches).filter((d) => d.new).length;
  if (newCount >= state.meta.limits.max_new) { $("#pointsHint").textContent = `At most ${state.meta.limits.max_new} test branches.`; return; }
  const taken = new Set([...state.meta.branches.map((b) => b.id), ...state.meta.hubs.map((h) => h.id), ...Object.keys(state.draft.branches)]);
  let i = 1, id;
  do { id = "TEST_" + String(i++).padStart(2, "0"); } while (taken.has(id));
  const nb = nearestBranches(lat, lon)[0];
  state.draft.branches[id] = { id, new: true, lat: r5(lat), lon: r5(lon), vol: state.meta.limits.vol_median, truck: nb.truck,
    eligible: false, days: [...state.meta.calendar], template: "" };
  showEditor("branch", id);
}
function setPos(lat, lon) {
  const { kind, id } = state.editing;
  const d = ensureDraft(kind, id);
  d.lat = r5(lat); d.lon = r5(lon);
  if ($("#fLat")) { $("#fLat").value = d.lat; $("#fLon").value = d.lon; $("#fLat").removeAttribute("aria-invalid"); $("#fLon").removeAttribute("aria-invalid"); }
  pointsChanged();
}

function pointsChanged(rerenderEditor = false) {
  drawBranches(); drawHandle(); renderEditList(); updateStale();
  if (rerenderEditor && state.editing) renderEditor();
  else if (state.editing) {
    const p = draftPoint(state.editing.kind, state.editing.id);
    if (p && $("#fStatus")) $("#fStatus").textContent = statusText(state.editing.kind, p);
  }
}
function updateStale() {
  const dirty = !!state.res && JSON.stringify(editsPayload()) !== state.resEdits;
  $("#stale").hidden = !dirty || state.running;
  $("#runBtn").classList.toggle("dirty", dirty);
}
function renderEditList() {
  const items = [...draftBranches().filter((b) => b.status).map((b) => ["branch", b.id, b.status]),
    ...draftHubs().filter((h) => h.status).map((h) => ["hub", h.id, h.status])];
  $("#editList").innerHTML = items.map(([k, id, st]) => `<li><button type="button" class="pid" data-k="${k}" data-id="${esc(id)}">${esc(id)}</button>
    <span class="st ${st}">${st}</span><button type="button" class="x" data-k="${k}" data-id="${esc(id)}" aria-label="Undo: ${st} ${esc(id)}" title="Undo">×</button></li>`).join("");
  $("#resetPoints").disabled = !items.length;
  document.querySelectorAll("#editList .pid").forEach((b) => b.addEventListener("click", () => showEditor(b.dataset.k, b.dataset.id)));
  document.querySelectorAll("#editList .x").forEach((b) => b.addEventListener("click", () => undoPoint(b.dataset.k, b.dataset.id)));
}
function undoPoint(kind, id) {
  if (kind === "hub") delete state.draft.hubs[id];
  else if (state.draft.removed.has(id)) state.draft.removed.delete(id);
  else delete state.draft.branches[id];
  const editingIt = state.editing && state.editing.kind === kind && state.editing.id === id;
  if (editingIt && !draftPoint(kind, id)) return closeEditor(), pointsChanged();
  pointsChanged(editingIt);
}

/* ---- editor in the drawer ---- */
function statusText(kind, p) {
  const what = kind === "hub" ? (p.edc ? "EDC (source)" : "Hub") : p.new ? "Test branch" : "Data-pack branch";
  const st = { added: "added", moved: "moved", edited: "changed", removed: "removed from the network", "": "unchanged" }[p.status];
  return `${what} · ${st}${p.status ? " · applies on the next run" : ""}`;
}
function onPointClick(kind, id, e) {
  if (state.mode) return onMapClick(e);
  if (kind === "hub") return showEditor("hub", id);
  showBranch(id);
}
function showEditor(kind, id) {
  state.editing = { kind, id }; state.sel = null;
  if (state.mode === "pick") setMode(null);
  drawRoutes(); renderEditor(); drawBranches(); drawHandle();
  const p = draftPoint(kind, id);
  if (p && !map.getBounds().pad(-0.1).contains([p.lat, p.lon])) map.panTo([p.lat, p.lon]);
}
function closeEditor() {
  state.editing = null;
  if (state.mode === "pick") setMode(null);
  editLayer.clearLayers(); drawBranches();
  if (state.res) tourList(); else $("#drawer").innerHTML = "";
}
function drawHandle() {
  editLayer.clearLayers();
  if (!state.editing) return;
  const p = draftPoint(state.editing.kind, state.editing.id);
  if (!p || p.status === "removed") return;
  const mk = L.marker([p.lat, p.lon], { draggable: true, zIndexOffset: 1000, title: `Drag to move ${p.id}`,
    icon: L.divIcon({ className: "", html: '<div class="handle"></div>', iconSize: [22, 22], iconAnchor: [11, 11] }) });
  mk.on("drag", (e) => { const ll = e.target.getLatLng(); if ($("#fLat")) { $("#fLat").value = r5(ll.lat); $("#fLon").value = r5(ll.lng); } });
  mk.on("dragend", (e) => {
    const ll = e.target.getLatLng();
    if (inArea(ll.lat, ll.lng)) setPos(ll.lat, ll.lng);
    else { $("#fErr").textContent = "That spot is outside the supported area."; drawHandle(); }
  });
  mk.addTo(editLayer);
}
function renderEditor() {
  const { kind, id } = state.editing;
  const p = draftPoint(kind, id);
  if (!p) return closeEditor();
  const lim = state.meta.limits, removed = p.status === "removed";
  const pos = `<div class="f"><span class="lab">Position ${help(kind === "hub" ? "hubpos" : "pos", "position")}</span>
      <div class="pair"><input type="number" id="fLat" step="0.0001" min="${lim.lat[0]}" max="${lim.lat[1]}" value="${r5(p.lat)}" aria-label="Latitude">
      <input type="number" id="fLon" step="0.0001" min="${lim.lon[0]}" max="${lim.lon[1]}" value="${r5(p.lon)}" aria-label="Longitude"></div>
      <div class="row"><button type="button" class="btn line" id="fPick" aria-pressed="${state.mode === "pick"}">Pick on map</button>
      ${p.status === "moved" ? '<button type="button" class="btn line" id="fResetPos">Back to original position</button>' : ""}</div></div>`;
  let fields, acts;
  if (kind === "hub") {
    fields = pos + `<div class="f"><label class="lab" for="fTransfer">Transfer minutes ${help("transfer", "transfer minutes")}</label>
      <input type="number" id="fTransfer" min="0" max="600" step="5" value="${p.transfer}" ${p.edc ? "disabled" : ""}></div>`;
    acts = p.status ? '<button type="button" class="btn line" id="fRevert">Undo changes</button>' : "";
  } else {
    const opts = nearestBranches(p.lat, p.lon);
    fields = `<fieldset ${removed ? "disabled" : ""} style="border:0;padding:0;margin:0;display:flex;flex-direction:column;gap:12px;min-width:0">
      ${p.new ? `<div class="f"><label class="lab" for="fId">Branch id ${help("pid", "branch id")}</label>
        <input type="text" id="fId" value="${esc(id)}" maxlength="24" spellcheck="false" autocomplete="off"></div>` : ""}
      ${pos}
      <div class="f"><label class="lab" for="fVol">Weekly volume (units) ${help("vol", "weekly volume")}</label>
        <input type="number" id="fVol" min="${p.new ? 0.01 : 0}" max="100" step="0.1" value="${p.vol}"></div>
      <label class="chk"><input type="checkbox" id="fTruck" ${p.truck ? "checked" : ""}> Truck access ${help("truck", "truck access")}</label>
      <label class="chk"><input type="checkbox" id="fElig" ${p.eligible ? "checked" : ""}> May drop a delivery day ${help("eligible", "may drop a delivery day")}</label>
      <div class="f"><span class="lab">Delivery days ${help("days", "delivery days")}</span>
        <div class="days" id="fDays">${state.meta.calendar.map((d) => `<button type="button" data-v="${d}" aria-pressed="${p.days.includes(d)}">${d}</button>`).join("")}</div></div>
      ${p.new ? `<div class="f"><label class="lab" for="fTpl">Demand profile from ${help("template", "demand profile")}</label>
        <select id="fTpl"><option value="">Nearest (${opts[0].id}, ${fmt(opts[0].d, 1)} km)</option>
        ${opts.slice(0, 40).map((o) => `<option value="${o.id}" ${p.template === o.id ? "selected" : ""}>${o.id} · ${fmt(o.d, 1)} km</option>`).join("")}</select></div>` : ""}
      </fieldset>`;
    acts = p.new ? '<button type="button" class="btn line danger" id="fDel">Delete test branch</button>'
      : removed ? '<button type="button" class="btn line" id="fRestore">Restore branch</button>'
      : `${p.status ? '<button type="button" class="btn line" id="fRevert">Undo changes</button>' : ""}<button type="button" class="btn line danger" id="fRemove">Remove from network</button>`;
  }
  $("#drawer").innerHTML = `<div class="head"><button class="back" id="back">← ${state.res ? state.day + " tours" : "back"}</button><h2>${esc(id)}</h2>
    <span class="muted" id="fStatus">${statusText(kind, p)}</span></div>
    <div class="detail form">${fields}<p class="err" id="fErr" role="alert"></p>
    <div class="acts"><button type="button" class="btn blue" id="fRun">Run scenario</button>${acts}</div></div>`;
  wireEditor(kind, id);
}
function wireEditor(kind, id) {
  const err = (m, el) => { $("#fErr").textContent = m || ""; if (el) el.setAttribute("aria-invalid", m ? "true" : "false"); };
  $("#back").addEventListener("click", closeEditor);
  $("#fRun").addEventListener("click", () => run());
  $("#fPick").addEventListener("click", () => setMode(state.mode === "pick" ? null : "pick"));
  $("#fResetPos")?.addEventListener("click", () => { const m = kind === "hub" ? metaHub(id) : metaBranch(id); setPos(m.lat, m.lon); renderEditor(); });
  for (const f of ["#fLat", "#fLon"]) $(f).addEventListener("change", () => {
    const lat = parseFloat($("#fLat").value), lon = parseFloat($("#fLon").value);
    if (!isFinite(lat) || !isFinite(lon) || !inArea(lat, lon)) {
      const L_ = state.meta.limits;
      return err(`Latitude must be ${L_.lat[0]}–${L_.lat[1]} and longitude ${L_.lon[0]}–${L_.lon[1]}.`, $(f));
    }
    err("", $("#fLat")); err("", $("#fLon")); setPos(lat, lon);
  });
  if (kind === "hub") {
    $("#fTransfer").addEventListener("change", (e) => {
      const v = Math.round(+e.target.value);
      if (!(v >= 0 && v <= 600)) return err("Transfer minutes must be 0–600.", e.target);
      err("", e.target); ensureDraft("hub", id).transfer = v; pointsChanged();
    });
    $("#fRevert")?.addEventListener("click", () => undoPoint("hub", id));
    return;
  }
  $("#fId")?.addEventListener("change", (e) => {
    const v = e.target.value.trim();
    const taken = state.meta.branches.some((b) => b.id === v) || state.meta.hubs.some((h) => h.id === v) || (v !== id && state.draft.branches[v]);
    if (!ID_RE.test(v) || v.toUpperCase() === "BREAK") return err("Use 1–24 letters, digits, _ or -.", e.target);
    if (taken) return err(`${v} already exists.`, e.target);
    const d = state.draft.branches[id]; delete state.draft.branches[id];
    d.id = v; state.draft.branches[v] = d; state.editing.id = v;
    pointsChanged(true);
  });
  $("#fVol").addEventListener("change", (e) => {
    const v = +e.target.value, lo = state.draft.branches[id]?.new ? 0.01 : 0;
    if (!(e.target.value !== "" && v >= lo && v <= 100)) return err(`Weekly volume must be ${lo}–100 units.`, e.target);
    err("", e.target); ensureDraft("branch", id).vol = Math.round(v * 1000) / 1000; pointsChanged();
  });
  $("#fTruck").addEventListener("change", (e) => { ensureDraft("branch", id).truck = e.target.checked; pointsChanged(); });
  $("#fElig").addEventListener("change", (e) => { ensureDraft("branch", id).eligible = e.target.checked; pointsChanged(); });
  document.querySelectorAll("#fDays button").forEach((b) => b.addEventListener("click", () => {
    const d = ensureDraft("branch", id), on = new Set(d.days);
    if (on.has(b.dataset.v)) { if (on.size === 1) return err("Keep at least one delivery day."); on.delete(b.dataset.v); } else on.add(b.dataset.v);
    err(""); d.days = state.meta.calendar.filter((x) => on.has(x));
    b.setAttribute("aria-pressed", String(on.has(b.dataset.v))); pointsChanged();
  }));
  $("#fTpl")?.addEventListener("change", (e) => { state.draft.branches[id].template = e.target.value; pointsChanged(); });
  $("#fDel")?.addEventListener("click", () => { delete state.draft.branches[id]; closeEditor(); pointsChanged(); });
  $("#fRemove")?.addEventListener("click", () => { state.draft.removed.add(id); pointsChanged(true); });
  $("#fRestore")?.addEventListener("click", () => { state.draft.removed.delete(id); pointsChanged(true); });
  $("#fRevert")?.addEventListener("click", () => undoPoint("branch", id));
}

/* ---------------- run ---------------- */
function render() {
  const r = state.res, s = r.summary;
  if (r.network) for (const n of [...r.network.branches, ...r.network.hubs]) coord[n.id] = [n.lat, n.lon];
  const fails = r.checks.filter((c) => c.status === "FAIL").length;
  $("#runPill").textContent = s.result_status;
  $("#runPill").className = "pill " + (s.result_status === "FEASIBLE" ? "ok" : s.result_status.includes("LATE") ? "warn" : "bad");
  $("#checkPill").textContent = `checker ${r.checks.length - fails}/${r.checks.length}`;
  $("#checkPill").className = "pill " + (fails ? "bad" : "ok");
  $("#runMeta").textContent = `${state.lastPreset} · solved in ${fmt(s.runtime_seconds, 1)} s`;
  $("#exportBtn").href = (!state.api && r.export_file) ? `/static/${r.export_file}` : `/api/export/${r.key}`;
  $("#exportBtn").setAttribute("aria-disabled", "false");
  $("#daySeg").innerHTML = DAYS.map((d) => `<button data-v="${d}" aria-pressed="${d === state.day}">${d}</button>`).join("");
  wireSeg("daySeg", (d) => { state.day = d; state.sel = null; drawBranches(); drawRoutes(); loadGeometry(); if (state.editing) renderEditor(); else tourList(); });
  buildRulesPanel();
  kpis(); drawBranches(); drawRoutes(); loadGeometry(); renderTab(); renderEditList(); updateStale();
  const tq = +new URLSearchParams(location.search).get("t");
  if (tq >= 120 && tq <= 960) { $("#clock").value = tq; updateVehicles(); }
  if (state.editing && draftPoint(state.editing.kind, state.editing.id)) { renderEditor(); drawHandle(); } else tourList();
}
async function run(label) {
  state.lastPreset = label || "Custom scenario";
  if (state.running) return;
  const body = readControls();
  body.network = editsPayload();
  if (state.mode) setMode(null);
  const presetUrl = !state.api && !hasEdits(body.network) ? PRESET_FILE[state.lastPreset] : null;
  if (!state.api && !presetUrl) {
    $("#runPill").textContent = "Local only"; $("#runPill").className = "pill warn";
    $("#runMeta").textContent = "Custom controls and point edits run with python server.py. This site serves the eight pitch presets.";
    return;
  }
  state.running = true; $("#stale").hidden = true;
  const what = !state.api ? "Loading the published plan" : (hasEdits(body.network) ? "Measuring changed points and solving" : "Solving 5 delivery days");
  $("#busy").hidden = false; $("#runBtn").disabled = true; $("#busyText").textContent = what + "…";
  const t0 = Date.now(); const timer = setInterval(() => { $("#busyText").textContent = `${what}… ${Math.round((Date.now() - t0) / 1000)} s`; }, 500);
  try {
    const r = presetUrl
      ? await fetch(presetUrl)
      : await fetch("/api/run", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    if (!r.ok) throw new Error(await r.text());
    state.res = await r.json(); state.sel = null; state.resEdits = JSON.stringify(body.network);
    render();
  } catch (e) {
    let msg = String(e.message || e);
    try { msg = JSON.parse(msg).detail || msg; } catch (_) { /* plain text */ }
    $("#runPill").textContent = "Run failed"; $("#runPill").className = "pill bad";
    $("#runMeta").textContent = msg.slice(0, 200);
    if ($("#fErr")) $("#fErr").textContent = msg;
  } finally { clearInterval(timer); state.running = false; $("#busy").hidden = true; $("#runBtn").disabled = false; updateStale(); }
}

/* ---------------- boot ---------------- */
(async function boot() {
  try {
    const r = await fetch("/api/meta");
    if (!r.ok) throw new Error(await r.text());
    state.meta = await r.json();
  } catch (_) {
    state.api = false;
    state.meta = await (await fetch("/static/meta.json")).json();
  }
  $("#matrixNote").textContent = state.meta.published
    ? `${state.meta.matrix} — eight pitch presets. Custom controls run locally with python server.py.`
    : state.meta.matrix;
  hydrateHelp(); wireTips();
  $("#presets").innerHTML = PRESETS.map((p, i) => `<button class="chip${i === 0 ? " active" : ""}" data-i="${i}">${p[0]}</button>`).join("");
  document.querySelectorAll(".chip").forEach((b) => b.addEventListener("click", () => {
    document.querySelectorAll(".chip").forEach((x) => x.classList.toggle("active", x === b));
    const [label, c, a] = PRESETS[+b.dataset.i]; applyControls(c, a || {}); run(label);
  }));
  ["hubSeg", "choiceSeg", "objSeg", "modeSeg"].forEach((id) => wireSeg(id, syncOutputs));
  ["demand", "tol", "tt", "play"].forEach((id) => $("#" + id).addEventListener("input", syncOutputs));
  $("#runBtn").addEventListener("click", () => { document.querySelectorAll(".chip").forEach((x) => x.classList.remove("active")); run(); });
  $("#playBtn").addEventListener("click", togglePlay);
  $("#clock").addEventListener("input", updateVehicles);
  $("#rulesOn").addEventListener("change", (e) => setRulesPanel(e.target.checked));
  $("#rulesClose").addEventListener("click", () => setRulesPanel(false));
  $("#changedOnly").addEventListener("change", drawRoutes);
  $("#roadGeo").addEventListener("change", () => { drawRoutes(); loadGeometry(); });
  $("#addPoint").addEventListener("click", () => setMode(state.mode === "place" ? null : "place"));
  $("#mapHintCancel").addEventListener("click", () => setMode(null));
  $("#resetPoints").addEventListener("click", () => {
    state.draft = { branches: {}, hubs: {}, removed: new Set() };
    if (state.editing) closeEditor();
    pointsChanged();
  });
  $("#staleRun").addEventListener("click", () => { document.querySelectorAll(".chip").forEach((x) => x.classList.remove("active")); run(); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") { hideTip(); if (state.mode) setMode(null); } });
  initMap();
  const want = new URLSearchParams(location.search).get("preset");
  const pi = PRESETS.findIndex((p) => p[0] === want);
  if (pi > 0) { document.querySelectorAll(".chip")[pi].click(); }
  else { applyControls({}, {}); run("Baseline"); }
})();
