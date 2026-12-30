/*
 * TaxiFlow customer app.
 *
 * Flow: choose pickup and destination -> see a fixed price for each car type
 * -> pick one -> log in or create an account -> book.
 *
 * Address search uses OpenStreetMap's Nominatim. Its rules allow at most one
 * search per second and no search-as-you-type, so we only search when the
 * customer presses Enter. Popular places are filtered locally while typing.
 */

const $ = (s) => document.querySelector(s);
const kr = (ore) => `${Math.round(ore / 100).toLocaleString("sv-SE")} kr`;
const timeFmt = new Intl.DateTimeFormat("sv-SE", { hour: "2-digit", minute: "2-digit" });
const dayFmt = new Intl.DateTimeFormat("sv-SE", { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });

const CLASSES = {
  standard: { name: "Standard", desc: "Upp till 4 personer" },
  kombi: { name: "Kombi", desc: "Upp till 4 personer, extra bagageplats" },
  storbil: { name: "Storbil", desc: "Upp till 8 personer" },
  rullstol: { name: "Rullstolsanpassad", desc: "Plats för rullstol och 3 personer" },
};
const CAR_SVG = '<svg viewBox="0 0 44 28" aria-hidden="true"><path d="M5 17l4-8a4 4 0 0 1 3.6-2.3h18.8A4 4 0 0 1 35 9l4 8v6a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2z" fill="#23262D"/><rect x="17" y="2" width="10" height="5" rx="1.5" fill="#FFC72C"/><circle cx="13" cy="24" r="3.5" fill="#646A73"/><circle cx="31" cy="24" r="3.5" fill="#646A73"/><path d="M11 15l2.6-5h16.8l2.6 5z" fill="#AFC4D6"/></svg>';

const state = {
  pickup: null, dropoff: null, focus: "pickup",
  passengers: 1, quote: null, selected: null, places: [],
  pendingBooking: false,
};

// ---------- Token (kept on this device so the customer stays logged in) ----------

let token = null;
try { token = localStorage.getItem("customer_token"); } catch { /* storage blocked */ }
function saveToken(value) {
  token = value;
  try { value ? localStorage.setItem("customer_token", value) : localStorage.removeItem("customer_token"); } catch { /* ignore */ }
  updateAccountUi();
}

async function api(path, { method = "GET", body, form, auth = false } = {}) {
  const headers = {};
  if (auth && token) headers.Authorization = `Bearer ${token}`;
  let payload;
  if (form) payload = new URLSearchParams(form);
  else if (body !== undefined) { headers["Content-Type"] = "application/json"; payload = JSON.stringify(body); }
  const res = await fetch(path, { method, headers, body: payload });
  if (res.status === 401 && auth) { saveToken(null); throw new Error("Logga in igen för att fortsätta."); }
  if (!res.ok) {
    const data = await res.json().catch(() => ({}));
    const d = data.detail;
    throw new Error(typeof d === "string" ? d : Array.isArray(d) ? d.map((x) => x.msg.replace(/^Value error, /, "")).join(" ") : "Något gick fel. Försök igen.");
  }
  return res.status === 204 ? null : res.json();
}

function toast(msg) {
  const t = $("#toast");
  t.textContent = msg; t.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => (t.hidden = true), 3200);
}

// ---------- Map ----------

const map = L.map("map", { zoomControl: false }).setView([62.40, 17.32], 11);
L.control.zoom({ position: "topright" }).addTo(map);
L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
  maxZoom: 19,
  attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
}).addTo(map);

const icons = {
  pickup: L.divIcon({ className: "", html: '<div class="pin pin-from"></div>', iconSize: [22, 22], iconAnchor: [11, 11] }),
  dropoff: L.divIcon({ className: "", html: '<div class="pin pin-to"></div>', iconSize: [22, 22], iconAnchor: [11, 11] }),
};
const markers = { pickup: null, dropoff: null };
// The map shares the screen with the sheet; tell Leaflet when its size changes
if ("ResizeObserver" in window) new ResizeObserver(() => map.invalidateSize()).observe(document.getElementById("map"));
let line = null;

