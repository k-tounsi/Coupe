const loginScreen = document.querySelector("#login-screen");
const appShell = document.querySelector("#app-shell");
const loginForm = document.querySelector("#login-form");
const barcodeLoginForm = document.querySelector("#barcode-login-form");
let token = localStorage.getItem("tc_token");
let currentUser = null;
let printerModelName = "Kyocera 1060";
let scanMode = "ENTREE";
let stockExitReceiver = null;
let selectedDashboardLine = "";
let stockRefreshTimer = null;
let stockEventsController = null;
let dashboardSource = null;
let dashboardRequestId = 0;
let idleTimer = null;
let pendingDashboardFilters = null;
let dashboardFilters = { project: "", version: "", coiffe: "", reference: "" };
let detailPage = 1;
let detailStatusFilter = "ALL";
let detailReferencesPage = 1;
const DETAIL_PAGE_SIZE = 8;
const IDLE_DELAY = 5000;
const SESSION_PRINTER_KEY = "tc_session_printer_id";
const PDF_PRINTER_ID = "pdf";
const STOCK_LOCATION_FORMAT_ERROR = "Emplacement invalide. Format attendu : U1-C-B1 ou U2-I-C4 (usine 1 ou 2, C complet ou I incomplet).";
const IDLE_FILTER_EVENTS = ["mousemove", "mousedown", "keydown", "touchstart", "scroll"];
const sectionRoutes = {
  dashboard: "/",
  detail: "/detail",
  print: "/impression",
  scan: "/stock-douchette",
  history: "/historique-entrees-sorties",
  ecopacks: "/inventaire-ecopacks",
  locations: "/emplacements",
  admin: "/administration",
};

function sectionFromPath() {
  return Object.keys(sectionRoutes).find((section) => sectionRoutes[section] === window.location.pathname) || "dashboard";
}

async function api(path, options = {}) {
  const headers = { ...options.headers };
  if (!(options.body instanceof FormData)) headers["Content-Type"] = "application/json";
  if (token) headers["Authorization"] = `Bearer ${token}`;

  const response = await fetch(path, { ...options, headers });
  const contentType = response.headers.get("content-type") || "";
  const body = contentType.includes("application/json")
    ? await response.json().catch(() => ({}))
    : null;

  if (!response.ok) {
    const error = new Error(body?.error || body?.message || `Erreur HTTP ${response.status}`);
    error.details = body || {};
    throw error;
  }
  return body;
}

function showAlert(message, icon = "info") {
  return Swal.fire({
    icon,
    text: String(message),
    confirmButtonText: "D’accord",
    confirmButtonColor: "#15803d",
  });
}

function showToast(message) {
  const text = String(message);
  const icon = /erreur|échec|impossible|indisponible|introuvable|aucun|invalide|refusé|échoué/i.test(text)
    ? "error" : "success";
  return showAlert(text, icon);
}

async function confirmAction(message) {
  const result = await Swal.fire({
    icon: "warning",
    text: message,
    showCancelButton: true,
    confirmButtonText: "Confirmer",
    cancelButtonText: "Annuler",
    confirmButtonColor: "#b91c1c",
  });
  return result.isConfirmed;
}

function escapeHtml(value) {
  const node = document.createElement("div");
  node.textContent = value == null ? "" : String(value);
  return node.innerHTML;
}

function escapeAttribute(value) {
  return escapeHtml(value).replaceAll('"', "&quot;").replaceAll("'", "&#39;");
}

function setSection(section) {
  if (currentUser?.role === "Magasinier") {
    section = "print";
  } else if (currentUser?.role === "Operateur_Coupe") {
    if (!["print", "scan", "history"].includes(section)) section = "scan";
  } else if (section === "locations" && currentUser?.role !== "Administrateur") {
    section = "dashboard";
  }
  stopIdleTimer();
  document.body.classList.remove("dashboard-idle");
  document.body.classList.remove("dashboard-menu-open");
  if (sectionRoutes[section] && window.location.pathname !== sectionRoutes[section]) {
    window.history.pushState({ section }, "", sectionRoutes[section]);
  }
  document.body.classList.toggle("dashboard-immersive", section === "dashboard");
  document.body.classList.toggle("dashboard-fullscreen", section === "dashboard" && Boolean(document.fullscreenElement));
  document.querySelectorAll(".module-section").forEach((element) => {
    element.hidden = element.id !== `${section}-section`;
  });
  document.querySelectorAll(".nav-button").forEach((button) => {
    button.classList.toggle("active", button.dataset.section === section);
    if (button.dataset.section === section) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  });
  const titles = {
    dashboard: "Tableau de bord",
    detail: "Détail",
    print: "Impression d'étiquettes",
    scan: "Stock par douchette",
    history: "Historique des entrées / sorties",
    ecopacks: "Inventaire Coupe",
    locations: "Emplacements",
    admin: "Administration",
  };
  document.querySelector("#page-title").textContent = titles[section];
  const activeButton = document.querySelector(".nav-button.active");
  if (activeButton && window.matchMedia("(max-width: 900px)").matches) {
    const nav = activeButton.parentElement;
    nav.scrollLeft = activeButton.offsetLeft - (nav.clientWidth - activeButton.offsetWidth) / 2;
  }
  const activeIcon = activeButton?.querySelector(".ui-icon");
  if (activeIcon) document.querySelector("#page-icon").replaceChildren(activeIcon.cloneNode(true));
  if (section === "dashboard") {
    selectedDashboardLine = "";
    dashboardFilters.version = "";
    dashboardFilters.coiffe = "";
    dashboardFilters.reference = "";
    loadDashboard();
    startStockRefresh(() => loadDashboard(selectedDashboardLine));
    startIdleTimer();
  } else if (section === "locations") {
    restoreLocationDimensions();
    renderLocations();
    loadLocations();
    startStockRefresh(loadLocations, 10000);
  } else {
    stopStockRefresh();
  }
  if (section === "detail") {
    loadDashboard(selectedDashboardLine);
    startStockRefresh(() => loadDashboard(selectedDashboardLine));
  }
  if (section === "print") loadPrintSection();
  if (section === "admin") loadAdmin();
  if (section === "scan") {
    activeStockScanInput().focus();
  } else {
    cancelPendingStockEntry();
  }
  if (section === "history") loadScanHistory();
  if (section === "ecopacks") {
    loadEcopackHistory();
    if (ecopackActiveSession) {
      loadEcopackSession(ecopackActiveSession.id);
    }
  }
}

function completeLogin(result) {
  localStorage.setItem(SESSION_PRINTER_KEY, "");
  sessionStorage.removeItem(SESSION_PRINTER_KEY);
  token = result.token;
  currentUser = result.user;
  localStorage.setItem("tc_token", token);
  loginScreen.hidden = true;
  appShell.hidden = false;
  loginForm.reset();
  barcodeLoginForm.reset();
  initializeApp();
}

loginForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const formData = new FormData(loginForm);
  try {
    const result = await api("/api/login", {
      method: "POST",
      body: JSON.stringify({
        matricule: formData.get("matricule"),
        password: formData.get("password"),
      }),
    });
    completeLogin(result);
  } catch (error) {
    showAlert(error.message, "error");
  }
});

barcodeLoginForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const formData = new FormData(barcodeLoginForm);
  try {
    const result = await api("/api/login-barcode", {
      method: "POST",
      body: JSON.stringify({ barcode: formData.get("barcode") }),
    });
    completeLogin(result);
  } catch (error) {
    barcodeLoginForm.elements.barcode.select();
    showAlert(error.message, "error");
  }
});

document.querySelectorAll(".login-mode-button").forEach((button) => {
  button.addEventListener("click", () => {
    const mode = button.dataset.loginMode;
    document.querySelectorAll(".login-mode-button").forEach((item) => {
      const active = item === button;
      item.classList.toggle("active", active);
      item.setAttribute("aria-selected", String(active));
    });
    barcodeLoginForm.hidden = mode !== "barcode";
    loginForm.hidden = mode !== "admin";
    if (mode === "barcode") {
      barcodeLoginForm.elements.barcode.focus();
    } else {
      loginForm.elements.matricule.focus();
    }
  });
});

async function initializeApp() {
  try {
    currentUser = await api("/api/me");
  } catch (error) {
    logout();
    showAlert(error.message, "error");
    return;
  }

  document.querySelector("#user-name").textContent = currentUser.nom;
  document.querySelector("#user-role").textContent = currentUser.role;
  const displayName = currentUser.nom || currentUser.matricule || "Utilisateur";
  document.querySelector("#sidebar-user-name").textContent = displayName;
  document.querySelector("#sidebar-user-role").textContent =
    currentUser.role === "Operateur_Coupe" ? "Opérateur Coupe" : currentUser.role;
  document.querySelector("#sidebar-user-initials").textContent = displayName.trim()
    .split(/\s+/).slice(0, 2).map((part) => part[0]).join("").toUpperCase();
  const staffRole = ["Operateur_Coupe", "Magasinier"].includes(currentUser.role);
  document.body.classList.toggle("staff-mobile-menu", staffRole);
  document.body.classList.toggle("magasinier-mobile-menu", currentUser.role === "Magasinier");
  document.querySelectorAll(".nav-button").forEach((button) => {
    let allowed = false;
    if (currentUser.role === "Magasinier") {
      allowed = button.dataset.section === "print";
    } else if (currentUser.role === "Operateur_Coupe") {
      allowed = button.dataset.section === "print" || button.dataset.section === "scan" || button.dataset.section === "history";
    } else {
      allowed = !button.classList.contains("admin-only") || currentUser.role === "Administrateur";
    }
    button.hidden = !allowed;
  });
  pendingDashboardFilters = readSavedDashboardFilters();
  applySavedDashboardFilters();
  stopIdleTimer();
  setSection(sectionFromPath());
}

function logout() {
  stopIdleTimer();
  cancelPendingStockEntry();
  stopStockRefresh();
  clearLocations();
  dashboardRequestId++;
  localStorage.setItem(SESSION_PRINTER_KEY, "");
  sessionStorage.removeItem(SESSION_PRINTER_KEY);
  document.querySelector("#print-confirm-dialog").close("cancel");
  document.body.classList.remove("dashboard-idle", "dashboard-immersive", "dashboard-menu-open");
  token = null;
  currentUser = null;
  stockExitReceiver = null;
  updateExitReceiverDisplay();
  localStorage.removeItem("tc_token");
  appShell.hidden = true;
  loginScreen.hidden = false;
  barcodeLoginForm.hidden = false;
  loginForm.hidden = true;
  document.querySelectorAll(".login-mode-button").forEach((item) => {
    const active = item.dataset.loginMode === "barcode";
    item.classList.toggle("active", active);
    item.setAttribute("aria-selected", String(active));
  });
  window.setTimeout(() => barcodeLoginForm.elements.barcode?.focus(), 0);
}

document.querySelector("#logout-button").addEventListener("click", logout);

document.querySelectorAll(".nav-button").forEach((button) => {
  button.addEventListener("click", (event) => {
    if (event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    setSection(button.dataset.section);
  });
});

async function loadDashboard(line = "") {
  const requestId = ++dashboardRequestId;
  try {
    selectedDashboardLine = line;
    const params = new URLSearchParams();
    if (line) params.set("line", line);
    const from = document.querySelector("#detail-date-from").value;
    const to = document.querySelector("#detail-date-to").value;
    if (from) params.set("date_from", from);
    if (to) params.set("date_to", to);
    const result = await api(`/api/dashboard?${params}`, { cache: "no-store" });
    if (requestId !== dashboardRequestId) return;
    dashboardSource = result;
    applySavedDashboardFilters();
    populateDashboardFilters();
    pendingDashboardFilters = null;
    document.querySelector("#dashboard-error").hidden = true;
    renderDashboard();
  } catch (error) {
    if (requestId !== dashboardRequestId) return;
    showAlert(error.message, "error");
    const message = document.querySelector("#dashboard-error");
    message.textContent = `Actualisation impossible : ${error.message}. Les données affichées peuvent être anciennes.`;
    message.hidden = false;
    fitDashboardTable();
  }
}

function filterState() {
  return { ...dashboardFilters };
}

function dashboardStorageKey() {
  const matricule = currentUser?.matricule || "global";
  return `tc_dashboard_filters_${matricule}`;
}

function readSavedDashboardFilters() {
  try {
    return JSON.parse(localStorage.getItem(dashboardStorageKey()) || "{}");
  } catch (error) {
    console.warn("Filtres du tableau de bord ignorés :", error);
    return {};
  }
}

function applySavedDashboardFilters() {
  if (!pendingDashboardFilters) return;
  ["project", "version", "coiffe", "reference"].forEach((field) => {
    const saved = pendingDashboardFilters[field];
    if (typeof saved === "string" && (field === "project" || !document.querySelector("#detail-section").hidden)) {
      dashboardFilters[field] = saved;
    }
  });
}

function saveDashboardFilters() {
  localStorage.setItem(dashboardStorageKey(), JSON.stringify(filterState()));
}

function resetIdleTimer() {
  stopIdleTimer();
  if (!currentUser || appShell.hidden || document.querySelector("#dashboard-section").hidden) return;
  if (document.body.classList.contains("dashboard-idle")) {
    document.body.classList.remove("dashboard-idle");
    fitDashboardTable();
  }
  if (localStorage.getItem("tc_dashboard_tv") === "disabled" || document.querySelector("dialog[open]")) return;
  idleTimer = window.setTimeout(showDashboardIdleScreen, IDLE_DELAY);
}

function showDashboardIdleScreen() {
  if (!currentUser || appShell.hidden || document.querySelector("#dashboard-section").hidden ||
      document.querySelector("dialog[open]")) return;
  document.body.classList.add("dashboard-idle");
  fitDashboardTable();
}

function startIdleTimer() {
  resetIdleTimer();
}

function stopIdleTimer() {
  window.clearTimeout(idleTimer);
  idleTimer = null;
}

IDLE_FILTER_EVENTS.forEach((eventName) => {
  window.addEventListener(eventName, resetIdleTimer, { passive: true });
});

document.querySelector("#admin-fullscreen-toggle")?.addEventListener("click", () => {
  const enabled = localStorage.getItem("tc_dashboard_tv") === "disabled";
  localStorage.setItem("tc_dashboard_tv", enabled ? "enabled" : "disabled");
  updateFullscreenIdleButton();
  resetIdleTimer();
  showToast(enabled ? "Mode TV automatique activé après 5 secondes sur le tableau de bord" : "Mode TV automatique désactivé");
});

function updateFullscreenIdleButton() {
  const button = document.querySelector("#admin-fullscreen-toggle");
  const state = document.querySelector("#admin-fullscreen-state");
  if (!button || !state) return;
  const enabled = localStorage.getItem("tc_dashboard_tv") !== "disabled";
  button.textContent = enabled ? "Désactiver le mode TV" : "Activer le mode TV";
  state.textContent = enabled ? "Activé" : "Désactivé";
  state.className = `printer-state ${enabled ? "ready" : ""}`;
}

if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("/sw.js").catch((error) => {
      console.warn("Installation de l'application indisponible :", error);
    });
  });
}

function filteredDashboardRows() {
  if (!dashboardSource) return [];
  const filters = filterState();
  return dashboardSource.references.filter((row) =>
    (!filters.project || row.project === filters.project) &&
    (!filters.version || row.version === filters.version) &&
    (!filters.coiffe || row.coiffe === filters.coiffe) &&
    (!filters.reference || row.reference === filters.reference)
  );
}

function fillDashboardSelect(id, rows, field, label, selected) {
  const values = [...new Set(rows.map((row) => row[field]))].sort((a, b) => a.localeCompare(b, "fr"));
  const select = document.querySelector(id);
  select.innerHTML = `<option value="">${label}</option>` +
    values.map((value) => `<option value="${escapeHtml(value)}">${escapeHtml(value)}</option>`).join("");
  if (values.includes(selected)) select.value = selected;
}

function populateDashboardFilters() {
  if (!dashboardSource) return;
  let rows = dashboardSource.references;
  [
    ["project", "Tous les projets"],
    ["version", "Toutes les versions"],
    ["coiffe", "Toutes les coiffes"],
    ["reference", "Toutes les références"],
  ].forEach(([field, label]) => {
    fillDashboardSelect(`#detail-${field}`, rows, field, label, dashboardFilters[field]);
    dashboardFilters[field] = document.querySelector(`#detail-${field}`).value;
    rows = rows.filter((row) => !dashboardFilters[field] || row[field] === dashboardFilters[field]);
  });
}

function renderDashboard() {
  if (!dashboardSource) return;
  const rows = filteredDashboardRows();
  const kpis = {
    ...dashboardSource.kpis,
    pieces: rows.reduce((sum, row) => sum + row.stockPieces, 0),
    boxes: rows.reduce((sum, row) => sum + row.stockBox, 0),
    completeBoxes: rows.reduce((sum, row) => sum + (row.completeBox || 0), 0),
    incompleteBoxes: rows.reduce((sum, row) => sum + (row.incompleteBox || 0), 0),
    inProgressBoxes: rows.reduce((sum, row) => sum + (row.inProgressBox || 0), 0),
    criticalReferences: rows.filter((row) => row.status === "CRITIQUE").length,
  };
  const result = { ...dashboardSource, references: rows, kpis };
  const kpiMarkup = `
    <article class="kpi accent-green"><span class="kpi-icon">▣</span><div><span>Total pièces en stock</span><strong>${result.kpis.pieces.toLocaleString("fr-FR")}</strong><small>Stock toutes références</small></div></article>
    <article class="kpi accent-blue"><span class="kpi-icon">▱</span><div><span>Box en stock</span><strong>${result.kpis.boxes.toLocaleString("fr-FR")}</strong><small>Conditionnements disponibles</small></div></article>
    <article class="kpi accent-green"><span class="kpi-icon">✓</span><div><span>Chariots complets</span><strong>${result.kpis.completeBoxes.toLocaleString("fr-FR")}</strong><small>Étiquettes prêtes</small></div></article>
    <article class="kpi accent-red"><span class="kpi-icon">!</span><div><span>Chariots incomplets</span><strong>${result.kpis.incompleteBoxes.toLocaleString("fr-FR")}</strong><small>À compléter ou vérifier</small></div></article>
    <article class="kpi accent-blue"><span class="kpi-icon">◷</span><div><span>Chariots en cours</span><strong>${result.kpis.inProgressBoxes.toLocaleString("fr-FR")}</strong><small>Traitement en cours</small></div></article>
    <article class="kpi accent-red"><span class="kpi-icon">⚠</span><div><span>Références critiques</span><strong>${result.kpis.criticalReferences}</strong><small>Stock sous le seuil minimum</small></div></article>
    <article class="kpi accent-purple"><span class="kpi-icon">⇄</span><div><span>Mouvements du jour</span><strong>${result.kpis.entriesToday + result.kpis.exitsToday}</strong><small>Tous projets · ${result.kpis.entriesToday} entrées · ${result.kpis.exitsToday} sorties</small></div></article>
  `;
  document.querySelector("#detail-kpis").innerHTML = kpiMarkup;
  renderDetailOverview(rows, kpis);

      document.querySelector("#detail-line-tabs").innerHTML =
      `<button class="tab ${!selectedDashboardLine ? "active" : ""}" type="button" data-line="">Toutes les lignes</button>` +
      result.lines.map((item) =>
        `<button class="tab ${selectedDashboardLine === item ? "active" : ""}" type="button" data-line="${escapeHtml(item)}">${escapeHtml(item)}</button>`
      ).join("");

    renderDetailTable(result.references);
    renderStockDashboard();
    renderDetailDistribution(result.references);
    if (document.querySelector("#detail-references-dialog").open) renderDetailReferencesDialog();
}

function filterDetailTableRows(rows) {
  if (detailStatusFilter === "ZERO") return rows.filter(row => row.stockPieces === 0);
  if (detailStatusFilter === "ALL") return rows;
  return rows.filter(row => row.status === detailStatusFilter);
}

function renderDetailOverview(rows, kpis) {
  const critical = rows.filter(row => row.status === "CRITIQUE");
  const alerts = rows.filter(row => row.status === "ALERTE");
  const zero = rows.filter(row => row.stockPieces === 0);
  const normal = rows.filter(row => row.status === "NORMAL");
  const total = rows.length;
  const number = value => Number(value).toLocaleString("fr-FR");
  const context = [dashboardFilters.project || "Tous les projets", dashboardFilters.version, dashboardFilters.coiffe, dashboardFilters.reference].filter(Boolean).join(" · ");
  const cards = [
    ["ALL", "Références suivies", total, "Vue complète"],
    ["ZERO", "Sans stock", zero.length, "Quantité disponible à zéro"],
    ["CRITIQUE", "Critiques", critical.length, "Seuil critique atteint"],
    ["ALERTE", "En alerte", alerts.length, "Seuil d’alerte atteint"],
    ["NORMAL", "Stock normal", normal.length, "Au-dessus du seuil d’alerte"],
  ];
  document.querySelector("#detail-overview").innerHTML = `
    <div class="detail-overview-header">
      <div><span class="detail-overview-eyebrow">PILOTAGE DU STOCK</span>
        <h2>La situation en un coup d’œil</h2>
        <p>Analyse des références selon les filtres sélectionnés</p>
        <span class="detail-overview-context">${escapeHtml(context)}</span>
      </div>
      <div class="detail-overview-total"><span>PIÈCES EN STOCK</span><strong>${number(kpis.pieces)}</strong><small>${number(kpis.boxes)} chariot(s)</small></div>
    </div>
    <div class="detail-overview-cards">${cards.map(([key, label, count, description]) => `
      <button type="button" class="detail-overview-card is-${key.toLowerCase()}${detailStatusFilter === key ? " active" : ""}" data-detail-status="${key}" aria-pressed="${detailStatusFilter === key}">
        <span>${label}</span><strong>${number(count)}</strong><small>${description}</small>
      </button>`).join("")}</div>
    <p class="detail-overview-note">Sélectionnez un indicateur pour afficher la liste des références.</p>`;

  const priority = [...critical, ...alerts].sort((a, b) =>
    (a.status === b.status ? 0 : a.status === "CRITIQUE" ? -1 : 1) ||
    a.stockPieces - b.stockPieces || String(a.reference).localeCompare(String(b.reference), "fr")
  ).slice(0, 5);
  document.querySelector("#detail-priorities").innerHTML = `
    <div class="detail-panel-heading"><div><span>À SURVEILLER</span><h2>Priorités de stock</h2></div><strong>${number(critical.length + alerts.length)}</strong></div>
    <p>Références critiques puis en alerte, classées par quantité croissante.</p>
    <div class="detail-priority-list">${priority.map(row => `
      <button type="button" class="detail-priority-row" data-priority-id="${escapeAttribute(row.id)}">
        <span><strong>${escapeHtml(row.reference)}</strong><small>${escapeHtml([row.project, row.coiffe].filter(Boolean).join(" · "))}</small></span>
        <span class="detail-priority-value"><strong>${number(row.stockPieces)} pièces</strong><small>Seuil alerte ${number(row.thresholdAlert)}</small></span>
        <i class="${row.status === "CRITIQUE" ? "critical" : "warning"}"></i>
      </button>`).join("") || '<p class="detail-empty">Aucune référence en alerte pour cette sélection.</p>'}</div>`;

  const composition = [
    ["Complets", kpis.completeBoxes, "complete"],
    ["Incomplets", kpis.incompleteBoxes, "incomplete"],
    ["En cours", kpis.inProgressBoxes, "progress"],
  ];
  document.querySelector("#detail-composition").innerHTML = `
    <div class="detail-panel-heading"><div><span>ÉTAT DES CHARIOTS</span><h2>Composition du stock</h2></div><strong>${number(kpis.boxes)}</strong></div>
    <p>Répartition des chariots pour les filtres sélectionnés.</p>
    <div class="detail-composition-bar" aria-hidden="true">${composition.map(([, count, style]) => `<i class="is-${style}" style="width:${kpis.boxes ? count / kpis.boxes * 100 : 0}%"></i>`).join("")}</div>
    <div class="detail-composition-list">${composition.map(([label, count, style]) => `<div><span><i class="is-${style}"></i>${label}</span><strong>${number(count)}</strong><small>${kpis.boxes ? Math.round(count / kpis.boxes * 100) : 0} %</small></div>`).join("")}</div>`;
  const lineTotals = new Map();
  rows.forEach(row => {
    const line = row.line || "Non renseignée";
    lineTotals.set(line, (lineTotals.get(line) || 0) + row.stockPieces);
  });
  const lines = [...lineTotals.entries()].filter(([, pieces]) => pieces > 0)
    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0], "fr"));
  const shown = lines.slice(0, 5);
  if (lines.length > 5) shown.push(["Autres lignes", lines.slice(5).reduce((sum, [, pieces]) => sum + pieces, 0)]);
  const maxPieces = Math.max(0, ...shown.map(([, pieces]) => pieces));
  document.querySelector("#detail-line-chart").innerHTML = `
    <div class="detail-panel-heading"><div><span>RÉPARTITION</span><h2>Pièces par ligne</h2></div><strong>${number(kpis.pieces)}</strong></div>
    <p>Quantités en stock selon les filtres sélectionnés.</p>
    <div class="detail-line-bars">${shown.map(([line, pieces]) => `
      <div class="detail-line-row"><div><strong>${escapeHtml(line)}</strong><span>${number(pieces)} pièces · ${kpis.pieces ? Math.round(pieces / kpis.pieces * 100) : 0} %</span></div>
      <div class="detail-line-track"><i style="width:${maxPieces ? pieces / maxPieces * 100 : 0}%"></i></div></div>`).join("") || '<p class="detail-empty">Aucune pièce en stock pour cette sélection.</p>'}</div>`;
}

