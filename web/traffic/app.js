/* TaxiFlow Trafikledning – live map, alarms, waiting rides and fallback mode.
   One call (/api/traffic/overview) gives the whole picture; the WebSocket moves
   cars on the map at once and triggers a fresh picture when anything else changes. */
"use strict";

const $ = (s) => document.querySelector(s);
const CENTER = [62.3912, 17.3069];

let token = sessionStorage.getItem("traffic_token");
let me = null;
let ws = null;
let data = { cars: [], rides: [], alarms: [], dispatch: null };
let clockOffset = 0;                       // server time minus browser time
let selected = null;                       // { type: "ride" | "car", id }
let showCandidates = false;
let firstLoad = true;
const alerted = new Set();                 // alarm ids that have already beeped
let soundOn = false;
let audio = null;

const RIDE_STATUS = { booked: "Väntar på bil", assigned: "Erbjuden", accepted: "Bil på väg", arrived: "Bilen framme", on_trip: "Pågår" };
const CAR_STATUS = { available: "Ledig", offered: "Erbjuden", busy: "Upptagen", on_break: "Rast" };
const CLASS = { standard: "Standard", kombi: "Kombi", storbil: "Storbil", rullstol: "Rullstol" };
const COMPATIBLE = { standard: ["standard", "kombi"], kombi: ["kombi"], storbil: ["storbil"], rullstol: ["rullstol"] };
const fmtTime = new Intl.DateTimeFormat("sv-SE", { hour: "2-digit", minute: "2-digit", timeZone: "Europe/Stockholm" });
const fmtClock = new Intl.DateTimeFormat("sv-SE", { hour: "2-digit", minute: "2-digit", second: "2-digit", timeZone: "Europe/Stockholm" });

// ---------- Small helpers ----------

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === false || value == null) continue;
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat()) if (child != null && child !== false) node.append(child);
  return node;
}

function toast(text, bad = false) {
  const t = $("#toast");
  t.textContent = text;
  t.className = bad ? "toast bad" : "toast";
  t.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => (t.hidden = true), 4000);
}

async function api(path, { method = "GET", body, form } = {}) {
  const headers = {};
  if (token) headers.Authorization = `Bearer ${token}`;
  if (body) headers["Content-Type"] = "application/json";
  const response = await fetch(path, { method, headers, body: form ? new URLSearchParams(form) : body ? JSON.stringify(body) : undefined });
  if (response.status === 401 && path !== "/api/auth/login") { logout(); throw new Error("Logga in igen."); }
  const result = response.status === 204 ? null : await response.json().catch(() => null);
  if (!response.ok) {
    const detail = result?.detail;
    throw new Error(typeof detail === "string" ? detail : "Något gick fel. Försök igen.");
  }
  return result;
}

const nowMs = () => Date.now() + clockOffset;
/** 7 min, 1 h 5 min, 24 h – long times in hours, like the server's alarm texts. */
function minutesText(seconds) {
  const m = Math.floor(Math.max(0, seconds) / 60);
  if (m < 1) return "under 1 min";
  if (m < 60) return `${m} min`;
  const h = Math.floor(m / 60), rest = m % 60;
  return rest === 0 || h >= 10 ? `${h} h` : `${h} h ${rest} min`;
}
function agoText(iso) { return minutesText((nowMs() - new Date(iso)) / 1000) + " sedan"; }
function place(address) { return address.split(",")[0]; }
function kr(ore) { return `${Math.round(ore / 100)} kr`; }

function distanceM(aLat, aLon, bLat, bLon) {
  const r = 6371000, rad = Math.PI / 180;
  const dLat = (bLat - aLat) * rad, dLon = (bLon - aLon) * rad;
  const h = Math.sin(dLat / 2) ** 2 + Math.cos(aLat * rad) * Math.cos(bLat * rad) * Math.sin(dLon / 2) ** 2;
  return 2 * r * Math.asin(Math.sqrt(h));
}
/** Same rough estimate as the server: roads 30 % longer, 32 km/h the first 5 km, then 72 km/h. */
function etaSeconds(aLat, aLon, bLat, bLon) {
  const road = distanceM(aLat, aLon, bLat, bLon) * 1.3;
  const city = Math.min(road, 5000);
  return Math.max(60, city / (32 / 3.6) + (road - city) / (72 / 3.6));
}

