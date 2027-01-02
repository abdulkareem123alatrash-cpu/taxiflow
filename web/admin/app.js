/*
 * TaxiFlow Admin – talks to the API at /api/...
 * Plain JavaScript. All text from the database is inserted with
 * textContent, never innerHTML, so it can never run as code.
 */

const $ = (sel) => document.querySelector(sel);
const fmtDate = new Intl.DateTimeFormat("sv-SE", { dateStyle: "medium" });
const fmtDateTime = new Intl.DateTimeFormat("sv-SE", { dateStyle: "short", timeStyle: "short" });

// ---------- API helper ----------

let token = sessionStorage.getItem("token");

async function api(path, { method = "GET", body, form } = {}) {
  const headers = {};
  if (token) headers.Authorization = `Bearer ${token}`;
  let payload;
  if (form) {
    payload = new URLSearchParams(form);
  } else if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    payload = JSON.stringify(body);
  }
  const response = await fetch(path, { method, headers, body: payload });
  if (response.status === 401 && token) {
    logout();
    throw new Error("Du har loggats ut. Logga in igen.");
  }
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(errorText(data.detail) || `Något gick fel (${response.status}).`);
  }
  return response.status === 204 ? null : response.json();
}

/** FastAPI sends validation errors as a list – turn them into one readable sentence. */
function errorText(detail) {
  if (!detail) return "";
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    return detail.map((d) => (d.msg || "").replace(/^Value error, /, "")).join(" ");
  }
  return String(detail);
}

// ---------- Small UI helpers ----------

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (key === "class") node.className = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value);
  }
  for (const child of children.flat()) {
    if (child == null) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

function badge(text, kind) {
  return el("span", { class: `badge badge-${kind}` }, text);
}

let toastTimer;
function toast(message, isError = false) {
  const t = $("#toast");
  t.textContent = message;
  t.classList.toggle("is-error", isError);
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (t.hidden = true), 3500);
}

function showTempPassword(name, password) {
  $("#password-for").textContent = `För ${name}:`;
  $("#temp-password").textContent = password;
  $("#password-dialog").showModal();
}

/** Ask for a reason before deactivating. Resolves to the reason, or null if cancelled. */
function askReason(title) {
  return new Promise((resolve) => {
    const dialog = $("#reason-dialog");
    $("#reason-title").textContent = title;
    $("#reason-form").reset();
    dialog.onclose = () => resolve(dialog.returnValue === "ok" ? $("#reason-form").reason.value : null);
    dialog.showModal();
  });
}

/** Open a form dialog; resolves to the form data, or null if cancelled. */
function formDialog(dialog, form, onSubmit) {
  const error = form.querySelector(".form-error");
  error.textContent = "";
  form.onsubmit = async (event) => {
    if (event.submitter?.value === "cancel") return;
    event.preventDefault();
    try {
      await onSubmit(Object.fromEntries(new FormData(form)));
      dialog.close();
    } catch (err) {
      error.textContent = err.message;
    }
  };
  dialog.showModal();
}

// ---------- Login ----------

async function start() {
  if (!token) return showLogin();
  try {
    const me = await api("/api/auth/me");
    if (me.role !== "admin") {
      logout();
      $("#login-error").textContent = "Admin är bara för administratörer.";
      return;
    }
    $("#who-name").textContent = me.full_name;
    $("#login-view").hidden = true;
    $("#app-view").hidden = false;
    if (me.must_change_password) $("#change-password-dialog").showModal();
    openTab(location.hash.slice(1) || "drivers");
    connectLive();
  } catch {
    showLogin();
  }
}

function showLogin() {
  $("#app-view").hidden = true;
  $("#login-view").hidden = false;
}

function logout() {
  token = null;
  sessionStorage.removeItem("token");
  if (ws) ws.close();
  showLogin();
}

$("#login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  $("#login-error").textContent = "";
  try {
    const data = await api("/api/auth/login", { method: "POST", form: new FormData(event.target) });
    token = data.access_token;
    sessionStorage.setItem("token", token);
    event.target.reset();
    start();
  } catch (err) {
    $("#login-error").textContent = err.message;
  }
});

$("#logout").addEventListener("click", logout);

$("#change-password-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.target;
  try {
    await api("/api/auth/change-password", { method: "POST", body: Object.fromEntries(new FormData(form)) });
    $("#change-password-dialog").close();
    toast("Ditt nya lösenord är sparat.");
  } catch (err) {
    form.querySelector(".form-error").textContent = err.message;
  }
});
// The forced password change cannot be skipped with Escape
$("#change-password-dialog").addEventListener("cancel", (event) => event.preventDefault());

// ---------- Tabs ----------

const loaders = { drivers: loadDrivers, vehicles: loadVehicles, rides: loadRides, tariffs: loadTariffs,
                  staff: loadStaff, stats: loadStats, audit: loadAudit };