document.querySelector("#detail-overview").addEventListener("click", event => {
  const button = event.target.closest("[data-detail-status]");
  if (!button) return;
  detailStatusFilter = button.dataset.detailStatus;
  detailPage = 1;
  detailReferencesPage = 1;
  document.querySelector("#detail-references-search").value = "";
  renderDashboard();
  renderDetailReferencesDialog();
  document.querySelector("#detail-references-dialog").showModal();
});

function renderDetailReferencesDialog() {
  const titles = { ALL: "Références suivies", ZERO: "Références sans stock", CRITIQUE: "Références critiques", ALERTE: "Références en alerte", NORMAL: "Références en stock normal" };
  const query = document.querySelector("#detail-references-search").value.trim().toLocaleLowerCase("fr");
  const rows = filterDetailTableRows(filteredDashboardRows()).filter(row =>
    [row.reference, row.project, row.version, row.coiffe, row.line].some(value =>
      String(value ?? "").toLocaleLowerCase("fr").includes(query)));
  const pages = Math.max(1, Math.ceil(rows.length / 20));
  detailReferencesPage = Math.min(detailReferencesPage, pages);
  const start = (detailReferencesPage - 1) * 20;
  const end = Math.min(start + 20, rows.length);
  document.querySelector("#detail-references-title").textContent = titles[detailStatusFilter];
  document.querySelector("#detail-references-context").textContent = "Résultats selon les filtres de la page.";
  document.querySelector("#detail-references-count").textContent = `${rows.length.toLocaleString("fr-FR")} référence(s)`;
  document.querySelector("#detail-references-list").innerHTML = rows.slice(start, end).map(row => `
    <tr><td><span class="status ${escapeAttribute(row.status.toLowerCase())}">${escapeHtml(row.status)}</span></td>
      <td><strong>${escapeHtml(row.reference)}</strong></td><td>${escapeHtml(row.project)}</td><td>${escapeHtml(row.version)}</td>
      <td>${escapeHtml(row.coiffe)}</td><td>${escapeHtml(row.line)}</td><td>${Number(row.stockPieces).toLocaleString("fr-FR")}</td>
      <td>${Number(row.thresholdAlert).toLocaleString("fr-FR")}</td><td>${Number(row.thresholdCritical).toLocaleString("fr-FR")}</td></tr>`).join("") ||
    '<tr><td colspan="9">Aucune référence pour cette sélection.</td></tr>';
  document.querySelector("#detail-references-page-summary").textContent = rows.length ? `${start + 1}–${end} sur ${rows.length}` : "Aucun résultat";
  document.querySelector("#detail-references-page-controls").innerHTML = `
    <button type="button" data-reference-page="${detailReferencesPage - 1}" ${detailReferencesPage <= 1 ? "disabled" : ""}>Précédent</button>
    <span>Page ${detailReferencesPage} / ${pages}</span>
    <button type="button" data-reference-page="${detailReferencesPage + 1}" ${detailReferencesPage >= pages ? "disabled" : ""}>Suivant</button>`;
}
document.querySelector("#detail-references-search").addEventListener("input", () => {
  detailReferencesPage = 1;
  renderDetailReferencesDialog();
});
document.querySelector("#detail-references-page-controls").addEventListener("click", event => {
  const button = event.target.closest("[data-reference-page]");
  if (!button || button.disabled) return;
  detailReferencesPage = Number(button.dataset.referencePage);
  renderDetailReferencesDialog();
});

document.querySelector("#detail-priorities").addEventListener("click", event => {
  const button = event.target.closest("[data-priority-id]");
  if (!button || !dashboardSource) return;
  const row = dashboardSource.references.find(item => String(item.id) === button.dataset.priorityId);
  if (!row) return;
  dashboardFilters = { project: row.project || "", version: row.version || "", coiffe: row.coiffe || "", reference: row.reference || "" };
  detailStatusFilter = "ALL";
  detailPage = 1;
  populateDashboardFilters();
  saveDashboardFilters();
  renderDashboard();
  document.querySelector(".detail-stock-card").scrollIntoView({ behavior: "smooth", block: "start" });
});

function renderDetailTable(rows) {
  rows = filterDetailTableRows(rows);
  const pageCount = Math.max(1, Math.ceil(rows.length / DETAIL_PAGE_SIZE));
  detailPage = Math.min(detailPage, pageCount);
  const start = (detailPage - 1) * DETAIL_PAGE_SIZE;
  const pageRows = rows.slice(start, start + DETAIL_PAGE_SIZE);
  document.querySelector("#detail-stock-table").innerHTML = pageRows.map((row) => `
      <tr class="row-${row.status.toLowerCase()}">
        <td><span class="status ${row.status.toLowerCase()}">${escapeHtml(row.status)}</span></td>
        <td>${escapeHtml(row.line)}</td>
        <td>${escapeHtml(row.project)}</td>
        <td>${escapeHtml(row.coiffe)}</td>
        <td>${escapeHtml(row.reference)}</td>
        <td><strong>${row.stockPieces}</strong></td>
        <td>${row.stockBox}</td>
        <td>${Number(row.thresholdAlert).toLocaleString("fr-FR")}</td>
        <td>${Number(row.thresholdCritical).toLocaleString("fr-FR")}</td>
      </tr>
    `).join("") || '<tr><td colspan="9">Aucune référence pour cette sélection.</td></tr>';
  const end = Math.min(start + DETAIL_PAGE_SIZE, rows.length);
  document.querySelector("#detail-page-summary").textContent =
    rows.length ? `Affichage de ${start + 1} à ${end} sur ${rows.length} références` : "Aucune référence";
  document.querySelector("#detail-page-controls").innerHTML = `
    <button type="button" data-detail-page="${detailPage - 1}" ${detailPage === 1 ? "disabled" : ""}>‹</button>
    ${Array.from({ length: pageCount }, (_, index) => index + 1)
      .filter((page) => page === 1 || page === pageCount || Math.abs(page - detailPage) <= 2)
      .map((page) => `<button type="button" class="${page === detailPage ? "active" : ""}" data-detail-page="${page}">${page}</button>`)
      .join("")}
    <button type="button" data-detail-page="${detailPage + 1}" ${detailPage === pageCount ? "disabled" : ""}>›</button>
  `;
}

function renderDetailDistribution(rows) {
  const counts = { NORMAL: 0, ALERTE: 0, CRITIQUE: 0 };
  rows.forEach((row) => counts[row.status]++);
  const total = rows.length;
  const normalEnd = total ? counts.NORMAL / total * 100 : 0;
  const alertEnd = normalEnd + (total ? counts.ALERTE / total * 100 : 0);
  document.querySelector("#detail-status-donut").style.background =
    total ? `conic-gradient(#16a34a 0 ${normalEnd}%, #f59e0b ${normalEnd}% ${alertEnd}%, #dc2626 ${alertEnd}% 100%)` : "#e8eeeb";
  document.querySelector("#detail-status-donut").innerHTML =
    `<strong>${total.toLocaleString("fr-FR")}</strong><small>Total</small>`;
  document.querySelector("#detail-status-donut").setAttribute("aria-label",
    `${total} références : ${counts.NORMAL} normales, ${counts.ALERTE} en alerte, ${counts.CRITIQUE} critiques`);
  document.querySelector("#detail-status-legend").innerHTML = [
    ["NORMAL", "Stock OK", "#16a34a"],
    ["ALERTE", "Stock faible", "#f59e0b"],
    ["CRITIQUE", "Stock critique", "#dc2626"],
  ].map(([status, label, color]) => `
    <div class="project-legend-row">
      <span><i style="background:${color}"></i>${label}</span>
      <strong>${total ? (counts[status] / total * 100).toFixed(1) : "0.0"}%</strong>
      <small>${counts[status]}</small>
    </div>
  `).join("");
  const healthIcon = document.querySelector(".detail-health-card .health-icon");
  const healthMessage = document.querySelector("#detail-health-message");
  if (counts.CRITIQUE || counts.ALERTE) {
    healthIcon.textContent = "!";
    healthIcon.classList.add("warning");
    healthMessage.textContent = [
      counts.CRITIQUE ? `${counts.CRITIQUE} référence(s) critique(s)` : "",
      counts.ALERTE ? `${counts.ALERTE} référence(s) au seuil d'alerte` : "",
    ].filter(Boolean).join(" · ");
  } else {
    healthIcon.textContent = "✓";
    healthIcon.classList.remove("warning");
    healthMessage.textContent = "Situation sous contrôle";
  }
}

document.querySelectorAll(".detail-filters select").forEach((select) => {
  select.addEventListener("change", () => {
    detailPage = 1;
    ["project", "version", "coiffe", "reference"].forEach((field) => {
      dashboardFilters[field] = document.querySelector(`#detail-${field}`).value;
    });
    populateDashboardFilters();
    saveDashboardFilters();
    renderDashboard();
  });
});

document.querySelector("#reset-detail-filters").addEventListener("click", () => {
  dashboardFilters = { project: "", version: "", coiffe: "", reference: "" };
  detailStatusFilter = "ALL";
  detailPage = 1;
  document.querySelector("#detail-date-from").value = "";
  document.querySelector("#detail-date-to").value = "";
  document.querySelector("#dashboard-date-from").value = "";
  document.querySelector("#dashboard-date-to").value = "";
  saveDashboardFilters();
  populateDashboardFilters();
  loadDashboard(selectedDashboardLine);
});

["#detail-date-from", "#detail-date-to", "#dashboard-date-from", "#dashboard-date-to"].forEach(selector => {
  document.querySelector(selector).addEventListener("change", () => {
    const dashboardInput = selector.startsWith("#dashboard");
    const suffix = selector.endsWith("from") ? "from" : "to";
    const counterpart = document.querySelector(`#${dashboardInput ? "detail" : "dashboard"}-date-${suffix}`);
    counterpart.value = document.querySelector(selector).value;
    const from = document.querySelector("#detail-date-from").value;
    const to = document.querySelector("#detail-date-to").value;
    if (from && to && from > to) {
      showAlert("La date de début doit précéder ou être égale à la date de fin.", "error");
      document.querySelector(selector).value = "";
      counterpart.value = "";
      loadDashboard(selectedDashboardLine);
      return;
    }
    detailPage = 1;
    loadDashboard(selectedDashboardLine);
  });
});
document.querySelector("#dashboard-date-reset").addEventListener("click", () => {
  ["#detail-date-from", "#detail-date-to", "#dashboard-date-from", "#dashboard-date-to"].forEach(selector => {
    document.querySelector(selector).value = "";
  });
  loadDashboard(selectedDashboardLine);
});

document.querySelectorAll("[data-open-section]").forEach((button) => {
  button.addEventListener("click", () => setSection(button.dataset.openSection));
});

document.querySelector("#detail-back-dashboard").addEventListener("click", () => setSection("dashboard"));
document.querySelector("#detail-export-excel").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  if (button.disabled) return;
  const params = new URLSearchParams();
  if (selectedDashboardLine) params.set("line", selectedDashboardLine);
  const from = document.querySelector("#detail-date-from").value;
  const to = document.querySelector("#detail-date-to").value;
  if (from) params.set("date_from", from);
  if (to) params.set("date_to", to);
  ["project", "version", "coiffe", "reference"].forEach(field => {
    if (dashboardFilters[field]) params.set(field, dashboardFilters[field]);
  });
  button.disabled = true;
  try {
    const response = await fetch(`/api/dashboard/stock-details.xlsx?${params}`, {
      headers: { Authorization: `Bearer ${token}` }, cache: "no-store",
    });
    if (!response.ok) {
      const body = await response.json().catch(() => ({}));
      throw new Error(body.error || "Export Excel impossible.");
    }
    const url = URL.createObjectURL(await response.blob());
    const link = document.createElement("a");
    link.href = url;
    link.download = "details-stock.xlsx";
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  } catch (error) {
    showAlert(error.message, "error");
  } finally {
    button.disabled = false;
  }
});

const fullscreenButton = document.querySelector("#fullscreen-dashboard");
async function toggleDashboardFullscreen() {
  try {
    if (!document.fullscreenElement) {
      await document.documentElement.requestFullscreen();
    } else {
      await document.exitFullscreen();
    }
  } catch (error) {
    showToast("Plein écran indisponible : utilisez F11 dans Chrome.");
  }
}
fullscreenButton.addEventListener("click", toggleDashboardFullscreen);
document.querySelector("#dashboard-menu-button").addEventListener("click", (event) => {
  const open = !document.body.classList.contains("dashboard-menu-open");
  document.body.classList.toggle("dashboard-menu-open", open);
  event.currentTarget.setAttribute("aria-pressed", String(open));
  event.currentTarget.textContent = open ? "× Fermer" : "☰ Menu";
  resetIdleTimer();
  fitDashboardTable();
});
document.addEventListener("fullscreenchange", () => {
  const active = Boolean(document.fullscreenElement);
  document.body.classList.toggle("dashboard-fullscreen", active && !document.querySelector("#dashboard-section").hidden);
  fullscreenButton.textContent = active ? "⛶ Quitter le plein écran" : "⛶ Plein écran";
  fullscreenButton.setAttribute("aria-pressed", String(active));
  resetIdleTimer();
  fitDashboardTable();
});

const stockCellStatuses = {
  COMPLET: { label: "Complet", style: "complete", quantity: "completePieces" },
  INCOMPLET: { label: "Incomplet", style: "incomplete", quantity: "incompletePieces" },
  EN_COURS: { label: "Traitement", style: "progress", quantity: "inProgressPieces" },
};

function renderStockDashboard() {
  const projectTotals = new Map();
  dashboardSource.references.forEach((row) => {
    projectTotals.set(row.project, (projectTotals.get(row.project) || 0) + row.stockPieces);
  });
  const totalStock = [...projectTotals.values()].reduce((sum, quantity) => sum + quantity, 0);
  const projects = [["", totalStock], ...[...projectTotals].sort(([a], [b]) => a.localeCompare(b, "fr"))];
  document.querySelector("#dashboard-project-buttons").innerHTML = projects.map(([project, quantity]) => `
    <button type="button" class="stock-project-button ${dashboardFilters.project === project ? "active" : ""}"
            data-dashboard-project="${escapeHtml(project)}" aria-pressed="${dashboardFilters.project === project}">
      <span>${escapeHtml(project || "Tous les projets")}</span>
      <small>${quantity.toLocaleString("fr-FR")} pièces</small>
    </button>
  `).join("");
  const rows = dashboardSource.references.filter((row) =>
    row.stockPieces > 0 && (!dashboardFilters.project || row.project === dashboardFilters.project)
  );
  const matrix = new Map();
  rows.forEach((row) => {
    const key = JSON.stringify([row.coiffe, row.version]);
    if (!matrix.has(key)) {
      matrix.set(key, {
        coiffe: row.coiffe,
        version: row.version,
        completePieces: 0,
        incompletePieces: 0,
        inProgressPieces: 0,
      });
    }
    const cell = matrix.get(key);
    cell.completePieces += row.completePieces || 0;
    cell.incompletePieces += row.incompletePieces || 0;
    cell.inProgressPieces += row.inProgressPieces || 0;
  });
  const matrixRows = [...matrix.values()];
  const versions = [...new Set(matrixRows.map((row) => row.version))]
    .sort((a, b) => a.localeCompare(b, "fr", { numeric: true }));
  const coiffes = [...new Set(matrixRows.map((row) => row.coiffe))]
    .sort((a, b) => a.localeCompare(b, "fr", { numeric: true }));
  const referenceCount = new Set(
    rows.map((row) => `${row.project}|${row.version}|${row.coiffe}|${row.reference}`)
  ).size;
  const total = rows.reduce((sum, row) => sum + row.stockPieces, 0);
  document.querySelector("#dashboard-project-title").textContent = dashboardFilters.project || "Tous les projets";
  document.querySelector("#dashboard-stock-summary").innerHTML = `
    <article class="stock-total-card"><span>Quantité totale en stock</span><strong>${total.toLocaleString("fr-FR")} <small>pièces</small></strong></article>
    ${[
      ["complet", "Chariots complets", "completeBox"],
      ["incomplet", "Chariots incomplets", "incompleteBox"],
      ["en-cours", "En cours de traitement", "inProgressBox"],
    ].map(([style, label, key]) => `
      <article class="stock-count-card ${style}"><span>${label}</span><strong>${rows.reduce((sum, row) => sum + (row[key] || 0), 0).toLocaleString("fr-FR")}</strong></article>
    `).join("")}
  `;
  document.querySelector("#dashboard-reference-count").textContent =
    `${coiffes.length} coiffe${coiffes.length > 1 ? "s" : ""} · ${versions.length} version${versions.length > 1 ? "s" : ""} · ${referenceCount} référence${referenceCount > 1 ? "s" : ""} en stock`;
  const table = document.querySelector(".stock-board-table");
  if (!coiffes.length || !versions.length) {
    table.innerHTML = `
      <caption class="stock-table-caption">Matrice des quantités en stock par coiffe verticale et version horizontale.</caption>
      <tbody><tr><td colspan="2" class="empty-state">Aucune référence en stock pour ce projet.</td></tr></tbody>
    `;
  } else {
    table.innerHTML = `
      <caption class="stock-table-caption">Matrice des quantités en stock par coiffe verticale et version horizontale.</caption>
      <colgroup><col class="matrix-coiffe-column" />${versions.map(() => "<col />").join("")}</colgroup>
      <thead>
        <tr>
          <th scope="col">Coiffe</th>
          ${versions.map((version) => `<th scope="col" class="matrix-version">${escapeHtml(version)}</th>`).join("")}
        </tr>
      </thead>
      <tbody>${coiffes.map((coiffe) => `
        <tr>
          <th scope="row" class="matrix-coiffe">${escapeHtml(coiffe)}</th>
          ${versions.map((version) => {
            const cell = matrix.get(JSON.stringify([coiffe, version]));
            const statuses = Object.entries(stockCellStatuses).filter(([, status]) => cell?.[status.quantity] > 0);
            if (!statuses.length) return '<td class="matrix-empty">—</td>';
            return `
              <td class="matrix-quantity-cell">
                <div class="matrix-status-list matrix-status-count-${statuses.length}">
                  ${statuses.map(([status, { label, style, quantity }]) => {
                    const pieces = cell[quantity].toLocaleString("fr-FR");
                    return `<button type="button" class="matrix-status-${style}" aria-haspopup="dialog"
                      data-stock-status="${status}" data-coiffe="${escapeHtml(coiffe)}" data-version="${escapeHtml(version)}"
                      aria-label="${pieces} pièces, ${label}, ${escapeHtml(coiffe)}, ${escapeHtml(version)}">
                      <strong>${pieces}</strong><small>${label}</small>
                    </button>`;
                  }).join("")}
                </div>
              </td>
            `;
          }).join("")}
        </tr>
      `).join("")}</tbody>
      <tfoot>
        <tr>
          <th scope="row">Total pièces en stock</th>
          <td id="dashboard-stock-total" colspan="${versions.length}" class="stock-quantity">${total.toLocaleString("fr-FR")}</td>
        </tr>
      </tfoot>
    `;
  }
  document.querySelector("#dashboard-updated").textContent =
    `Actualisé à ${new Date().toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" })} · Stock actuel uniquement`;
  fitDashboardTable();
}

function stockCellAssignment(row, field) {
  if (row[field] != null) return escapeHtml(row[field]);
  if (currentUser?.role !== "Administrateur") return "Non renseigné";
  const cart = field === "numero_chariot";
  const label = cart ? "Numéro de chariot" : "Emplacement";
  return `<form class="stock-cell-cart-form" data-stock-field="${field}" data-label-id="${escapeHtml(row.id_unique)}">
    <input name="value" type="text" autocomplete="off" spellcheck="false" required
      ${cart ? 'inputmode="numeric" pattern="[0-9]+" maxlength="18"' : 'maxlength="120"'}
      aria-label="${label} pour ${escapeHtml(row.id_unique)}" placeholder="${cart ? "Non renseigné" : "Scanner l’emplacement"}" />
    <button type="submit" class="secondary">Enregistrer</button>
    <small role="status"></small>
  </form>`;
}