function drawMap() {
  for (const kind of ["pickup", "dropoff"]) {
    const p = state[kind];
    if (markers[kind]) { map.removeLayer(markers[kind]); markers[kind] = null; }
    if (p) markers[kind] = L.marker([p.lat, p.lon], { icon: icons[kind], title: kind === "pickup" ? "Hämtning" : "Resmål" }).addTo(map);
  }
  if (line) { map.removeLayer(line); line = null; }
  if (state.pickup && state.dropoff) {
    line = L.polyline([[state.pickup.lat, state.pickup.lon], [state.dropoff.lat, state.dropoff.lon]],
      { color: "#23262D", weight: 3, dashArray: "6 8" }).addTo(map);
    map.fitBounds(line.getBounds(), { padding: [50, 50] });
  } else if (state.pickup || state.dropoff) {
    const p = state.pickup || state.dropoff;
    map.setView([p.lat, p.lon], 14);
  }
}

map.on("click", async (e) => {
  const kind = state.focus;
  const point = { address: "Vald plats på kartan", lat: e.latlng.lat, lon: e.latlng.lng };
  setPoint(kind, point);
  point.address = await reverseGeocode(point.lat, point.lon);
  if (state[kind] === point) setPoint(kind, point);
});

// ---------- Places and address search ----------

let lastNominatim = 0;
async function nominatim(path, params) {
  const wait = 1100 - (Date.now() - lastNominatim);      // max one request per second
  if (wait > 0) await new Promise((r) => setTimeout(r, wait));
  lastNominatim = Date.now();
  const url = new URL(`https://nominatim.openstreetmap.org/${path}`);
  for (const [k, v] of Object.entries({ format: "jsonv2", "accept-language": "sv", ...params })) url.searchParams.set(k, v);
  const res = await fetch(url);
  if (!res.ok) throw new Error("Adressökningen svarar inte just nu.");
  return res.json();
}

async function reverseGeocode(lat, lon) {
  try {
    const r = await nominatim("reverse", { lat, lon, zoom: 18 });
    const a = r.address || {};
    const street = [a.road, a.house_number].filter(Boolean).join(" ");
    const town = a.city || a.town || a.village || a.suburb || "";
    return [street, town].filter(Boolean).join(", ") || r.display_name || "Vald plats på kartan";
  } catch {
    return "Vald plats på kartan";
  }
}

async function searchAddress(text) {
  const results = await nominatim("search", {
    q: text, countrycodes: "se", limit: 6, bounded: 1,
    viewbox: "15.5,63.9,19.4,62.0",                         // Västernorrland
  });
  return results.map((r) => ({ address: r.display_name.split(",").slice(0, 3).join(","), lat: Number(r.lat), lon: Number(r.lon), kind: "Adress" }));
}

const inputs = { pickup: $("#pickup-input"), dropoff: $("#dropoff-input") };

function showSuggestions(items) {
  const list = $("#suggestions");
  list.replaceChildren(...items.map((item) => {
    const li = document.createElement("li");
    li.setAttribute("role", "option");
    const text = document.createElement("span");
    text.textContent = item.address;
    const kind = document.createElement("span");
    kind.className = "kind";
    kind.textContent = item.kind || "";
    li.append(text, kind);
    li.addEventListener("mousedown", (e) => { e.preventDefault(); pick(item); });
    return li;
  }));
  list.hidden = items.length === 0;
  $("#map-hint").hidden = items.length > 0;
}

function localSuggestions(text) {
  const t = text.trim().toLowerCase();
  const places = state.places.filter((p) => !t || p.name.toLowerCase().includes(t))
    .map((p) => ({ address: p.name, lat: p.lat, lon: p.lon, kind: "Populär plats" }));
  const extra = state.focus === "pickup" && !t ? [{ address: "Min position", gps: true, kind: "" }] : [];
  return [...extra, ...places];           // the list scrolls, so every place is reachable
}

async function pick(item) {
  $("#suggestions").hidden = true;
  $("#map-hint").hidden = false;
  if (item.gps) return locate();
  setPoint(state.focus, { address: item.address, lat: item.lat, lon: item.lon });
  if (state.focus === "pickup" && !state.dropoff) inputs.dropoff.focus();
  else inputs[state.focus].blur();
}