/** Seconds a ride has waited, counted on from the last overview so the numbers keep moving. */
function waited(ride) { return ride.waited_s + (nowMs() - loadedAt) / 1000; }
function waitLevel(ride) { const s = waited(ride); return s >= 600 ? "critical" : s >= 300 ? "warning" : ""; }
function carState(car) { return car.lost_contact ? "lost" : car.status; }

// ---------- Login ----------

async function start() {
  if (!token) return showLogin();
  try {
    me = await api("/api/auth/me");
    if (!["admin", "operator"].includes(me.role)) {
      logout();
      $("#login-error").textContent = "Trafikledningen är bara för trafikledare och administratörer.";
      return;
    }
    $("#who").textContent = me.full_name;
    $("#to-admin").hidden = me.role !== "admin";
    $("#simulate").hidden = me.role !== "admin";
    $("#login-view").hidden = true;
    $("#app-view").hidden = false;
    initMap();
    await load();
    connect();
  } catch (err) {
    if (token) toast(err.message, true);
    showLogin();
  }
}

function showLogin() { $("#app-view").hidden = true; $("#login-view").hidden = false; }

function logout() {
  token = null;
  sessionStorage.removeItem("traffic_token");
  if (ws) { ws.onclose = null; ws.close(); }
  showLogin();
}

$("#login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  $("#login-error").textContent = "";
  try {
    const result = await api("/api/auth/login", { method: "POST", form: new FormData(event.target) });
    token = result.access_token;
    sessionStorage.setItem("traffic_token", token);
    event.target.reset();
    start();
  } catch (err) {
    $("#login-error").textContent = err.message;
  }
});
$("#logout").addEventListener("click", logout);

// ---------- Map ----------

let map = null;
const carMarkers = new Map();
const rideMarkers = new Map();
const routeLines = new Map();
let dropMarker = null;

function initMap() {
  if (map) return;
  map = L.map("map", { zoomControl: true }).setView(CENTER, 12);
  L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19, className: "dark-tiles",
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
  }).addTo(map);
}

function carIcon(car) {
  const chosen = selected?.type === "car" && selected.id === car.id ? " chosen" : "";
  const cls = car.lost_contact ? "lost" : `s-${car.status}`;
  const spoof = car.gps_flag ? " spoof" : "";
  return L.divIcon({ className: "car-icon", iconSize: [40, 22], iconAnchor: [20, 11],
                     html: `<div class="car-sign ${cls}${spoof}${chosen}">${car.car_number}</div>` });
}

function rideIcon(ride) {
  const chosen = selected?.type === "ride" && selected.id === ride.id ? " chosen" : "";
  const level = waitLevel(ride);
  return L.divIcon({ className: "ride-icon", iconSize: [28, 28], iconAnchor: [14, 28],
                     html: `<div class="ride-pin ${level ? "w-" + level : ""}${chosen}"><span>${Math.floor(waited(ride) / 60)}</span></div>` });
}