function openTab(name) {
  if (!loaders[name]) name = "drivers";
  document.querySelectorAll("[role=tab]").forEach((b) => b.setAttribute("aria-selected", b.dataset.tab === name));
  document.querySelectorAll(".tab-panel").forEach((p) => (p.hidden = p.id !== `tab-${name}`));
  history.replaceState(null, "", `#${name}`);
  loaders[name]().catch((err) => toast(err.message, true));
}

document.querySelectorAll("[role=tab]").forEach((b) => b.addEventListener("click", () => openTab(b.dataset.tab)));

// ---------- Drivers ----------

function licenseCell(d) {
  const days = Math.floor((new Date(d.taxi_license_expires) - new Date()) / 86400000);
  let note = `gäller till ${fmtDate.format(new Date(d.taxi_license_expires))}`;
  let cls = "sub";
  if (!d.license_valid) { note = `gick ut ${fmtDate.format(new Date(d.taxi_license_expires))}`; cls = "sub lic-bad"; }
  else if (days <= 30) { note = `går ut om ${days} dagar`; cls = "sub lic-warn"; }
  return el("td", {}, d.taxi_license_number, el("span", { class: cls }, note));
}

function driverStatus(d) {
  if (d.is_active) return badge("Aktiv", "ok");
  if (!d.license_valid) return badge("Legitimation ogiltig", "bad");
  if (!d.approved_at) return badge("Väntar på godkännande", "warn");
  return badge("Avstängd", "off");
}

async function loadDrivers() {
  const params = new URLSearchParams();
  if ($("#driver-search").value) params.set("q", $("#driver-search").value);
  if ($("#driver-filter").value) params.set("active", $("#driver-filter").value);
  const drivers = await api(`/api/admin/drivers?${params}`);
  const all = params.toString() ? null : drivers;
  if (all) {
    const active = all.filter((d) => d.is_active).length;
    const waiting = all.filter((d) => !d.is_active && !d.approved_at).length;
    $("#driver-summary").textContent = `${all.length} förare, ${active} aktiva` + (waiting ? `, ${waiting} väntar på godkännande` : "");
  }

  const rows = drivers.map((d) => el("tr", {},
    el("td", { class: "num" }, d.driver_number),
    el("td", {}, d.full_name, el("span", { class: "sub" }, d.email)),
    el("td", {}, d.phone || "–"),
    licenseCell(d),
    el("td", {}, driverStatus(d)),
    el("td", {}, d.last_login_at ? fmtDateTime.format(new Date(d.last_login_at)) : "Aldrig"),
    el("td", {}, el("div", { class: "actions" },
      d.is_active
        ? el("button", { class: "btn btn-quiet btn-small", onclick: () => deactivateDriver(d) }, "Stäng av")
        : el("button", { class: "btn btn-quiet btn-small", onclick: () => activateDriver(d) }, "Aktivera"),
      el("button", { class: "btn btn-quiet btn-small", onclick: () => editDriver(d) }, "Ändra"),
      el("button", { class: "btn btn-quiet btn-small", onclick: () => resetPassword(d) }, "Nytt lösenord"),
    )),
  ));
  $("#driver-rows").replaceChildren(...(rows.length ? rows :
    [el("tr", { class: "empty-row" }, el("td", { colspan: 7 }, "Inga förare hittades."))]));
}

let searchTimer;
$("#driver-search").addEventListener("input", () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => loadDrivers().catch((e) => toast(e.message, true)), 250);
});
$("#driver-filter").addEventListener("change", () => loadDrivers().catch((e) => toast(e.message, true)));

$("#new-driver").addEventListener("click", () => {
  const form = $("#driver-form");
  form.reset();
  form.email.disabled = form.driver_number.disabled = false;
  $("#driver-dialog-title").textContent = "Ny förare";
  $("#driver-hint").hidden = false;
  formDialog($("#driver-dialog"), form, async (data) => {
    data.driver_number = Number(data.driver_number);
    const created = await api("/api/admin/drivers", { method: "POST", body: data });
    await loadDrivers();
    showTempPassword(created.full_name, created.temporary_password);
  });
});

function editDriver(d) {
  const form = $("#driver-form");
  form.reset();
  for (const key of ["full_name", "email", "phone", "driver_number", "taxi_license_number", "taxi_license_expires", "notes"]) {
    form[key].value = d[key] ?? "";
  }
  form.email.disabled = form.driver_number.disabled = true;     // fixed after creation
  $("#driver-dialog-title").textContent = `Ändra ${d.full_name}`;
  $("#driver-hint").hidden = true;
  formDialog($("#driver-dialog"), form, async (data) => {
    const { full_name, phone, taxi_license_number, taxi_license_expires, notes } = data;
    await api(`/api/admin/drivers/${d.id}`, { method: "PATCH",
      body: { full_name, phone, taxi_license_number, taxi_license_expires, notes } });
    toast("Föraren är uppdaterad.");
    await loadDrivers();
  });
}