function stockDetailSummary(rows) {
  const pieces = rows.reduce((sum, row) => sum + row.quantite, 0);
  return `${pieces.toLocaleString("fr-FR")} pièce${pieces === 1 ? "" : "s"} · ${rows.length.toLocaleString("fr-FR")} étiquette${rows.length === 1 ? "" : "s"}`;
}

function renderStockDetailRows(rows, { editable = false } = {}) {
  const fieldValue = (row, field) => editable ? stockCellAssignment(row, field) : escapeHtml(row[field] ?? "Non renseigné");
  return rows.map((row) => `
    <tr>
      <th scope="row">${fieldValue(row, "numero_chariot")}</th>
      <td>${fieldValue(row, "emplacement")}</td>
      <td>${escapeHtml(row.id_unique)}</td>
      <td><strong>${escapeHtml(row.reference)}</strong>
        <small>${[row.projet, row.ligne].filter(Boolean).map(escapeHtml).join(" · ")}</small>
        ${row.designation ? `<small>${escapeHtml(row.designation)}</small>` : ""}</td>
      <td>${row.quantite.toLocaleString("fr-FR")}</td>
      <td>${formatDateTime(row.date_entree) || "—"}<small>${escapeHtml(row.operateur_entree || "")}</small></td>
      <td>${formatDateTime(row.date_impression) || "—"}<small>${escapeHtml(row.operateur_impression || "")}</small></td>
      <td><span class="processing-status-badge ${row.etat_traitement === "COMPLET" ? "complet" : row.etat_traitement === "INCOMPLET" ? "incomplet" : "en-cours"}">${escapeHtml(row.etat_traitement === "COMPLET" ? "Complet" : row.etat_traitement === "INCOMPLET" ? "Incomplet" : "En cours de traitement")}</span></td>
      <td>${row.etat_traitement === "EN_COURS" || !row.etat_traitement ? "En cours de traitement" + (row.description_statut ? `<small>${escapeHtml(row.description_statut)}</small>` : "") : escapeHtml(row.description_statut || "-")}</td>
      <td><button type="button" class="secondary scan-history-edit"
        data-change-status="${escapeAttribute(row.id_unique)}"
        data-current-status="${escapeAttribute(row.etat_traitement || "EN_COURS")}"
        data-description="${escapeAttribute(row.description_statut || "")}">Modifier le statut</button></td>
    </tr>
  `).join("");
}

document.querySelector(".stock-board-table").addEventListener("click", async (event) => {
  const button = event.target.closest("[data-stock-status]");
  if (!button) return;

  const { coiffe, version, stockStatus: status } = button.dataset;
  const project = dashboardFilters.project;
  const line = dashboardSource.selectedLine;
  const params = new URLSearchParams({ coiffe, version, status });
  if (document.querySelector("#dashboard-date-from").value) params.set("date_from", document.querySelector("#dashboard-date-from").value);
  if (document.querySelector("#dashboard-date-to").value) params.set("date_to", document.querySelector("#dashboard-date-to").value);
  if (project) params.set("project", project);
  if (line) params.set("line", line);

  const dialog = document.querySelector("#stock-cell-dialog");
  const summary = document.querySelector("#stock-cell-summary");
  const table = document.querySelector("#stock-cell-table");
  const labels = document.querySelector("#stock-cell-labels");
  const controller = new AbortController();
  document.querySelector("#stock-cell-title").textContent = `Stock · ${stockCellStatuses[status].label}`;
  document.querySelector("#stock-cell-context").textContent =
    [coiffe || "Sans coiffe", version || "Sans version", project || "Tous les projets", line].filter(Boolean).join(" · ");
  table.hidden = true;
  labels.replaceChildren();
  summary.textContent = "Chargement des étiquettes…";
  dialog.showModal();
  resetIdleTimer();

  dialog.addEventListener("close", () => {
    controller.abort();
    const matchingButton = [...document.querySelectorAll("[data-stock-status]")].find(({ dataset }) =>
      dataset.stockStatus === status && dataset.coiffe === coiffe && dataset.version === version
    );
    (matchingButton || document.querySelector("#dashboard-menu-button")).focus({ preventScroll: true });
    resetIdleTimer();
  }, { once: true });

  try {
    const rows = await api(`/api/dashboard/stock-cell?${params}`, {
      signal: controller.signal,
      cache: "no-store",
    });
    if (controller.signal.aborted || !dialog.open) return;
    if (!rows.length) {
      summary.textContent = "Aucune étiquette en stock pour cette sélection.";
      return;
    }
    summary.textContent = stockDetailSummary(rows);
    labels.innerHTML = renderStockDetailRows(rows, { editable: true });
    table.hidden = false;
  } catch (error) {
    if (!controller.signal.aborted && dialog.open) {
      summary.textContent = `Chargement impossible. ${error.message}`;
      showAlert(error.message, "error");
    }
  }
});

document.querySelector("#stock-cell-labels").addEventListener("submit", async (event) => {
  const form = event.target.closest(".stock-cell-cart-form");
  if (!form) return;
  event.preventDefault();
  const input = form.elements.value;
  const button = form.querySelector('button[type="submit"]');
  const feedback = form.querySelector('[role="status"]');
  if (button.disabled) return;
  const field = form.dataset.stockField;
  const cart = field === "numero_chariot";
  feedback.textContent = "";
  input.removeAttribute("aria-invalid");
  if (!cart && !locationPosition(input.value)) {
    feedback.textContent = STOCK_LOCATION_FORMAT_ERROR;
    showAlert(STOCK_LOCATION_FORMAT_ERROR, "error");
    input.setAttribute("aria-invalid", "true");
    input.focus();
    input.select();
    return;
  }
  button.disabled = true;
  input.readOnly = true;
  try {
    const result = await api(`/api/admin/labels/${encodeURIComponent(form.dataset.labelId)}/${cart ? "cart" : "location"}`, {
      method: "PATCH",
      body: JSON.stringify({ [cart ? "chariot" : "emplacement"]: input.value }),
    });
    const cell = form.closest("th, td");
    cell.textContent = result[field];
    cell.tabIndex = -1;
    cell.focus({ preventScroll: true });
  } catch (error) {
    feedback.textContent = error.message;
    showAlert(error.message, "error");
    input.setAttribute("aria-invalid", "true");
    input.focus();
    input.select();
  } finally {
    button.disabled = false;
    input.readOnly = false;
  }
});

document.querySelector("#stock-cell-labels").addEventListener("keydown", (event) => {
  const input = event.target.closest('form[data-stock-field="emplacement"] input');
  if (!input || event.key !== "Tab" || event.shiftKey || !input.value.trim() || input.readOnly) return;
  event.preventDefault();
  input.form.requestSubmit();
});

document.querySelector("#dashboard-project-buttons").addEventListener("click", (event) => {
  const button = event.target.closest("[data-dashboard-project]");
  if (!button) return;
  dashboardFilters = { project: button.dataset.dashboardProject, version: "", coiffe: "", reference: "" };
  detailPage = 1;
  populateDashboardFilters();
  saveDashboardFilters();
  renderDashboard();
  document.querySelector(".stock-project-button.active").focus({ preventScroll: true });
  resetIdleTimer();
});

function fitDashboardTable() {
  const section = document.querySelector("#dashboard-section");
  if (section.hidden || appShell.hidden) return;
  const bottomInset = parseFloat(getComputedStyle(appShell).paddingBottom) || 0;
  section.style.height = `${Math.max(0, window.innerHeight - section.getBoundingClientRect().top - bottomInset - 12)}px`;
  const viewport = section.querySelector(".stock-board-table-wrap");
  const table = section.querySelector(".stock-board-table");
  const tvMode = document.body.classList.contains("dashboard-idle");
  const maxFont = tvMode ? Math.min(44, Math.max(28, Math.floor(window.innerWidth / 52))) : 22;
  const rowCount = table.querySelectorAll("tbody tr").length || 1;
  const headerHeight = table.querySelector("thead")?.getBoundingClientRect().height || 40;
  const availableRowHeight = Math.max(28, (viewport.clientHeight - headerHeight) / rowCount);
  viewport.classList.toggle("stock-table-dense", rowCount > 8);
  let font = maxFont;
  for (; font >= 6; font--) {
    viewport.style.setProperty("--stock-table-font", `${font}px`);
    viewport.style.setProperty("--stock-row-padding", `${Math.max(1, Math.floor(font * 0.3))}px`);
    const statusNumberSize = Math.max(18, Math.min(
      tvMode ? 64 : (rowCount <= 4 ? 44 : 54),
      Math.floor(availableRowHeight * 0.48)
    ));
    const statusLabelSize = Math.max(9, Math.min(
      rowCount <= 4 ? 14 : 18,
      Math.floor(availableRowHeight * 0.12)
    ));
    viewport.style.setProperty("--matrix-status-number-size", `${statusNumberSize}px`);
    viewport.style.setProperty("--matrix-status-label-size", `${statusLabelSize}px`);
    viewport.style.setProperty("--matrix-status-min-height", `${Math.max(28, Math.floor(availableRowHeight * 0.72))}px`);
    const bodyRows = [...table.querySelectorAll("tbody tr")];
    const contentHeight = (table.querySelector("thead")?.getBoundingClientRect().height || 0)
      + bodyRows.reduce((sum, row) => sum + row.getBoundingClientRect().height, 0)
      + (table.querySelector("tfoot")?.getBoundingClientRect().height || 0);
    if (contentHeight <= viewport.clientHeight) break;
  }
  document.querySelector("#dashboard-reading-hint").textContent = font < 14
    ? "Affichage dense : sélectionnez un projet pour agrandir les caractères."
    : tvMode
      ? "Mode TV · Bougez la souris ou cliquez pour retrouver les commandes."
      : "Mode TV après 5 secondes sans interaction · Bougez la souris pour retrouver les commandes.";
}

window.addEventListener("resize", fitDashboardTable);

function startStockRefresh(refresh, fallbackInterval = 30000) {
  stopStockRefresh();
  stockRefreshTimer = window.setInterval(() => {
    if (!document.hidden) refresh();
  }, fallbackInterval);
  stockEventsController = new AbortController();
  listenForStockChanges(stockEventsController.signal, refresh);
}

function stopStockRefresh() {
  if (stockRefreshTimer) window.clearInterval(stockRefreshTimer);
  stockRefreshTimer = null;
  stockEventsController?.abort();
  stockEventsController = null;
}

async function listenForStockChanges(signal, refresh) {
  while (!signal.aborted) {
    try {
      const response = await fetch("/api/dashboard/events", {
        headers: { "Authorization": `Bearer ${token}` },
        cache: "no-store",
        signal,
      });
      if (response.status === 401 || response.status === 403) return;
      if (!response.ok || !response.body) throw new Error("Flux de stock indisponible");
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let pending = "";
      try {
        while (!signal.aborted) {
          const { value, done } = await reader.read();
          if (done || signal.aborted) break;
          const frames = (pending + decoder.decode(value, { stream: true }))
            .replaceAll("\r\n", "\n").split("\n\n");
          pending = frames.pop();
          if (frames.some((frame) => frame.split("\n").includes("data: stock"))) refresh();
        }
      } finally {
        reader.releaseLock();
      }
    } catch {
      // The regular refresh remains available while the event stream reconnects.
    }
    if (!signal.aborted) await new Promise((resolve) => window.setTimeout(resolve, 3000));
  }
}

document.addEventListener("visibilitychange", () => {
  if (!document.hidden && !locationsSection.hidden && !locationDemoActive) loadLocations();
});

const locationPageSize = { columns: 26, rows: 20 };
let locationDimensions = { ...locationPageSize };
let locationRowOffset = 0;
const locationsSection = document.querySelector("#locations-section");
const locationGrid = document.querySelector("#location-grid");
const locationGridWrap = document.querySelector("#location-grid-wrap");
const locationResults = document.querySelector("#location-results");
const locationSearch = document.querySelector("#location-search");
const locationFactory = document.querySelector("#location-factory");
const locationFilter = document.querySelector("#location-filter");
const locationColumnCount = document.querySelector("#location-column-count");
const locationRowCount = document.querySelector("#location-row-count");
const locationResetSize = document.querySelector("#location-reset-size");
const locationPagination = document.querySelector("#location-pagination");
const locationFeedback = document.querySelector("#location-feedback");
const locationDemoButton = document.querySelector("#location-demo");
const locationOutside = document.querySelector("#location-outside");
const locationDialog = document.querySelector("#location-detail-dialog");
let occupiedLocations = new Map();
let activeLocation = null;
let locationsAvailable = false;
let locationsError = "";
let locationsRequestId = 0;
let locationDemoActive = false;
let lastLocationsSnapshot = "";
const locationSectionSearches = new Map();

function demoLocationRows() {
  const rows = [];
  for (let factory = 1; factory <= 2; factory++) {
    for (let column = 0; column < 26; column++) {
      for (let number = 1; number <= 20; number++) {
        const seed = factory * 101 + column * 37 + number * 19;
        if (seed % 11 < 3) continue;
        const state = seed % 5 < 3 ? "C" : "I";
        const place = `${String.fromCharCode(65 + column)}${number}`;
        rows.push({
          emplacement: `U${factory}-${state}-${place}`,
          numero_chariot: String(10000 + seed),
          id_unique: `DEMO-U${factory}-${place}`,
          reference: `REF-${String(seed % 97).padStart(3, "0")}`,
          projet: `Projet démo ${factory}`,
          ligne: `Ligne ${number}`,
          designation: "Donnée de démonstration",
          quantite: 10 + seed % 40,
          description_statut: state === "C" ? "Complet" : "Incomplet",
        });
      }
    }
  }
  return rows;
}

function showDemoLocations() {
  locationsRequestId++;
  locationDemoActive = true;
  lastLocationsSnapshot = "";
  locationDemoButton.setAttribute("aria-pressed", "true");
  locationDemoButton.textContent = "Revenir aux données réelles";
  occupiedLocations = new Map(demoLocationRows().map((row) => {
    const position = locationPosition(row.emplacement);
    return [`${position.factory}-${position.place}`, [row]];
  }));
  locationsAvailable = true;
  locationsError = "";
  document.querySelector("#location-unassigned").hidden = true;
  renderLocations();
  if (locationDialog.open) renderLocationDetail();
}

function locationDimensionsKey() {
  return `tc_location_dimensions_${currentUser.id}`;
}

function restoreLocationDimensions() {
  let saved;
  try {
    saved = JSON.parse(localStorage.getItem(locationDimensionsKey()) || "{}");
  } catch {
    saved = {};
  }
  const columns = Number(saved?.columns);
  const rows = Number(saved?.rows);
  locationDimensions = {
    columns: Number.isSafeInteger(columns) && columns > 0 ? Math.min(columns, locationPageSize.columns) : locationPageSize.columns,
    rows: Number.isSafeInteger(rows) && rows > 0 ? rows : locationPageSize.rows,
  };
  locationColumnCount.value = locationDimensions.columns;
  locationRowCount.value = locationDimensions.rows;
  locationRowOffset = 0;
}

function saveLocationDimensions() {
  for (const input of [locationColumnCount, locationRowCount]) {
    const value = Number(input.value);
    if (!Number.isSafeInteger(value) || value < 1 || (input === locationColumnCount && value > 26)) {
      input.setCustomValidity(input === locationColumnCount
        ? "Saisissez un nombre de colonnes de 1 à 26."
        : "Saisissez un nombre entier positif.");
      input.reportValidity();
      return;
    }
  }
  locationDimensions = { columns: Number(locationColumnCount.value), rows: Number(locationRowCount.value) };
  locationRowOffset = 0;
  localStorage.setItem(locationDimensionsKey(), JSON.stringify(locationDimensions));
  renderLocations();
}

function locationPosition(value) {
  const code = value.trim().toUpperCase();
  const match = code.length <= 120 ? /^U([12])-([CI])-([A-Z])([0-9]+)$/.exec(code) : null;
  if (!match) return null;
  const row = Number(match[4]);
  if (!Number.isSafeInteger(row) || row < 1) return null;
  const place = match[3] + row;
  return { row, column: match[3].charCodeAt(0) - 64, key: `U${match[1]}-${match[2]}-${place}`, factory: `U${match[1]}`, state: match[2], place };
}

function locationInPlan(position) {
  return position && position.row <= locationDimensions.rows && position.column <= locationDimensions.columns;
}

function locationMatchesSearch(key, stock, query, queryKey) {
  return !query || key === queryKey || key.toUpperCase().includes(query) ||
    stock.some((row) => [row.emplacement, row.numero_chariot, row.reference, row.id_unique, row.projet]
      .some((value) => String(value ?? "").toUpperCase().includes(query)));
}

function locationStockState(stock) {
  if (!stock.length) return "free";
  if (stock.every((row) => (row.etat_traitement || "EN_COURS") === "EN_COURS")) return "progress";
  const position = locationPosition(stock[0].emplacement || "");
  return position?.state === "C" ? "complete" : position?.state === "I" ? "incomplete" : "occupied";
}

function applyLocationSectionSearch(group) {
  const query = group.querySelector(".location-section-search").value.trim().toUpperCase();
  let visible = 0;
  for (const button of group.querySelectorAll(".location-slot")) {
    button.hidden = Boolean(query) && !button.dataset.search.includes(query);
    if (!button.hidden) visible++;
  }
  group.querySelector("h3 span").textContent = visible;
  group.querySelector(".locations-empty").hidden = visible > 0;
}

locationResults.addEventListener("input", (event) => {
  const input = event.target.closest(".location-section-search");
  if (!input) return;
  locationSectionSearches.set(input.dataset.searchKey, input.value);
  applyLocationSectionSearch(input.closest(".location-results-group"));
});

async function loadLocations() {
  if (locationDemoActive) return;
  if (locationsSection.hidden || currentUser?.role !== "Administrateur") return;
  const requestId = ++locationsRequestId;
  const user = currentUser;
  try {
    const result = await api("/api/admin/locations", { cache: "no-store" });
    if (locationsSection.hidden || requestId !== locationsRequestId || currentUser !== user) return;
    const snapshot = JSON.stringify([result.occupied, result.unassigned]);
    if (locationsAvailable && snapshot === lastLocationsSnapshot) {
      if (locationsError) {
        locationsError = "";
        renderLocations();
      }
      return;
    }
    lastLocationsSnapshot = snapshot;
    occupiedLocations = new Map();
    for (const row of result.occupied) {
      const position = locationPosition(row.emplacement);
      const key = position ? `${position.factory}-${position.place}` : row.emplacement;
      if (!occupiedLocations.has(key)) occupiedLocations.set(key, []);
      occupiedLocations.get(key).push(row);
    }
    const unassigned = document.querySelector("#location-unassigned");
    unassigned.textContent = `${result.unassigned} étiquette(s) en stock sans emplacement renseigné.`;
    unassigned.hidden = !result.unassigned;
    locationsAvailable = true;
    locationsError = "";
    renderLocations();
    if (locationDialog.open) renderLocationDetail();
  } catch (error) {
    if (locationsSection.hidden || requestId !== locationsRequestId || currentUser !== user) return;
    locationsError = `Actualisation impossible. ${error.message}`;
    showAlert(error.message, "error");
    renderLocations();
  }
}

