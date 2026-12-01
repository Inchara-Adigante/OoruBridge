// OoruBridge storefront: browse, live all-in quote, checkout and tracking, in English and Kannada.
const $ = (s) => document.querySelector(s);
const ZIP_EXAMPLE = { SJC: "95112", DEN: "80202" };

const store = {                                   // per-device conveniences; the page works without them
  get(k, d) { try { return JSON.parse(localStorage.getItem(k)) ?? d; } catch { return d; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch { /* private mode */ } },
};

const state = {
  i18n: null,
  lang: store.get("ooru-lang", (navigator.language || "en").startsWith("kn") ? "kn" : "en"),
  city: store.get("ooru-city", "SJC"),
  category: null,
  products: [],
  names: new Map(),                                // every product name seen, for cart lines under any filter
  cart: new Map(store.get("ooru-cart", [])),     // product_id -> quantity
  orderKey: null,                                  // idempotency key for the checkout in progress
};

function t(key, vars = {}) {
  const s = state.i18n[state.lang][key] ?? state.i18n.en[key] ?? key;
  return s.replace(/\{(\w+)\}/g, (_, k) => vars[k] ?? "");
}
const label = (group, key) => state.i18n[group][state.lang][key] ?? key;
const inr = (v) => "₹" + Number(v).toLocaleString("en-IN", { maximumFractionDigits: 2 });
const usd = (v) => "$" + Number(v).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

async function api(path, options = {}) {
  const r = await fetch(path, { headers: { "content-type": "application/json" }, ...options });
  const body = r.status === 204 ? null : await r.json().catch(() => null);
  if (!r.ok) {
    const detail = body?.detail;
    const err = new Error(typeof detail === "string" ? detail : detail?.message || r.statusText);
    err.status = r.status;
    throw err;
  }
  return body;
}

// ------------------------------------------------------------------ text
function applyText() {
  document.documentElement.lang = state.lang;
  document.querySelectorAll("[data-t]").forEach((el) => { el.textContent = t(el.dataset.t); });
  $("#search").placeholder = t("search");
  $("#lang").textContent = t("language");
  $("#city").querySelectorAll("option").forEach((o) => { o.textContent = label("cities", o.value); });
  $("#zip-hint").textContent = t("zip_hint", { city: label("cities", state.city), example: ZIP_EXAMPLE[state.city] });
  $("#zip").placeholder = ZIP_EXAMPLE[state.city];
  renderChips(); renderGrid(); renderCart();
}

// ------------------------------------------------------------------ catalog
function renderChips() {
  const cats = [null, ...Object.keys(state.i18n.categories.en)];
  $("#cats").replaceChildren(...cats.map((c) => {
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = c ? label("categories", c) : t("all_categories");
    b.setAttribute("aria-pressed", String(c === state.category));
    b.onclick = () => { state.category = c; renderChips(); loadProducts(); };
    return b;
  }));
}

async function loadProducts() {
  const params = new URLSearchParams();
  if (state.category) params.set("category", state.category);
  const q = $("#search").value.trim();
  if (q) params.set("q", q);
  state.products = await api("/products?" + params);
  for (const p of state.products) state.names.set(p.product_id, p.name);
  renderGrid();
}

function renderGrid() {
  $("#grid").replaceChildren(...state.products.map((p) => {
    const card = document.createElement("article");
    card.className = "card";
    const inCart = state.cart.get(p.product_id) || 0;
    card.innerHTML = `
      <span class="cat"></span><h4></h4><span class="seller"></span>
      <div class="row"><span class="price"></span><span class="stock"></span></div>
      <button type="button" class="primary"></button>`;
    card.querySelector(".cat").textContent = label("categories", p.category);
    card.querySelector("h4").textContent = p.name;
    card.querySelector(".seller").textContent = `${p.seller} · ${t("from_area", { area: p.area })}`;
    card.querySelector(".price").textContent = inr(p.price_inr);
    card.querySelector(".stock").textContent = p.stock > 0 ? t("in_stock", { n: p.stock }) : t("sold_out");
    const btn = card.querySelector("button");
    btn.textContent = t("add");
    btn.disabled = p.stock <= inCart;
    btn.onclick = () => changeQty(p.product_id, 1);
    return card;
  }));
}

// ------------------------------------------------------------------ cart and quote
function changeQty(id, delta) {
  const n = Math.max(0, Math.min(20, (state.cart.get(id) || 0) + delta));
  if (n) state.cart.set(id, n); else state.cart.delete(id);
  store.set("ooru-cart", [...state.cart]);
  state.orderKey = null;                           // a changed cart is a new checkout
  renderCart(); renderGrid();
}

let quoteTimer, quoteSeq = 0;
function renderCart() {
  const names = state.names;
  $("#lines").replaceChildren(...[...state.cart].map(([id, n]) => {
    const li = document.createElement("li");
    li.innerHTML = `<span class="nm"></span><span class="qty"><button type="button" aria-label="-">−</button><b></b><button type="button" aria-label="+">+</button></span><button type="button" class="link"></button>`;
    li.querySelector(".nm").textContent = names.get(id) || `#${id}`;
    li.querySelector("b").textContent = n;
    const [minus, plus] = li.querySelectorAll(".qty button");
    minus.onclick = () => changeQty(id, -1);
    plus.onclick = () => changeQty(id, 1);
    const rm = li.querySelector(".link");
    rm.textContent = t("remove");
    rm.onclick = () => changeQty(id, -n);
    return li;
  }));
  const empty = state.cart.size === 0;
  $("#empty").hidden = !empty;
  $("#checkout").hidden = empty;
  if (empty) {
    clearTimeout(quoteTimer); quoteSeq++;            // drop any quote still on its way for the old cart
    $("#quote").hidden = true; $("#warnings").replaceChildren(); return;
  }
  clearTimeout(quoteTimer);
  quoteTimer = setTimeout(refreshQuote, 150);
}

async function refreshQuote() {
  const items = [...state.cart].map(([product_id, quantity]) => ({ product_id, quantity }));
  const seq = ++quoteSeq;
  try {
    const q = await api("/quotes", { method: "POST", body: JSON.stringify({ destination: state.city, items }) });
    if (seq !== quoteSeq) return;                    // the cart changed while this quote was in flight
    const rows = [
      [t("items"), usd(q.subtotal_usd)],
      [t("shipping", { kg: (q.parcel_weight_g / 1000).toFixed(1) }), usd(q.shipping_usd)],
      [t("duty"), usd(q.duty_usd)],
      [t("fee"), usd(q.service_fee_usd)],
    ];
    const dl = $("#quote");
    dl.replaceChildren();
    for (const [k, v] of rows) dl.append(Object.assign(document.createElement("dt"), { textContent: k }),
                                         Object.assign(document.createElement("dd"), { textContent: v }));
    dl.append(Object.assign(document.createElement("dt"), { className: "total", textContent: t("total") }),
              Object.assign(document.createElement("dd"), { className: "total", textContent: usd(q.total_usd) }),
              Object.assign(document.createElement("p"), { className: "note",
                textContent: `${t("delivery_days", q.delivery_days)} · ${t("rate_note", { fx: Number(q.fx_inr_per_usd) })}` }));
    dl.hidden = false;
    $("#warnings").replaceChildren(...q.warnings.map((w) => Object.assign(document.createElement("li"), { textContent: w })));
  } catch (e) {
    $("#warnings").replaceChildren(Object.assign(document.createElement("li"), { textContent: t("error", { msg: e.message }) }));
  }
}

// ------------------------------------------------------------------ checkout
async function checkout(ev) {
  ev.preventDefault();
  const msg = $("#checkout-msg");
  const email = $("#email").value.trim().toLowerCase();
  const btn = $("#place");
  btn.disabled = true; btn.textContent = t("placing"); msg.className = "msg"; msg.textContent = "";
  try {
    const accounts = store.get("ooru-accounts", {});
    let customerId = accounts[email];
    if (!customerId) {
      try {
        const c = await api("/customers", { method: "POST", body: JSON.stringify({
          email, full_name: $("#name").value.trim(), destination: state.city, zip: $("#zip").value.trim() }) });
        customerId = c.customer_id;
        store.set("ooru-accounts", { ...accounts, [email]: customerId });
      } catch (e) {
        if (e.status === 409) throw Object.assign(new Error(t("account_exists")), { friendly: true });
        throw e;
      }
    }
    state.orderKey ||= "web-" + crypto.randomUUID();   // a retry after a network error reuses the same key
    const items = [...state.cart].map(([product_id, quantity]) => ({ product_id, quantity }));
    const order = await api("/orders", { method: "POST", body: JSON.stringify({
      customer_id: customerId, items, idempotency_key: state.orderKey }) });
    state.cart.clear(); store.set("ooru-cart", []); state.orderKey = null;
    renderCart(); loadProducts();
    msg.className = "msg ok";
    msg.innerHTML = "";
    msg.append(t("order_placed", { id: order.order_id }), " ", t("pay_note"), " ");
    const a = Object.assign(document.createElement("a"), { href: `#track/${order.order_id}`, textContent: t("track_this") });
    msg.append(a);
    $("#checkout").hidden = false;
  } catch (e) {
    msg.className = "msg err";
    msg.textContent = e.friendly ? e.message : t("error", { msg: e.message });
  } finally {
    btn.disabled = false; btn.textContent = t("place_order");
  }
}

// ------------------------------------------------------------------ tracking
async function showTracking(id) {
  const box = $("#tracking");
  $("#order-id").value = id;
  try {
    const tr = await api(`/orders/${encodeURIComponent(id)}/tracking`);
    const locale = state.lang === "kn" ? "kn-IN" : "en-US";
    const when = (s) => new Date(s).toLocaleString(locale, { dateStyle: "medium", timeStyle: "short" });
    const day = (s) => new Date(s + "T12:00:00").toLocaleDateString(locale, { dateStyle: "medium" });
    let eta = "";
    if (tr.estimated_delivery?.earliest) eta = t("eta", { from: day(tr.estimated_delivery.earliest), to: day(tr.estimated_delivery.latest) });
    else if (tr.estimated_delivery?.delivered_on) eta = t("delivered_on", { date: day(tr.estimated_delivery.delivered_on) });
    box.innerHTML = `<h3></h3><div class="bar"><span></span></div><p class="muted pct"></p><p class="eta"></p><ul class="timeline"></ul>`;
    const code = Object.keys(state.i18n.cities.en).find((c) => state.i18n.cities.en[c] === tr.destination);
    box.querySelector("h3").textContent = `#${tr.order_id} · ${label("statuses", tr.status)} · ${label("cities", code)}`;
    box.querySelector(".bar span").style.width = `${tr.progress_pct ?? 0}%`;
    box.querySelector(".pct").textContent = tr.progress_pct == null ? "" : t("progress", { pct: tr.progress_pct });
    box.querySelector(".eta").textContent = eta;
    box.querySelector(".timeline").replaceChildren(...[...tr.timeline].reverse().map((e) => {
      const li = document.createElement("li");
      li.innerHTML = "<b></b><span class='where'></span><time></time>";
      li.querySelector("b").textContent = label("statuses", e.status);
      li.querySelector(".where").textContent = e.location;
      li.querySelector("time").textContent = when(e.happened_at);
      return li;
    }));
  } catch (e) {
    box.textContent = e.status === 404 ? t("not_found") : t("error", { msg: e.message });
  }
}

// ------------------------------------------------------------------ routing and start-up
function route() {
  const [view, id] = location.hash.replace("#", "").split("/");
  const tracking = view === "track";
  $("#shop-view").hidden = tracking;
  $("#track-view").hidden = !tracking;
  document.querySelectorAll(".nav a").forEach((a) => a.toggleAttribute("aria-current", a.hash === `#${tracking ? "track" : "shop"}`));
  if (tracking && id) showTracking(id);
}

async function start() {
  state.i18n = await (await fetch("i18n.json")).json();
  $("#city").value = state.city;
  $("#city").onchange = (e) => { state.city = e.target.value; store.set("ooru-city", state.city); applyText(); };
  $("#lang").onclick = () => { state.lang = state.lang === "en" ? "kn" : "en"; store.set("ooru-lang", state.lang); applyText(); route(); };
  let searchTimer;
  $("#search").oninput = () => { clearTimeout(searchTimer); searchTimer = setTimeout(loadProducts, 200); };
  $("#checkout").onsubmit = checkout;
  $("#track-form").onsubmit = (e) => { e.preventDefault(); location.hash = `#track/${$("#order-id").value.trim()}`; };
  window.onhashchange = route;
  await loadProducts();
  applyText();
  route();
}
start();