function syncMarkers() {
  const seenCars = new Set();
  for (const car of data.cars) {
    if (car.lat == null) continue;
    seenCars.add(car.id);
    const title = `Bil ${car.car_number}, ${car.driver_first_name}: ${car.lost_contact ? "tappat kontakt" : CAR_STATUS[car.status]}`
                  + (car.gps_flag ? ` – GPS ser förfalskad ut` : "");
    let marker = carMarkers.get(car.id);
    if (!marker) {
      marker = L.marker([car.lat, car.lon], { icon: carIcon(car), title, zIndexOffset: 1000, keyboard: true })
        .on("click", () => select("car", car.id)).addTo(map);
      carMarkers.set(car.id, marker);
    } else {
      marker.setLatLng([car.lat, car.lon]);
      marker.setIcon(carIcon(car));
      marker.options.title = title;
    }
  }
  for (const [id, marker] of carMarkers) if (!seenCars.has(id)) { map.removeLayer(marker); carMarkers.delete(id); }

  const seenRides = new Set();
  for (const ride of data.rides) {
    if (!["booked", "assigned"].includes(ride.status) || !ride.due) continue;
    seenRides.add(ride.id);
    let marker = rideMarkers.get(ride.id);
    const title = `Resa ${ride.id} från ${place(ride.pickup_address)}, väntat ${minutesText(waited(ride))}`;
    if (!marker) {
      marker = L.marker([ride.pickup_lat, ride.pickup_lon], { icon: rideIcon(ride), title, zIndexOffset: 500 })
        .on("click", () => select("ride", ride.id)).addTo(map);
      rideMarkers.set(ride.id, marker);
    } else {
      marker.setIcon(rideIcon(ride));
    }
  }
  for (const [id, marker] of rideMarkers) if (!seenRides.has(id)) { map.removeLayer(marker); rideMarkers.delete(id); }

  // Where each busy car is heading: to the customer, or to the destination
  const carsById = new Map(data.cars.map((c) => [c.id, c]));
  const seenLines = new Set();
  for (const ride of data.rides) {
    const car = carsById.get(ride.shift_id);
    if (!car || car.lat == null || !["accepted", "on_trip"].includes(ride.status)) continue;
    const to = ride.status === "accepted" ? [ride.pickup_lat, ride.pickup_lon] : [ride.dropoff_lat, ride.dropoff_lon];
    const chosen = selected?.type === "ride" && selected.id === ride.id;
    const style = { color: ride.status === "accepted" ? "#4C9AFF" : "#8BE3B4", weight: chosen ? 4 : 2,
                    opacity: chosen ? 0.95 : 0.55, dashArray: "6 6", interactive: false };
    seenLines.add(ride.id);
    let line = routeLines.get(ride.id);
    if (!line) { line = L.polyline([[car.lat, car.lon], to], style).addTo(map); routeLines.set(ride.id, line); }
    else { line.setLatLngs([[car.lat, car.lon], to]); line.setStyle(style); }
  }
  for (const [id, line] of routeLines) if (!seenLines.has(id)) { map.removeLayer(line); routeLines.delete(id); }

  const ride = selected?.type === "ride" ? data.rides.find((r) => r.id === selected.id) : null;
  if (dropMarker) { map.removeLayer(dropMarker); dropMarker = null; }
  if (ride) {
    dropMarker = L.marker([ride.dropoff_lat, ride.dropoff_lon], { interactive: false,
      icon: L.divIcon({ className: "", html: '<div class="drop-dot"></div>', iconSize: [12, 12], iconAnchor: [6, 6] }) }).addTo(map);
  }
}

// ---------- Loading and live updates ----------

let loadedAt = Date.now();

async function load() {
  const result = await api("/api/traffic/overview");
  clockOffset = new Date(result.now) - Date.now();
  loadedAt = Date.now();
  data = result;
  if (selected && !findSelected()) { selected = null; showCandidates = false; }
  render();
  alertNewCritical();
  if (firstLoad) {
    firstLoad = false;
    const points = [...data.cars.filter((c) => c.lat != null).map((c) => [c.lat, c.lon]),
                    ...data.rides.map((r) => [r.pickup_lat, r.pickup_lon])];
    if (points.length > 1) map.fitBounds(points, { padding: [60, 60], maxZoom: 14 });
  }
}

let reloadTimer = null;
function reloadSoon() {
  clearTimeout(reloadTimer);
  reloadTimer = setTimeout(() => load().catch(() => {}), 300);
}

function connect() {
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  ws = new WebSocket(`${scheme}://${location.host}/ws?token=${encodeURIComponent(token)}`);
  setConn("Ansluter", "");
  ws.onopen = () => { setConn("Live", "live"); reloadSoon(); };
  ws.onmessage = (event) => {
    const m = JSON.parse(event.data);
    if (m.type === "vehicle.position") {
      const car = data.cars.find((c) => c.id === m.shift_id);
      if (car) {
        Object.assign(car, { lat: m.lat, lon: m.lon, heading: m.heading, position_age_s: 0 });
        if (car.lost_contact) reloadSoon();          // it is back: let the server say so
        syncMarkers();
      } else reloadSoon();
    } else if (["ride.updated", "shift.updated", "shift.ended", "dispatch.status",
                "alarm.raised", "alarm.updated", "alarm.resolved", "gps.flag"].includes(m.type)) {
      reloadSoon();
    }
  };
  ws.onclose = () => {
    setConn("Ingen live-anslutning – försöker igen", "down");
    setTimeout(() => { if (token) connect(); }, 3000);
  };
}