async function activateDriver(d) {
  try {
    await api(`/api/admin/drivers/${d.id}/activate`, { method: "POST", body: { reason: "" } });
    toast(`${d.full_name} är aktiverad.`);
    await loadDrivers();
  } catch (err) { toast(err.message, true); }
}

async function deactivateDriver(d) {
  const reason = await askReason(`Stäng av ${d.full_name}?`);
  if (reason === null) return;
  try {
    await api(`/api/admin/drivers/${d.id}/deactivate`, { method: "POST", body: { reason } });
    toast(`${d.full_name} är avstängd och utloggad.`);
    await loadDrivers();
  } catch (err) { toast(err.message, true); }
}

async function resetPassword(d) {
  if (!confirm(`Skapa ett nytt tillfälligt lösenord för ${d.full_name}? Det gamla slutar fungera.`)) return;
  try {
    const result = await api(`/api/admin/drivers/${d.id}/reset-password`, { method: "POST" });
    showTempPassword(d.full_name, result.temporary_password);
  } catch (err) { toast(err.message, true); }
}

// ---------- Vehicles ----------

const CLASS_NAMES = { standard: "Standard", kombi: "Kombi", storbil: "Storbil", rullstol: "Rullstolsanpassad" };

async function loadVehicles() {
  const vehicles = await api("/api/admin/vehicles");
  const active = vehicles.filter((v) => v.is_active).length;
  $("#vehicle-summary").textContent = `${vehicles.length} bilar, ${active} i trafik`;
  const rows = vehicles.map((v) => el("tr", {},
    el("td", { class: "num" }, v.car_number),
    el("td", {}, el("span", { class: "plate" }, v.registration)),
    el("td", {}, `${v.make} ${v.model}`, v.color ? el("span", { class: "sub" }, v.color) : null),
    el("td", {}, CLASS_NAMES[v.vehicle_class] || v.vehicle_class),
    el("td", { class: "num" }, v.seats),
    el("td", {}, v.taximeter_serial || "–"),
    el("td", {}, v.is_active ? badge("I trafik", "ok") : badge("Ur trafik", "off")),
    el("td", {}, el("div", { class: "actions" },
      v.is_active
        ? el("button", { class: "btn btn-quiet btn-small", onclick: () => setVehicle(v, false) }, "Ta ur trafik")
        : el("button", { class: "btn btn-quiet btn-small", onclick: () => setVehicle(v, true) }, "Sätt i trafik"),
      el("button", { class: "btn btn-quiet btn-small", onclick: () => editVehicle(v) }, "Ändra"),
    )),
  ));
  $("#vehicle-rows").replaceChildren(...(rows.length ? rows :
    [el("tr", { class: "empty-row" }, el("td", { colspan: 8 }, "Inga bilar ännu. Lägg till den första."))]));
}

$("#new-vehicle").addEventListener("click", () => {
  const form = $("#vehicle-form");
  form.reset();
  form.car_number.disabled = form.registration.disabled = false;
  $("#vehicle-dialog-title").textContent = "Ny bil";
  formDialog($("#vehicle-dialog"), form, async (data) => {
    data.car_number = Number(data.car_number);
    data.seats = Number(data.seats);
    await api("/api/admin/vehicles", { method: "POST", body: data });
    toast("Bilen är tillagd.");
    await loadVehicles();
  });
});

function editVehicle(v) {
  const form = $("#vehicle-form");
  form.reset();
  for (const key of ["car_number", "registration", "make", "model", "vehicle_class", "seats", "color", "taximeter_serial"]) {
    form[key].value = v[key] ?? "";
  }
  form.car_number.disabled = form.registration.disabled = true;
  $("#vehicle-dialog-title").textContent = `Ändra bil ${v.car_number}`;
  formDialog($("#vehicle-dialog"), form, async (data) => {
    const { make, model, vehicle_class, color, taximeter_serial } = data;
    await api(`/api/admin/vehicles/${v.id}`, { method: "PATCH",
      body: { make, model, vehicle_class, color, taximeter_serial, seats: Number(data.seats) } });
    toast("Bilen är uppdaterad.");
    await loadVehicles();
  });
}

async function setVehicle(v, active) {
  let reason = "";
  if (!active) {
    reason = await askReason(`Ta bil ${v.car_number} ur trafik?`);
    if (reason === null) return;
  }
  try {
    await api(`/api/admin/vehicles/${v.id}/${active ? "activate" : "deactivate"}`, { method: "POST", body: { reason } });
    toast(active ? `Bil ${v.car_number} är i trafik.` : `Bil ${v.car_number} är tagen ur trafik.`);
    await loadVehicles();
  } catch (err) { toast(err.message, true); }
}

// ---------- Bookings ----------