function renderLocations() {
  const focusedSectionSearch = document.activeElement?.classList?.contains("location-section-search")
    ? { key: document.activeElement.dataset.searchKey, start: document.activeElement.selectionStart } : null;
  const previousScroll = new Map([...locationResults.querySelectorAll(".location-results-group")]
    .map((group) => [`${group.closest("[data-plant]")?.dataset.plant}-${group.classList[1]}`,
      group.querySelector(".location-results-slots")?.scrollTop || 0]));
  const rowCount = Math.min(locationPageSize.rows, locationDimensions.rows - locationRowOffset);
  const columns = Array.from({ length: locationDimensions.columns }, (_, index) => String.fromCharCode(65 + index));
  const rows = Array.from({ length: rowCount }, (_, index) => locationRowOffset + index + 1);
  const factory = locationFactory.value;
  const factories = factory === "all" ? ["U1", "U2"] : [factory];
  const total = BigInt(locationDimensions.columns) * BigInt(locationDimensions.rows) * BigInt(factories.length);
  document.querySelector("#location-total-count").textContent = total.toLocaleString("fr-FR");
  locationResetSize.hidden = locationDimensions.columns === locationPageSize.columns && locationDimensions.rows === locationPageSize.rows;
  locationFeedback.textContent = locationsError || "Chargement des emplacements…";
  if (!locationsAvailable) return;
  const query = locationSearch.value.trim().toUpperCase();
  const queryPosition = locationPosition(query);
  const queryKey = queryPosition ? `${queryPosition.factory}-${queryPosition.place}` : null;
  const filter = locationFilter.value;
  const focusedKey = document.activeElement?.dataset?.locationKey;
  let matchCount = 0;

  function renderLocationButton(key, stock) {
    const occupied = stock.length > 0;
    const blocked = stock.some((row) => row.emplacement_bloque);
    const state = locationStockState(stock);
    const label = { free: "Libre", complete: "Complet", incomplete: "Incomplet", progress: "En cours de traitement", occupied: "Occupé" }[state];
    const mixedProgress = (state === "complete" || state === "incomplete") &&
      stock.some((row) => (row.etat_traitement || "EN_COURS") === "EN_COURS");
    const matches = (!filter || filter === state || (filter === "occupied" && occupied)) && locationMatchesSearch(key, stock, query, queryKey);
    if (matches) matchCount++;
    const searchable = [key, ...stock.flatMap((row) => [row.emplacement, row.numero_chariot, row.reference, row.id_unique])]
      .filter(Boolean).join(" ").toUpperCase();
    return `<button type="button" class="location-slot is-${state}${mixedProgress ? " has-progress" : ""}${blocked ? " is-blocked" : ""}${matches ? "" : " is-muted"}"
      data-location-key="${escapeHtml(key)}" data-search="${escapeAttribute(searchable)}" aria-haspopup="dialog" aria-label="${escapeHtml(key)}, ${blocked ? "Bloqué, " : ""}${label}${mixedProgress ? ", contient aussi des chariots en cours de traitement" : ""}" title="${mixedProgress ? "Contient aussi des chariots en cours de traitement" : label}"
      ${matches ? "" : 'tabindex="-1"'}><strong>${escapeHtml(key)}</strong><small>${label}</small>${mixedProgress ? '<small class="location-progress-label">+ En cours</small>' : ""}</button>`;
  }

  const compactResults = factory === "all";
  locationResults.hidden = !compactResults;
  if (compactResults) {
    matchCount = 0;
    const sections = filter === "free" ? [["free", "Libres"]]
      : filter === "complete" ? [["complete", "Complets"]]
      : filter === "incomplete" ? [["incomplete", "Incomplets"]]
      : filter === "progress" ? [["progress", "En cours de traitement"]]
      : filter === "occupied" ? [["complete", "Complets"], ["incomplete", "Incomplets"], ["progress", "En cours de traitement"]]
      : [["complete", "Complets"], ["incomplete", "Incomplets"], ["progress", "En cours de traitement"], ["free", "Libres"]];
    locationResults.innerHTML = factories.map((plant) => {
      const plantSections = sections.map(([state, title]) => {
        const keys = state === "free"
          ? Array.from({ length: locationDimensions.rows }, (_, index) => index + 1)
            .flatMap((index) => columns.map((letter) => `${plant}-${letter}${index}`))
          : [...occupiedLocations.keys()].filter((key) => key.startsWith(`${plant}-`));
        const buttons = keys.flatMap((key) => {
          const stock = occupiedLocations.get(key) || [];
          const belongs = locationStockState(stock) === state;
          return belongs && locationMatchesSearch(key, stock, query, queryKey)
            ? [renderLocationButton(key, stock)] : [];
        });
        const searchKey = `${plant}-${state}`;
        return `<section class="location-results-group is-${state}">
          <h3>${title} <span>${buttons.length}</span></h3>
          <input class="location-section-search" type="search" autocomplete="off"
            data-search-key="${searchKey}" aria-label="Rechercher dans ${title.toLowerCase()} de l’usine ${plant.slice(1)}"
            placeholder="Rechercher dans ${title.toLowerCase()}…" value="${escapeAttribute(locationSectionSearches.get(searchKey) || "")}" />
          <div class="location-results-slots">${buttons.join("")}<p class="locations-empty" hidden>Aucun emplacement correspondant.</p></div>
        </section>`;
      });
      return `<article class="location-factory-panel" data-plant="${plant}" aria-label="Usine ${plant.slice(1)}">
        <h2>Usine ${plant.slice(1)} <span>${plant}</span></h2>
        ${plantSections.join("")}
      </article>`;
    }).join("");
    for (const group of locationResults.querySelectorAll(".location-results-group")) {
      const key = `${group.closest("[data-plant]")?.dataset.plant}-${group.classList[1]}`;
      applyLocationSectionSearch(group);
      group.querySelector(".location-results-slots").scrollTop = previousScroll.get(key) || 0;
    }
    if (focusedSectionSearch) {
      const input = [...locationResults.querySelectorAll(".location-section-search")]
        .find((item) => item.dataset.searchKey === focusedSectionSearch.key);
      input?.focus({ preventScroll: true });
      input?.setSelectionRange(focusedSectionSearch.start, focusedSectionSearch.start);
    }
  }
  const compactCount = matchCount;

  locationGrid.style.setProperty("--location-columns", columns.length);
  locationGridWrap.setAttribute("aria-label", `Grille de ${columns.length} colonnes et ${rows.length} lignes pour ${factory === "all" ? "les deux usines" : `l’usine ${factory.slice(1)}`}`);
  locationGrid.innerHTML = compactResults ? "" : `
    <thead><tr><th scope="col">Ligne</th>${columns.map((letter) => `<th scope="col">${letter}</th>`).join("")}</tr></thead>
    <tbody>${factories.map((plant) => `
      <tr class="location-factory-heading"><th colspan="${columns.length + 1}" scope="colgroup">Usine ${plant.slice(1)}</th></tr>
      ${rows.map((index) => `
      <tr><th scope="row">${index}</th>${columns.map((letter) => {
        const key = `${plant}-${letter}${index}`;
        const stock = occupiedLocations.get(key) || [];
        return `<td>${renderLocationButton(key, stock)}</td>`;
      }).join("")}</tr>
    `).join("")}`).join("")}</tbody>`;
  const factoryLocations = [...occupiedLocations].filter(([key]) => factories.some((plant) => key.startsWith(`${plant}-`)));
  const outside = factoryLocations.filter(([key]) => {
    const place = key.slice(3);
    return !/^[A-Z][1-9][0-9]*$/.test(place) || Number(place.slice(1)) > locationDimensions.rows || place.charCodeAt(0) - 64 > locationDimensions.columns;
  });
  const occupiedCount = factoryLocations.length - outside.length;
  document.querySelector("#location-free-count").textContent = (total - BigInt(occupiedCount)).toLocaleString("fr-FR");
  document.querySelector("#location-occupied-count").textContent = occupiedCount.toLocaleString("fr-FR");
  const percentage = new Intl.NumberFormat("fr-FR", { maximumFractionDigits: 1 });
  const occupiedPercent = total > 0n ? occupiedCount / Number(total) * 100 : 0;
  document.querySelector("#location-free-percent").textContent = `${percentage.format(100 - occupiedPercent)} %`;
  document.querySelector("#location-occupied-percent").textContent = `${percentage.format(occupiedPercent)} %`;
  document.querySelector("#location-free-percent").style.setProperty("--percent", `${100 - occupiedPercent}%`);
  document.querySelector("#location-occupied-percent").style.setProperty("--percent", `${occupiedPercent}%`);
  document.querySelector("#location-outside-list").innerHTML =
    outside.map(([key, stock]) => renderLocationButton(key, stock)).join("");
  locationOutside.hidden = compactResults || !outside.length;
  if (compactResults) matchCount = compactCount;
  locationGridWrap.hidden = compactResults;
  locationPagination.hidden = compactResults || rows.length === locationDimensions.rows;
  for (const button of locationPagination.querySelectorAll("[data-location-axis]")) {
    button.disabled = button.dataset.direction === "-1" ? locationRowOffset === 0 : rows.at(-1) >= locationDimensions.rows;
  }
  document.querySelector("#location-range").textContent =
    `Lignes ${rows[0]} à ${rows.at(-1)} sur ${locationDimensions.rows} · Colonnes A à ${columns.at(-1)}`;
  locationFeedback.textContent = locationsError || `${locationDemoActive ? "DÉMONSTRATION · Données statiques · " : ""}` + (query || filter
    ? `${matchCount} résultat(s) ${compactResults ? "dans toutes les usines" : "dans la zone affichée et hors grille"}.`
    : `${factory === "all" ? "Toutes les usines" : `Usine ${factory.slice(1)}`} : sélectionnez une case pour voir son détail.`);
  if (focusedKey) focusLocation(focusedKey);
}

function focusLocation(key) {
  const button = [...locationsSection.querySelectorAll("[data-location-key]")]
    .find((item) => item.dataset.locationKey === key && !item.closest("[hidden]"));
  button?.focus({ preventScroll: true });
}

function renderLocationDetail() {
  document.querySelector("#location-detail-title").textContent = `Emplacement ${activeLocation}`;
  const rows = occupiedLocations.get(activeLocation) || [];
  const contexts = new Set(rows.map((row) => [row.coiffe, row.version, row.projet].filter(Boolean).join(" · ")));
  const context = contexts.size === 1 ? [...contexts][0] : "";
  document.querySelector("#location-detail-context").textContent =
    rows.length ? [rows.some((row) => row.emplacement_bloque) ? "Bloqué" : "Occupé", context].filter(Boolean).join(" · ") : "Libre";
  document.querySelector("#location-detail-summary").textContent =
    rows.length ? stockDetailSummary(rows) : "Aucune étiquette en stock à cet emplacement.";
  document.querySelector("#location-detail-body").innerHTML = renderStockDetailRows(rows);
  document.querySelector("#location-detail-table").hidden = !rows.length;
  const blockButton = document.querySelector("#location-block-toggle");
  const blocked = rows.some((row) => row.emplacement_bloque);
  blockButton.hidden = !rows.length || locationDemoActive || currentUser?.role !== "Administrateur";
  blockButton.textContent = blocked ? "Débloquer cet emplacement" : "Bloquer cet emplacement";
  blockButton.classList.toggle("is-blocked", blocked);
  blockButton.dataset.labelId = rows[0]?.id_unique || "";
  blockButton.dataset.blocked = String(blocked);
}

document.querySelector("#location-block-toggle").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  const blocked = button.dataset.blocked === "true";
  const labelId = button.dataset.labelId;
  const locationKey = activeLocation;
  locationDialog.close();
  const reopenDetail = () => {
    if (locationKey && !locationsSection.hidden && !locationDialog.open) {
      activeLocation = locationKey;
      renderLocationDetail();
      locationDialog.showModal();
    }
  };
  if (!blocked && !await confirmAction("Bloquer cet emplacement ? Le chariot ne pourra pas sortir en couture.")) {
    reopenDetail();
    return;
  }
  button.disabled = true;
  try {
    const result = await api(`/api/admin/labels/${encodeURIComponent(labelId)}/location-block`, {
      method: "PATCH",
      body: JSON.stringify({ blocked: !blocked }),
    });
    await loadLocations();
    await showAlert(result.message, "success");
  } catch (error) {
    await showAlert(error.message, "error");
  } finally {
    button.disabled = false;
    reopenDetail();
  }
});

function clearLocations() {
  locationsRequestId++;
  locationDemoActive = false;
  lastLocationsSnapshot = "";
  locationSectionSearches.clear();
  locationDemoButton.setAttribute("aria-pressed", "false");
  locationDemoButton.textContent = "Voir une démonstration";
  occupiedLocations.clear();
  locationsAvailable = false;
  locationsError = "";
  locationDialog.close();
  locationGrid.replaceChildren();
  locationGridWrap.hidden = true;
  locationResults.hidden = true;
  locationResults.replaceChildren();
  document.querySelector("#location-block-toggle").hidden = true;
  locationOutside.hidden = true;
  document.querySelector("#location-outside-list").replaceChildren();
  document.querySelector("#location-detail-body").replaceChildren();
  document.querySelector("#location-unassigned").hidden = true;
  locationPagination.hidden = true;
  document.querySelector("#location-free-count").textContent = "—";
  document.querySelector("#location-occupied-count").textContent = "—";
  document.querySelector("#location-free-percent").textContent = "—";
  document.querySelector("#location-occupied-percent").textContent = "—";
  document.querySelector("#location-free-percent").style.setProperty("--percent", "0%");
  document.querySelector("#location-occupied-percent").style.setProperty("--percent", "0%");
  locationSearch.value = "";
  locationFilter.value = "";
  locationFactory.value = "all";
  locationDimensions = { ...locationPageSize };
  locationRowOffset = 0;
  locationColumnCount.value = locationDimensions.columns;
  locationRowCount.value = locationDimensions.rows;
  renderLocations();
}

document.querySelector("#location-refresh").addEventListener("click", () => {
  if (locationDemoActive) showDemoLocations();
  else loadLocations();
});
locationDemoButton.addEventListener("click", () => {
  if (locationDemoActive) {
    locationDemoActive = false;
    locationDemoButton.setAttribute("aria-pressed", "false");
    locationDemoButton.textContent = "Voir une démonstration";
    locationsAvailable = false;
    occupiedLocations.clear();
    locationResults.hidden = true;
    locationGridWrap.hidden = true;
    locationFeedback.textContent = "Chargement des emplacements réels…";
    loadLocations();
  } else {
    showDemoLocations();
  }
});
locationSearch.addEventListener("input", () => {
  const query = locationSearch.value.trim().toUpperCase();
  let target = locationPosition(query);
  if (target) {
    if (locationFactory.value !== "all") locationFactory.value = target.factory;
    target = { ...target, key: `${target.factory}-${target.place}` };
  }
  if (query && !target && locationFilter.value !== "free") {
    for (const [key, stock] of occupiedLocations) {
      if (locationFactory.value !== "all" && !key.startsWith(`${locationFactory.value}-`)) continue;
      const position = locationPosition(`${key.slice(0, 2)}-C-${key.slice(3)}`);
      if (locationInPlan(position) && locationMatchesSearch(key, stock, query)) {
        target = { ...position, key };
        break;
      }
    }
  }
  if (locationInPlan(target)) {
    locationRowOffset = Math.floor((target.row - 1) / locationPageSize.rows) * locationPageSize.rows;
    locationGridWrap.scrollTo(0, 0);
  }
  renderLocations();
  if (locationInPlan(target)) {
    [...locationsSection.querySelectorAll("[data-location-key]")].find((button) => button.dataset.locationKey === target.key && !button.closest("[hidden]"))
      ?.scrollIntoView({ block: "nearest", inline: "nearest" });
  }
});
locationFilter.addEventListener("change", renderLocations);
locationFactory.addEventListener("change", () => {
  locationRowOffset = 0;
  renderLocations();
});
document.querySelector("#location-dimensions").addEventListener("submit", (event) => {
  event.preventDefault();
  saveLocationDimensions();
});
for (const input of [locationColumnCount, locationRowCount]) {
  input.addEventListener("input", () => input.setCustomValidity(""));
}
locationResetSize.addEventListener("click", () => {
  locationColumnCount.setCustomValidity("");
  locationRowCount.setCustomValidity("");
  locationColumnCount.value = locationPageSize.columns;
  locationRowCount.value = locationPageSize.rows;
  saveLocationDimensions();
});
locationPagination.addEventListener("click", (event) => {
  const button = event.target.closest("[data-location-axis]");
  if (!button || button.disabled) return;
  locationRowOffset += Number(button.dataset.direction) * locationPageSize.rows;
  locationGridWrap.scrollTo(0, 0);
  renderLocations();
});
locationsSection.addEventListener("click", (event) => {
  const slot = event.target.closest("[data-location-key]");
  if (!slot) return;
  activeLocation = slot.dataset.locationKey;
  renderLocationDetail();
  locationDialog.showModal();
});
locationDialog.addEventListener("close", () => {
  if (activeLocation && !locationsSection.hidden && !appShell.hidden) focusLocation(activeLocation);
  activeLocation = null;
});

document.querySelector("#export-dashboard-ppt").addEventListener("click", async () => {
  const button = document.querySelector("#export-dashboard-ppt");
  button.disabled = true;
  button.textContent = "Génération du rapport...";
  try {
    const params = new URLSearchParams();
    if (selectedDashboardLine) params.set("line", selectedDashboardLine);
    const filters = filterState();
    Object.entries(filters).forEach(([key, value]) => {
      if (value) params.set(key, value);
    });
    if (document.querySelector("#dashboard-date-from").value) params.set("date_from", document.querySelector("#dashboard-date-from").value);
    if (document.querySelector("#dashboard-date-to").value) params.set("date_to", document.querySelector("#dashboard-date-to").value);
    const response = await fetch(
      `/api/dashboard/report.pptx${params.toString() ? `?${params}` : ""}`,
      { headers: { "Authorization": `Bearer ${token}` } }
    );
    if (!response.ok) {
      const body = await response.json().catch(() => ({}));
      throw new Error(body.error || "Export PowerPoint impossible");
    }
    const blob = await response.blob();
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `rapport-stock-${new Date().toISOString().slice(0, 10)}.pptx`;
    link.click();
    URL.revokeObjectURL(url);
    showToast("Rapport PowerPoint généré");
  } catch (error) {
    showAlert(error.message, "error");
  } finally {
    button.disabled = false;
    button.textContent = "Exporter rapport PowerPoint";
  }
});

document.querySelector("#detail-line-tabs").addEventListener("click", (event) => {
  const button = event.target.closest("[data-line]");
  if (!button) return;
  loadDashboard(button.dataset.line);
});

document.querySelector("#detail-page-controls").addEventListener("click", (event) => {
  const button = event.target.closest("[data-detail-page]");
  if (!button || button.disabled) return;
  detailPage = Number(button.dataset.detailPage);
  renderDetailTable(filteredDashboardRows());
});

function loadPrintSection() {
  updatePrintDestinationControl();
  printForm.elements.reference.focus();
  loadPrintedLabels();
}

const printForm = document.querySelector("#print-form");
const referenceInput = printForm.elements.reference;
const chariotInput = printForm.elements.chariot;
const quantityInput = printForm.elements.quantity;
chariotInput.addEventListener("invalid", (event) => {
  event.preventDefault();
  if (Swal.isVisible()) return;
  Swal.fire({
    icon: "warning",
    title: "N° de chariot obligatoire",
    text: "Saisissez un numéro de chariot de 1 à 18 chiffres.",
    confirmButtonText: "D’accord",
    confirmButtonColor: "#15803d",
    returnFocus: false
  }).then(() => chariotInput.focus());
});
quantityInput.addEventListener("invalid", (event) => {
  event.preventDefault();
  if (Swal.isVisible()) return;
  Swal.fire({
    icon: "warning",
    title: "Quantité obligatoire",
    text: "Saisissez une quantité entière de 1 à 1000.",
    confirmButtonText: "D’accord",
    confirmButtonColor: "#15803d",
    returnFocus: false
  }).then(() => quantityInput.focus());
});
const articleChoice = printForm.elements.articleChoice;
const choiceField = document.querySelector("#reference-choice");
const referenceFeedback = document.querySelector("#reference-feedback");
const printStatus = document.querySelector("#print-status");
let referenceRequest = 0;
let referenceTimer;
let referenceLookup;
let matchedArticles = [];
let selectedArticle = null;
let lastChariot = "";

function setReferenceFeedback(message = "") {
  referenceFeedback.textContent = message;
  referenceFeedback.hidden = !message;
  if (message) showAlert(message, "error");
}

function selectPrintArticle(article) {
  selectedArticle = article;
  for (const [field, property] of [["project", "projet"], ["version", "version"], ["coiffe", "coiffe"]]) {
    printForm.elements[field].value = article?.[property] ?? "";
  }
  previewLabels();
}

function clearReferenceSelection() {
  window.clearTimeout(referenceTimer);
  referenceLookup?.abort();
  referenceRequest++;
  matchedArticles = [];
  articleChoice.replaceChildren();
  choiceField.hidden = true;
  setReferenceFeedback();
  selectPrintArticle(null);
}

async function lookupPrintReference(moveFocus = true) {
  const reference = referenceInput.value.trim();
  clearReferenceSelection();
  if (!reference) {
    referenceInput.focus();
    return;
  }
  const request = referenceRequest;
  const controller = new AbortController();
  referenceLookup = controller;
  showPrintStatus("Recherche de la référence", reference);
  try {
    const articles = await api(`/api/referentiel/scan?reference=${encodeURIComponent(reference)}`, {
      signal: controller.signal,
      cache: "no-store",
    });
    if (request !== referenceRequest) return;
    if (!articles.length) {
      showPrintStatus("En attente", "Vérifiez la référence scannée.");
      setReferenceFeedback("Référence introuvable dans la base.");
      if (moveFocus) referenceInput.select();
      return;
    }
    if (articles.length === 1) {
      selectPrintArticle(articles[0]);
      if (moveFocus) chariotInput.focus();
      return;
    }
    matchedArticles = articles;
    articleChoice.add(new Option("Sélectionner le projet, la version et la coiffe", ""));
    for (const article of articles) {
      articleChoice.add(new Option(`${article.projet} / ${article.version} / ${article.coiffe}`, article.id));
    }
    choiceField.hidden = false;
    showPrintStatus("Plusieurs articles trouvés", "Sélectionnez l’article correspondant.");
    if (moveFocus) articleChoice.focus();
  } catch (error) {
    if (request !== referenceRequest) return;
    setReferenceFeedback(error.message);
    showPrintStatus("Recherche impossible", error.message);
    if (moveFocus) referenceInput.select();
  } finally {
    if (referenceLookup === controller) referenceLookup = null;
  }
}

referenceInput.addEventListener("input", (event) => {
  clearReferenceSelection();
  if (!event.isComposing && referenceInput.value.trim()) {
    referenceTimer = window.setTimeout(() => lookupPrintReference(false), 200);
  }
});
referenceInput.addEventListener("scan", () => lookupPrintReference());
referenceInput.addEventListener("keydown", (event) => {
  if (event.isComposing || !referenceInput.value.trim() ||
      (event.key !== "Enter" && (event.key !== "Tab" || event.shiftKey || selectedArticle))) return;
  event.preventDefault();
  if (selectedArticle) {
    chariotInput.focus();
    return;
  }
  if (!choiceField.hidden) {
    articleChoice.focus();
    return;
  }
  lookupPrintReference();
});
articleChoice.addEventListener("change", () => {
  const article = matchedArticles.find((item) => String(item.id) === articleChoice.value) ?? null;
  selectPrintArticle(article);
  if (article) chariotInput.focus();
});
chariotInput.addEventListener("input", () => {
  if (/^[0-9]*$/.test(chariotInput.value)) lastChariot = chariotInput.value;
  else chariotInput.value = lastChariot;
});
quantityInput.addEventListener("input", () => {
  quantityInput.setCustomValidity(quantityInput.validity.rangeOverflow ? "La quantité totale ne peut pas dépasser 1000." : "");
  previewLabels();
});

function resetPrintForm() {
  printForm.reset();
  lastChariot = "";
  quantityInput.setCustomValidity("");
  clearReferenceSelection();
  referenceInput.focus();
}
document.querySelector("#print-reset").addEventListener("click", resetPrintForm);

function showPrintStatus(title, message, ready = false) {
  printStatus.classList.toggle("ready", ready);
  printStatus.innerHTML = `<span>${ready ? "✓" : "…"}</span><div><strong>${escapeHtml(title)}</strong><small>${escapeHtml(message)}</small></div>`;
}

function setPrintConfirmMode(mode, direct) {
  printConfirmMode = mode;
  const title = document.querySelector("#print-confirm-title");
  const subtitle = document.querySelector("#print-confirm-subtitle");
  const submit = document.querySelector("#print-confirm-submit");
  if (mode === "reprint" && direct) {
    title.textContent = "Réimprimer l'étiquette";
    subtitle.textContent = "A5 paysage 210 × 148 mm. L'étiquette conserve son ID unique.";
    submit.textContent = "Réimprimer directement";
  } else if (mode === "reprint") {
    title.textContent = "Réimprimer une étiquette";
    subtitle.textContent = "A5 paysage 210 × 148 mm. Génération du PDF sans changement d'ID.";
    submit.textContent = "Télécharger le PDF A5";
  } else {
    title.textContent = "Confirmer le PDF A5";
    subtitle.textContent = "210 × 148 mm, paysage.";
    submit.textContent = direct
      ? "Imprimer directement"
      : "Télécharger le PDF A5";
  }
}

let printedLabelRows = [];
let printedLabelsPage = 1;
const PRINTED_LABELS_PAGE_SIZE = 12;

function filteredPrintedLabels() {
  const query = document.querySelector("#printed-labels-search").value.trim().toLocaleLowerCase("fr");
  const selectedProject = document.querySelector("#printed-labels-project").value;
  return printedLabelRows.filter((row) => [
    row.id_unique, row.projet, row.version, row.coiffe, row.reference, row.quantite,
    row.format_impression, row.numero_chariot, row.operateur_impression, row.statut,
    formatDateTime(row.date_impression),
  ].some((value) => String(value ?? "").toLocaleLowerCase("fr").includes(query)) &&
    (!selectedProject || row.projet === selectedProject));
}

