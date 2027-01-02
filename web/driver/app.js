/*
 * TaxiFlow driver app.
 *
 * Screens: log in -> (change temporary password) -> choose a car -> on shift.
 * On shift the app shares the car's position, receives offers over the
 * WebSocket and walks the driver through each step of the ride.
 *
 * Test mode (for a computer without GPS): click the map to move the car.
 * When a ride is active the car then also drives itself towards the next stop.
 */

const $ = (s) => document.querySelector(s);
const kr = (ore) => `${Math.round(ore / 100).toLocaleString("sv-SE")} kr`;
const mins = (s) => `${Math.max(1, Math.round(s / 60))} min`;
const km = (m) => `${(m / 1000).toLocaleString("sv-SE", { maximumFractionDigits: 1 })} km`;
const STATUS = { available: "Ledig", offered: "Erbjudande", busy: "Upptagen", on_break: "Rast" };

let token = null;
try { token = localStorage.getItem("driver_token"); } catch { /* storage blocked */ }
let state = { shift: null, ride: null };
let me = null;

function saveToken(value) {
  token = value;
  try { value ? localStorage.setItem("driver_token", value) : localStorage.removeItem("driver_token"); } catch { /* ignore */ }
}

async function api(path, { method = "GET", body, form } = {}) {
  const headers = {};
  if (token) headers.Authorization = `Bearer ${token}`;
  let payload;
  if (form) payload = new URLSearchParams(form);
  else if (body !== undefined) { headers["Content-Type"] = "application/json"; payload = JSON.stringify(body); }
  const res = await fetch(path, { method, headers, body: payload });
  if (res.status === 401 && token) { logout(); throw new Error("Du har loggats ut. Logga in igen."); }
  if (!res.ok) {
    const data = await res.json().catch(() => ({}));
    const d = data.detail;
    throw new Error(typeof d === "string" ? d : Array.isArray(d) ? d.map((x) => x.msg).join(" ") : "Något gick fel.");
  }
  return res.status === 204 ? null : res.json();
}

function toast(msg, ms = 3500) {
  const t = $("#toast");
  t.textContent = msg; t.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => (t.hidden = true), ms);
}

function show(screen) {
  for (const s of ["login", "password", "car", "shift"]) $(`#screen-${s}`).hidden = s !== screen;
  if (screen === "shift") setTimeout(() => map.invalidateSize(), 50);
}

function formError(form, message) {
  const e = form.querySelector(".error");
  e.textContent = message || "";
  e.hidden = !message;
}

// ---------- Start and login ----------

async function boot() {
  if (!token) return show("login");
  try {
    me = await api("/api/auth/me");
    if (me.role !== "driver") { logout(); return formError($("#login-form"), "Det här kontot är inte ett förarkonto."); }
    if (me.must_change_password) return show("password");
    $("#hello").textContent = `Hej ${me.full_name.split(" ")[0]}`;
    await refresh();
    connect();
  } catch { show("login"); }
}

$("#login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  formError(e.target, "");
  try {
    const data = await api("/api/auth/login", { method: "POST", form: new FormData(e.target) });
    saveToken(data.access_token);
    e.target.reset();
    boot();
  } catch (err) { formError(e.target, err.message); }
});

$("#password-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  formError(e.target, "");
  try {
    await api("/api/auth/change-password", { method: "POST", body: Object.fromEntries(new FormData(e.target)) });
    e.target.reset();
    toast("Ditt nya lösenord är sparat.");
    boot();
  } catch (err) { formError(e.target, err.message); }
});

function logout() {
  saveToken(null);
  if (ws) ws.close();
  show("login");
}
$("#logout").addEventListener("click", logout);

// ---------- Choose a car ----------

async function showCars() {
  show("car");
  const cars = await api("/api/driver/vehicles");
  const list = $("#car-list");
  list.replaceChildren(...cars.map((c) => {
    const b = document.createElement("button");
    b.className = "car";
    const num = Object.assign(document.createElement("span"), { className: "car-num", textContent: c.car_number });
    const name = document.createElement("span");
    const plate = Object.assign(document.createElement("span"), { className: "plate", textContent: c.registration });
    name.append(plate, document.createTextNode(`  ${c.make} ${c.model}`));
    const sub = Object.assign(document.createElement("span"), { className: "car-sub",
      textContent: `${c.color || ""} ${CLASS_NAMES[c.vehicle_class]}, ${c.seats} platser`.trim() });
    b.append(num, name, sub);
    b.addEventListener("click", () => startShift(c));
    return b;
  }));
  if (!cars.length) {
    list.replaceChildren(Object.assign(document.createElement("p"), { className: "muted", textContent: "Alla bilar är upptagna eller ur trafik. Kontakta trafikledningen." }));
  }
}
const CLASS_NAMES = { standard: "Standard", kombi: "Kombi", storbil: "Storbil", rullstol: "Rullstolsanpassad" };