const kr = (ore) => `${(ore / 100).toLocaleString("sv-SE", { maximumFractionDigits: 2 })} kr`;
const RIDE_STATUS = {
  booked: ["Väntar på bil", "warn"], assigned: ["Skickad till bil", "ok"], accepted: ["Accepterad", "ok"],
  arrived: ["Bilen framme", "ok"], on_trip: ["Pågår", "ok"], completed: ["Klar", "ok"],
  cancelled: ["Avbokad", "off"], no_show: ["Uteblev", "bad"],
};

// ---------- Automatic dispatch: on/off and how it is going ----------

function minutes(seconds) {
  if (seconds < 60) return seconds ? "under 1 min" : "–";
  return `${Math.round(seconds / 60)} min`;
}

function renderDispatch(st) {
  $("#auto-dispatch").checked = st.auto_dispatch;
  const state = $("#auto-state");
  state.textContent = st.mode === "fallback"
    ? "Reservläge – automatiken slutade fungera. Skicka för hand, eller slå på igen för att återgå."
    : st.auto_dispatch
      ? "På – varje bokning skickas till närmaste lediga bil"
      : "Av – skicka bokningarna för hand med Skicka till bil";
  state.classList.toggle("off", !st.auto_dispatch);
  $("#ds-free").textContent = st.free_cars;
  $("#ds-waiting").textContent = st.waiting_rides;
  $("#ds-later").textContent = st.prebooked_later;
  const wait = $("#ds-wait");
  wait.textContent = minutes(st.longest_wait_s);
  wait.className = st.longest_wait_s >= 600 ? "bad" : st.longest_wait_s >= 300 ? "warn" : "";
}

async function loadDispatch() {
  renderDispatch(await api("/api/dispatch/status"));
}

$("#auto-dispatch").addEventListener("change", async (e) => {
  const on = e.target.checked;
  if (!on && !confirm("Stänga av automatisk utdelning? Nya bokningar måste då skickas till bilarna för hand.")) {
    e.target.checked = true;
    return;
  }
  try {
    renderDispatch(await api("/api/dispatch/settings", { method: "PUT", body: { auto_dispatch: on } }));
    toast(on ? "Automatisk utdelning är på." : "Automatisk utdelning är av. Skicka bokningarna för hand.");
  } catch (err) {
    e.target.checked = !on;
    toast(err.message, true);
  }
});

setInterval(() => { if (token && !$("#tab-rides").hidden) loadDispatch().catch(() => {}); }, 15000);

async function loadRides() {
  loadDispatch().catch(() => {});
  const filter = $("#ride-filter").value;
  const rides = await api(`/api/admin/rides${filter ? `?status_filter=${filter}` : ""}`);
  if (!filter) {
    const waiting = rides.filter((r) => r.status === "booked").length;
    const total = rides.filter((r) => r.status !== "cancelled").reduce((s, r) => s + r.price_ore, 0);
    const n = rides.length === 1 ? "1 bokning" : `${rides.length} bokningar`;
    $("#ride-summary").textContent = `${n} de senaste 7 dagarna, ${waiting} väntar på bil, bokat värde ${kr(total)}`;
  }
  const rows = rides.map((r) => {
    const [text, kind] = RIDE_STATUS[r.status] || [r.status, "off"];
    return el("tr", {},
      el("td", {}, fmtDateTime.format(new Date(r.pickup_at)), el("span", { class: "sub" }, r.is_prebooked ? "Förbokad" : "Direkt")),
      el("td", {}, r.customer_name, el("span", { class: "sub" }, r.customer_phone)),
      el("td", { class: "details" }, r.pickup_address, el("span", { class: "sub" }, `till ${r.dropoff_address}`)),
      el("td", {}, r.car_number ? el("strong", {}, `Bil ${r.car_number}`) : CLASS_NAMES[r.vehicle_class],
        el("span", { class: "sub" }, `${r.car_number ? CLASS_NAMES[r.vehicle_class] + ", " : ""}${r.passengers} pers.`)),
      el("td", { class: "num" }, kr(r.price_ore), el("span", { class: "sub" }, `${(r.distance_m / 1000).toFixed(1)} km`)),
      el("td", {}, badge(text, kind),
        r.gps_suspect ? el("span", { class: "sub gps-suspect", title: r.gps_note || "" }, "GPS misstänkt") : null,
        r.distance_source === "taxameter" ? el("span", { class: "sub" }, "Sträcka från taxametern") : null),
      el("td", {}, el("div", { class: "actions" },
        r.status === "booked" ? el("button", { class: "btn btn-primary btn-small", onclick: () => openAssign(r) }, "Skicka till bil") : null,
        ["booked", "assigned", "accepted", "arrived"].includes(r.status)
          ? el("button", { class: "btn btn-quiet btn-small", onclick: () => cancelRide(r) }, "Avboka") : null,
      )),
    );
  });
  $("#ride-rows").replaceChildren(...(rows.length ? rows :
    [el("tr", { class: "empty-row" }, el("td", { colspan: 7 }, "Inga bokningar."))]));
}

