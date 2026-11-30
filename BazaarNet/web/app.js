/* BazaarNet web client.
 * Talks to the application server with the BZN/1.0 protocol (JSON over HTTP).
 * All user-supplied text is inserted with textContent (never innerHTML) to prevent XSS.
 */
"use strict";

const API = "/api/v1";
const state = { token: sessionStorage.getItem("bzn_token"), user: null, categories: [], itemFilter: "" };

/* ------------------------------------------------------------ helpers */
const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v);
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    el.appendChild(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}

const money = (v) => Number(v || 0).toLocaleString("en-EG", { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + " EGP";
const fmtDate = (v) => (v ? String(v).replace("T", " ").slice(0, 16) : "");
const badge = (text, cls) => h("span", { class: "badge " + (cls || text) }, String(text).replace(/_/g, " "));

function toast(message, isError = false) {
  const t = $("#toast");
  t.textContent = message;
  t.className = "toast" + (isError ? " error" : "");
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => t.classList.add("hidden"), 4200);
}

/* Sends one protocol request and unwraps the BZN/1.0 envelope. */
async function api(method, path, data) {
  const opts = { method, headers: { Accept: "application/json" } };
  if (state.token) opts.headers.Authorization = "Bearer " + state.token;
  if (data !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(data);
  }
  let res, body;
  try {
    res = await fetch(API + path, opts);
    body = await res.json();
  } catch (e) {
    throw new Error("Cannot reach the BazaarNet server");
  }
  if (body.status !== "OK") {
    if (["AUTH_REQUIRED", "SESSION_EXPIRED"].includes(body.code) && state.token) {
      logoutLocal();
    }
    const err = new Error(body.message || "Request failed");
    err.code = body.code;
    throw err;
  }
  return body.data;
}

async function downloadCsv(path, filename) {
  const res = await fetch(API + path + (path.includes("?") ? "&" : "?") + "format=csv",
    { headers: { Authorization: "Bearer " + state.token } });
  if (!res.ok) { toast("Could not export the report", true); return; }
  const url = URL.createObjectURL(await res.blob());
  const a = h("a", { href: url, download: filename + ".csv" });
  document.body.appendChild(a); a.click(); a.remove();
  URL.revokeObjectURL(url);
}

function formData(form) {
  const out = {};
  new FormData(form).forEach((v, k) => { out[k] = typeof v === "string" ? v.trim() : v; });
  return out;
}

function query(params) {
  const q = new URLSearchParams();
  Object.entries(params).forEach(([k, v]) => { if (v !== "" && v !== undefined && v !== null) q.set(k, v); });
  const s = q.toString();
  return s ? "?" + s : "";
}

/* Builds a table from rows and column definitions. */
function table(rows, cols, emptyText = "Nothing to show yet.") {
  if (!rows || !rows.length) return h("p", { class: "empty" }, emptyText);
  return h("table", {},
    h("thead", {}, h("tr", {}, cols.map((c) => h("th", { class: c.num ? "num" : "" }, c.label)))),
    h("tbody", {}, rows.map((r) => h("tr", {}, cols.map((c) => {
      const v = c.render ? c.render(r) : r[c.key];
      return h("td", { class: c.num ? "num" : c.cls || "" }, v);
    })))));
}

function card(label, value, highlight = false) {
  return h("div", { class: "card" + (highlight ? " highlight" : "") },
    h("div", { class: "label" }, label), h("div", { class: "value" }, value));
}

function fill(sel, ...nodes) {
  const el = typeof sel === "string" ? $(sel) : sel;
  el.replaceChildren(...nodes);
}

/* ------------------------------------------------------------ modal */
function openModal(title, content) {
  $("#modal-title").textContent = title;
  fill("#modal-body", content);
  $("#modal").classList.remove("hidden");
  const first = $("#modal-body input, #modal-body select");
  if (first) first.focus();
}
function closeModal() { $("#modal").classList.add("hidden"); }

function modalForm(fields, submitText, onSubmit) {
  const form = h("form", { class: "form" }, fields,
    h("button", { class: "btn primary", type: "submit" }, submitText));
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const btn = form.querySelector("button[type=submit]");
    btn.disabled = true;
    try { await onSubmit(formData(form)); closeModal(); }
    catch (e) { toast(e.message, true); }
    finally { btn.disabled = false; }
  });
  return form;
}