async function startShift(car) {
  try {
    state = await api("/api/driver/shift/start", { method: "POST", body: { vehicle_id: car.id } });
    toast(`Körpass startat i bil ${car.car_number}. Kör försiktigt!`);
    render();
  } catch (err) {
    $("#car-error").textContent = err.message; $("#car-error").hidden = false;
    showCars();
  }
}

// ---------- Map ----------

const map = L.map("map", { zoomControl: false }).setView([62.39, 17.31], 13);
L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
  maxZoom: 19, attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
  className: "dark-tiles",
}).addTo(map);
const darkStyle = document.createElement("style");
darkStyle.textContent = ".dark-tiles { filter: invert(1) hue-rotate(180deg) brightness(.85) contrast(.9); }";
document.head.append(darkStyle);

const pin = (cls) => L.divIcon({ className: "", html: `<div class="${cls}"></div>`, iconSize: [26, 26], iconAnchor: [13, 13] });
let meMarker = null, stopMarker = null;

function drawMap() {
  const s = state.shift;
  if (s?.lat != null) {
    if (!meMarker) meMarker = L.marker([s.lat, s.lon], { icon: pin("me"), zIndexOffset: 1000 }).addTo(map);
    else meMarker.setLatLng([s.lat, s.lon]);
  }
  const target = nextStop();
  if (stopMarker) { map.removeLayer(stopMarker); stopMarker = null; }
  if (target) {
    stopMarker = L.marker([target.lat, target.lon], { icon: pin(target.kind === "pickup" ? "pin pin-from" : "pin pin-to") }).addTo(map);
    const points = [[target.lat, target.lon]];
    if (s?.lat != null) points.push([s.lat, s.lon]);
    map.fitBounds(L.latLngBounds(points), { padding: [60, 60], maxZoom: 15 });
  } else if (s?.lat != null) {
    map.setView([s.lat, s.lon], Math.max(map.getZoom(), 14));
  }
}

function nextStop() {
  const r = state.ride;
  if (!r) return null;
  if (["assigned", "accepted", "arrived"].includes(r.status)) return { kind: "pickup", lat: r.pickup_lat, lon: r.pickup_lon };
  if (r.status === "on_trip") return { kind: "dropoff", lat: r.dropoff_lat, lon: r.dropoff_lon };
  return null;
}

// ---------- Drawing the shift screen ----------

let countdownTimer = null;

async function refresh() {
  state = await api("/api/driver/state");
  render();
}

function render() {
  if (!state.shift) { stopGps(); releaseWakeLock(); return showCars(); }
  show("shift");
  startGps();
  keepScreenOn();
  const s = state.shift, r = state.ride;
  $("#car-chip").textContent = `Bil ${s.car_number}`;
  const chip = $("#status-chip");
  chip.textContent = STATUS[s.status];
  chip.className = `status-chip ${s.status}`;
  $("#toggle-break").textContent = s.status === "on_break" ? "Avsluta rasten" : "Ta rast";
  $("#gps-warn").hidden = s.lat != null;

  $("#panel-idle").hidden = !!r;
  $("#panel-offer").hidden = !(r && r.status === "assigned");
  $("#panel-ride").hidden = !(r && r.status !== "assigned");
  clearInterval(countdownTimer);

  if (!r) {
    $("#idle-title").textContent = s.status === "on_break" ? "Du har rast" : "Du är ledig";
    $("#idle-text").textContent = s.status === "on_break" ? "Du får inga körningar under rasten." : "Körningar dyker upp här. Håll appen öppen.";
    loadToday();
  } else if (r.status === "assigned") {
    renderOffer(r);
  } else {
    renderRide(r);
  }
  drawMap();
}

function renderOffer(r) {
  $("#offer-pickup").textContent = r.pickup_address;
  $("#offer-eta").textContent = r.eta_s ? `Ca ${mins(r.eta_s)} bort` : "";
  $("#offer-dropoff").textContent = r.dropoff_address;
  $("#offer-trip").textContent = `${CLASS_NAMES[r.vehicle_class]}, ${r.passengers} pers., fast pris ${kr(r.price_ore)}`;
  $("#offer-note").textContent = r.note_to_driver;
  $("#offer-note").hidden = !r.note_to_driver;
  const ends = new Date(r.offer_expires_at).getTime();
  const tick = () => {
    const left = Math.max(0, Math.round((ends - Date.now()) / 1000));
    $("#seconds").textContent = left;
    $("#ring").style.strokeDashoffset = String(100.5 * (1 - left / 30));
    if (left === 0) clearInterval(countdownTimer);
  };
  tick();
  countdownTimer = setInterval(tick, 1000);
  if (navigator.vibrate) navigator.vibrate([300, 150, 300]);
}