function renderPrintedLabels() {
  const tbody = document.querySelector("#printed-labels-list");
  const filteredRows = filteredPrintedLabels();
  const pageCount = Math.max(1, Math.ceil(filteredRows.length / PRINTED_LABELS_PAGE_SIZE));
  printedLabelsPage = Math.min(printedLabelsPage, pageCount);
  const start = (printedLabelsPage - 1) * PRINTED_LABELS_PAGE_SIZE;
  const rows = filteredRows.slice(start, start + PRINTED_LABELS_PAGE_SIZE);
  tbody.innerHTML = rows.map((row) => `
      <tr>
        <td><strong class="reference-code">${escapeHtml(row.id_unique)}</strong></td>
        <td>${formatDateTime(row.date_impression)}</td>
        <td>${escapeHtml(row.projet)}</td>
        <td>${escapeHtml(row.version)}</td>
        <td>${escapeHtml(row.coiffe)}</td>
        <td>${escapeHtml(row.reference)}</td>
        <td>${row.quantite}</td>
        <td>${row.label_width_mm && row.label_height_mm ? `${row.label_width_mm} × ${row.label_height_mm} mm` : "Ancien format"}</td>
        <td>${escapeHtml(row.numero_chariot ?? "—")}</td>
        <td>${escapeHtml(row.operateur_impression || "—")}</td>
        <td><span class="status ${row.statut === "SORTIE" ? "alerte" : "normal"}">${escapeHtml(row.statut)}</span></td>
        <td><div class="printed-label-actions">
          ${row.statut !== "ANNULEE" ? `<button class="small" type="button" data-reprint="${escapeHtml(row.id_unique)}">Réimprimer</button>` : ""}
          ${row.statut === "IMPRIMEE" ? `<button class="small secondary" type="button" data-edit-label="${escapeAttribute(row.id_unique)}">Modifier</button>
          <button class="small secondary" type="button" data-delete-label="${escapeAttribute(row.id_unique)}">Supprimer</button>` : ""}
        </div></td>
      </tr>
    `).join("") || '<tr><td colspan="12">Aucune étiquette trouvée.</td></tr>';
  document.querySelector("#printed-labels-page-summary").textContent = filteredRows.length
    ? `${start + 1}–${Math.min(start + PRINTED_LABELS_PAGE_SIZE, filteredRows.length)} sur ${filteredRows.length} étiquettes · page ${printedLabelsPage}/${pageCount}`
    : "0 étiquette";
  const controls = document.querySelector("#printed-labels-page-controls");
  controls.innerHTML = pageCount > 1 ? `
    <button type="button" class="secondary" data-printed-label-page="${printedLabelsPage - 1}" ${printedLabelsPage <= 1 ? "disabled" : ""}>Précédent</button>
    <button type="button" class="secondary" data-printed-label-page="${printedLabelsPage + 1}" ${printedLabelsPage >= pageCount ? "disabled" : ""}>Suivant</button>
  ` : "";
}

async function loadPrintedLabels() {
  try {
    printedLabelRows = await api("/api/labels?limit=500");
    const projectSelect = document.querySelector("#printed-labels-project");
    const previousProject = projectSelect.value;
    const projects = [...new Set(printedLabelRows.map((row) => row.projet).filter(Boolean))]
      .sort((left, right) => left.localeCompare(right, "fr", { numeric: true }));
    projectSelect.innerHTML = '<option value="">Tous les projets</option>' + projects
      .map((project) => `<option value="${escapeAttribute(project)}">${escapeHtml(project)}</option>`).join("");
    if (projects.includes(previousProject)) projectSelect.value = previousProject;
    printedLabelsPage = 1;
    renderPrintedLabels();
  } catch (error) {
    showAlert(error.message, "error");
  }
}

document.querySelector("#labels-history-refresh").addEventListener("click", loadPrintedLabels);
document.querySelector("#printed-labels-export").addEventListener("click", () => {
  const fields = ["id_unique", "date_impression", "projet", "version", "coiffe", "reference", "quantite", "format_impression", "numero_chariot", "operateur_impression", "statut"];
  const headings = ["ID unique", "Date / heure", "Projet", "Version", "Coiffe", "Référence", "Quantité", "Format", "N° de chariot", "Opérateur", "Statut"];
  const cell = value => {
    let text = String(value ?? "");
    if (/^[\s]*[=+@\-\t\r]/.test(text)) text = "'" + text;
    return '"' + text.replaceAll('"', '""') + '"';
  };
  const rows = filteredPrintedLabels().map(row => fields.map(key => cell(key === "date_impression" ? formatDateTime(row[key]) : row[key])).join(";"));
  const url = URL.createObjectURL(new Blob(["\ufeff", headings.map(cell).join(";"), "\r\n", rows.join("\r\n")], { type: "text/csv;charset=utf-8" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = "historique-etiquettes.csv";
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
});
document.querySelector("#printed-labels-search").addEventListener("input", () => {
  printedLabelsPage = 1;
  renderPrintedLabels();
});
document.querySelector("#printed-labels-project").addEventListener("change", () => {
  printedLabelsPage = 1;
  renderPrintedLabels();
});
document.querySelector("#printed-labels-page-controls").addEventListener("click", (event) => {
  const button = event.target.closest("[data-printed-label-page]");
  if (!button || button.disabled) return;
  printedLabelsPage = Number(button.dataset.printedLabelPage);
  renderPrintedLabels();
});
const printSubmit = printForm.querySelector('button[type="submit"]');
const printPreviewButton = document.querySelector("#print-preview-pdf");
const printDestinationButton = document.querySelector("#print-change-destination");
const printerSelect = document.querySelector("#print-printer-select");
let printPending = false;
let printConfirmMode = "print";

function rememberedPrinterId() {
  return (localStorage.getItem(SESSION_PRINTER_KEY) ?? sessionStorage.getItem(SESSION_PRINTER_KEY)) || undefined;
}

function updatePrintDestinationControl() {
  printDestinationButton.hidden = !rememberedPrinterId();
}

async function runPrintRequest(action) {
  if (printPending) return;
  printPending = true;
  printSubmit.disabled = true;
  printPreviewButton.disabled = true;
  printDestinationButton.disabled = true;
  try {
    await action();
  } catch (error) {
    showAlert(error.message, "error");
  } finally {
    printPending = false;
    printSubmit.disabled = false;
    printPreviewButton.disabled = false;
    printDestinationButton.disabled = false;
  }
}

async function confirmPrint(dialog) {
  const printUser = currentUser;
  syncPrintDestination();
  dialog.returnValue = "";
  const decision = await new Promise((resolve) => {
    dialog.addEventListener("close", () => resolve(dialog.returnValue), { once: true });
    dialog.showModal();
  });
  const printerId = printerSelect.value || undefined;
  printerSelect.value = "";
  dialog.returnValue = "";
  const confirmed = decision === "confirm" && !!printerId && currentUser === printUser && localStorage.getItem("tc_token") === token;
  if (confirmed && printerId !== PDF_PRINTER_ID) {
    localStorage.setItem(SESSION_PRINTER_KEY, printerId);
    sessionStorage.removeItem(SESSION_PRINTER_KEY);
    updatePrintDestinationControl();
  }
  return { confirmed, printerId };
}

document.querySelector("#printed-labels-list").addEventListener("click", async (event) => {
  const editButton = event.target.closest("[data-edit-label]");
  if (editButton) {
    const row = printedLabelRows.find(item => item.id_unique === editButton.dataset.editLabel);
    if (!row) return;
    const result = await Swal.fire({
      title: "Modifier l’étiquette",
      html: `<p>ID conservé : <strong>${escapeHtml(row.id_unique)}</strong></p>
        <label for="edit-label-quantity">Quantité</label><input id="edit-label-quantity" class="swal2-input" type="number" min="1" max="1000" step="1" value="${escapeAttribute(row.quantite)}">
        <label for="edit-label-cart">N° de chariot</label><input id="edit-label-cart" class="swal2-input" inputmode="numeric" maxlength="18" value="${escapeAttribute(row.numero_chariot ?? "")}">`,
      showCancelButton: true, confirmButtonText: "Modifier et réimprimer", cancelButtonText: "Annuler",
      preConfirm: () => {
        const quantity = document.querySelector("#edit-label-quantity").value;
        const cart = document.querySelector("#edit-label-cart").value.trim();
        if (!/^[0-9]+$/.test(quantity) || Number(quantity) < 1 || Number(quantity) > 1000 || !/^[0-9]{1,18}$/.test(cart)) {
          Swal.showValidationMessage("Saisissez une quantité de 1 à 1000 et un numéro de chariot numérique.");
          return false;
        }
        return { quantity: Number(quantity), cart };
      },
    });
    if (result.isConfirmed) runPrintRequest(() => reprintLabel(row.id_unique, result.value));
    return;
  }
  const deleteButton = event.target.closest("[data-delete-label]");
  if (deleteButton) {
    if (!await confirmAction(`Supprimer l’étiquette ${deleteButton.dataset.deleteLabel} ? Cette action annule l’étiquette.`)) return;
    try {
      await api(`/api/labels/${encodeURIComponent(deleteButton.dataset.deleteLabel)}`, { method: "DELETE" });
      await loadPrintedLabels();
      showToast("Étiquette supprimée.");
    } catch (error) { showAlert(error.message, "error"); }
    return;
  }
  const pdfButton = event.target.closest("[data-export-label-pdf]");
  if (pdfButton) {
    exportLabelPdf(pdfButton);
    return;
  }
  const button = event.target.closest("[data-reprint]");
  if (button) runPrintRequest(() => reprintLabel(button.dataset.reprint));
});

async function exportLabelPdf(button) {
  if (button.disabled) return;
  const labelId = button.dataset.exportLabelPdf;
  const exportToken = token;
  const exportUser = currentUser;
  button.disabled = true;
  try {
    const response = await fetch(`/api/labels/${encodeURIComponent(labelId)}/pdf`, {
      headers: { "Accept": "application/pdf", "Authorization": `Bearer ${exportToken}` },
      cache: "no-store",
    });
    if (!response.ok) {
      const body = await response.json().catch(() => ({}));
      throw new Error(body.error || `Extraction PDF impossible (${response.status})`);
    }
    if (token !== exportToken || currentUser !== exportUser || localStorage.getItem("tc_token") !== exportToken) return;
    await downloadLabelPdf(response, `etiquette-${labelId}`);
  } catch (error) {
    showAlert(error.message, "error");
  } finally {
    button.disabled = false;
  }
}

async function reprintLabel(labelId, correction = null, remainingStock = false) {
  const printUser = currentUser;
  const printer = await loadPrinterConfigForConfirmation();
  if (!printer || printUser !== currentUser) return false;
  const { direct: physicalAvailable, selectedPrinterId } = printer;
  let printerId = selectedPrinterId;
  if (!printerId) {
    setPrintConfirmMode("reprint", physicalAvailable);
    const dialog = document.querySelector("#print-confirm-dialog");
    document.querySelector("#print-confirm-details").innerHTML = `
    <div><span>Nombre d'étiquettes</span><strong>1</strong></div>
    <div><span>ID unique</span><strong>${escapeHtml(labelId)}</strong></div>
    <div><span>Dimensions</span><strong>${printer.label_width_mm} × ${printer.label_height_mm} mm</strong></div>
    <div class="${physicalAvailable ? "printer-ready" : "printer-pdf"}">
      <span>Mode d'impression</span>
      <strong id="print-confirm-printer-name">Choisissez une destination ci-dessous</strong>
    </div>
  `;
    const decision = await confirmPrint(dialog);
    if (!decision.confirmed) return false;
    printerId = decision.printerId;
  }
  const direct = printerId !== PDF_PRINTER_ID;
  try {
    const response = await fetch(`/api/admin/labels/${encodeURIComponent(labelId)}/reprint`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "Authorization": `Bearer ${token}` },
      body: JSON.stringify({
        preserve: true,
        direct,
        printerId,
        remainingStock,
        ...(correction ? { correction } : {}),
      }),
    });
    if (!response.ok) throw new Error((await response.json()).error || "Réimpression impossible");
    if (direct && (response.headers.get("content-type") || "").includes("application/json")) {
      const result = await response.json();
      showToast(`Étiquette envoyée à ${result.printer} — ${result.id}`);
      loadPrintedLabels();
      return true;
    }
    await downloadLabelPdf(response, `duplicata-${labelId}`);
    showToast("Duplicata A5 enregistré en PDF");
    loadPrintedLabels();
    return true;
  } catch (error) {
    await showAlert(error.message, "error");
    return false;
  }
}

function previewLabels() {
  if (!selectedArticle || !quantityInput.validity.valid) {
    showPrintStatus("En attente", selectedArticle ? "Saisissez une quantité entière de 1 à 1000." : "Scannez une référence pour commencer.");
    return;
  }
  const cstd = selectedArticle.conditionnement_std;
  const quantity = quantityInput.valueAsNumber;
  const remainder = quantity % cstd;
  let message = `${Math.floor(quantity / cstd)} étiquette(s) complète(s) de ${cstd}`;
  if (remainder) message += ` + 1 étiquette reliquat de ${remainder}`;
  showPrintStatus("Étiquettes calculées", message, true);
}

printForm.addEventListener("submit", (event) => {
  event.preventDefault();
  runPrintRequest(printLabels);
});

printPreviewButton.addEventListener("click", () => runPrintRequest(previewPrintPdf));
printDestinationButton.addEventListener("click", () => {
  if (printForm.reportValidity()) runPrintRequest(() => printLabels({ chooseDestination: true }));
});

async function previewPrintPdf() {
  if (!printForm.reportValidity()) return;
  if (!selectedArticle) {
    if (choiceField.hidden) await lookupPrintReference();
    else articleChoice.focus();
    return;
  }

  const articleId = selectedArticle.id;
  const quantity = quantityInput.valueAsNumber;
  const chariot = chariotInput.value;
  const printUser = currentUser;
  const previewToken = token;
  const request = referenceRequest;
  // Open during the click, before the network request, to avoid popup blocking.
  const previewWindow = window.open("about:blank", "_blank");
  if (!previewWindow) throw new Error("Autorisez les fenêtres contextuelles pour afficher l'aperçu PDF.");

  try {
    previewWindow.opener = null;
    previewWindow.document.title = "Aperçu PDF A5";
    previewWindow.document.body.textContent = "Génération de l'aperçu PDF…";
    const response = await fetch("/api/labels/preview", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "Accept": "application/pdf",
        "Authorization": `Bearer ${previewToken}`,
      },
      body: JSON.stringify({ articleId: Number(articleId), quantity, chariot }),
      cache: "no-store",
    });
    if (!response.ok) {
      const body = await response.json().catch(() => ({}));
      throw new Error(body.error || `Aperçu PDF impossible (${response.status})`);
    }
    const blob = await readLabelPdf(response);
    if (previewWindow.closed || currentUser !== printUser || token !== previewToken
        || localStorage.getItem("tc_token") !== previewToken || request !== referenceRequest
        || articleId !== selectedArticle?.id || quantity !== quantityInput.valueAsNumber
        || chariot !== chariotInput.value) {
      previewWindow.close();
      return;
    }
    const url = URL.createObjectURL(blob);
    previewWindow.location.replace(url);
    const cleanup = window.setInterval(() => {
      if (!previewWindow.closed) return;
      URL.revokeObjectURL(url);
      window.clearInterval(cleanup);
    }, 5000);
  } catch (error) {
    previewWindow.close();
    throw error;
  }
}

async function printLabels({ chooseDestination = false } = {}) {
  if (!selectedArticle) {
    if (choiceField.hidden) await lookupPrintReference();
    else articleChoice.focus();
    return;
  }
  const articleId = selectedArticle.id;
  const quantity = quantityInput.valueAsNumber;
  const chariot = chariotInput.value;
  const printUser = currentUser;
  const request = referenceRequest;
  const formMatchesRequest = () => printUser === currentUser
    && request === referenceRequest && articleId === selectedArticle?.id
    && quantity === quantityInput.valueAsNumber && chariot === chariotInput.value;

  const printer = await loadPrinterConfigForConfirmation({ chooseDestination });
  if (!printer || !formMatchesRequest()) return;
  const { direct: physicalAvailable, selectedPrinterId } = printer;
  let printerId = selectedPrinterId;
  if (!printerId) {
    const preview = await api("/api/labels/preview", {
      method: "POST",
      body: JSON.stringify({ articleId: Number(articleId), quantity }),
    });
    if (!formMatchesRequest()) return;
    setPrintConfirmMode("print", physicalAvailable);
    const dialog = document.querySelector("#print-confirm-dialog");
    document.querySelector("#print-confirm-details").innerHTML = `
    <div><span>Nombre d'étiquettes</span><strong>${preview.labels.length}</strong></div>
    <div><span>Quantité totale</span><strong>${quantity} pièces</strong></div>
    <div><span>N° de chariot</span><strong>${escapeHtml(chariot)}</strong></div>
    <div><span>Conditionnement</span><strong>${preview.cstd} pièces / étiquette</strong></div>
    <div><span>Référence</span><strong>${escapeHtml(preview.article.reference)}</strong></div>
    <div><span>Dimensions</span><strong>${printer.label_width_mm} × ${printer.label_height_mm} mm</strong></div>
    <div class="${physicalAvailable ? "printer-ready" : "printer-pdf"}">
      <span>Mode d'impression</span>
      <strong id="print-confirm-printer-name">Choisissez une destination ci-dessous</strong>
    </div>
    ${preview.remainder ? `<p class="remainder-note">Inclut 1 étiquette reliquat de ${preview.remainder} pièce(s).</p>` : ""}
  `;
    const decision = await confirmPrint(dialog);
    if (!decision.confirmed || !formMatchesRequest()) return;
    printerId = decision.printerId;
  }
  const direct = printerId !== PDF_PRINTER_ID;

  try {
    const response = await fetch("/api/labels/print", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "Authorization": `Bearer ${token}`,
      },
      body: JSON.stringify({
        articleId: Number(articleId),
        quantity,
        chariot,
        format: printer.default_format,
        confirmed: true,
        direct,
        printerId,
      }),
    });
    if (!response.ok) {
      const body = await response.json();
      throw new Error(body.error || "Erreur d'impression");
    }
    if (direct && (response.headers.get("content-type") || "").includes("application/json")) {
      const result = await response.json();
      showToast(`${result.labels} étiquette(s) envoyée(s) à ${result.printer}`);
    } else {
      await downloadLabelPdf(response, "etiquettes-decoupe-a5");
      showToast("PDF A5 enregistré — étiquette(s) ajoutée(s) à l'historique comme imprimée(s)");
    }
    if (formMatchesRequest()) resetPrintForm();
    loadPrintedLabels();
  } catch (error) {
    showAlert(error.message, "error");
  }
}

async function loadPrinterConfigForConfirmation({ chooseDestination = false } = {}) {
  try {
    const config = await api("/api/printer/status");
    if (!token || localStorage.getItem("tc_token") !== token) {
      throw new Error("La session a changé. Reconnectez-vous pour imprimer.");
    }
    const direct = config.printers.some((printer) => printer.enabled);
    const savedPrinterId = rememberedPrinterId();
    const selectedPrinterId = config.printers.some((printer) => printer.id === savedPrinterId && printer.enabled)
      ? savedPrinterId : undefined;
    if (selectedPrinterId) {
      localStorage.setItem(SESSION_PRINTER_KEY, selectedPrinterId);
      sessionStorage.removeItem(SESSION_PRINTER_KEY);
      updatePrintDestinationControl();
      if (!chooseDestination) return { ...config, direct, selectedPrinterId };
    } else if (savedPrinterId) {
      localStorage.setItem(SESSION_PRINTER_KEY, "");
      sessionStorage.removeItem(SESSION_PRINTER_KEY);
      updatePrintDestinationControl();
    }
    document.querySelector("#print-printer-field").hidden = false;
    printerSelect.required = true;
    printerSelect.disabled = false;
    printerSelect.replaceChildren(new Option("Sélectionnez une imprimante ou le PDF", ""));
    for (const printer of config.printers) {
      const option = new Option(
        `${printer.name} — ${printer.model} — ${printer.ip_address || "Non configurée"}:${printer.port}`,
        printer.id,
      );
      option.disabled = !printer.enabled;
      printerSelect.add(option);
    }
    printerSelect.add(new Option("Enregistrer en PDF", PDF_PRINTER_ID));
    printerSelect.value = selectedPrinterId || (direct ? "" : PDF_PRINTER_ID);
    return { ...config, direct };
  } catch (error) {
    showAlert(error.message, "error");
    return null;
  }
}

function syncPrintDestination() {
  const isPdf = printerSelect.value === PDF_PRINTER_ID;
  const status = document.querySelector("#print-confirm-printer-name");
  status.textContent = isPdf
    ? "PDF A5 — enregistré dans l'historique, sans impression physique"
    : printerSelect.value ? printerSelect.selectedOptions[0].textContent : "Choisissez une imprimante ou Enregistrer en PDF";
  status.parentElement.classList.toggle("printer-pdf", isPdf);
  status.parentElement.classList.toggle("printer-ready", !isPdf);
  document.querySelector("#print-confirm-submit").textContent = isPdf
    ? "Enregistrer en PDF"
    : printConfirmMode === "reprint" ? "Réimprimer directement" : "Imprimer directement";
}

printerSelect.addEventListener("change", syncPrintDestination);

function readLabelPdf(response) {
  if (!(response.headers.get("content-type") || "").includes("application/pdf")) {
    throw new Error("Le serveur n'a pas renvoyé un document PDF.");
  }
  return response.blob();
}

async function downloadLabelPdf(response, filename) {
  const blob = await readLabelPdf(response);
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = `${filename}-${Date.now()}.pdf`;
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 30000);
}

document.querySelectorAll(".mode-button[data-mode]").forEach((button) => {
  button.addEventListener("click", () => {
    if (scanMode !== button.dataset.mode) {
      cancelPendingStockEntry();
      stockExitReceiver = null;
      updateExitReceiverDisplay();
    }
    scanMode = button.dataset.mode;
    document.querySelectorAll(".mode-button[data-mode]").forEach((item) => {
      item.classList.toggle("active", item === button);
      item.setAttribute("aria-pressed", String(item === button));
    });
    document.querySelector("#scan-mode-label").textContent =
      scanMode === "ENTREE" ? "Entrée magasin" : "Sortie couture";
    document.querySelector("#scan-entry-status").hidden = scanMode !== "ENTREE";
    activeStockScanInput().focus();
  });
});

const scanForm = document.querySelector("#scan-form");
const scanInput = document.querySelector("#scan-input");
const scanLocationStep = document.querySelector("#scan-location-step");
const scanLocationInput = document.querySelector("#scan-location-input");
const scanFeedback = document.querySelector("#scan-feedback");
let scanInProgress = false;
let scanAutoTimer = null;
let scanCorrectionMode = false;
const scanCommandCodes = new Set([
  "TCMD-MODIFIER", "TCMD-COMPLET", "TCMD-INCOMPLET", "TCMD-ENCOURS",
  "TCMD-ANNULER", "TCMD-ENTREE", "TCMD-SORTIE",
]);

