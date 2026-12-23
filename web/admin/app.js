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

const loaders = { drivers: loadDrivers, vehicles: loadVehicles, staff: loadStaff, audit: loadAudit };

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
};

const ENTITIES = { driver: "Förare", vehicle: "Bil", user: "Konto" };

function describe(details) {
  const parts = [];
  if (details.reason) parts.push(`Anledning: ${details.reason}`);
  if (details.registration) parts.push(details.registration);
  if (details.driver_number) parts.push(`förare nr ${details.driver_number}`);
  if (details.fields) parts.push(`ändrade: ${details.fields.join(", ")}`);
  if (details.role) parts.push(details.role === "admin" ? "administratör" : "trafikledare");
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