function categorySelect(selected) {
  return h("select", { name: "category_id", required: true },
    state.categories.map((c) => h("option", { value: c.category_id, selected: c.category_id == selected ? "selected" : null }, c.name)));
}

/* ------------------------------------------------------------ auth */
function showAuth() {
  $("#app-view").classList.add("hidden");
  $("#auth-view").classList.remove("hidden");
}

function logoutLocal() {
  state.token = null; state.user = null;
  sessionStorage.removeItem("bzn_token");
  showAuth();
}

async function initAuth() {
  $$("[data-auth]").forEach((b) => b.addEventListener("click", () => {
    $$("[data-auth]").forEach((x) => x.classList.toggle("active", x === b));
    $("#login-form").classList.toggle("hidden", b.dataset.auth !== "login");
    $("#register-form").classList.toggle("hidden", b.dataset.auth !== "register");
  }));

  // Demo accounts only fill in the form; the user still presses Log in.
  $$("[data-demo-user]").forEach((b) => b.addEventListener("click", () => {
    $("#login-form [name=username]").value = b.dataset.demoUser;
    $("#login-form [name=password]").value = b.dataset.demoPassword;
    $("#login-form button[type=submit]").focus();
  }));

  try {
    const { regions } = await api("GET", "/regions");
    fill("#region-select", ...regions.map((r) => h("option", { value: r }, r)));
  } catch (e) { toast(e.message, true); }

  $("#login-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    try {
      const data = await api("POST", "/auth/login", formData(ev.target));
      state.token = data.token;
      sessionStorage.setItem("bzn_token", data.token);
      ev.target.reset();
      await enterApp();
    } catch (e) { toast(e.message, true); }
  });

  $("#register-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const data = formData(ev.target);
    try {
      const res = await api("POST", "/auth/register", data);
      toast(`Account created on site ${res.home_node}. You can log in now.`);
      ev.target.reset();
      $("[data-auth=login]").click();
      $("#login-form [name=username]").value = res.username;
    } catch (e) { toast(e.message, true); }
  });
}

async function enterApp() {
  state.user = await api("GET", "/account");
  const { categories } = await api("GET", "/categories");
  state.categories = categories;
  $$(".category-select").forEach((sel) => {
    sel.replaceChildren(h("option", { value: "" }, "All categories"),
      ...categories.map((c) => h("option", { value: c.category_id }, c.name)));
  });
  $("#user-name").textContent = state.user.full_name;
  $("#user-node").textContent = `${state.user.region} · ${state.user.home_node}`;
  $$(".admin-only").forEach((el) => el.classList.toggle("hidden", state.user.role !== "ADMIN"));
  $("#auth-view").classList.add("hidden");
  $("#app-view").classList.remove("hidden");
  show("dashboard");
}

/* ------------------------------------------------------------ navigation */
const loaders = {
  dashboard: loadDashboard, market: () => runSearch(), items: loadItems,
  wallet: loadWallet, reports: () => loadMyReport(), admin: () => loadAdmin(),
};

function show(view) {
  $$("#nav button").forEach((b) => b.classList.toggle("active", b.dataset.view === view));
  $$(".view").forEach((v) => v.classList.toggle("hidden", v.id !== "view-" + view));
  loaders[view]().catch((e) => toast(e.message, true));
}