const FITS = { standard: ["standard", "kombi"], kombi: ["kombi"], storbil: ["storbil"], rullstol: ["rullstol"] };

async function openAssign(ride) {
  const shifts = await api("/api/dispatch/shifts");
  const free = shifts.filter((s) => s.status === "available" && FITS[ride.vehicle_class].includes(s.vehicle_class));
  const distance = (s) => (s.lat == null ? Infinity
    : Math.hypot((s.lat - ride.pickup_lat) * 111, (s.lon - ride.pickup_lon) * 52));     // rough km in Västernorrland
  free.sort((a, b) => distance(a) - distance(b));
  $("#assign-title").textContent = `Skicka resa från ${ride.pickup_address}`;
  $("#assign-list").replaceChildren(...(free.length ? free.map((s) => el("button", { class: "assign-car", onclick: () => assign(ride, s) },
    el("span", {}, el("strong", {}, `Bil ${s.car_number}`), ` ${s.driver_name}`,
      el("span", { class: "sub" }, `${CLASS_NAMES[s.vehicle_class]}, ${s.registration}`)),
    el("span", { class: "sub" }, distance(s) === Infinity ? "Position saknas" : `ca ${distance(s).toFixed(1)} km bort`),
  )) : [el("p", { class: "hint" }, "Ingen ledig bil av rätt typ är inloggad just nu.")]));
  $("#assign-dialog").showModal();
}

async function assign(ride, shift) {
  try {
    await api(`/api/dispatch/rides/${ride.id}/assign`, { method: "POST", body: { shift_id: shift.id } });
    $("#assign-dialog").close();
    toast(`Resan är skickad till bil ${shift.car_number}.`);
    loadRides();
  } catch (err) { toast(err.message, true); }
}
$("#assign-close").addEventListener("click", () => $("#assign-dialog").close());

async function cancelRide(ride) {
  const reason = await askReason(`Avboka resan från ${ride.pickup_address}?`);
  if (reason === null) return;
  try {
    await api(`/api/dispatch/rides/${ride.id}/cancel`, { method: "POST", body: { reason } });
    toast("Resan är avbokad. Kunden och föraren har fått besked.");
    loadRides();
  } catch (err) { toast(err.message, true); }
}

// ---------- Live updates: the bookings list refreshes by itself ----------