function setConn(text, cls) { $("#conn-text").textContent = text; $("#conn").className = `conn ${cls}`; }

setInterval(() => { if (token && !$("#app-view").hidden) load().catch(() => {}); }, 10000);
setInterval(() => { $("#clock").textContent = fmtClock.format(new Date(nowMs())); }, 1000);

// ---------- Sound for new critical alarms ----------

$("#sound").addEventListener("click", () => {
  soundOn = !soundOn;
  if (soundOn && !audio) audio = new AudioContext();
  $("#sound").textContent = soundOn ? "Ljud på" : "Ljud av";
  $("#sound").setAttribute("aria-pressed", soundOn);
  if (soundOn) beep();
});

function beep() {
  if (!soundOn || !audio) return;
  [880, 660].forEach((freq, i) => {
    const osc = audio.createOscillator(), gain = audio.createGain();
    osc.frequency.value = freq;
    gain.gain.setValueAtTime(0.15, audio.currentTime + i * 0.18);
    gain.gain.exponentialRampToValueAtTime(0.001, audio.currentTime + i * 0.18 + 0.16);
    osc.connect(gain).connect(audio.destination);
    osc.start(audio.currentTime + i * 0.18);
    osc.stop(audio.currentTime + i * 0.18 + 0.17);
  });
}

function alertNewCritical() {
  let fresh = false;
  for (const a of data.alarms) {
    if (a.severity === "critical" && !a.acknowledged_at && !alerted.has(a.id)) { alerted.add(a.id); fresh = true; }
    if (a.acknowledged_at) alerted.delete(a.id);
  }
  if (fresh) beep();
}

// ---------- Rendering ----------

function render() {
  renderTop();
  syncMarkers();
  renderAlarms();
  renderRides();
  renderCars();
  renderSelected();
  const loud = data.alarms.filter((a) => !a.acknowledged_at).length;
  document.title = loud ? `(${loud}) Trafikledning – TaxiFlow` : "Trafikledning – TaxiFlow";
}

function renderTop() {
  const d = data.dispatch;
  const modeBtn = $("#mode");
  modeBtn.className = `mode ${d.mode}`;
  $("#mode-text").textContent = { auto: "Automatisk utdelning", manual: "Manuell utdelning", fallback: "RESERVLÄGE" }[d.mode];
  modeBtn.title = { auto: "Klicka för att stänga av automatisk utdelning", manual: "Klicka för att slå på automatisk utdelning",
                    fallback: "Klicka för att återgå till automatik" }[d.mode];

  const fb = $("#fallback");
  fb.hidden = d.mode !== "fallback";
  if (d.mode === "fallback") {
    $("#fb-since").textContent = d.fallback_since ? fmtTime.format(new Date(d.fallback_since)) : "";
    $("#fb-reason").textContent = d.fallback_reason ? `Orsak: ${d.fallback_reason}` : "";
  }

  const live = data.cars;
  $("#c-free").textContent = live.filter((c) => c.status === "available" && !c.lost_contact).length;
  $("#c-busy").textContent = live.filter((c) => ["offered", "busy"].includes(c.status)).length;
  $("#c-break").textContent = live.filter((c) => c.status === "on_break").length;
  const waiting = data.rides.filter((r) => r.status === "booked" && r.due).length;
  $("#c-waiting").textContent = waiting;
  $("#c-waiting").className = waiting ? "alert" : "";

  const loud = data.alarms.filter((a) => !a.acknowledged_at).length;
  const pill = $("#n-alarms");
  pill.textContent = data.alarms.length;
  pill.className = loud ? "pill" : "pill zero";
  $("#n-rides").textContent = data.rides.length;
  $("#n-cars").textContent = data.cars.length;
}

function statusChip(text, cls) { return el("span", { class: `status st-${cls}` }, text); }