/* ------------------------------------------------------------ dashboard */
async function loadDashboard() {
  const [acc, p, s, forSale] = await Promise.all([
    api("GET", "/account"), api("GET", "/account/purchases"), api("GET", "/account/sales"),
    api("GET", "/items?status=FOR_SALE")]);
  state.user = acc;
  fill("#stat-cards",
    card("Cash balance", money(acc.balance), true),
    card("Items for sale", acc.items_for_sale),
    card("Items purchased", acc.purchases),
    card("Items sold", acc.sales),
    card("Total earned", money(acc.total_earned)),
    card("Total spent", money(acc.total_spent)));
  fill("#dash-purchases", table(p.purchases, [
    { label: "Date", render: (r) => fmtDate(r.created_at) },
    { label: "Item", key: "item_title" }, { label: "Seller", key: "seller" },
    { label: "Qty", key: "quantity", num: true },
    { label: "Total", render: (r) => money(r.total), num: true }], "You have not bought anything yet."));
  fill("#dash-sales", table(s.sales, [
    { label: "Date", render: (r) => fmtDate(r.created_at) },
    { label: "Item", key: "item_title" }, { label: "Buyer", key: "buyer" },
    { label: "Qty", key: "quantity", num: true },
    { label: "Total", render: (r) => money(r.total), num: true }], "You have not sold anything yet."));
  fill("#dash-forsale", table(forSale.items, [
    { label: "Item", key: "title" }, { label: "Category", key: "category" },
    { label: "Price", render: (r) => money(r.price), num: true },
    { label: "In stock", key: "quantity", num: true }], "No items are waiting to be sold."));
}

/* ------------------------------------------------------------ marketplace */
async function runSearch() {
  const params = formData($("#search-form"));
  const res = await api("GET", "/market/search" + query(params));
  const per = Object.entries(res.per_node).map(([n, c]) => `${n}: ${c}`).join(", ");
  $("#search-meta").textContent = `${res.count} item(s) found — results merged from ${per || "no sites"}` +
    (res.unavailable_nodes.length ? ` (unavailable: ${res.unavailable_nodes.join(", ")})` : "");
  if (!res.items.length) { fill("#search-results", h("p", { class: "empty" }, "No items match your search.")); return; }
  fill("#search-results", ...res.items.map((it) => h("div", { class: "item-card" },
    h("div", { class: "row" }, badge(it.category, "cat"), badge(it.node, "node")),
    h("h4", {}, it.title),
    h("div", { class: "desc" }, it.description || "No description"),
    h("div", { class: "row" }, h("span", {}, `Seller: ${it.seller} (${it.seller_region})`),
      h("span", {}, `${it.quantity} in stock`)),
    h("div", { class: "row" }, h("span", { class: "price" }, money(it.price)),
      h("button", { class: "btn primary small", onclick: () => buyDialog(it) }, "Buy")))));
}

function buyDialog(it) {
  const qty = h("input", { name: "quantity", type: "number", min: 1, max: it.quantity, value: 1, required: true });
  const total = h("div", { class: "total" });
  const update = () => { total.textContent = "Total: " + money(it.price * (Number(qty.value) || 0)); };
  qty.addEventListener("input", update); update();
  openModal("Buy " + it.title, modalForm([
    h("div", { class: "summary" },
      h("div", {}, `Seller: ${it.seller} (site ${it.node})`),
      h("div", {}, `Unit price: ${money(it.price)}`),
      h("div", {}, `Your balance: ${money(state.user.balance)}`),
      h("div", {}, `Your site: ${state.user.home_node}` +
        (state.user.home_node !== it.node ? " — this purchase uses a distributed two-phase commit" : "")),
      total),
    h("label", {}, "Quantity", qty)], "Confirm purchase", async (d) => {
    const res = await api("POST", "/market/purchase", {
      item_id: it.item_id, node: it.node, quantity: d.quantity, expected_price: it.price });
    state.user.balance = res.balance;
    toast(`Bought ${res.quantity} × ${res.title} for ${money(res.total)}. New balance ${money(res.balance)}`);
    runSearch();
  }));
}