let ws = null;
function connectLive() {
  if (!token || ws) return;
  ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws?token=${encodeURIComponent(token)}`);
  let timer;
  ws.onmessage = (e) => {
    const m = JSON.parse(e.data);
    if ($("#tab-rides").hidden) return;
    if (m.type === "dispatch.status") renderDispatch(m.status);
    if (["ride.updated", "shift.updated", "shift.ended"].includes(m.type)) {
      clearTimeout(timer);
      timer = setTimeout(() => loadRides().catch(() => {}), 400);    // many updates at once -> one reload
    }
  };
  ws.onclose = () => { ws = null; if (token) setTimeout(connectLive, 3000); };
}
$("#ride-filter").addEventListener("change", () => loadRides().catch((e) => toast(e.message, true)));

// ---------- Prices ----------

const PERIODS = { dag: "Dag (vardag 06–19)", kvall_helg: "Kväll och helg" };

async function loadTariffs() {
  const tariffs = await api("/api/admin/tariffs");
  const rows = tariffs.map((t) => el("tr", {},
    el("td", {}, CLASS_NAMES[t.vehicle_class]),
    el("td", {}, PERIODS[t.period]),
    el("td", { class: "num" }, kr(t.start_fee_ore)),
    el("td", { class: "num" }, kr(t.per_km_ore)),
    el("td", { class: "num" }, kr(t.per_minute_ore)),
    el("td", { class: "num" }, kr(t.minimum_fare_ore)),
    el("td", { class: "num" }, el("strong", {}, kr(t.comparison_price_ore))),
    el("td", {}, el("div", { class: "actions" },
      el("button", { class: "btn btn-quiet btn-small", onclick: () => editTariff(t) }, "Ändra"))),
  ));
  $("#tariff-rows").replaceChildren(...(rows.length ? rows :
    [el("tr", { class: "empty-row" }, el("td", { colspan: 8 }, "Ingen prislista än. Kör: python -m app.cli seed-tariffs"))]));
}

function editTariff(t) {
  const form = $("#tariff-form");
  form.start_fee.value = t.start_fee_ore / 100;
  form.per_km.value = t.per_km_ore / 100;
  form.per_minute.value = t.per_minute_ore / 100;
  form.minimum_fare.value = t.minimum_fare_ore / 100;
  $("#tariff-dialog-title").textContent = `${CLASS_NAMES[t.vehicle_class]}, ${PERIODS[t.period].toLowerCase()}`;
  const preview = () => {
    const cmp = Number(form.start_fee.value) + 10 * Number(form.per_km.value) + 15 * Number(form.per_minute.value);
    $("#tariff-preview").textContent = `Nytt jämförpris: ${Math.round(cmp)} kr (var ${kr(t.comparison_price_ore)})`;
  };
  form.oninput = preview;
  preview();
  formDialog($("#tariff-dialog"), form, async (data) => {
    const ore = (v) => Math.round(Number(v) * 100);
    await api(`/api/admin/tariffs/${t.id}`, { method: "PUT", body: {
      start_fee_ore: ore(data.start_fee), per_km_ore: ore(data.per_km),
      per_minute_ore: ore(data.per_minute), minimum_fare_ore: ore(data.minimum_fare) } });
    toast("Taxan är sparad. Den gäller nya bokningar.");
    await loadTariffs();
  });
}

// ---------- Staff ----------

async function loadStaff() {
  const staff = await api("/api/admin/staff");
  $("#staff-rows").replaceChildren(...staff.map((s) => el("tr", {},
    el("td", {}, s.full_name),
    el("td", {}, s.email),
    el("td", {}, s.role === "admin" ? "Administratör" : "Trafikledare"),
    el("td", {}, s.is_active ? badge("Aktiv", "ok") : badge("Avstängd", "off")),
    el("td", {}, s.last_login_at ? fmtDateTime.format(new Date(s.last_login_at)) : "Aldrig"),
    el("td", {}, el("div", { class: "actions" },
      s.is_active
        ? el("button", { class: "btn btn-quiet btn-small", onclick: () => setStaff(s, false) }, "Stäng av")
        : el("button", { class: "btn btn-quiet btn-small", onclick: () => setStaff(s, true) }, "Aktivera"),
    )),
  )));
}

$("#new-staff").addEventListener("click", () => {
  const form = $("#staff-form");
  form.reset();
  formDialog($("#staff-dialog"), form, async (data) => {
    const created = await api("/api/admin/staff", { method: "POST", body: data });
    await loadStaff();
    showTempPassword(created.full_name, created.temporary_password);
  });
});

async function setStaff(s, active) {
  let reason = "";
  if (!active) {
    reason = await askReason(`Stäng av ${s.full_name}?`);
    if (reason === null) return;
  }
  try {
    await api(`/api/admin/staff/${s.id}/${active ? "activate" : "deactivate"}`, { method: "POST", body: { reason } });
    await loadStaff();
  } catch (err) { toast(err.message, true); }
}

// ---------- Audit log ----------

const ACTIONS = {
  "user.login": "Loggade in", "user.password_changed": "Bytte lösenord",
  "driver.created": "Skapade förare", "driver.updated": "Ändrade förare",
  "driver.activated": "Aktiverade förare", "driver.deactivated": "Stängde av förare",
  "driver.password_reset": "Nytt lösenord för förare",
  "vehicle.created": "Lade till bil", "vehicle.updated": "Ändrade bil",
  "vehicle.activated": "Satte bil i trafik", "vehicle.deactivated": "Tog bil ur trafik",
  "staff.created": "Skapade personalkonto", "staff.activated": "Aktiverade personal",
  "staff.deactivated": "Stängde av personal",
  "customer.registered": "Nytt kundkonto", "ride.booked": "Bokade resa", "ride.cancelled": "Avbokade resa",
  "tariff.updated": "Ändrade taxa",
  "shift.started": "Startade körpass", "shift.ended": "Avslutade körpass",
  "ride.dispatched_manually": "Skickade resa till bil",
  "dispatch.auto_on": "Slog på automatisk utdelning",
  "dispatch.auto_off": "Stängde av automatisk utdelning",
  "dispatch.fallback_on": "Reservläge: automatiken slutade fungera",
  "dispatch.resumed": "Återgick till automatisk utdelning",
  "dispatch.failure_simulated": "Testade reservläget",
  "shift.ended_by_staff": "Avslutade ett körpass",
};

const ENTITIES = { driver: "Förare", vehicle: "Bil", user: "Konto", ride: "Resa", tariff: "Taxa", shift: "Körpass", setting: "Inställning" };

function describe(details) {
  const parts = [];
  if (details.reason) parts.push(`Anledning: ${details.reason}`);
  if (details.registration) parts.push(details.registration);
  if (details.driver_number) parts.push(`förare nr ${details.driver_number}`);
  if (details.car_number) parts.push(`bil ${details.car_number}`);
  if (details.fields) parts.push(`ändrade: ${details.fields.join(", ")}`);
  if (details.role) parts.push(details.role === "admin" ? "administratör" : "trafikledare");
  if (details.price_ore) parts.push(kr(details.price_ore));
  if (details.vehicle_class) parts.push(CLASS_NAMES[details.vehicle_class] || details.vehicle_class);
  if (details.before && details.after) {
    const cmp = (t) => t.start_fee_ore + 10 * t.per_km_ore + 15 * t.per_minute_ore;
    parts.push(`jämförpris ${kr(cmp(details.before))} → ${kr(cmp(details.after))}`);
  }
  return parts.join(" · ");
}

async function loadAudit() {
  const log = await api("/api/admin/audit");
  $("#audit-rows").replaceChildren(...log.map((e) => el("tr", {},
    el("td", {}, fmtDateTime.format(new Date(e.at))),
    el("td", {}, e.actor_name || "System"),
    el("td", {}, ACTIONS[e.action] || e.action, e.entity_id ? el("span", { class: "sub" }, `${ENTITIES[e.entity] || e.entity} #${e.entity_id}`) : null),
    el("td", { class: "details" }, describe(e.details)),
  )));
}