function renderAlarms() {
  const box = $("#list-alarms");
  box.replaceChildren();
  if (!data.alarms.length) { box.append(el("p", { class: "empty" }, "Inga larm. Allt rullar.")); return; }
  for (const a of data.alarms) {
    const target = a.ride_id ? ["ride", a.ride_id] : a.shift_id ? ["car", a.shift_id] : null;
    box.append(el("article", { class: `item alarm ${a.severity}${a.acknowledged_at ? " acked" : ""}` },
      el("div", { class: "item-top" },
        el("span", { class: `sev ${a.severity}` }, a.severity === "critical" ? "Akut" : "Varning"),
        el("span", { class: "item-sub" }, agoText(a.raised_at))),
      el("p", { style: "margin:6px 0 0" }, a.message),
      el("div", { class: "alarm-row" },
        el("span", { class: "item-sub" }, a.acknowledged_at ? `Kvitterat ${fmtTime.format(new Date(a.acknowledged_at))}` : ""),
        el("span", { class: "actions", style: "margin:0" },
          target && el("button", { class: "btn btn-small", type: "button", onclick: () => select(...target) }, "Visa"),
          a.kind === "car_lost_contact" && el("button", { class: "btn btn-small btn-danger", type: "button",
            onclick: () => { const car = data.cars.find((c) => c.id === a.shift_id); if (car) endShift(car); } }, "Avsluta passet"),
          a.kind === "dispatch_fallback" && el("button", { class: "btn btn-small btn-primary", type: "button", onclick: resume }, "Återgå till automatik"),
          !a.acknowledged_at && el("button", { class: "btn btn-small", type: "button", onclick: () => acknowledge(a) }, "Kvittera")))));
  }
}

function rideItem(r) {
  const chosen = selected?.type === "ride" && selected.id === r.id;
  const level = ["booked", "assigned"].includes(r.status) && r.due ? waitLevel(r) : "";
  const wait = r.is_prebooked && !r.due ? `Hämtas ${fmtTime.format(new Date(r.pickup_at))}`
             : ["booked", "assigned"].includes(r.status) ? `Väntat ${minutesText(waited(r))}` : `Bil ${r.car_number}`;
  return el("button", { class: `item${chosen ? " chosen" : ""}`, type: "button", onclick: () => select("ride", r.id) },
    el("div", { class: "item-top" },
      el("span", { class: "item-title" }, `Resa ${r.id} · ${place(r.pickup_address)} → ${place(r.dropoff_address)}`),
      statusChip(r.status === "assigned" ? `Erbjuden bil ${r.car_number}` : RIDE_STATUS[r.status], r.status)),
    el("div", { class: "item-sub" },
      el("span", { style: level ? `color:var(--${level});font-weight:700` : "" }, wait),
      ` · ${CLASS[r.vehicle_class]}, ${r.passengers} pers.`,
      r.gps_suspect && el("span", { class: "gps-badge", title: r.gps_note || "" }, "GPS misstänkt")));
}

function renderRides() {
  const box = $("#list-rides");
  box.replaceChildren();
  const groups = [
    ["Väntar på bil", data.rides.filter((r) => ["booked", "assigned"].includes(r.status) && r.due).sort((a, b) => b.waited_s - a.waited_s)],
    ["På väg och pågår", data.rides.filter((r) => ["accepted", "arrived", "on_trip"].includes(r.status))],
    ["Förbokade senare", data.rides.filter((r) => !r.due)],
  ];
  for (const [title, rows] of groups) {
    if (!rows.length) continue;
    box.append(el("h3", { class: "group" }, `${title} (${rows.length})`), ...rows.map(rideItem));
  }
  if (!data.rides.length) box.append(el("p", { class: "empty" }, "Inga pågående eller väntande resor."));
}