/* ------------------------------------------------------------ my items / inventory */
async function loadItems() {
  const [list, sum, logRes] = await Promise.all([
    api("GET", "/items" + query({ status: state.itemFilter })),
    api("GET", "/inventory/summary"), api("GET", "/inventory/log")]);
  const s = (k, f) => (sum.summary[k] ? sum.summary[k][f] : 0);
  fill("#inv-cards",
    card("Listed for sale", s("FOR_SALE", "items")),
    card("Units in stock (for sale)", s("FOR_SALE", "units")),
    card("Stock value", money(s("FOR_SALE", "value")), true),
    card("Owned, not for sale", s("NOT_FOR_SALE", "items")),
    card("Sold out", s("SOLD_OUT", "items")));
  fill("#my-items", table(list.items, [
    { label: "Item", key: "title" }, { label: "Category", key: "category" },
    { label: "Price", render: (r) => money(r.price), num: true },
    { label: "Stock", key: "quantity", num: true },
    { label: "Status", render: (r) => badge(r.status) },
    { label: "Origin", render: (r) => (r.source_txn_id ? "Purchased" : "Own listing") },
    { label: "Actions", cls: "actions", render: itemActions }], "No items in this list."));
  fill("#inv-log", table(logRes.log.slice(0, 30), [
    { label: "Date", render: (r) => fmtDate(r.created_at) }, { label: "Item", key: "title" },
    { label: "Movement", render: (r) => badge(r.reason, "") },
    { label: "Change", render: (r) => (r.change_qty > 0 ? "+" : "") + r.change_qty, num: true },
    { label: "Note", key: "note" }]));
}

function itemActions(it) {
  if (it.status === "REMOVED") return [];
  const btns = [
    h("button", { class: "btn small", onclick: () => editDialog(it) }, "Edit"),
    h("button", { class: "btn small", onclick: () => stockDialog(it) }, "Stock"),
  ];
  if (it.status === "FOR_SALE") {
    btns.push(h("button", { class: "btn small", onclick: () => setStatus(it, "NOT_FOR_SALE") }, "Unlist"));
  } else if (it.quantity > 0) {
    btns.push(h("button", { class: "btn small", onclick: () => listDialog(it) }, "Sell"));
  }
  btns.push(h("button", { class: "btn small danger", onclick: () => removeItem(it) }, "Remove"));
  return btns;
}

$("#add-item-btn").addEventListener("click", () => openModal("Add a new item", modalForm([
  h("label", {}, "Title", h("input", { name: "title", required: true, minlength: 3, maxlength: 100 })),
  h("label", {}, "Description", h("textarea", { name: "description", rows: 3, maxlength: 1000 })),
  h("label", {}, "Category", categorySelect()),
  h("label", {}, "Price (EGP)", h("input", { name: "price", type: "number", min: "0.01", step: "0.01", required: true })),
  h("label", {}, "Quantity", h("input", { name: "quantity", type: "number", min: 1, value: 1, required: true })),
], "Add item", async (d) => {
  await api("POST", "/items", d);
  toast("Item added and listed for sale");
  loadItems();
})));

function editDialog(it) {
  openModal("Edit item", modalForm([
    h("label", {}, "Title", h("input", { name: "title", value: it.title, required: true, minlength: 3, maxlength: 100 })),
    h("label", {}, "Description", (() => { const t = h("textarea", { name: "description", rows: 3 }); t.value = it.description; return t; })()),
    h("label", {}, "Category", categorySelect(it.category_id)),
    h("label", {}, "Price (EGP)", h("input", { name: "price", type: "number", min: "0.01", step: "0.01", value: it.price, required: true })),
  ], "Save changes", async (d) => {
    await api("PUT", "/items/" + it.item_id, d);
    toast("Item updated");
    loadItems();
  }));
}

function stockDialog(it) {
  openModal(`Manage stock – ${it.title}`, modalForm([
    h("p", { class: "meta" }, `Current stock: ${it.quantity}. Use a positive number to restock or a negative number to correct the stock.`),
    h("label", {}, "Change", h("input", { name: "change", type: "number", value: 1, required: true })),
    h("label", {}, "Note", h("input", { name: "note", maxlength: 200, placeholder: "e.g. new shipment" })),
  ], "Update stock", async (d) => {
    await api("POST", `/items/${it.item_id}/stock`, d);
    toast("Stock updated");
    loadItems();
  }));
}