const PHASES = {
  accepted: { phase: "Kör till upphämtning", next: "Jag är framme", action: "arrived", stop: "pickup" },
  arrived: { phase: "Väntar på kunden", next: "Kunden är i bilen", action: "start", stop: "pickup" },
  on_trip: { phase: "Kör till resmålet", next: "Avsluta resan", action: "complete", stop: "dropoff" },
};

function renderRide(r) {
  const p = PHASES[r.status];
  if (!p) return;
  const pickup = p.stop === "pickup";
  $("#ride-phase").textContent = p.phase;
  $("#ride-dot").className = `dot ${pickup ? "dot-from" : "dot-to"}`;
  $("#ride-address").textContent = pickup ? r.pickup_address : r.dropoff_address;
  $("#ride-sub").textContent = pickup
    ? `Sedan till ${r.dropoff_address}`
    : `Fast pris ${kr(r.price_ore)}, inklusive moms`;
  $("#ride-note").textContent = r.note_to_driver;
  $("#ride-note").hidden = !r.note_to_driver || !pickup;
  const c = r.customer;
  $("#customer-row").hidden = !c || !pickup;
  if (c) {
    $("#customer-name").textContent = `${c.first_name}, ${r.passengers} pers.`;
    $("#call").href = `tel:${c.phone.replace(/[^\d+]/g, "")}`;
  }
  const lat = pickup ? r.pickup_lat : r.dropoff_lat, lon = pickup ? r.pickup_lon : r.dropoff_lon;
  $("#navigate").href = `https://www.google.com/maps/dir/?api=1&destination=${lat},${lon}&travelmode=driving`;
  $("#navigate").hidden = r.status === "arrived";
  $("#ride-next").textContent = p.next;
  $("#ride-next").dataset.action = p.action;
  $("#ride-noshow").hidden = r.status !== "arrived";
}

async function rideAction(action, confirmText) {
  if (confirmText && !confirm(confirmText)) return;
  try {
    state = await api(`/api/driver/rides/${state.ride.id}/${action}`, { method: "POST" });
    if (action === "complete") toast("Resan är klar. Kunden har fått sitt kvitto.");
    render();
  } catch (err) { toast(err.message); refresh(); }
}

$("#accept").addEventListener("click", () => rideAction("accept"));
$("#decline").addEventListener("click", () => rideAction("decline"));
$("#ride-next").addEventListener("click", (e) => rideAction(e.target.dataset.action));
$("#ride-noshow").addEventListener("click", () => rideAction("no-show", "Markera att kunden inte kom?"));

async function loadToday() {
  try {
    const t = await api("/api/driver/today");
    $("#stat-rides").textContent = t.rides;
    $("#stat-revenue").textContent = kr(t.revenue_ore);
  } catch { /* not important */ }
}

// ---------- Menu ----------

$("#menu-btn").addEventListener("click", () => {
  const open = $("#menu").hidden;
  $("#menu").hidden = !open;
  $("#menu-btn").setAttribute("aria-expanded", String(open));
});
$("#toggle-break").addEventListener("click", async () => {
  $("#menu").hidden = true;
  const status = state.shift.status === "on_break" ? "available" : "on_break";
  try { state = await api("/api/driver/status", { method: "POST", body: { status } }); render(); }
  catch (err) { toast(err.message); }
});
$("#end-shift").addEventListener("click", async () => {
  $("#menu").hidden = true;
  if (!confirm("Avsluta körpasset?")) return;
  try { state = await api("/api/driver/shift/end", { method: "POST" }); toast("Körpasset är avslutat. Tack för i dag!"); render(); }
  catch (err) { toast(err.message); }
});

// ---------- Position: real GPS or test mode ----------

let watchId = null, lastSent = 0, lastSentAt = null, testTimer = null;
// A real car sends its taximeter reading (GPS Guard compares it with the GPS). A phone has
// no taximeter, so only test mode pretends to have one: it counts the metres the test car
// drives – and not a click on the map, which is a jump the taximeter never saw.
let testOdometer = null;
const testMode = $("#test-mode");
try { testMode.checked = localStorage.getItem("driver_test_mode") === "1"; } catch { /* ignore */ }

async function sendPosition(lat, lon, heading = null, speed = null, force = false, accuracy = null) {
  const nowMs = Date.now();
  const moved = lastSentAt ? map.distance([lat, lon], lastSentAt) : Infinity;
  if (!force && nowMs - lastSent < 4000 && moved < 30) return;     // at most every 4 s unless moved 30 m
  lastSent = nowMs;
  lastSentAt = [lat, lon];
  state.shift.lat = lat; state.shift.lon = lon;
  if (meMarker) meMarker.setLatLng([lat, lon]);
  else drawMap();
  $("#gps-warn").hidden = true;
  try {
    const body = { lat, lon, heading, speed_kmh: speed };
    if (accuracy != null) body.accuracy_m = Math.min(10000, accuracy);
    if (testMode.checked && testOdometer != null) { body.odometer_m = testOdometer; body.accuracy_m = 5; }
    await api("/api/driver/position", { method: "POST", body });
  } catch { /* the next update will try again */ }
}