function renderCars() {
  const box = $("#list-cars");
  box.replaceChildren();
  const order = { lost: 0, available: 1, offered: 2, busy: 3, on_break: 4 };
  const cars = [...data.cars].sort((a, b) => order[carState(a)] - order[carState(b)] || a.car_number - b.car_number);
  for (const c of cars) {
    const chosen = selected?.type === "car" && selected.id === c.id;
    const state = carState(c);
    box.append(el("button", { class: `item${chosen ? " chosen" : ""}`, type: "button", onclick: () => select("car", c.id) },
      el("div", { class: "item-top" },
        el("span", { class: "item-title" }, `Bil ${c.car_number} · ${c.driver_first_name}`),
        statusChip(state === "lost" ? "Tappat kontakt" : CAR_STATUS[c.status], state)),
      el("div", { class: "item-sub" },
        `${CLASS[c.vehicle_class]} · ${c.registration}`,
        c.ride_id ? ` · resa ${c.ride_id}` : "",
        c.position_age_s != null ? ` · position ${minutesText(c.position_age_s)} sedan` : " · ingen position än",
        c.gps_flag && el("span", { class: "gps-badge", title: c.gps_flag }, "GPS misstänkt"))));
  }
  if (!cars.length) box.append(el("p", { class: "empty" }, "Inga bilar har startat sitt pass."));
}

function findSelected() {
  if (!selected) return null;
  return selected.type === "ride" ? data.rides.find((r) => r.id === selected.id) : data.cars.find((c) => c.id === selected.id);
}

function select(type, id) {
  if (selected?.type === type && selected.id === id) return;
  selected = { type, id };
  showCandidates = false;
  render();
  const item = findSelected();
  if (!item) { toast(type === "ride" ? "Resan är inte längre aktiv." : "Bilen är inte längre inloggad.", true); return; }
  const at = type === "ride" ? [item.pickup_lat, item.pickup_lon] : item.lat != null ? [item.lat, item.lon] : null;
  if (at) map.panTo(at);
}

function closeSelected() { selected = null; showCandidates = false; render(); }

function renderSelected() {
  const box = $("#selected");
  const item = findSelected();
  box.hidden = !item;
  if (!item) return;
  box.replaceChildren(selected.type === "ride" ? rideDetails(item) : carDetails(item));
}

function fact(label, ...value) { return [el("dt", {}, label), el("dd", {}, ...value)]; }

function rideDetails(r) {
  const waitingForCar = ["booked", "assigned"].includes(r.status);
  const facts = el("dl", { class: "facts" },
    fact("Kund", `${r.customer_first_name}, `, el("a", { href: `tel:${r.customer_phone}` }, r.customer_phone)),
    fact("Från", r.pickup_address),
    fact("Till", r.dropoff_address),
    fact("Hämtning", r.is_prebooked ? fmtTime.format(new Date(r.pickup_at)) : `Nu, bokad ${fmtTime.format(new Date(r.created_at))}`),
    fact("Bil", `${CLASS[r.vehicle_class]}, ${r.passengers} pers.${r.car_number ? ` · bil ${r.car_number}` : ""}`),
    fact("Pris", kr(r.price_ore)),
    waitingForCar && r.due ? fact("Väntat", minutesText(waited(r))) : null,
    r.note_to_driver ? fact("Till föraren", r.note_to_driver) : null,
    r.gps_suspect ? fact("GPS-kontroll", el("span", { class: "gps-text" }, r.gps_note || "GPS Guard larmade under resan")) : null);

  const actions = el("div", { class: "actions" });
  if (r.status === "booked") {
    actions.append(el("button", { class: "btn btn-primary", type: "button", onclick: () => { showCandidates = !showCandidates; renderSelected(); } },
      showCandidates ? "Dölj bilar" : "Skicka till bil"));
  }
  if (r.status === "assigned" && r.offer_expires_at) {
    const left = Math.max(0, Math.round((new Date(r.offer_expires_at) - nowMs()) / 1000));
    actions.append(el("span", { class: "item-sub" }, `Erbjuden bil ${r.car_number}, svar inom ${left} s.`));
  }
  if (r.shift_id) actions.append(el("button", { class: "btn", type: "button", onclick: () => select("car", r.shift_id) }, "Visa bilen"));
  if (["booked", "assigned", "accepted", "arrived"].includes(r.status)) {
    actions.append(el("button", { class: "btn btn-danger", type: "button", onclick: () => cancelRide(r) }, "Avboka"));
  }

  return el("div", {},
    el("div", { class: "sel-head" },
      el("div", {}, el("h2", {}, `Resa ${r.id}`), statusChip(RIDE_STATUS[r.status], r.status)),
      el("button", { class: "sel-close", type: "button", "aria-label": "Stäng", onclick: closeSelected }, "×")),
    facts, actions, showCandidates ? candidates(r) : null);
}