function activeStockScanInput() {
  return scanLocationStep.hidden ? scanInput : scanLocationInput;
}

function cancelPendingStockEntry() {
  if (!scanLocationStep.hidden) scanInput.value = "";
  scanLocationStep.hidden = true;
  scanLocationInput.disabled = true;
  scanLocationInput.value = "";
  scanLocationInput.removeAttribute("aria-invalid");
  scanInput.readOnly = false;
}

document.querySelector("#scan-location-cancel").addEventListener("click", () => {
  if (scanInProgress) return;
  cancelPendingStockEntry();
  setScanFeedback("neutral", "Entrée annulée. Scannez une étiquette.");
  scanInput.focus();
});

function isAutomaticScanCode(code) {
  return /^TC-[0-9A-F]{12}$/i.test(code) || scanCommandCodes.has(code.toUpperCase());
}

function handleScanCommand(rawCode, source) {
  const code = rawCode.toUpperCase();
  if (!code.startsWith("TCMD-")) return false;
  source.value = "";
  if (statusUpdateInProgress || scanInProgress) {
    showToast("Traitement en cours. Attendez le résultat puis scannez à nouveau la commande.");
    source.focus();
    return true;
  }
  const statusCommands = {
    "TCMD-COMPLET": "COMPLET",
    "TCMD-INCOMPLET": "INCOMPLET",
    "TCMD-ENCOURS": "EN_COURS",
  };
  if (entryStatusDialog.open) {
    if (code === "TCMD-ANNULER") {
      entryStatusDialog.close("cancel");
    } else if (statusCommands[code]) {
      entryStatusForm.querySelector(`input[value="${statusCommands[code]}"]`).checked = true;
      entryStatusForm.requestSubmit();
    } else {
      document.querySelector("#entry-status-feedback").textContent =
        "Scannez COMPLET, INCOMPLET, EN COURS ou ANNULER.";
      document.querySelector("#status-new-location").focus();
    }
    return true;
  }
  if (code === "TCMD-MODIFIER") {
    cancelPendingStockEntry();
    scanCorrectionMode = true;
    setScanFeedback("neutral", "Modification : scannez l'ID du chariot, puis son nouveau statut.");
  } else if (code === "TCMD-ANNULER" || code === "TCMD-ENTREE" || code === "TCMD-SORTIE") {
    cancelPendingStockEntry();
    scanCorrectionMode = false;
    pendingHistoryEditCode = "";
    if (code !== "TCMD-ANNULER") {
      document.querySelector(code === "TCMD-ENTREE" ? "#mode-entree" : "#mode-sortie").click();
    }
    setScanFeedback("neutral", `Prêt pour la lecture — ${scanMode === "ENTREE" ? "Entrée magasin" : "Sortie couture"}`);
  } else {
    setScanFeedback("error", "Scannez MODIFIER puis l'ID du chariot avant le nouveau statut.");
  }
  activeStockScanInput().focus();
  return true;
}

document.querySelector("#scan-entry-status").addEventListener("change", () => {
  activeStockScanInput().focus();
});

function setScanFeedback(type, message, silent = false) {
  if (!silent && (type === "success" || type === "error")) showAlert(message, type);
  scanFeedback.className = `scan-feedback ${type}`;
  scanFeedback.textContent = message;
  const submitButton = document.querySelector(".scan-submit");
  submitButton.classList.remove("success", "error");
  if (type !== "neutral") submitButton.classList.add(type);
  scanInput.classList.remove("valid", "invalid");
  if (type !== "neutral" && scanLocationStep.hidden) scanInput.classList.add(type === "success" ? "valid" : "invalid");
  const visualStatus = document.querySelector(".scanner-status");
  visualStatus.className = `scanner-status ${type}`;
  visualStatus.querySelector("span").textContent = type === "success" ? "✓" : type === "neutral" ? "ⓘ" : "!";
}

scanForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  window.clearTimeout(scanAutoTimer);
  if (scanInProgress) return;
  const input = activeStockScanInput();
  const scanned = input.value.trim();
  if (!scanned) {
    input.setAttribute("aria-invalid", "true");
    setScanFeedback("error", input === scanLocationInput ? "Scannez un emplacement." : "Scannez ou saisissez un code-barres avant de valider.");
    input.focus();
    return;
  }

  if (handleScanCommand(scanned, input)) return;
  const location = input === scanLocationInput ? locationPosition(scanned) : null;
  if (input === scanLocationInput && !location) {
    input.setAttribute("aria-invalid", "true");
    setScanFeedback("error", STOCK_LOCATION_FORMAT_ERROR);
    input.select();
    return;
  }
  input.removeAttribute("aria-invalid");
  const code = scanInput.value.trim();
  const emplacement = location?.key;
  const mode = scanMode;
  const processingStatus = mode === "ENTREE" ? new FormData(scanForm).get("scanEntryStatus") : null;
  scanInProgress = true;
  try {
    if (scanCorrectionMode) {
      document.querySelector("#scan-history-search").value = code;
      pendingHistoryEditCode = code.toUpperCase();
      scanInput.value = "";
      await loadScanHistory();
      return;
    }
    const success = await processStockScan(code, mode, processingStatus, emplacement);
    if (success) {
      if (scanInput.value.trim() === code) scanInput.value = "";
      const selectedStatus = scanForm.querySelector('input[name="scanEntryStatus"]:checked');
      if (mode === "ENTREE" && selectedStatus?.value === processingStatus) {
        scanForm.querySelector('input[name="scanEntryStatus"][value="COMPLET"]').checked = true;
      }
    }
  } finally {
    scanInProgress = false;
    if (!entryStatusDialog.open) {
      const nextInput = activeStockScanInput();
      nextInput.focus();
      if (nextInput.value.trim()) nextInput.select();
    }
  }
});

const entryStatusDialog = document.querySelector("#entry-status-dialog");
const entryStatusForm = document.querySelector("#entry-status-form");
const entryStatusCode = document.querySelector("#entry-status-code");
let pendingEntryCode = "";
let statusReturnFocus = scanInput;
let statusUpdateInProgress = false;
const statusLocationInput = document.querySelector("#status-new-location");

function openStatusChangeDialog(code, currentStatus, currentDescription = "", returnFocus = scanInput) {
  pendingEntryCode = code;
  statusReturnFocus = scanCorrectionMode ? scanInput : returnFocus;
  entryStatusCode.textContent = code;
  entryStatusForm.reset();
  const statusInput = entryStatusForm.querySelector(`input[name="processingStatus"][value="${currentStatus || "EN_COURS"}"]`);
  if (statusInput) statusInput.checked = true;
  entryStatusForm.elements.statusDescription.value = currentDescription || "";
  document.querySelector("#entry-status-feedback").textContent = "";
  entryStatusDialog.showModal();
  entryStatusForm.querySelector('input[name="processingStatus"]:checked').focus();
}

document.querySelector("#entry-status-cancel").addEventListener("click", () => {
  if (statusUpdateInProgress) return;
  entryStatusDialog.close("cancel");
});

entryStatusDialog.addEventListener("cancel", (event) => {
  if (statusUpdateInProgress) event.preventDefault();
});

entryStatusDialog.addEventListener("close", () => {
  pendingEntryCode = "";
  scanCorrectionMode = false;
  statusReturnFocus.focus();
  if (statusReturnFocus.id === "scan-history-search") statusReturnFocus.select();
});

entryStatusForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const formData = new FormData(entryStatusForm);
  const processingStatus = formData.get("processingStatus");
  if (statusUpdateInProgress || !processingStatus || !pendingEntryCode) return;

  const code = pendingEntryCode;
  const description = formData.get("statusDescription")?.trim() || "";
  const location = formData.get("newLocation")?.trim() || "";
  statusUpdateInProgress = true;
  entryStatusForm.querySelectorAll("button").forEach((button) => button.disabled = true);
  try {
    if (await changeProcessingStatus(code, processingStatus, description, location)) {
      entryStatusDialog.close("confirm");
    } else {
      statusLocationInput.focus();
      statusLocationInput.select();
    }
  } finally {
    statusUpdateInProgress = false;
    entryStatusForm.querySelectorAll("button").forEach((button) => button.disabled = false);
  }
});

function updateExitReceiverDisplay() {
  const button = document.querySelector("#change-exit-receiver");
  if (!button) return;
  button.hidden = scanMode !== "SORTIE" || !stockExitReceiver;
  button.textContent = stockExitReceiver
    ? `Réceptionnaire : ${stockExitReceiver.name} · ${stockExitReceiver.matricule} — Modifier`
    : "Modifier le réceptionnaire";
}

async function requestStockExitReceiver(availableQuantity = null, labelId = "") {
  const previous = stockExitReceiver;
  const result = await Swal.fire({
    title: availableQuantity == null ? "Réceptionnaire du stock" : "Sortie couture",
    customClass: { popup: "exit-dialog", title: "exit-dialog-title", htmlContainer: "exit-dialog-content", actions: "exit-dialog-actions", confirmButton: "exit-dialog-confirm", cancelButton: "exit-dialog-cancel", validationMessage: "exit-dialog-validation" },
    html: `<p class="exit-dialog-intro">${availableQuantity == null ? "Renseignez les informations du réceptionnaire." : "Renseignez le réceptionnaire et la quantité à transférer."}</p>
      ${availableQuantity == null ? "" : `<div class="exit-dialog-summary"><div><span>ÉTIQUETTE</span><strong>${escapeHtml(labelId)}</strong></div><div><span>DISPONIBLE</span><strong>${availableQuantity} <small>pièces</small></strong></div></div>`}
      <div class="exit-dialog-fields">
        <label for="exit-receiver-name">Nom du réceptionnaire <span>*</span><input id="exit-receiver-name" placeholder="Saisir le nom complet" maxlength="150" autocomplete="off"></label>
        <label for="exit-receiver-matricule">Matricule <span>*</span><input id="exit-receiver-matricule" placeholder="Saisir le matricule" maxlength="50" autocomplete="off"></label>
        ${availableQuantity == null ? "" : `<label for="exit-quantity">Quantité à sortir <span>*</span><input id="exit-quantity" type="number" inputmode="numeric" min="1" max="${availableQuantity}" step="1" value="${availableQuantity}" aria-describedby="exit-quantity-help"><small id="exit-quantity-help">Entre 1 et ${availableQuantity} pièces</small></label>
        <div class="exit-dialog-remaining" role="status"><span>Stock restant après sortie</span><strong id="exit-remaining">0 pièce</strong></div>`}
      </div>`,
    showCancelButton: true,
    confirmButtonText: availableQuantity == null ? "Enregistrer" : "Confirmer la sortie",
    cancelButtonText: "Annuler",
    confirmButtonColor: "#15803d",
    focusConfirm: false,
    didOpen: () => {
      const popup = Swal.getPopup();
      popup.querySelector("#exit-receiver-name").value = previous?.name || "";
      popup.querySelector("#exit-receiver-matricule").value = previous?.matricule || "";
      const input = popup.querySelector("#exit-quantity");
      if (input) {
        input.addEventListener("input", () => {
          const value = Number(input.value);
          const valid = input.value.trim() !== "" && Number.isInteger(value) && value >= 1 && value <= availableQuantity;
          const remaining = valid ? availableQuantity - value : null;
          popup.querySelector("#exit-remaining").textContent = remaining == null ? "—" : `${remaining} pièce${remaining === 1 ? "" : "s"}`;
          Swal.resetValidationMessage();
        });
      }
      popup.querySelector("#exit-receiver-name").focus();
    },
    preConfirm: () => {
      const popup = Swal.getPopup();
      const name = popup.querySelector("#exit-receiver-name").value.trim();
      const matricule = popup.querySelector("#exit-receiver-matricule").value.trim();
      if (!name || !matricule) {
        Swal.showValidationMessage("Veuillez renseigner le nom et le matricule.");
        return false;
      }
      const quantity = availableQuantity == null ? null : Number(popup.querySelector("#exit-quantity").value);
      if (availableQuantity != null && (!Number.isInteger(quantity) || quantity < 1 || quantity > availableQuantity)) {
        Swal.showValidationMessage(`Saisissez une quantité entière entre 1 et ${availableQuantity}.`);
        return false;
      }
      return { name, matricule, quantity };
    }
  });
  if (!result.isConfirmed) return false;
  stockExitReceiver = { name: result.value.name, matricule: result.value.matricule };
  updateExitReceiverDisplay();
  return result.value;
}

document.querySelector("#change-exit-receiver")?.addEventListener("click", async () => {
  if (scanInProgress || scanMode !== "SORTIE") return;
  scanInProgress = true;
  try {
    await requestStockExitReceiver();
  } finally {
    scanInProgress = false;
    scanInput.focus();
  }
});