function startGps() {
  if (testMode.checked) { stopRealGps(); startTestDrive(); return; }
  stopTestDrive();
  if (watchId !== null || !navigator.geolocation) return;
  watchId = navigator.geolocation.watchPosition(
    (p) => sendPosition(p.coords.latitude, p.coords.longitude, p.coords.heading,
                        p.coords.speed != null ? p.coords.speed * 3.6 : null, false, p.coords.accuracy),
    () => { $("#gps-warn").hidden = false; },
    { enableHighAccuracy: true, maximumAge: 5000, timeout: 20000 },
  );
}
function stopRealGps() { if (watchId !== null) { navigator.geolocation.clearWatch(watchId); watchId = null; } }
function stopGps() { stopRealGps(); stopTestDrive(); }

testMode.addEventListener("change", () => {
  try { localStorage.setItem("driver_test_mode", testMode.checked ? "1" : "0"); } catch { /* ignore */ }
  toast(testMode.checked ? "Testläge: klicka på kartan för att flytta bilen." : "Testläget är av. Bilens GPS används.");
  startGps();
});

map.on("click", (e) => {
  if (!testMode.checked || !state.shift) return;
  sendPosition(e.latlng.lat, e.latlng.lng, null, null, true);
});

/** In test mode the car drives itself towards the next stop, fast-forwarded
 *  (about 60 m per second) so a demo ride takes a minute instead of ten. */
const TEST_STEP_M = 60;
function startTestDrive() {
  if (testTimer) return;
  if (testOdometer == null) testOdometer = 0;
  testTimer = setInterval(() => {
    const target = nextStop(), s = state.shift;
    if (!target || s?.lat == null || state.ride?.status === "arrived" || state.ride?.status === "assigned") return;
    const dist = map.distance([s.lat, s.lon], [target.lat, target.lon]);
    if (dist < 20) return;
    const step = Math.min(1, TEST_STEP_M / dist);
    testOdometer += dist * step;
    sendPosition(s.lat + (target.lat - s.lat) * step, s.lon + (target.lon - s.lon) * step, null,
                 dist * step * 3.6, true);
  }, 1000);
}
function stopTestDrive() { clearInterval(testTimer); testTimer = null; }

// ---------- Keep the screen on during the shift ----------

let wakeLock = null;
async function keepScreenOn() {
  if (wakeLock || !("wakeLock" in navigator)) return;
  try { wakeLock = await navigator.wakeLock.request("screen"); wakeLock.addEventListener("release", () => (wakeLock = null)); }
  catch { /* not allowed right now */ }
}
function releaseWakeLock() { if (wakeLock) { wakeLock.release(); wakeLock = null; } }
document.addEventListener("visibilitychange", () => { if (!document.hidden && state.shift) keepScreenOn(); });

// ---------- Live updates ----------

let ws = null, retry = 1000;
function connect() {
  if (!token || ws) return;
  const url = `${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws?token=${encodeURIComponent(token)}`;
  ws = new WebSocket(url);
  ws.onopen = () => { retry = 1000; $("#conn").className = "conn ok"; $("#conn").title = "Ansluten"; };
  ws.onmessage = (e) => {
    const m = JSON.parse(e.data);
    if (m.type === "offer") { toast("Ny körning!"); refresh(); }
    else if (m.type === "offer.withdrawn") { toast(m.reason === "timeout" ? "Erbjudandet gick ut." : "Erbjudandet är borta."); refresh(); }
    else if (m.type === "ride.cancelled") { toast("Kunden har avbokat resan.", 6000); refresh(); }
    else if (m.type === "ride.updated") refresh();
    else if (m.type === "shift.ended_by_staff") { toast(`Trafikledningen har avslutat ditt pass: ${m.reason}`, 8000); refresh(); }
  };
  ws.onclose = () => {
    ws = null;
    $("#conn").className = "conn"; $("#conn").title = "Ingen anslutning – försöker igen";
    if (token) setTimeout(connect, retry);
    retry = Math.min(retry * 2, 30000);
  };
}
setInterval(() => { if (ws?.readyState === 1) ws.send("ping"); }, 25000);
// Backup if the live connection is down: check every 10 seconds
setInterval(() => { if (token && state.shift && ws?.readyState !== 1) refresh().catch(() => {}); }, 10000);

if ("serviceWorker" in navigator) navigator.serviceWorker.register("sw.js").catch(() => {});
boot();