for (const kind of ["pickup", "dropoff"]) {
  const input = inputs[kind];
  input.addEventListener("focus", () => { state.focus = kind; input.select(); showSuggestions(localSuggestions("")); });
  input.addEventListener("input", () => showSuggestions(localSuggestions(input.value)));
  input.addEventListener("blur", () => setTimeout(() => { $("#suggestions").hidden = true; $("#map-hint").hidden = false; }, 150));
  input.addEventListener("keydown", async (e) => {
    if (e.key !== "Enter") return;
    e.preventDefault();
    const text = input.value.trim();
    if (text.length < 3) return;
    try {
      const found = await searchAddress(text);
      showSuggestions([...localSuggestions(text), ...found]);
      if (!found.length && !localSuggestions(text).length) showError("Hittade ingen adress i Västernorrland. Prova en annan stavning eller klicka på kartan.");
    } catch (err) { showError(err.message); }
  });
}

function setPoint(kind, point) {
  state[kind] = point;
  inputs[kind].value = point ? point.address : "";
  drawMap();
  requestQuote();
}

function locate() {
  if (!navigator.geolocation) return showError("Din webbläsare kan inte visa din position.");
  toast("Hämtar din position…");
  navigator.geolocation.getCurrentPosition(async (pos) => {
    const point = { address: "Min position", lat: pos.coords.latitude, lon: pos.coords.longitude };
    setPoint("pickup", point);
    point.address = await reverseGeocode(point.lat, point.lon);
    if (state.pickup === point) setPoint("pickup", point);
  }, () => showError("Kunde inte hämta din position. Tillåt platsåtkomst eller välj adress."),
  { enableHighAccuracy: true, timeout: 10000 });
}
$("#locate").addEventListener("click", () => { state.focus = "pickup"; locate(); });

// ---------- When and how many ----------