/** Free cars that can take the ride, nearest first – for sending it by hand. */
function candidates(r) {
  const cars = data.cars
    .filter((c) => c.status === "available" && !c.lost_contact && c.lat != null
                && COMPATIBLE[r.vehicle_class].includes(c.vehicle_class) && c.seats >= r.passengers)
    .map((c) => ({ car: c, eta: etaSeconds(c.lat, c.lon, r.pickup_lat, r.pickup_lon) }))
    .sort((a, b) => a.eta - b.eta);
  const box = el("div", { class: "cands" });
  if (!cars.length) { box.append(el("p", { class: "item-sub" }, "Ingen ledig bil kan ta den här resan just nu.")); return box; }
  for (const { car, eta } of cars.slice(0, 8)) {
    box.append(el("div", { class: "cand" },
      el("div", {}, el("strong", {}, `Bil ${car.car_number}`), ` ${car.driver_first_name}`,
        el("div", { class: "item-sub" }, `${CLASS[car.vehicle_class]} · ca ${Math.max(1, Math.round(eta / 60))} min bort`)),
      el("button", { class: "btn btn-small btn-primary", type: "button", onclick: () => assign(r, car) }, "Skicka")));
  }
  return box;
}

function carDetails(c) {
  const ride = c.ride_id ? data.rides.find((r) => r.id === c.ride_id) : null;
  const facts = el("dl", { class: "facts" },
    fact("Förare", `${c.driver_name}, förarnr ${c.driver_number}`),
    fact("Bil", `${c.make_model}, ${c.registration}`),
    fact("Typ", `${CLASS[c.vehicle_class]}, ${c.seats} platser`),
    fact("Position", c.position_age_s != null ? `${minutesText(c.position_age_s)} sedan` : "Ingen än"),
    c.speed_kmh != null ? fact("Fart", `${Math.round(c.speed_kmh)} km/h`) : null,
    c.gps_flag ? fact("GPS-kontroll", el("span", { class: "gps-text" },
      `${c.gps_flag}${c.gps_flag_source === "modell" ? " (maskininlärning)" : ""}. Jämför med taxametern och ring föraren.`)) : null,
    fact("Pass sedan", fmtTime.format(new Date(c.started_at))),
    ride ? fact("Resa", `${ride.id}: ${place(ride.pickup_address)} → ${place(ride.dropoff_address)}`) : null);
  const state = carState(c);
  return el("div", {},
    el("div", { class: "sel-head" },
      el("div", {}, el("h2", {}, `Bil ${c.car_number}`), statusChip(state === "lost" ? "Tappat kontakt" : CAR_STATUS[c.status], state)),
      el("button", { class: "sel-close", type: "button", "aria-label": "Stäng", onclick: closeSelected }, "×")),
    facts,
    el("div", { class: "actions" },
      ride && el("button", { class: "btn", type: "button", onclick: () => select("ride", ride.id) }, "Visa resan"),
      el("button", { class: "btn btn-danger", type: "button", onclick: () => endShift(c) }, "Avsluta passet")));
}

// ---------- Actions ----------

async function assign(ride, car) {
  try {
    await api(`/api/dispatch/rides/${ride.id}/assign`, { method: "POST", body: { shift_id: car.id } });
    toast(`Resa ${ride.id} är skickad till bil ${car.car_number}. Föraren har 30 sekunder på sig att svara.`);
    showCandidates = false;
    await load();
  } catch (err) { toast(err.message, true); }
}

async function cancelRide(ride) {
  const reason = prompt(`Avboka resa ${ride.id}? Skriv en kort orsak (kunden och föraren får besked).`, "Avbokad av trafikledningen");
  if (reason === null) return;
  try {
    await api(`/api/dispatch/rides/${ride.id}/cancel`, { method: "POST", body: { reason } });
    toast(`Resa ${ride.id} är avbokad.`);
    await load();
  } catch (err) { toast(err.message, true); }
}

/** For a car whose phone died, or a pass left open: the driver is logged out of the car,
    and a ride it had (unless the customer is in the car) goes back in the queue. */