async function processStockScan(code, mode, processingStatus, emplacement) {
  const scanUser = currentUser;
  try {
    if (scanUser !== currentUser || scanMode !== mode) return false;
    const sendScan = (exit = null) => {
      const body = { code, mode, emplacement };
      if (mode === "SORTIE" && stockExitReceiver) body.receiver = stockExitReceiver;
      if (exit) Object.assign(body, exit);
      if (processingStatus) body.processingStatus = processingStatus;
      return api("/api/scans", { method: "POST", body: JSON.stringify(body) });
    };
    let result;
    if (mode === "SORTIE") {
      let preview;
      try {
        preview = await api(`/api/scans/exit-preview/${encodeURIComponent(code)}`, { cache: "no-store" });
      } catch (error) {
        if (error.message === "Erreur HTTP 404" || error.message === "Erreur HTTP 405") {
          throw new Error("La mise à jour du serveur est nécessaire avant d'effectuer une sortie avec quantité.");
        }
        throw error;
      }
      if (!preview || !preview.quantityRequired || !Number.isInteger(preview.availableQuantity) || preview.availableQuantity < 1) {
        throw new Error("La quantité disponible n'a pas pu être vérifiée. Vérifiez que le serveur est à jour. Aucune sortie n'a été effectuée.");
      }
      const decision = await requestStockExitReceiver(preview.availableQuantity, code);
      if (!decision || scanUser !== currentUser || scanMode !== mode) return false;
      result = await sendScan({ exitQuantity: decision.quantity, expectedQuantity: preview.availableQuantity });
    } else {
      result = await sendScan();
    }
    if (scanUser !== currentUser || document.querySelector("#scan-section").hidden) return false;
    if (result.locationRequired) {
      if (scanMode !== "ENTREE" || scanInput.value.trim() !== code) return false;
      scanLocationStep.hidden = false;
      scanLocationInput.disabled = false;
      scanInput.readOnly = true;
      setScanFeedback("neutral", result.message);
      document.querySelector("#scanner-status-text").textContent = result.message;
      return false;
    }
    if (emplacement) cancelPendingStockEntry();
    setScanFeedback("success", result.message, Boolean(result.partialExit));
    document.querySelector("#scanner-status-text").textContent = result.message;
    if (result.label) {
      const processingStatusLabel = result.processingStatusLabel ||
        (result.processingStatus === "COMPLET" ? "Complet" :
         result.processingStatus === "INCOMPLET" ? "Incomplet" :
         result.processingStatus === "EN_COURS" ? "En cours de traitement" : "—");
      const statusClass = result.processingStatus === "COMPLET" ? "complet" :
        result.processingStatus === "INCOMPLET" ? "incomplet" : "en-cours";
      const statusDescription = escapeHtml(result.statusDescription || "");
      document.querySelector("#scanner-result-details").innerHTML = `
        <table class="scanner-result-table">
          <tbody>
            <tr><th>Projet</th><td>${escapeHtml(result.label.project)}</td></tr>
            <tr><th>Référence</th><td>${escapeHtml(result.label.reference)}</td></tr>
            <tr><th>Coiffe</th><td>${escapeHtml(result.label.coiffe)}</td></tr>
            <tr><th>${mode === "SORTIE" ? "Quantité sortie" : "Quantité"}</th><td>${Number(result.quantity) || "-"}</td></tr>
            ${result.partialExit ? `<tr><th>Quantité restante</th><td>${result.remainingQuantity}</td></tr>` : ""}
            <tr><th>Emplacement</th><td>${escapeHtml(result.emplacement ?? "—")}</td></tr>
            <tr>
              <th>Statut</th>
              <td><span class="processing-status-badge ${statusClass}">${escapeHtml(processingStatusLabel)}</span></td>
            </tr>
            ${statusDescription ? `<tr><th>Description</th><td>${statusDescription}</td></tr>` : ""}
            <tr class="scan-result-id"><th>ID unique</th><td>${escapeHtml(result.label.id)}</td></tr>
          </tbody>
        </table>
        ${result.partialExit ? `<button type="button" class="secondary" data-reprint-remaining="${escapeAttribute(result.label.id)}">Réimprimer l'étiquette restante</button>` : ""}
        ${result.status || result.processingStatus ? `
          <button type="button" class="scanner-status-change" data-change-status="${escapeHtml(result.label.id)}"
                  data-current-status="${escapeHtml(result.processingStatus || "EN_COURS")}"
                  data-description="${escapeHtml(result.statusDescription || "")}">
            Modifier le statut
          </button>` : ""}
      `;
    }
    if (result.partialExit) {
      await showAlert(`${result.message} Réimprimez l'étiquette avec le même identifiant et remplacez l'ancienne étiquette sur le chariot.`, "success");
      const printed = await reprintLabel(code, null, true);
      if (!printed) await showAlert("La sortie est enregistrée. L'étiquette du stock restant n'a pas été réimprimée. Utilisez le bouton « Réimprimer l'étiquette restante ».", "warning");
    }
    return true;
  } catch (error) {
    if (error.details?.status === "SORTIE") {
      const details = error.details;
      const alertMessage = `${details.message}\nÉmetteur : ${details.emetteur || "—"}\nRécepteur : ${details.recepteurNom || "—"} (${details.recepteurMatricule || "—"})`;
      setScanFeedback("error", details.message);
      document.querySelector("#scanner-status-text").textContent = details.message;
      await showAlert(alertMessage, "error");
      return false;
    }
    if (emplacement && !scanLocationStep.hidden) scanLocationInput.setAttribute("aria-invalid", "true");
    setScanFeedback("error", error.message);
    document.querySelector("#scanner-status-text").textContent = error.message;
    return false;
  }
}

["#scanner-result-details", "#scan-history-list", "#stock-cell-labels", "#location-detail-body"].forEach((selector) => {
  document.querySelector(selector).addEventListener("click", (event) => {
    const reprint = event.target.closest("[data-reprint-remaining]");
    if (reprint) {
      runPrintRequest(() => reprintLabel(reprint.dataset.reprintRemaining, null, true));
      return;
    }
    const button = event.target.closest("[data-change-status]");
    if (!button) return;
    openStatusChangeDialog(
      button.dataset.changeStatus,
      button.dataset.currentStatus,
      button.dataset.description,
      button
    );
  });
});

async function loadScanHistory() {
  const tbody = document.querySelector("#scan-history-list");
  if (!tbody) return;
  const search = document.querySelector("#scan-history-search").value.trim();
  const project = document.querySelector("#scan-history-project").value;
  const dateFrom = document.querySelector("#scan-history-date-from").value;
  const dateTo = document.querySelector("#scan-history-date-to").value;
  const requestId = ++scanHistoryRequestId;
  scanHistoryRows = [];
  tbody.innerHTML = '<tr><td colspan="10" class="scan-history-empty">Recherche en cours…</td></tr>';
  document.querySelector("#scan-history-count").textContent = "…";
  try {
    const params = new URLSearchParams({ limit: "500", search, project, date_from: dateFrom, date_to: dateTo });
    const rows = await api(`/api/scans/history?${params}`);
    if (requestId !== scanHistoryRequestId ||
        search !== document.querySelector("#scan-history-search").value.trim() ||
        project !== document.querySelector("#scan-history-project").value ||
        dateFrom !== document.querySelector("#scan-history-date-from").value ||
        dateTo !== document.querySelector("#scan-history-date-to").value) return;
    scanHistoryRows = rows;
    const projectSelect = document.querySelector("#scan-history-project");
    const selectedProject = projectSelect.value;
    const projects = [...new Set([
      ...[...projectSelect.options].map((option) => option.value).filter(Boolean),
      ...rows.map((row) => row.projet).filter(Boolean),
    ])]
      .sort((left, right) => left.localeCompare(right, "fr", { numeric: true }));
    projectSelect.innerHTML = '<option value="">Tous les projets</option>' + projects
      .map((name) => `<option value="${escapeAttribute(name)}">${escapeHtml(name)}</option>`).join("");
    if (projects.includes(selectedProject)) projectSelect.value = selectedProject;
    if (pendingHistoryEditCode && pendingHistoryEditCode === search.toUpperCase()) {
      pendingHistoryEditCode = "";
      const label = rows.find((row) => row.id_unique?.toUpperCase() === search.toUpperCase() &&
        ["COMPLET", "INCOMPLET", "EN_COURS"].includes(row.etat_traitement));
      if (label && !entryStatusDialog.open) {
        openStatusChangeDialog(
          label.id_unique, label.etat_traitement, label.description_statut || "",
          document.querySelector("#scan-history-search")
        );
      } else if (!label) {
        setScanFeedback("error", "Aucune étiquette modifiable pour cet ID. Scannez un autre ID ou ANNULER.");
      }
    }
    if (!rows.length) {
      tbody.innerHTML = `<tr><td colspan="10" class="scan-history-empty">${
        search ? "Aucune transaction pour cet ID unique." : "Aucune transaction enregistrée."
      }</td></tr>`;
      document.querySelector("#scan-history-count").textContent = "0 transaction";
      return;
    }
    renderScanHistory();
  } catch (error) {
    if (requestId !== scanHistoryRequestId ||
        search !== document.querySelector("#scan-history-search").value.trim()) return;
    tbody.innerHTML = `<tr><td colspan="10" class="scan-history-empty">${escapeHtml(error.message)}</td></tr>`;
    document.querySelector("#scan-history-count").textContent = "Erreur";
    showAlert(error.message, "error");
  }
}

document.querySelector("#scan-history-refresh")?.addEventListener("click", loadScanHistory);

[
  "#scan-history-project",
  "#scan-history-date-from",
  "#scan-history-date-to",
].forEach((selector) => {
  document.querySelector(selector).addEventListener("change", () => {
    loadScanHistory();
  });
});

document.querySelector("#scan-history-export")?.addEventListener("click", async () => {
  if (scanHistoryActionFilter === "ERREUR_SCAN") {
    showAlert("Les erreurs de scan sont exclues de l'export. Choisissez un autre filtre.", "info");
    return;
  }
  const params = new URLSearchParams({
    search: document.querySelector("#scan-history-search").value.trim(),
    project: document.querySelector("#scan-history-project").value,
    date_from: document.querySelector("#scan-history-date-from").value,
    date_to: document.querySelector("#scan-history-date-to").value,
    action: scanHistoryActionFilter,
  });
  try {
    const response = await fetch(`/api/scans/history/export.xlsx?${params}`, {
      headers: { "Authorization": `Bearer ${token}` },
    });
    if (!response.ok) {
      const body = await response.json().catch(() => ({}));
      throw new Error(body.error || "Export Excel impossible");
    }
    const blob = await response.blob();
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = "historique-entrees-sorties.xlsx";
    link.click();
    URL.revokeObjectURL(url);
  } catch (error) {
    showAlert(error.message, "error");
  }
});

let scanHistoryRows = [];
let scanHistoryActionFilter = "ALL";
let scanHistoryRequestId = 0;
let scanHistorySearchTimer = null;
let pendingHistoryEditCode = "";

document.querySelector("#scan-history-search").addEventListener("input", (event) => {
  window.clearTimeout(scanHistorySearchTimer);
  const code = event.target.value.trim();
  if (scanCommandCodes.has(code.toUpperCase())) {
    pendingHistoryEditCode = "";
    scanHistorySearchTimer = window.setTimeout(
      () => handleScanCommand(code, event.target), 200
    );
    return;
  }
  pendingHistoryEditCode = /^TC-[0-9A-F]{12}$/i.test(code) ? code.toUpperCase() : "";
  scanHistorySearchTimer = window.setTimeout(loadScanHistory, 250);
});

function renderScanHistory() {
  const tbody = document.querySelector("#scan-history-list");
  if (!tbody) return;

  const actionConfig = {
    ENTREE: ["Entrée", "entree"],
    SORTIE: ["Sortie", "sortie"],
    CHANGEMENT_STATUT: ["Changement statut", "statut"],
    AJUSTEMENT_STOCK: ["Ajustement", "ajustement"],
    ERREUR_SCAN: ["Erreur scan", "erreur"],
  };
  const filteredRows = scanHistoryActionFilter === "ALL"
    ? scanHistoryRows
    : scanHistoryRows.filter((row) => row.type_action === scanHistoryActionFilter);

  document.querySelector("#scan-history-count").textContent =
    `${filteredRows.length} transaction${filteredRows.length > 1 ? "s" : ""}`;

  if (!filteredRows.length) {
    tbody.innerHTML = '<tr><td colspan="10" class="scan-history-empty">Aucune transaction pour ce filtre.</td></tr>';
    return;
  }

  tbody.innerHTML = filteredRows.map((row) => {
    const [actionLabel, actionClass] = actionConfig[row.type_action] || [row.type_action, "statut"];
    let statusLabel = "—";
    let statusClass = "en-cours";
    if (row.etat_traitement === "COMPLET") {
      statusLabel = "Complet";
      statusClass = "complet";
    } else if (row.etat_traitement === "INCOMPLET") {
      statusLabel = "Incomplet";
      statusClass = "incomplet";
    } else if (row.etat_traitement === "EN_COURS") {
      statusLabel = "En cours";
      statusClass = "en-cours";
    }
    return `
      <tr>
        <td>${formatDateTime(row.date_heure)}</td>
        <td><span class="scan-history-action ${actionClass}">${escapeHtml(actionLabel)}</span></td>
        <td><strong>${escapeHtml(row.id_unique || "—")}</strong></td>
        <td>${escapeHtml(row.projet || "—")}</td>
        <td>${escapeHtml(row.reference || "—")}</td>
        <td>${escapeHtml(row.coiffe || "—")}</td>
        <td>${row.quantite == null ? "—" : escapeHtml(row.quantite)}</td>
        <td>
          <span class="processing-status-badge ${statusClass}">${escapeHtml(statusLabel)}</span>
          ${row.id_unique && ["COMPLET", "INCOMPLET", "EN_COURS"].includes(row.etat_traitement) ? `
            <button type="button" class="scan-history-edit"
                    aria-label="Modifier le statut de ${escapeHtml(row.id_unique)}"
                    data-change-status="${escapeHtml(row.id_unique)}"
                    data-current-status="${escapeHtml(row.etat_traitement)}"
                    data-description="${escapeHtml(row.description_statut || "")}">
              <svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z"/></svg>
              <span>Modifier</span>
            </button>
          ` : ""}
        </td>
        <td>${escapeHtml(row.description_statut || row.message || "—")}</td>
        <td>${escapeHtml(row.operateur || "—")}</td>
      </tr>
    `;
  }).join("");
}

document.querySelectorAll("[data-history-action]").forEach((button) => {
  button.addEventListener("click", () => {
    scanHistoryActionFilter = button.dataset.historyAction;
    document.querySelectorAll("[data-history-action]").forEach((item) => {
      item.classList.toggle("active", item === button);
    });
    renderScanHistory();
  });
});

async function changeProcessingStatus(code, status, description, location) {
  try {
    const result = await api(`/api/labels/${encodeURIComponent(code)}/processing-status`, {
      method: "PUT",
      body: JSON.stringify({ status, description, location }),
    });
    setScanFeedback("success", `Statut modifié : ${result.processingStatusLabel}`);
    document.querySelector("#scanner-status-text").textContent =
      `Statut modifié : ${result.processingStatusLabel}`;
    showToast(
      description
        ? `Statut modifié : ${result.processingStatusLabel} — ${description}`
        : `Statut modifié : ${result.processingStatusLabel}`
    );

    const table = document.querySelector("#scanner-result-details .scanner-result-table");
    const changeButton = document.querySelector("#scanner-result-details [data-change-status]");
    if (table && changeButton?.dataset.changeStatus === code) {
      if (result.location) {
        const locationRow = [...table.querySelectorAll("tr")].find(row => row.firstElementChild?.textContent === "Emplacement");
        if (locationRow) locationRow.lastElementChild.textContent = result.location;
      }
      const badge = table.querySelector(".processing-status-badge");
      if (badge) {
        badge.textContent = result.processingStatusLabel;
        badge.className = `processing-status-badge ${
          status === "COMPLET" ? "complet" :
          status === "INCOMPLET" ? "incomplet" : "en-cours"
        }`;
      }

      const descriptionRow = [...table.querySelectorAll("tr")]
        .find((row) => row.firstElementChild?.textContent === "Description");
      if (description) {
        if (descriptionRow) {
          descriptionRow.lastElementChild.textContent = description;
        } else {
          const row = table.insertRow(table.rows.length - 1);
          row.innerHTML = `<th>Description</th><td>${escapeHtml(description)}</td>`;
        }
      } else if (descriptionRow) {
        descriptionRow.remove();
      }

      if (changeButton) {
        changeButton.dataset.currentStatus = status;
        changeButton.dataset.description = description;
      }
    }
    loadScanHistory();
    if (document.querySelector("#stock-cell-dialog").open) {
      document.querySelector("#stock-cell-dialog").close();
      loadDashboard(selectedDashboardLine);
    }
    if (document.querySelector("#location-detail-dialog").open) loadLocations();
    return true;
  } catch (error) {
    setScanFeedback("error", error.message);
    document.querySelector("#scanner-status-text").textContent = error.message;
    document.querySelector("#entry-status-feedback").textContent = error.message;
    return false;
  }
}

scanInput.addEventListener("input", () => {
  scanInput.removeAttribute("aria-invalid");
  window.clearTimeout(scanAutoTimer);
  if (isAutomaticScanCode(scanInput.value.trim())) {
    scanAutoTimer = window.setTimeout(() => scanForm.requestSubmit(), 200);
  }
});

document.addEventListener("keydown", (event) => {
  if (document.querySelector("#scan-section").hidden || appShell.hidden ||
      document.querySelector("dialog[open]") || event.ctrlKey || event.altKey || event.metaKey ||
      event.key.length !== 1 || event.target.closest("input, textarea, select, [contenteditable]")) return;
  activeStockScanInput().focus();
});

scanInput.addEventListener("scan", () => {
  scanForm.requestSubmit();
});

scanLocationInput.addEventListener("input", (event) => {
  scanLocationInput.removeAttribute("aria-invalid");
  if (event.inputType === "insertFromPaste" && scanLocationInput.value.trim()) scanForm.requestSubmit();
});
scanLocationInput.addEventListener("scan", () => scanForm.requestSubmit());
scanLocationInput.addEventListener("keydown", (event) => {
  if (event.key !== "Tab" || event.shiftKey || !scanLocationInput.value.trim()) return;
  event.preventDefault();
  scanForm.requestSubmit();
});

let cameraStream = null;
let cameraFrameTimer = null;
let zxingReader = null;
let nativeCameraInput = null;
const cameraDialog = document.querySelector("#camera-dialog");
const cameraVideo = document.querySelector("#camera-video");

async function openCameraScanner() {
  const target = activeStockScanInput();
  if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) {
    openNativeCameraCapture(target);
    return;
  }
  try {
    cameraStream = await navigator.mediaDevices.getUserMedia({
      video: { facingMode: { ideal: "environment" } },
      audio: false,
    });
    cameraVideo.srcObject = cameraStream;
    cameraDialog.showModal();
    if ("BarcodeDetector" in window) {
      const detector = new BarcodeDetector({
        formats: ["qr_code", "code_128", "code_39", "ean_13", "ean_8", "upc_a", "upc_e"],
      });
      await cameraVideo.play();
      cameraFrameTimer = window.setInterval(async () => {
        if (cameraVideo.readyState < 2) return;
        try {
          const codes = await detector.detect(cameraVideo);
          if (cameraDialog.open && codes.length) acceptCameraCode(codes[0].rawValue, target);
        } catch (error) {
          document.querySelector("#camera-message").textContent = "Lecture en cours…";
        }
      }, 300);
    } else if (window.ZXing) {
      zxingReader = new window.ZXing.BrowserMultiFormatReader();
      await zxingReader.decodeFromVideoDevice(undefined, cameraVideo, (result, error) => {
        if (cameraDialog.open && result) acceptCameraCode(result.getText(), target);
      });
    } else {
      closeCameraScanner();
      showToast("Lecteur QR indisponible. Rechargez la page avec une connexion Internet.");
    }
  } catch (error) {
    openNativeCameraCapture(target);
    showToast("L'autorisation caméra a échoué. Utilisez la caméra native de votre téléphone.");
  }
}

function acceptCameraCode(rawValue, target) {
  if (!rawValue || target !== activeStockScanInput() || document.querySelector("#scan-section").hidden) return;
  target.value = String(rawValue).trim();
  closeCameraScanner();
  showToast(`Code détecté : ${target.value}`);
  scanForm.requestSubmit();
}

function openNativeCameraCapture(target) {
  if (nativeCameraInput) nativeCameraInput.remove();
  nativeCameraInput = document.createElement("input");
  nativeCameraInput.type = "file";
  nativeCameraInput.accept = "image/*";
  nativeCameraInput.setAttribute("capture", "environment");
  nativeCameraInput.style.display = "none";
  nativeCameraInput.addEventListener("change", async () => {
    const file = nativeCameraInput.files?.[0];
    if (!file) return;
    document.querySelector("#camera-message").textContent = "Lecture de l'image…";
    if (!window.ZXing) {
      showToast("Lecteur QR indisponible. Rechargez la page ou utilisez la douchette.");
      return;
    }
    const objectUrl = URL.createObjectURL(file);
    let reader = null;
    try {
      reader = new window.ZXing.BrowserMultiFormatReader();
      const result = await reader.decodeFromImageUrl(objectUrl);
      acceptCameraCode(result.getText(), target);
    } catch (error) {
      showToast("Aucun QR ou code-barres reconnu dans la photo.");
    } finally {
      URL.revokeObjectURL(objectUrl);
      reader?.reset();
      nativeCameraInput.remove();
      nativeCameraInput = null;
    }
  });
  document.body.appendChild(nativeCameraInput);
  nativeCameraInput.click();
}

function closeCameraScanner() {
  window.clearInterval(cameraFrameTimer);
  cameraFrameTimer = null;
  if (zxingReader) {
    zxingReader.reset();
    zxingReader = null;
  }
  cameraStream?.getTracks().forEach((track) => track.stop());
  cameraStream = null;
  cameraVideo.srcObject = null;
  if (cameraDialog.open) cameraDialog.close();
}

document.querySelector("#open-camera-scan").addEventListener("click", openCameraScanner);
document.querySelector("#manual-camera-button").addEventListener("click", openCameraScanner);
document.querySelector("#camera-close").addEventListener("click", closeCameraScanner);
cameraDialog.addEventListener("close", closeCameraScanner);

const touchDevice = matchMedia("(pointer: coarse)").matches;
document.querySelector("#scan-device-badge").textContent = touchDevice ? "MOBILE / CAMÉRA" : "DOUCHETTE / USB";

const certificateLink = document.querySelector("#camera-certificate-link");
if (certificateLink) {
  const host = location.hostname === "localhost" ? "127.0.0.1" : location.hostname;
  certificateLink.href = `http://${host}:8092/server-certificate.cer`;
  certificateLink.target = "_blank";
  certificateLink.rel = "noopener";
}

async function loadAdmin() {
  await loadUsers();
  selectAdminTab(document.querySelector(".admin-tab.active")?.dataset.adminTab || "users");
}

function selectAdminTab(tabName) {
  document.querySelectorAll(".admin-tab").forEach((button) => {
    const active = button.dataset.adminTab === tabName;
    button.classList.toggle("active", active);
    button.setAttribute("aria-selected", String(active));
  });
  document.querySelectorAll(".admin-panel").forEach((panel) => {
    panel.hidden = panel.id !== `admin-${tabName}-panel`;
  });
  if (tabName === "users") loadUsers();
  if (tabName === "settings") {
    updateFullscreenIdleButton();
    loadReferentiel();
  }
  if (tabName === "printer") loadPrinterConfig();
  if (tabName === "history") loadLogs();
}

let currentLogView = "connexions";

document.querySelectorAll(".admin-tab").forEach((button) => {
  button.addEventListener("click", () => selectAdminTab(button.dataset.adminTab));
});

function formatDateTime(value) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return escapeHtml(String(value));
  return date.toLocaleString("fr-FR", {
    day: "2-digit", month: "2-digit", year: "numeric",
    hour: "2-digit", minute: "2-digit", second: "2-digit",
  });
}

async function loadLogs() {
  const head = document.querySelector("#logs-head");
  const body = document.querySelector("#logs-table");
  const count = document.querySelector("#logs-count");
  const search = document.querySelector("#logs-search")?.value.trim() || "";
  try {
    if (currentLogView === "connexions") {
      const rows = await api(`/api/admin/logins?limit=500&search=${encodeURIComponent(search)}`);
      head.innerHTML = "<tr><th>Date / heure</th><th>Matricule</th><th>Nom</th><th>Rôle</th><th>Adresse IP</th><th>Résultat</th></tr>";
      body.innerHTML = rows.map((row) => `
        <tr>
          <td>${formatDateTime(row.date_heure)}</td>
          <td><strong>${escapeHtml(row.matricule)}</strong></td>
          <td>${escapeHtml(row.nom_complet || "—")}</td>
          <td>${escapeHtml(row.role || "—")}</td>
          <td>${escapeHtml(row.ip || "—")}</td>
          <td><span class="status ${row.succes ? "normal" : "critique"}">${row.succes ? "RÉUSSIE" : "ÉCHOUÉE"}</span></td>
        </tr>
      `).join("") || '<tr><td colspan="6">Aucune connexion enregistrée.</td></tr>';
      if (count) count.textContent = `${rows.length} connexion${rows.length > 1 ? "s" : ""}`;
    } else {
      const rows = await api(`/api/admin/audit?limit=500&search=${encodeURIComponent(search)}`);
      head.innerHTML = "<tr><th>Date / heure</th><th>Opérateur</th><th>Action</th><th>ID unique</th><th>Projet</th><th>Référence</th><th>Coiffe</th><th>Quantité</th><th>Détail</th></tr>";
      body.innerHTML = rows.map((row) => `
        <tr>
          <td>${formatDateTime(row.date_heure)}</td>
          <td><strong>${escapeHtml(row.operateur || "—")}</strong></td>
          <td>${escapeHtml(row.type_action)}</td>
          <td>${escapeHtml(row.id_unique || "—")}</td>
          <td>${escapeHtml(row.projet || "—")}</td>
          <td>${escapeHtml(row.reference || "—")}</td>
          <td>${escapeHtml(row.coiffe || "—")}</td>
          <td>${row.quantite == null ? "—" : escapeHtml(row.quantite)}</td>
          <td>${escapeHtml(row.message || "—")}</td>
        </tr>
      `).join("") || '<tr><td colspan="9">Aucune transaction enregistrée.</td></tr>';
      if (count) count.textContent = `${rows.length} transaction${rows.length > 1 ? "s" : ""}`;
    }
  } catch (error) {
    showAlert(error.message, "error");
  }
}

document.querySelectorAll(".logs-tab").forEach((button) => {
  button.addEventListener("click", () => {
    currentLogView = button.dataset.log;
    document.querySelectorAll(".logs-tab").forEach((item) => item.classList.remove("active"));
    button.classList.add("active");
    loadLogs();
  });
});

document.querySelector("#logs-refresh").addEventListener("click", loadLogs);

let logsSearchTimer = null;
document.querySelector("#logs-search")?.addEventListener("input", () => {
  window.clearTimeout(logsSearchTimer);
  logsSearchTimer = window.setTimeout(loadLogs, 250);
});

async function loadPrinterConfig() {
  try {
    const config = await api("/api/admin/printer");
    const form = document.querySelector("#printer-config-form");
    const model = config.model || "Kyocera 1060";
    const format =
      config.default_format === "A5_PORTRAIT" ? "A5_PORTRAIT"
      : config.default_format === "A4" ? "A4"
      : "A5_PAYSAGE";
    const modelInput = form.querySelector(`[name="model"][value="${CSS.escape(model)}"]`);
    const formatInput = form.querySelector(`[name="format"][value="${format}"]`);
    if (modelInput) modelInput.checked = true;
    if (formatInput) formatInput.checked = true;
    form.elements.ipAddress.value = config.ip_address || "192.168.9.12";
    form.elements.port.value = config.port || 9100;
    if (form.elements.magasinierModel) form.elements.magasinierModel.value =
      config.magasinier_model || "Kyocera 1060";
    if (form.elements.magasinierIpAddress) form.elements.magasinierIpAddress.value =
      config.magasinier_ip_address || "192.168.10.183";
    if (form.elements.magasinierPort) form.elements.magasinierPort.value =
      config.magasinier_port || 9100;
    if (form.elements.operateurModel) form.elements.operateurModel.value =
      config.operateur_model || "HP LaserJet Pro M404dn";
    if (form.elements.operateurIpAddress) form.elements.operateurIpAddress.value =
      config.operateur_ip_address || "192.168.10.182";
    if (form.elements.operateurPort) form.elements.operateurPort.value =
      config.operateur_port || 9100;
    form.elements.labelWidthMm.value = config.label_width_mm || 210;
    form.elements.labelHeightMm.value = config.label_height_mm || 148;
    applyPrinterFormat(format);
    printerModelName = config.model || "Kyocera 1060";
    updatePrinterConfigState(config);
  } catch (error) {
    showAlert(error.message, "error");
  }
}

function applyPrinterFormat(format) {
  const form = document.querySelector("#printer-config-form");
  const dimensions = {
    A4: [210, 297],
    A5_PORTRAIT: [148, 210],
    A5_PAYSAGE: [210, 148],
  };
  const [width, height] = dimensions[format] || dimensions.A5_PAYSAGE;
  form.elements.labelWidthMm.value = width;
  form.elements.labelHeightMm.value = height;
}

document.querySelectorAll("#printer-config-form [name=format]")
  .forEach((input) => input.addEventListener("change", (event) => {
    if (event.target.checked) applyPrinterFormat(event.target.value);
  }));

function updatePrinterConfigState(config) {
  const state = document.querySelector("#printer-config-state-top");
  state.className = `printer-state ${config.enabled ? "ready" : ""}`;
  state.textContent = config.enabled
    ? `${config.model || "Imprimante"} — impression directe active`
    : config.ip_address
      ? "PDF A5 — pilote / file réseau à configurer"
      : "PCL 5/PJL — adresse imprimante en attente";
}

document.querySelector("#printer-config-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const formData = new FormData(event.currentTarget);
  try {
    const config = await api("/api/admin/printer", {
      method: "PUT",
      body: JSON.stringify({
        model: formData.get("model"),
        format: formData.get("format"),
        ipAddress: formData.get("ipAddress"),
        port: Number(formData.get("port")),
        magasinierModel: formData.get("magasinierModel"),
        magasinierIpAddress: formData.get("magasinierIpAddress"),
        magasinierPort: Number(formData.get("magasinierPort")),
        operateurModel: formData.get("operateurModel"),
        operateurIpAddress: formData.get("operateurIpAddress"),
        operateurPort: Number(formData.get("operateurPort")),
        labelWidthMm: Number(formData.get("labelWidthMm")),
        labelHeightMm: Number(formData.get("labelHeightMm")),
        enabled: true,
      }),
    });
    updatePrinterConfigState(config);
    printerModelName = config.model || "Kyocera 1060";
    showToast(config.enabled
      ? `Impression directe ${printerModelName} activée`
      : "Configuration imprimante enregistrée");
  } catch (error) {
    showAlert(error.message, "error");
  }
});

async function testRolePrinter(role) {
  const form = document.querySelector("#printer-config-form");
  const formData = new FormData(form);
  const operator = role === "Operateur_Coupe";
  const roleModel = operator
    ? formData.get("operateurModel")
    : formData.get("magasinierModel");
  const roleIp = operator
    ? formData.get("operateurIpAddress")
    : formData.get("magasinierIpAddress");
  const rolePort = operator
    ? Number(formData.get("operateurPort"))
    : Number(formData.get("magasinierPort"));
  const status = document.querySelector(
    operator ? "#printer-test-operateur-status" : "#printer-test-magasinier-status"
  );
  status.className = "printer-test-status";
  status.textContent = "Test…";
  try {
    const result = await api("/api/admin/printer/test", {
      method: "POST",
      body: JSON.stringify({
        role,
        model: roleModel,
        format: formData.get("format"),
        ipAddress: roleIp,
        port: rolePort,
      }),
    });
    status.className = "printer-test-status success";
    status.textContent = "Connectée";
    showToast(result.message);
    document.querySelector("#printer-test-role-dialog")?.close();
  } catch (error) {
    status.className = "printer-test-status error";
    status.textContent = "Échec";
    showAlert(error.message, "error");
    document.querySelector("#printer-test-role-dialog")?.close();
  }
}

document.querySelector("#printer-test-magasinier")?.addEventListener("click", () => testRolePrinter("Magasinier"));
document.querySelector("#printer-test-operateur")?.addEventListener("click", () => testRolePrinter("Operateur_Coupe"));