function listDialog(it) {
  openModal(`Sell – ${it.title}`, modalForm([
    h("label", {}, "Selling price (EGP)", h("input", { name: "price", type: "number", min: "0.01", step: "0.01", value: it.price, required: true })),
  ], "List for sale", async (d) => {
    await api("POST", `/items/${it.item_id}/status`, { status: "FOR_SALE", price: d.price });
    toast("Item is now listed on the marketplace");
    loadItems();
  }));
}

async function setStatus(it, status) {
  try {
    await api("POST", `/items/${it.item_id}/status`, { status });
    toast("Item taken off sale");
    loadItems();
  } catch (e) { toast(e.message, true); }
}

function removeItem(it) {
  openModal("Remove item", modalForm([
    h("p", {}, `Remove "${it.title}" from your inventory? It will no longer appear on the marketplace.`),
  ], "Remove item", async () => {
    await api("DELETE", "/items/" + it.item_id);
    toast("Item removed");
    loadItems();
  }));
}

$$("#item-filter button").forEach((b) => b.addEventListener("click", () => {
  $$("#item-filter button").forEach((x) => x.classList.toggle("active", x === b));
  state.itemFilter = b.dataset.status;
  loadItems().catch((e) => toast(e.message, true));
}));

/* ------------------------------------------------------------ wallet */
async function loadWallet() {
  const [acc, dep] = await Promise.all([api("GET", "/account"), api("GET", "/account/deposits")]);
  state.user = acc;
  $("#wallet-balance").textContent = money(acc.balance);
  fill("#deposit-list", table(dep.deposits, [
    { label: "Date", render: (r) => fmtDate(r.created_at) },
    { label: "Amount", render: (r) => money(r.amount), num: true }], "No deposits yet."));
}

$("#deposit-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  try {
    const res = await api("POST", "/account/deposit", formData(ev.target));
    toast(`Deposited ${money(res.amount)}. New balance ${money(res.balance)}`);
    ev.target.reset();
    loadWallet();
  } catch (e) { toast(e.message, true); }
});

/* ------------------------------------------------------------ reports */
async function loadMyReport() {
  const params = query(formData($("#my-report-form")));
  const res = await api("GET", "/reports/my-transactions" + params);
  const s = res.summary;
  fill("#my-report-cards",
    card("Purchases", s.purchases), card("Sales", s.sales),
    card("Total spent", money(s.total_spent)), card("Total earned", money(s.total_earned)),
    card("Net result", money(s.net), true), card("Deposits", money(s.deposits_total)));
  fill("#my-report-table", table(res.rows, [
    { label: "Date", render: (r) => fmtDate(r.date) }, { label: "Type", render: (r) => badge(r.type) },
    { label: "Item", key: "item" }, { label: "Category", key: "category" },
    { label: "Counterparty", key: "counterparty" }, { label: "Qty", key: "quantity", num: true },
    { label: "Unit price", render: (r) => money(r.unit_price), num: true },
    { label: "Total", render: (r) => money(r.total), num: true }], "No transactions in this period."));
}
$("#my-report-form").addEventListener("submit", (ev) => { ev.preventDefault(); loadMyReport().catch((e) => toast(e.message, true)); });
$("#my-report-csv").addEventListener("click", () =>
  downloadCsv("/reports/my-transactions" + query(formData($("#my-report-form"))), "my_transactions"));