// ---------- Temporary password dialog ----------

$("#copy-password").addEventListener("click", async () => {
  await navigator.clipboard.writeText($("#temp-password").textContent);
  toast("Lösenordet är kopierat.");
});
$("#close-password").addEventListener("click", () => {
  $("#temp-password").textContent = "";
  $("#password-dialog").close();
});

start();


// ---------- Statistics ----------

const SVG = "http://www.w3.org/2000/svg";
function svg(tag, attrs = {}, text) {
  const node = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  if (text != null) node.textContent = text;
  return node;
}

/** A nice round top for the y axis and 3–4 gridlines below it. */
function niceScale(max) {
  if (max <= 0) return { top: 4, step: 1 };
  const rough = max / 4;
  const mag = 10 ** Math.floor(Math.log10(rough));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => s >= rough);
  return { top: Math.ceil(max / step) * step, step };
}

/**
 * Column chart, one series. items: [{ label, value, tip }]. Bars at most 24 px wide with a
 * 4 px rounded top, recessive gridlines, the largest value labelled, a tooltip on hover and
 * keyboard focus. labelEvery: show every n-th x label so they never collide.
 */
function columnChart(box, items, { labelEvery = 1 } = {}) {
  box.replaceChildren();
  if (!items.some((d) => d.value > 0)) {
    box.append(el("div", { class: "chart-empty" }, "Inga resor i perioden än."));
    return;
  }
  const width = box.clientWidth || 520, height = box.clientHeight || 230;
  const pad = { top: 18, right: 4, bottom: 24, left: 34 };
  const plotW = width - pad.left - pad.right, plotH = height - pad.top - pad.bottom;
  const { top, step } = niceScale(Math.max(...items.map((d) => d.value)));
  const y = (v) => pad.top + plotH - (v / top) * plotH;
  const band = plotW / items.length;
  const barW = Math.max(2, Math.min(24, band * 0.7));
  const root = svg("svg", { viewBox: `0 0 ${width} ${height}`, role: "img",
                            "aria-label": items.map((d) => `${d.label}: ${d.value}`).join(", ") });

  for (let v = 0; v <= top + 1e-9; v += step) {
    root.append(svg("line", { class: v === 0 ? "baseline" : "grid", x1: pad.left, x2: width - pad.right, y1: y(v), y2: y(v) }));
    root.append(svg("text", { class: "tick", x: pad.left - 6, y: y(v) + 4, "text-anchor": "end" }, Number.isInteger(v) ? v : v.toFixed(1)));
  }

  const tip = el("div", { class: "chart-tip", hidden: "" });
  const maxIndex = items.reduce((best, d, i) => (d.value > items[best].value ? i : best), 0);
  items.forEach((d, i) => {
    const cx = pad.left + band * i + band / 2;
    const x0 = cx - barW / 2, yTop = y(d.value), yBase = y(0);
    if (d.value > 0) {
      const r = Math.min(4, barW / 2, yBase - yTop);
      root.append(svg("path", { class: "bar",
        d: `M${x0},${yBase} V${yTop + r} Q${x0},${yTop} ${x0 + r},${yTop} H${x0 + barW - r} Q${x0 + barW},${yTop} ${x0 + barW},${yTop + r} V${yBase} Z` }));
    }
    if (i === maxIndex) root.append(svg("text", { class: "value", x: cx, y: yTop - 5, "text-anchor": "middle" }, d.value));
    if (i % labelEvery === 0) root.append(svg("text", { class: "tick", x: cx, y: height - 6, "text-anchor": "middle" }, d.label));
    // A hit target the whole band wide, so thin bars are easy to point at
    const hit = svg("rect", { class: "hit", x: pad.left + band * i, y: pad.top, width: band, height: plotH,
                              tabindex: 0, "aria-label": d.tip });
    const ring = svg("rect", { class: "focus-ring", x: pad.left + band * i + 1, y: pad.top, width: Math.max(1, band - 2), height: plotH, rx: 3 });
    const show = () => { tip.textContent = d.tip; tip.hidden = false; tip.style.left = `${cx}px`; tip.style.top = `${Math.min(yTop, yBase - 4)}px`; };
    hit.addEventListener("mouseenter", show);
    hit.addEventListener("focus", show);
    hit.addEventListener("mouseleave", () => (tip.hidden = true));
    hit.addEventListener("blur", () => (tip.hidden = true));
    root.append(hit, ring);
  });
  box.append(root, tip);
}