const printerTestDialog = document.querySelector("#printer-test-role-dialog");
document.querySelector("#printer-test-open")?.addEventListener("click", () => {
  if (printerTestDialog && !printerTestDialog.open) printerTestDialog.showModal();
});
document.querySelector("#printer-test-role-close")?.addEventListener("click", () => {
  printerTestDialog?.close();
});

document.querySelector("#printer-print-test").addEventListener("click", async () => {
  try {
    const response = await fetch("/api/admin/printer/print-test", {
      method: "POST",
      headers: { "Authorization": `Bearer ${token}`, "Content-Type": "application/json" },
      body: JSON.stringify({}),
    });
    if (!response.ok) throw new Error((await response.json()).error || "Génération du test A5 impossible");
    if ((response.headers.get("content-type") || "").includes("application/json")) {
      const result = await response.json();
      showToast(result.message || `Commande de test PCL 5 envoyée à ${printerModelName}`);
      return;
    }
    await downloadLabelPdf(response, "test-kyocera-a5");
    showToast("Test A5 téléchargé — aucune impression réseau envoyée");
  } catch (error) {
    showAlert(error.message, "error");
  }
});

async function loadReferentiel() {
  try {
    const rows = await api("/api/admin/referentiel?codes_barres=1");
    const search = document.querySelector("#referentiel-search");
    document.querySelector("#referentiel-select-all").checked = false;
    document.querySelector("#referentiel-delete-selected").disabled = true;
    document.querySelector("#referentiel-count").textContent =
      `${rows.length} référence${rows.length > 1 ? "s" : ""}`;
    document.querySelector("#referentiel-list").innerHTML = rows.map((row) => `
      <tr>
        <td class="selection-column"><input type="checkbox" data-referentiel-select="${row.id}" aria-label="Sélectionner ${escapeHtml(row.reference)}" /></td>
        <td><span class="project-badge">${escapeHtml(row.projet)}</span></td>
        <td>${escapeHtml(row.version)}</td>
        <td><strong>${escapeHtml(row.coiffe)}</strong></td>
        <td>
          <strong class="reference-code">${escapeHtml(row.reference)}</strong>
          ${row.code_barres_svg
            ? `<img class="reference-barcode" src="data:image/svg+xml;base64,${escapeHtml(row.code_barres_svg)}"
                    width="180" height="34" alt="" loading="lazy" decoding="async" />`
            : '<small class="reference-barcode-status">Code-barres non disponible</small>'}
        </td>
        <td>${escapeHtml(row.designation || "—")}</td>
        <td class="number-column"><span class="metric-badge">${row.conditionnement_std}</span></td>
        <td class="number-column"><span class="threshold-badge critical">${row.seuil_critique}</span></td>
        <td class="number-column"><span class="threshold-badge warning">${row.seuil_alerte}</span></td>
        <td class="referentiel-actions">
          <button type="button" class="small" data-referentiel-edit="${row.id}">Modifier</button>
          <button type="button" class="small danger" data-referentiel-delete="${row.id}">Supprimer</button>
        </td>
      </tr>
    `).join("") || '<tr><td colspan="10">Aucune référence configurée.</td></tr>';
    filterReferentielRows(search.value);
  } catch (error) {
    showAlert(error.message, "error");
  }

  function filterReferentielRows(searchValue = "") {
    const query = searchValue.trim().toLocaleLowerCase("fr");
    const rows = [...document.querySelectorAll("#referentiel-list tr")];
    let visible = 0;
    rows.forEach((row) => {
      const matches = !query || row.textContent.toLocaleLowerCase("fr").includes(query);
      row.hidden = !matches;
      if (matches && row.querySelector("[data-referentiel-select]")) visible++;
    });
    const total = rows.filter((row) => row.querySelector("[data-referentiel-select]")).length;
    document.querySelector("#referentiel-count").textContent =
      query ? `${visible} / ${total} références` : `${total} référence${total > 1 ? "s" : ""}`;
    updateReferentielSelection();
  }

  document.querySelector("#referentiel-search").addEventListener("input", (event) => {
    filterReferentielRows(event.target.value);
  });

  function updateReferentielSelection() {
    const boxes = [...document.querySelectorAll("[data-referentiel-select]")];
    const selected = boxes.filter((box) => box.checked);
    document.querySelector("#referentiel-delete-selected").disabled = selected.length === 0;
    document.querySelector("#referentiel-select-all").checked =
      boxes.length > 0 && selected.length === boxes.length;
  }

  document.querySelector("#referentiel-select-all").addEventListener("change", (event) => {
    document.querySelectorAll("[data-referentiel-select]").forEach((box) => {
      if (!box.closest("tr").hidden) box.checked = event.target.checked;
    });
    updateReferentielSelection();
  });

  document.querySelector("#referentiel-list").addEventListener("change", (event) => {
    if (event.target.matches("[data-referentiel-select]")) updateReferentielSelection();
  });

  document.querySelector("#referentiel-delete-selected").addEventListener("click", async () => {
    const ids = [...document.querySelectorAll("[data-referentiel-select]:checked")]
      .map((box) => Number(box.dataset.referentielSelect));
    if (!await confirmAction(`Supprimer ${ids.length} référence(s) sélectionnée(s) ?`)) return;
    try {
      const result = await api("/api/admin/referentiel/delete", {
        method: "POST",
        body: JSON.stringify({ ids }),
      });
      showToast(`${result.deleted} référence(s) supprimée(s)`);
      loadReferentiel();
    } catch (error) {
      showAlert(error.message, "error");
    }
  });

  document.querySelector("#referentiel-list").addEventListener("click", async (event) => {
    const editButton = event.target.closest("[data-referentiel-edit]");
    const deleteButton = event.target.closest("[data-referentiel-delete]");
    if (editButton) {
      const rows = await api("/api/admin/referentiel");
      const row = rows.find((item) => item.id === Number(editButton.dataset.referentielEdit));
      if (!row) return;
      const form = document.querySelector("#referentiel-edit-form");
      ["id", "projet", "version", "coiffe", "reference", "designation", "conditionnement_std", "seuil_critique", "seuil_alerte"]
        .forEach((name) => form.elements[name].value = row[name]);
      document.querySelector("#referentiel-edit-dialog").showModal();
    }
    if (deleteButton) {
      if (!await confirmAction("Supprimer définitivement cette référence ?")) return;
      try {
        await api(`/api/admin/referentiel/${deleteButton.dataset.referentielDelete}`, { method: "DELETE" });
        showToast("Référence supprimée");
        loadReferentiel();
      } catch (error) {
        showAlert(error.message, "error");
      }
    }
  });

  document.querySelector("#referentiel-edit-close").addEventListener("click", () => {
    document.querySelector("#referentiel-edit-dialog").close();
  });

  document.querySelector("#referentiel-edit-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const formData = new FormData(event.currentTarget);
    const id = formData.get("id");
    const body = {};
    ["projet", "version", "coiffe", "reference", "designation"].forEach((name) => body[name] = formData.get(name));
    ["conditionnement_std", "seuil_critique", "seuil_alerte"]
      .forEach((name) => body[name] = Number(formData.get(name)));
    try {
      await api(`/api/admin/referentiel/${id}`, { method: "PUT", body: JSON.stringify(body) });
      document.querySelector("#referentiel-edit-dialog").close();
      showToast("Référence modifiée");
      loadReferentiel();
    } catch (error) {
      showAlert(error.message, "error");
    }
  });
}

const USER_ROLES = [
  ["Operateur_Coupe", "Opérateur Coupe"],
  ["Magasinier", "Magasinier"],
  ["Administrateur", "Administrateur"],
];

async function loadUsers() {
  try {
    const users = await api("/api/admin/users");
    document.querySelector("#users-count").textContent =
      `${users.length} compte${users.length > 1 ? "s" : ""}`;
    document.querySelector("#users-list").innerHTML = users.map((user) => `
      <tr class="user-row" data-id="${user.id}" data-matricule="${escapeHtml(user.matricule)}">
        <td><strong>${escapeHtml(user.nom_complet)}</strong></td>
        <td class="user-matricule"><strong>${escapeHtml(user.matricule)}</strong></td>
        <td>
          <select data-action="role" aria-label="Rôle de ${escapeHtml(user.matricule)}">
            ${USER_ROLES.map(([value, label]) =>
              `<option value="${value}" ${user.role === value ? "selected" : ""}>${label}</option>`
            ).join("")}
          </select>
        </td>
        <td class="user-row-actions">
          <button type="button" class="small" data-action="save">Enregistrer</button>
          ${user.role === "Administrateur"
            ? '<button type="button" class="small" data-action="password">Mot de passe</button>'
            : '<button type="button" class="small" data-action="barcode">Code-barres</button>'}
          <button type="button" class="small danger" data-action="delete">Supprimer</button>
        </td>
      </tr>
    `).join("") || '<tr><td colspan="4">Aucun utilisateur créé.</td></tr>';
  } catch (error) {
    showAlert(error.message, "error");
  }
}

document.querySelector("#users-list").addEventListener("click", async (event) => {
  const button = event.target.closest("button[data-action]");
  if (!button) return;
  const row = button.closest(".user-row");
  const userId = row.dataset.id;
  const matricule = row.dataset.matricule;
  const action = button.dataset.action;

  try {
    if (action === "save") {
      const role = row.querySelector('select[data-action="role"]').value;
      await api(`/api/admin/users/${userId}`, {
        method: "PUT",
        body: JSON.stringify({ role }),
      });
      showToast(`Rôle de ${matricule} mis à jour`);
      await loadUsers();
    } else if (action === "password") {
      const { value: password, isConfirmed } = await Swal.fire({
        title: `Nouveau mot de passe pour ${matricule}`,
        input: "password",
        inputLabel: "6 caractères minimum",
        inputValidator: (value) => value?.length >= 6 ? undefined : "Saisissez au moins 6 caractères.",
        showCancelButton: true,
        confirmButtonText: "Enregistrer",
        cancelButtonText: "Annuler",
      });
      if (!isConfirmed) return;
      await api(`/api/admin/users/${userId}/password`, {
        method: "POST",
        body: JSON.stringify({ password }),
      });
      showToast(`Mot de passe de ${matricule} réinitialisé`);
    } else if (action === "barcode") {
      const response = await fetch(`/api/admin/users/${userId}/barcode.pdf`, {
        headers: { "Authorization": `Bearer ${token}` },
      });
      if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        throw new Error(body.error || "Code-barres impossible");
      }
      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = `code-barres-${matricule}.pdf`;
      link.click();
      URL.revokeObjectURL(url);
      showToast(`Code-barres de ${matricule} généré`);
    } else if (action === "delete") {
      if (!await confirmAction(`Supprimer définitivement le compte ${matricule} ?`)) return;
      await api(`/api/admin/users/${userId}`, { method: "DELETE" });
      showToast(`Compte ${matricule} supprimé`);
      await loadUsers();
    }
  } catch (error) {
    showAlert(error.message, "error");
  }
});

function updateUserPasswordField() {
  const role = document.querySelector("#user-form select[name=role]")?.value;
  const passwordField = document.querySelector("#admin-user-password-field");
  const passwordInput = passwordField?.querySelector("input");
  if (!passwordField || !passwordInput) return;
  const admin = role === "Administrateur";
  passwordField.hidden = !admin;
  passwordInput.required = admin;
  passwordInput.value = admin ? passwordInput.value : "";
}

document.querySelector("#user-form select[name=role]")
  ?.addEventListener("change", updateUserPasswordField);
updateUserPasswordField();

document.querySelector("#user-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const formData = new FormData(form);
  try {
    await api("/api/admin/users", {
      method: "POST",
      body: JSON.stringify({
        nom: formData.get("nom"),
        matricule: formData.get("matricule"),
        role: formData.get("role"),
        password: formData.get("password"),
      }),
    });
    form.reset();
    updateUserPasswordField();
    showAlert("Utilisateur créé avec succès.", "success");
    await loadUsers();
  } catch (error) {
    showAlert(error.message, "error");
  }
});

document.querySelector("#import-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const formData = new FormData(form);
  try {
    const result = await api("/api/admin/referentiel/import", {
      method: "POST",
      body: formData,
    });
    form.reset();
    showToast(`${result.imported} ligne(s) importée(s) — ${result.labelsGenerated || 0} étiquette(s) générée(s)`);
    await loadReferentiel();
  } catch (error) {
    showAlert(error.message, "error");
  }
});

document.querySelectorAll("#export-referentiel, #export-referentiel-pdf").forEach((exportLink) => {
  exportLink.addEventListener("click", downloadReferentiel);
});

async function downloadReferentiel(event) {
  event.preventDefault();
  const exportLink = event.currentTarget;
  try {
    const response = await fetch(exportLink.href, {
      headers: { "Authorization": `Bearer ${token}` },
    });
    if (!response.ok) throw new Error("Export impossible");
    const blob = await response.blob();
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = exportLink.download || "referentiel-decoupe.xlsx";
    link.click();
    URL.revokeObjectURL(url);
  } catch (error) {
    showAlert(error.message, "error");
  }
}

document.querySelector("#adjustment-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const formData = new FormData(form);
  try {
    await api("/api/admin/stock-adjustments", {
      method: "POST",
      body: JSON.stringify({
        code: formData.get("code"),
        status: formData.get("status"),
        reason: formData.get("reason"),
      }),
    });
    form.reset();
    showToast("Ajustement enregistré");
  } catch (error) {
    showAlert(error.message, "error");
  }
});

let ecopackActiveSession = null;
let ecopackAutoScanTimer = null;

function setEcopackFeedback(type, message) {
  if (type === "success" || type === "error") showAlert(message, type);
  const feedback = document.querySelector("#ecopack-scan-feedback");
  feedback.className = `ecopack-feedback ${type}`;
  feedback.textContent = message;
}

async function loadEcopackHistory() {
  const tbody = document.querySelector("#ecopack-history-list");
  if (!tbody) return;
  tbody.innerHTML = '<tr><td colspan="8" class="ecopack-empty">Chargement…</td></tr>';
  try {
    const sessions = await api("/api/ecopacks/sessions?limit=100");
    if (!sessions.length) {
      tbody.innerHTML = '<tr><td colspan="8" class="ecopack-empty">Aucun lot écopack créé.</td></tr>';
      return;
    }
    tbody.innerHTML = sessions.map((session) => {
      const statusClass = session.statut === "OUVERT" ? "ouvert" : "cloture";
      const statusLabel = session.statut === "OUVERT" ? "Ouvert" : "Clôturé";
      return `
        <tr>
          <td><strong>${escapeHtml(session.reference)}</strong></td>
          <td>${escapeHtml(String(session.destination).replaceAll("_", " "))}</td>
          <td><span class="ecopack-status ${statusClass}">${statusLabel}</span></td>
          <td>${Number(session.articles) || 0}</td>
          <td>${Number(session.anomalies) || 0}</td>
          <td>${formatDateTime(session.date_creation)}</td>
          <td>${escapeHtml(session.operateur_creation || "—")}</td>
          <td>
            ${session.statut === "OUVERT"
              ? `<button type="button" class="ecopack-open-button" data-open-ecopack="${session.id}">Continuer</button>`
              : `<button type="button" class="secondary" data-open-ecopack="${session.id}">Consulter</button>`}
          </td>
        </tr>`;
    }).join("");
  } catch (error) {
    tbody.innerHTML = `<tr><td colspan="8" class="ecopack-empty">${escapeHtml(error.message)}</td></tr>`;
    showAlert(error.message, "error");
  }
}

function renderEcopackItems(items) {
  const tbody = document.querySelector("#ecopack-items-list");
  if (!tbody) return;
  if (!items.length) {
    tbody.innerHTML = '<tr><td colspan="10" class="ecopack-empty">Aucun article scanné.</td></tr>';
    return;
  }
  tbody.innerHTML = items.map((item) => {
    const known = item.resolution === "CONNU";
    const resolutionClass = known ? "connu" : "anomalie";
    const statusClass = item.statut === "TRIE" ? "trie" : item.statut === "ANOMALIE" ? "anomalie" : "attente";
    return `
      <tr>
        <td>${formatDateTime(item.date_scan)}</td>
        <td><strong>${escapeHtml(item.code_barres)}</strong></td>
        <td>${escapeHtml(item.projet || "—")}</td>
        <td>${escapeHtml(item.reference || "—")}</td>
        <td>${escapeHtml(item.coiffe || "—")}</td>
        <td>${Number(item.quantite) || 1}</td>
        <td><span class="ecopack-result ${resolutionClass}">${known ? "Reconnu" : "Anomalie"}</span></td>
        <td>
          <select data-ecopack-item-destination="${item.id}">
            ${["A_TRIER", "MAGASIN", "COUTURE", "REPRISE", "QUARANTAINE", "REBUT"].map((destination) =>
              `<option value="${destination}" ${item.destination === destination ? "selected" : ""}>${destination.replaceAll("_", " ")}</option>`
            ).join("")}
          </select>
        </td>
        <td><span class="ecopack-status ${statusClass}">${String(item.statut).replaceAll("_", " ")}</span></td>
        <td>
          <button type="button" class="ecopack-tri-button" data-ecopack-item-id="${item.id}"
                  data-ecopack-status="${item.statut === "TRIE" ? "ANOMALIE" : "TRIE"}">
            ${item.statut === "TRIE" ? "Marquer anomalie" : "Marquer trié"}
          </button>
        </td>
      </tr>`;
  }).join("");
}

async function loadEcopackSession(sessionId) {
  try {
    const result = await api(`/api/ecopacks/sessions/${sessionId}`);
    ecopackActiveSession = result.session.statut === "OUVERT" ? result.session : null;
    document.querySelector("#ecopack-session-status").textContent =
      result.session.statut === "OUVERT" ? "LOT OUVERT" : "LOT CLÔTURÉ";
    document.querySelector("#ecopack-session-status").className =
      `users-count ${result.session.statut === "OUVERT" ? "ready" : ""}`;
    document.querySelector("#ecopack-session-reference").textContent =
      `${result.session.reference} · ${String(result.session.destination).replaceAll("_", " ")}`;
    document.querySelector("#ecopack-count-articles").textContent = result.summary.articles;
    document.querySelector("#ecopack-count-known").textContent = result.summary.connus;
    document.querySelector("#ecopack-count-anomalies").textContent = result.summary.anomalies;
    document.querySelector("#ecopack-count-tried").textContent = result.summary.tries;
    document.querySelector("#ecopack-scan-form").hidden = result.session.statut !== "OUVERT";
    document.querySelector("#ecopack-close-session").hidden = result.session.statut !== "OUVERT";
    document.querySelector("#ecopack-create-form").hidden = result.session.statut === "OUVERT";
    renderEcopackItems(result.items);
    if (result.session.statut === "OUVERT") {
      setEcopackFeedback("neutral", `Lot ouvert : scannez les articles de ${result.session.reference}.`);
      document.querySelector("#ecopack-scan-input").focus();
    } else {
      setEcopackFeedback("success", "Lot clôturé. Consultez les articles scannés.");
    }
  } catch (error) {
    setEcopackFeedback("error", error.message);
  }
}

document.querySelector("#ecopack-create-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const formData = new FormData(form);
  try {
    const session = await api("/api/ecopacks/sessions", {
      method: "POST",
      body: JSON.stringify({
        reference: formData.get("reference"),
        destination: formData.get("destination"),
      }),
    });
    form.reset();
    ecopackActiveSession = session;
    await loadEcopackSession(session.id);
    await loadEcopackHistory();
    showAlert("Lot écopack créé.", "success");
  } catch (error) {
    setEcopackFeedback("error", error.message);
  }
});

async function submitEcopackScan() {
  if (!ecopackActiveSession) {
    setEcopackFeedback("error", "Créez ou ouvrez un lot écopack avant le scan.");
    return;
  }
  const input = document.querySelector("#ecopack-scan-input");
  const code = input.value.trim();
  if (!code) return;
  window.clearTimeout(ecopackAutoScanTimer);
  try {
    const result = await api(`/api/ecopacks/sessions/${ecopackActiveSession.id}/scan`, {
      method: "POST",
      body: JSON.stringify({ code }),
    });
    input.value = "";
    const known = result.item.resolution === "CONNU";
    setEcopackFeedback(
      known ? "success" : "error",
      known
        ? `${result.message} · ${result.item.reference || "Référence"}`
        : result.message
    );
    await loadEcopackSession(ecopackActiveSession.id);
  } catch (error) {
    setEcopackFeedback("error", error.message);
  } finally {
    input.focus();
  }
}

document.querySelector("#ecopack-scan-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  await submitEcopackScan();
});

document.querySelector("#ecopack-scan-input").addEventListener("input", (event) => {
  window.clearTimeout(ecopackAutoScanTimer);
  const code = event.target.value.trim();
  if (code.length >= 6) {
    ecopackAutoScanTimer = window.setTimeout(submitEcopackScan, 300);
  }
});

document.querySelector("#ecopack-close-session").addEventListener("click", async () => {
  if (!ecopackActiveSession) return;
  if (!await confirmAction("Clôturer ce lot écopack ?")) return;
  try {
    const result = await api(`/api/ecopacks/sessions/${ecopackActiveSession.id}/close`, {
      method: "POST",
    });
    showToast(result.message);
    await loadEcopackSession(ecopackActiveSession.id);
    await loadEcopackHistory();
  } catch (error) {
    setEcopackFeedback("error", error.message);
  }
});

document.querySelector("#ecopack-items-refresh").addEventListener("click", () => {
  if (ecopackActiveSession) loadEcopackSession(ecopackActiveSession.id);
});

document.querySelector("#ecopack-history-refresh").addEventListener("click", loadEcopackHistory);

document.querySelector("#ecopack-history-list").addEventListener("click", (event) => {
  const button = event.target.closest("[data-open-ecopack]");
  if (button) loadEcopackSession(Number(button.dataset.openEcopack));
});

document.querySelector("#ecopack-items-list").addEventListener("click", async (event) => {
  const button = event.target.closest("[data-ecopack-item-id]");
  if (!button) return;
  const itemId = Number(button.dataset.ecopackItemId);
  const status = button.dataset.ecopackStatus;
  const destinationSelect = document.querySelector(`[data-ecopack-item-destination="${itemId}"]`);
  try {
    await api(`/api/ecopacks/items/${itemId}`, {
      method: "POST",
      body: JSON.stringify({
        status,
        destination: destinationSelect?.value || "A_TRIER",
        note: "",
      }),
    });
    if (ecopackActiveSession) await loadEcopackSession(ecopackActiveSession.id);
  } catch (error) {
    setEcopackFeedback("error", error.message);
  }
});

window.addEventListener("popstate", () => {
  if (!token) return;
  setSection(sectionFromPath());
});

if (token) {
  appShell.hidden = false;
  loginScreen.hidden = true;
  initializeApp();
} else {
  barcodeLoginForm.hidden = false;
  loginForm.hidden = true;
  window.setTimeout(() => barcodeLoginForm.elements.barcode?.focus(), 0);
}