async function endShift(car) {
  const ride = car.ride_id ? data.rides.find((r) => r.id === car.ride_id) : null;
  if (ride?.status === "on_trip") {
    toast(`Bil ${car.car_number} kör en kund just nu. Ring föraren och be hen avsluta resan först.`, true);
    return;
  }
  const extra = ride ? ` Resa ${ride.id} går tillbaka i kön och skickas till en annan bil.` : "";
  const reason = prompt(`Avsluta passet för bil ${car.car_number} (${car.driver_name})?${extra}\n\nSkriv en kort orsak:`,
                        car.lost_contact ? "Tappade kontakten" : "Avslutat av trafikledningen");
  if (reason === null) return;
  try {
    const result = await api(`/api/traffic/shifts/${car.id}/end`, { method: "POST", body: { reason: reason || "Avslutat av trafikledningen" } });
    toast(result.ride_returned ? `Passet är avslutat. Resa ${result.ride_returned} väntar på en ny bil.` : "Passet är avslutat.");
    if (selected?.type === "car" && selected.id === car.id) selected = null;
    await load();
  } catch (err) { toast(err.message, true); }
}

async function acknowledge(alarm) {
  try {
    await api(`/api/traffic/alarms/${alarm.id}/acknowledge`, { method: "POST" });
    await load();
  } catch (err) { toast(err.message, true); }
}

async function resume() {
  try {
    await api("/api/traffic/resume", { method: "POST" });
    toast("Automatisk utdelning är igång igen.");
    await load();
  } catch (err) { toast(err.message, true); }
}

$("#resume").addEventListener("click", resume);

$("#mode").addEventListener("click", async () => {
  const mode = data.dispatch?.mode;
  if (mode === "fallback") return resume();
  const on = mode !== "auto";
  if (!on && !confirm("Stänga av automatisk utdelning? Nya bokningar måste då skickas till bilarna för hand.")) return;
  try {
    await api("/api/dispatch/settings", { method: "PUT", body: { auto_dispatch: on } });
    toast(on ? "Automatisk utdelning är på." : "Automatisk utdelning är av. Skicka bokningarna för hand.");
    await load();
  } catch (err) { toast(err.message, true); }
});

$("#simulate").addEventListener("click", async () => {
  $(".menu").open = false;
  if (!confirm("Testa reservläget? Den automatiska utdelningen får ett simulerat fel, och efter tre misslyckade försök " +
               "slår systemet över till manuell utdelning. Du avslutar testet med Återgå till automatik.")) return;
  try {
    await api("/api/traffic/simulate-failure", { method: "POST" });
    toast("Utdelningen fallerar nu med flit. Reservläget slår till inom några sekunder.");
  } catch (err) { toast(err.message, true); }
});

$("#history-open").addEventListener("click", async () => {
  $(".menu").open = false;
  const list = $("#history-list");
  list.replaceChildren(el("p", { class: "empty" }, "Hämtar …"));
  $("#history-dialog").showModal();
  try {
    const rows = await api("/api/traffic/alarms/history");
    list.replaceChildren(...(rows.length ? rows.map((a) => el("div", { class: `item alarm ${a.severity}` },
      el("div", { class: "item-top" },
        el("span", { class: `sev ${a.severity}` }, a.severity === "critical" ? "Akut" : "Varning"),
        el("span", { class: "item-sub" }, `${fmtTime.format(new Date(a.raised_at))}–${fmtTime.format(new Date(a.resolved_at))}`)),
      el("p", { style: "margin:6px 0 0" }, a.message))) : [el("p", { class: "empty" }, "Inga lösta larm det senaste dygnet.")]));
  } catch (err) { list.replaceChildren(el("p", { class: "empty" }, err.message)); }
});

// ---------- Side tabs ----------

document.querySelectorAll(".side-tabs [role=tab]").forEach((tab) => tab.addEventListener("click", () => {
  document.querySelectorAll(".side-tabs [role=tab]").forEach((t) => t.setAttribute("aria-selected", t === tab));
  for (const name of ["alarms", "rides", "cars"]) $(`#list-${name}`).hidden = name !== tab.dataset.list;
}));

start();