function waitText(seconds) {
  if (seconds == null) return "–";
  if (seconds < 60) return `${seconds} s`;
  return `${Math.round(seconds / 60)} min`;
}
const pct = (share) => (share == null ? "–" : `${Math.round(share * 100)} %`);
const wholeKr = (ore) => `${Math.round(ore / 100).toLocaleString("sv-SE")} kr`;
const fmtDay = new Intl.DateTimeFormat("sv-SE", { day: "numeric", month: "numeric" });
const fmtWeekday = new Intl.DateTimeFormat("sv-SE", { weekday: "short", day: "numeric", month: "short" });

function kpi(label, value, note) {
  return el("div", { class: "kpi" }, el("div", { class: "kpi-label" }, label),
            el("div", { class: "kpi-value" }, value), el("div", { class: "kpi-note" }, note));
}

let lastStats = null;

async function loadStats() {
  const st = await api(`/api/admin/stats?days=${$("#stats-period").value}`);
  lastStats = st;
  $("#stats-summary").textContent = st.days === 1
    ? `Idag, ${fmtDate.format(new Date(st.to))}.`
    : `${fmtDate.format(new Date(st.from))} – ${fmtDate.format(new Date(st.to))}.`;

  $("#stats-kpis").replaceChildren(
    kpi("Klara resor", st.completed, `av ${st.booked} bokade`),
    kpi("Intäkter inkl. moms", wholeKr(st.revenue_ore),
        st.completed ? `varav moms ${wholeKr(st.vat_ore)}, snitt ${wholeKr(st.average_price_ore)} per resa` : "Inga klara resor än"),
    kpi("Väntan på bil, median", waitText(st.wait_median_s),
        st.wait_p90_s != null ? `9 av 10 fick en bil inom ${waitText(st.wait_p90_s)}` : "Tid från bokning till att en bil tackat ja"),
    kpi("Automatisk utdelning", pct(st.auto_share),
        st.offers ? `${st.offers} erbjudanden, förarna tackade ja till ${pct(st.acceptance)}` : "Inga erbjudanden än"),
    kpi("Avbokade", st.cancelled, st.no_show ? `och ${st.no_show} där kunden inte kom` : "Ingen kund uteblev"),
  );
  renderStatsCharts();

  $("#table-days").replaceChildren(...st.per_day.map((d) => el("tr", {},
    el("td", {}, fmtWeekday.format(new Date(d.date))), el("td", { class: "num" }, d.rides), el("td", { class: "num" }, wholeKr(d.revenue_ore)))));
  $("#table-hours").replaceChildren(...st.per_hour.map((n, h) => el("tr", {},
    el("td", {}, `${String(h).padStart(2, "0")}–${String((h + 1) % 24).padStart(2, "0")}`), el("td", { class: "num" }, n))));

  $("#stats-cars").replaceChildren(...(st.cars.length ? st.cars.map((c) => el("tr", {},
    el("td", {}, `Bil ${c.car_number}`), el("td", { class: "num" }, c.rides), el("td", { class: "num" }, wholeKr(c.revenue_ore)),
    el("td", { class: "num" }, c.offers), el("td", { class: "num" }, pct(c.acceptance))))
    : [el("tr", { class: "empty-row" }, el("td", { colspan: 5 }, "Inga resor i perioden."))]));
  $("#stats-places").replaceChildren(...(st.places.length ? st.places.map((p) => el("tr", {},
    el("td", {}, p.place), el("td", { class: "num" }, p.rides)))
    : [el("tr", { class: "empty-row" }, el("td", { colspan: 2 }, "Inga bokningar i perioden."))]));
}

function renderStatsCharts() {
  const st = lastStats;
  if (!st || $("#tab-stats").hidden) return;
  $("#card-days").hidden = st.days === 1;
  if (st.days > 1) {
    columnChart($("#chart-days"), st.per_day.map((d) => ({
      label: fmtDay.format(new Date(d.date)), value: d.rides,
      tip: `${fmtWeekday.format(new Date(d.date))}: ${d.rides} ${d.rides === 1 ? "resa" : "resor"}, ${wholeKr(d.revenue_ore)}` })),
      { labelEvery: st.days > 10 ? 5 : 1 });
  }
  columnChart($("#chart-hours"), st.per_hour.map((n, h) => ({
    label: String(h).padStart(2, "0"), value: n,
    tip: `Kl. ${String(h).padStart(2, "0")}–${String((h + 1) % 24).padStart(2, "0")}: ${n} ${n === 1 ? "bokning" : "bokningar"}` })),
    { labelEvery: 3 });
}

$("#stats-period").addEventListener("change", () => loadStats().catch((err) => toast(err.message, true)));
let statsResize = null;
window.addEventListener("resize", () => { clearTimeout(statsResize); statsResize = setTimeout(renderStatsCharts, 150); });