const pickupAt = $("#pickup-at");
document.querySelectorAll('input[name="when"]').forEach((r) => r.addEventListener("change", () => {
  const later = r.value === "later" && r.checked;
  pickupAt.hidden = !later;
  if (later && !pickupAt.value) {
    const d = new Date(Date.now() + 60 * 60 * 1000);
    d.setMinutes(Math.ceil(d.getMinutes() / 5) * 5, 0, 0);
    pickupAt.value = new Date(d - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
  }
  requestQuote();
}));
pickupAt.addEventListener("change", requestQuote);

function setPassengers(n) {
  state.passengers = Math.min(8, Math.max(1, n));
  $("#pax").textContent = state.passengers;
  $("#pax-label").textContent = state.passengers === 1 ? "person" : "personer";
  $("#pax-minus").disabled = state.passengers === 1;
  $("#pax-plus").disabled = state.passengers === 8;
  requestQuote();
}
$("#pax-minus").addEventListener("click", () => setPassengers(state.passengers - 1));
$("#pax-plus").addEventListener("click", () => setPassengers(state.passengers + 1));

// ---------- Quote ----------

function showError(msg) {
  const e = $("#quote-error");
  e.textContent = msg || "";
  e.hidden = !msg;
}

let quoteSeq = 0;
async function requestQuote() {
  showError("");
  if (!state.pickup || !state.dropoff) { $("#quote").hidden = true; return; }
  const later = document.querySelector('input[name="when"]:checked').value === "later";
  const body = { pickup: state.pickup, dropoff: state.dropoff, passengers: state.passengers };
  if (later) {
    if (!pickupAt.value) return;
    body.pickup_at = new Date(pickupAt.value).toISOString();
  }
  const seq = ++quoteSeq;
  try {
    const quote = await api("/api/quotes", { method: "POST", body });
    if (seq !== quoteSeq) return;                 // a newer request is on its way
    state.quote = quote;
    if (!quote.options.some((o) => o.vehicle_class === state.selected)) state.selected = null;
    renderQuote();
  } catch (err) {
    if (seq !== quoteSeq) return;
    $("#quote").hidden = true;
    showError(err.message);
  }
}

function renderQuote() {
  const q = state.quote;
  const km = (q.distance_m / 1000).toLocaleString("sv-SE", { maximumFractionDigits: 1 });
  const min = Math.round(q.duration_s / 60);
  const when = document.querySelector('input[name="when"]:checked').value === "later"
    ? `Hämtning ${dayFmt.format(new Date(q.pickup_at))}` : "Hämtning så snart som möjligt";
  $("#trip-facts").textContent = `Ca ${km} km och ${min} min. ${when}.`;

  $("#classes").replaceChildren(...q.options.map((o) => {
    const c = CLASSES[o.vehicle_class];
    const b = document.createElement("button");
    b.type = "button";
    b.className = "car";
    b.setAttribute("role", "radio");
    b.setAttribute("aria-checked", String(state.selected === o.vehicle_class));
    b.innerHTML = CAR_SVG;
    const text = document.createElement("span");
    const name = document.createElement("span"); name.className = "car-name"; name.textContent = c.name;
    const desc = document.createElement("span"); desc.className = "car-desc"; desc.textContent = c.desc;
    text.append(name, desc);
    const price = document.createElement("span"); price.className = "car-price"; price.textContent = kr(o.price_ore);
    const cmp = document.createElement("span"); cmp.className = "car-cmp"; cmp.textContent = `Jämförpris ${kr(o.comparison_price_ore)}`;
    price.append(cmp);
    b.append(text, price);
    b.addEventListener("click", () => { state.selected = o.vehicle_class; renderQuote(); });
    return b;
  }));

  const chosen = q.options.find((o) => o.vehicle_class === state.selected);
  const book = $("#book");
  book.disabled = !chosen;
  book.textContent = chosen ? `Boka ${CLASSES[chosen.vehicle_class].name.toLowerCase()}, fast pris ${kr(chosen.price_ore)}` : "Välj en bil";
  $("#quote-expiry").textContent = `Fast pris, inklusive moms. Priset gäller till kl. ${timeFmt.format(new Date(q.expires_at))}.`;
  $("#quote").hidden = false;
}

// ---------- Booking ----------

$("#book").addEventListener("click", () => {
  if (!token) { state.pendingBooking = true; openAccount("login"); return; }
  book();
});

async function book() {
  const chosen = state.quote?.options.find((o) => o.vehicle_class === state.selected);
  if (!chosen) return;
  const button = $("#book");
  button.disabled = true;
  try {
    const ride = await api("/api/rides", { method: "POST", auth: true,
      body: { quote_token: chosen.quote_token, note_to_driver: $("#note").value } });
    $("#booked-text").textContent = ride.is_prebooked
      ? `Vi hämtar dig ${dayFmt.format(new Date(ride.pickup_at))} vid ${ride.pickup_address}. Fast pris ${kr(ride.price_ore)}.`
      : `Vi letar upp närmaste lediga bil till ${ride.pickup_address}. Fast pris ${kr(ride.price_ore)}.`;
    $("#booked-dialog").showModal();
    if (!ride.is_prebooked) loadActive();
    setPoint("dropoff", null);
    $("#note").value = "";
    state.selected = null;
  } catch (err) {
    if (/gått ut|passerat/.test(err.message)) { toast("Priset hann gå ut – här är ett nytt pris."); requestQuote(); }
    else showError(err.message);
  } finally {
    button.disabled = false;
  }
}

$("#booked-ok").addEventListener("click", () => { $("#booked-dialog").close(); });

// ---------- Account ----------

function openAccount(mode) {
  setMode(mode);
  $("#account-dialog").showModal();
}

function setMode(mode) {
  $("#account-title").textContent = mode === "login" ? "Logga in" : "Skapa konto";
  document.querySelectorAll("#account-dialog [role=tab]").forEach((t) => t.setAttribute("aria-selected", String(t.dataset.mode === mode)));
  $("#login-form").hidden = mode !== "login";
  $("#register-form").hidden = mode !== "register";
}
document.querySelectorAll("#account-dialog [role=tab]").forEach((t) => t.addEventListener("click", () => setMode(t.dataset.mode)));
$("#account-close").addEventListener("click", () => { state.pendingBooking = false; $("#account-dialog").close(); });

async function afterLogin(accessToken, role) {
  if (role !== "customer") { throw new Error("Det här kontot är inte ett kundkonto."); }
  saveToken(accessToken);
  connect();
  loadActive();
  $("#account-dialog").close();
  toast("Du är inloggad.");
  if (state.pendingBooking) { state.pendingBooking = false; book(); }
}

for (const [formId, handler] of [
  ["#login-form", (fd) => api("/api/auth/login", { method: "POST", form: fd })],
  ["#register-form", (fd) => api("/api/customers/register", { method: "POST", body: Object.fromEntries(fd) })],
]) {
  $(formId).addEventListener("submit", async (e) => {
    e.preventDefault();
    const error = e.target.querySelector(".error");
    error.hidden = true;
    try {
      const data = await handler(new FormData(e.target));
      await afterLogin(data.access_token, data.role);
      e.target.reset();
    } catch (err) {
      error.textContent = err.message;
      error.hidden = false;
    }
  });
}

$("#nav-account").addEventListener("click", () => {
  if (token) { saveToken(null); if (ws) ws.close(); renderLive(null); toast("Du är utloggad."); location.hash = "#boka"; }
  else openAccount("login");
});

function updateAccountUi() {
  $("#nav-account").textContent = token ? "Logga ut" : "Logga in";
  $("#nav-rides").hidden = !token;
}

// ---------- My rides ----------

const STATUS = { booked: "Bokad", assigned: "Bil på väg", accepted: "Bil på väg", arrived: "Bilen är framme",
  on_trip: "Pågår", completed: "Klar", cancelled: "Avbokad", no_show: "Uteblev" };

async function loadRides() {
  const list = $("#ride-list");
  if (!token) { list.replaceChildren(); openAccount("login"); return; }
  try {
    const rides = await api("/api/rides/mine", { auth: true });
    if (!rides.length) {
      const li = document.createElement("li"); li.className = "empty"; li.textContent = "Du har inga resor än.";
      return list.replaceChildren(li);
    }
    list.replaceChildren(...rides.map((r) => {
      const li = document.createElement("li"); li.className = "ride";
      const top = document.createElement("div"); top.className = "ride-top";
      const when = document.createElement("span"); when.className = "ride-when"; when.textContent = dayFmt.format(new Date(r.pickup_at));
      const price = document.createElement("span"); price.className = "ride-price"; price.textContent = kr(r.price_ore);
      top.append(when, price);
      const route = document.createElement("div"); route.className = "ride-route";
      for (const [cls, text] of [["dot dot-from", r.pickup_address], ["dot dot-to", r.dropoff_address]]) {
        const s = document.createElement("span"); const d = document.createElement("i"); d.className = cls;
        s.append(d, document.createTextNode(text)); route.append(s);
      }
      const foot = document.createElement("div"); foot.className = "ride-foot";
      const st = document.createElement("span"); st.className = `status status-${r.status}`; st.textContent = STATUS[r.status] || r.status;
      const info = document.createElement("span"); info.textContent = `${CLASSES[r.vehicle_class].name}, varav moms ${kr(r.vat_ore)}`;
      foot.append(st, info);
      if (r.status === "completed") {
        const receipt = document.createElement("button"); receipt.className = "btn btn-small"; receipt.textContent = "Kvitto";
        receipt.addEventListener("click", () => showReceipt(r.id));
        foot.append(receipt);
      }
      if (["booked", "assigned", "accepted"].includes(r.status)) {
        const cancel = document.createElement("button"); cancel.className = "btn btn-small"; cancel.textContent = "Avboka";
        cancel.addEventListener("click", async () => {
          if (!confirm("Vill du avboka resan?")) return;
          try { await api(`/api/rides/${r.id}/cancel`, { method: "POST", auth: true, body: {} }); toast("Resan är avbokad."); loadRides(); }
          catch (err) { toast(err.message); }
        });
        foot.append(cancel);
      }
      li.append(top, route, foot);
      return li;
    }));
  } catch (err) { toast(err.message); }
}

// ---------- Price list ----------

async function loadPrices() {
  const tariffs = await api("/api/prices");
  const byClass = {};
  for (const t of tariffs) (byClass[t.vehicle_class] ||= {})[t.period] = t;
  $("#price-table").replaceChildren(...Object.entries(byClass).map(([vc, periods]) => {
    const card = document.createElement("section"); card.className = "price-card";
    const h = document.createElement("h2"); h.textContent = CLASSES[vc].name;
    const table = document.createElement("table");
    const rows = [["", "Dag", "Kväll och helg"],
      ["Startavgift", periods.dag?.start_fee_ore, periods.kvall_helg?.start_fee_ore],
      ["Per km", periods.dag?.per_km_ore, periods.kvall_helg?.per_km_ore],
      ["Per minut", periods.dag?.per_minute_ore, periods.kvall_helg?.per_minute_ore],
      ["Lägsta pris", periods.dag?.minimum_fare_ore, periods.kvall_helg?.minimum_fare_ore],
      ["Jämförpris", periods.dag?.comparison_price_ore, periods.kvall_helg?.comparison_price_ore]];
    rows.forEach((row, i) => {
      const tr = document.createElement("tr");
      row.forEach((cell, j) => {
        const c = document.createElement(i === 0 ? "th" : "td");
        c.textContent = i === 0 || j === 0 ? cell : (cell == null ? "–" : kr(cell));
        if (row[0] === "Jämförpris" && j > 0) c.className = "cmp-big";
        tr.append(c);
      });
      table.append(tr);
    });
    card.append(h, table);
    return card;
  }));
}

// ---------- The ride in progress (live) ----------

let liveRide = null, carMarker = null;
const carIcon = L.divIcon({ className: "", html: '<div class="car-pin">🚕</div>', iconSize: [30, 30], iconAnchor: [15, 15] });
const LIVE_TEXT = {
  booked: ["Vi letar efter en bil", "Du får besked så fort en förare har tackat ja."],
  assigned: ["Vi letar efter en bil", "En förare har fått din resa."],
  accepted: ["Bilen är på väg", ""],
  arrived: ["Bilen är framme", "Din taxi väntar vid upphämtningsplatsen."],
  on_trip: ["Trevlig resa!", ""],
  completed: ["Framme! Tack för resan", "Ditt kvitto är klart."],
  cancelled: ["Resan är avbokad", ""],
  no_show: ["Föraren hittade dig inte", "Resan är avslutad. Kontakta oss om något blev fel."],
};

function renderLive(ride, position) {
  liveRide = ride;
  const box = $("#live");
  if (!ride) { box.hidden = true; removeCar(); return; }
  const [title, sub] = LIVE_TEXT[ride.status] || [ride.status, ""];
  $("#live-title").textContent = title;
  let subText = sub;
  if (ride.status === "accepted" && ride.driver) subText = `${ride.driver.first_name} kör bil ${ride.vehicle.car_number} och hämtar dig vid ${ride.pickup_address}.`;
  if (ride.status === "on_trip") subText = `På väg till ${ride.dropoff_address}.`;
  $("#live-sub").textContent = subText;
  const hasCar = ride.vehicle && ["accepted", "arrived", "on_trip"].includes(ride.status);
  $("#live-car").hidden = !hasCar;
  if (hasCar) {
    $("#live-plate").textContent = ride.vehicle.registration;
    $("#live-car-text").textContent = `${ride.vehicle.color ? ride.vehicle.color.toLowerCase() + " " : ""}${ride.vehicle.make} ${ride.vehicle.model}`;
  }
  setEta(ride.status === "accepted" ? ride.eta_s : null);
  $("#live-cancel").hidden = !["booked", "assigned", "accepted"].includes(ride.status);
  $("#live-receipt").hidden = ride.status !== "completed";
  $("#live-close").hidden = !["completed", "cancelled", "no_show"].includes(ride.status);
  box.hidden = false;
  showMeetingPoint(ride);
  if (position && hasCar) moveCar(position.lat, position.lon);
  if (!hasCar) removeCar();
}

function setEta(seconds) {
  const eta = $("#live-eta");
  eta.hidden = !seconds;
  if (seconds) eta.textContent = `${Math.max(1, Math.round(seconds / 60))} min`;
}

function moveCar(lat, lon) {
  if (!carMarker) carMarker = L.marker([lat, lon], { icon: carIcon, zIndexOffset: 1000, title: "Din taxi" }).addTo(map);
  else carMarker.setLatLng([lat, lon]);
  if (liveRide && liveRide.status !== "on_trip") {
    // The live card makes the sheet taller and the map shorter: measure first
    map.invalidateSize();
    map.fitBounds(L.latLngBounds([[lat, lon], [liveRide.pickup_lat, liveRide.pickup_lon]]),
      { paddingTopLeft: [40, 40], paddingBottomRight: [40, 60], maxZoom: 16 });
  }
}
function removeCar() {
  if (carMarker) { map.removeLayer(carMarker); carMarker = null; }
  if (meetMarker) { map.removeLayer(meetMarker); meetMarker = null; }
}
/** Where the car picks you up, kept on the map while you wait, whatever the form shows. */
let meetMarker = null;
function showMeetingPoint(ride) {
  const show = ["assigned", "accepted", "arrived"].includes(ride.status);
  if (!show) { if (meetMarker) { map.removeLayer(meetMarker); meetMarker = null; } return; }
  if (!meetMarker) meetMarker = L.marker([ride.pickup_lat, ride.pickup_lon], { icon: icons.pickup, zIndexOffset: 500, title: "Här hämtas du" }).addTo(map);
  else meetMarker.setLatLng([ride.pickup_lat, ride.pickup_lon]);
}

async function loadActive() {
  if (!token) return renderLive(null);
  try {
    const ride = await api("/api/rides/active", { auth: true });
    renderLive(ride, ride?.vehicle_position);
  } catch { /* shown again on the next update */ }
}

$("#live-cancel").addEventListener("click", async () => {
  if (!liveRide || !confirm("Vill du avboka resan?")) return;
  try {
    await api(`/api/rides/${liveRide.id}/cancel`, { method: "POST", auth: true, body: {} });
    toast("Resan är avbokad.");
  } catch (err) { toast(err.message); }
  loadActive();
});
$("#live-close").addEventListener("click", () => renderLive(null));
$("#live-receipt").addEventListener("click", () => showReceipt(liveRide.id));

// ---------- Receipt ----------

async function showReceipt(rideId) {
  try {
    const r = await api(`/api/rides/${rideId}/receipt`, { auth: true });
    const rows = [
      ["Kvittonummer", r.receipt_number], ["Företag", `${r.company_name}, org.nr ${r.company_org_nr}`],
      ["Från", r.pickup_address], ["Till", r.dropoff_address],
      ["Start", dayFmt.format(new Date(r.started_at))], ["Slut", dayFmt.format(new Date(r.completed_at))],
      ["Körd sträcka", `${(r.distance_m / 1000).toLocaleString("sv-SE", { maximumFractionDigits: 1 })} km`],
      ["Restid", `${Math.max(1, Math.round(r.duration_s / 60))} min`],
      ["Bil", `${r.car_number}, ${r.vehicle_registration}`], ["Förarnummer", r.driver_number],
      ["Pris", r.price_type], ["Varav moms " + r.vat_rate_percent + " %", kr(r.vat_ore)], ["Att betala", kr(r.price_ore)],
    ];
    $("#receipt-body").replaceChildren(...rows.flatMap(([k, v], i) => {
      const dt = document.createElement("dt"); dt.textContent = k;
      const dd = document.createElement("dd"); dd.textContent = v;
      if (i === rows.length - 1) dd.className = "total";
      return [dt, dd];
    }));
    $("#receipt-dialog").showModal();
  } catch (err) { toast(err.message); }
}
$("#receipt-close").addEventListener("click", () => $("#receipt-dialog").close());
$("#receipt-print").addEventListener("click", () => window.print());

// ---------- Live updates over WebSocket ----------

let ws = null, retry = 1000;
function connect() {
  if (!token || ws) return;
  ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws?token=${encodeURIComponent(token)}`);
  ws.onopen = () => { retry = 1000; loadActive(); };
  ws.onmessage = (e) => {
    const m = JSON.parse(e.data);
    if (m.type === "ride.updated") {
      const was = liveRide?.status;
      renderLive(m.ride, m.ride.vehicle_position);
      if (m.ride.status === "accepted" && was !== "accepted") toast("En förare har tackat ja – bilen är på väg!");
      if (m.ride.status === "arrived") { toast("Din taxi är framme!"); if (navigator.vibrate) navigator.vibrate(300); }
      if (!$("#view-resor").hidden) loadRides();
    } else if (m.type === "vehicle.position" && liveRide && m.ride_id === liveRide.id) {
      moveCar(m.lat, m.lon);
      if (m.eta_s) setEta(m.eta_s);
    }
  };
  ws.onclose = () => { ws = null; if (token) setTimeout(connect, retry); retry = Math.min(retry * 2, 30000); };
}
setInterval(() => { if (ws?.readyState === 1) ws.send("ping"); }, 25000);

// ---------- Views ----------

function route() {
  const view = (location.hash.slice(1) || "boka");
  for (const v of ["boka", "resor", "priser"]) $(`#view-${v}`).hidden = v !== view;
  if (view === "boka") setTimeout(() => map.invalidateSize(), 50);
  if (view === "resor") loadRides();
  if (view === "priser") loadPrices().catch((e) => toast(e.message));
}
window.addEventListener("hashchange", route);

// ---------- Start ----------

api("/api/places").then((p) => (state.places = p)).catch(() => {});
updateAccountUi();
setPassengers(1);
route();
if (token) { connect(); loadActive(); }

if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("sw.js").catch(() => { /* the app works without it */ });
}