/* ------------------------------------------------------------ admin */
const adminColumns = {
  "transactions": [
    { label: "Date", render: (r) => fmtDate(r.date) }, { label: "Item", key: "item" },
    { label: "Buyer", key: "buyer" }, { label: "Seller", key: "seller" },
    { label: "Sites", render: (r) => `${r.buyer_node} ← ${r.seller_node}` },
    { label: "Type", render: (r) => badge(r.type) }, { label: "Qty", key: "quantity", num: true },
    { label: "Total", render: (r) => money(r.total), num: true }],
  "sales-by-category": [
    { label: "Category", key: "category" }, { label: "Sales", key: "sales", num: true },
    { label: "Units", key: "units", num: true }, { label: "Revenue", render: (r) => money(r.revenue), num: true }],
  "top-sellers": [
    { label: "Seller", key: "seller" }, { label: "Region", key: "region" },
    { label: "Site", render: (r) => badge(r.node, "node") }, { label: "Sales", key: "sales", num: true },
    { label: "Units", key: "units", num: true }, { label: "Revenue", render: (r) => money(r.revenue), num: true }],
  "daily-volume": [
    { label: "Day", key: "day" }, { label: "Transactions", key: "txns", num: true },
    { label: "Volume", render: (r) => money(r.volume), num: true }],
  "deposits": [
    { label: "Day", key: "day" }, { label: "Site", render: (r) => badge(r.node, "node") },
    { label: "Deposits", key: "deposits", num: true }, { label: "Total", render: (r) => money(r.total), num: true }],
  "node-stats": [
    { label: "Site", render: (r) => badge(r.node, "node") }, { label: "Database", key: "database" },
    { label: "Server", key: "server" }, { label: "Regions", key: "regions" },
    { label: "Accounts", key: "accounts", num: true }, { label: "Items", key: "items", num: true },
    { label: "For sale", key: "for_sale", num: true }, { label: "Txn rows", key: "txn_rows_stored", num: true },
    { label: "Cross-site rows", key: "cross_site_rows", num: true },
    { label: "Balances", render: (r) => money(r.total_balance), num: true }],
};

async function loadAdmin() {
  const f = formData($("#admin-form"));
  const report = f.report;
  const res = await api("GET", `/admin/reports/${report}` + query({ from: f.from, to: f.to }));
  const cards = [];
  if (res.summary) {
    cards.push(card("Transactions", res.summary.count), card("Trading volume", money(res.summary.volume), true),
      card("Cross-site (2PC)", res.summary.cross_site));
  }
  if (res.central) {
    cards.push(card("Registered users", res.central.users), card("Active sessions", res.central.active_sessions),
      card("2PC commits", res.central.commits_2pc), card("2PC aborts", res.central.aborts_2pc));
    Object.entries(res.health).forEach(([n, st]) => cards.push(card("Site " + n, st, st === "UP")));
  }
  fill("#admin-cards", ...cards);
  fill("#admin-table", table(res.rows, adminColumns[report], "No data for this period."));
}
$("#admin-form").addEventListener("submit", (ev) => { ev.preventDefault(); loadAdmin().catch((e) => toast(e.message, true)); });
$("#admin-form [name=report]").addEventListener("change", () => loadAdmin().catch((e) => toast(e.message, true)));
$("#admin-csv").addEventListener("click", () => {
  const f = formData($("#admin-form"));
  downloadCsv(`/admin/reports/${f.report}` + query({ from: f.from, to: f.to }), f.report);
});
$("#recover-btn").addEventListener("click", async () => {
  try {
    const res = await api("POST", "/admin/recover");
    toast(res.actions.length ? `Recovered ${res.actions.length} in-doubt branch(es)` : "No in-doubt transactions found");
  } catch (e) { toast(e.message, true); }
});

/* ------------------------------------------------------------ start */
$$("#nav button").forEach((b) => b.addEventListener("click", () => show(b.dataset.view)));
$("#search-form").addEventListener("submit", (ev) => { ev.preventDefault(); runSearch().catch((e) => toast(e.message, true)); });
$("#modal-close").addEventListener("click", closeModal);
$("#modal").addEventListener("click", (ev) => { if (ev.target.id === "modal") closeModal(); });
$("#logout-btn").addEventListener("click", async () => {
  try { await api("POST", "/auth/logout"); } catch (e) { /* ignore */ }
  logoutLocal();
});

(async function start() {
  await initAuth();
  if (state.token) {
    try { await enterApp(); return; } catch (e) { logoutLocal(); }
  }
  showAuth();
})();
