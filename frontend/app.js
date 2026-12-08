const API_URL = "http://localhost:8000";
const content = document.querySelector("#content");
const navigation = document.querySelector("#navigation");
const notice = document.querySelector("#notice");

let token = sessionStorage.getItem("food-token");
let account;
let currentPage;
let renderVersion = 0;
let fieldId = 0;
const cart = new Map();
let submittingOrder = false;
const mealFilters = {};
let merchantStore = "";
let merchantTab = "品項";
let adminTab = "店家";
const PAGE_SIZE = 50;

const statuses = ["待取餐", "已完成", "消費者取消", "商家取消", "逾時未取"];
const hasRole = (role) => account?.roles.includes(role);
const money = (price) => `NT$ ${price}`;
const time = (value) => value?.slice(0, 5) ?? "";
const dateTime = (value) => value?.replace("T", " ").slice(0, 16) ?? "";
const pickupTime = (row) => `${row.supply_date} ${time(row.pickup_start)}–${time(row.pickup_end)}`;
const asOptions = (rows, key, label) => rows.map((row) => [row[key], row[label]]);

function element(tag, content = null, className = "") {
  const node = document.createElement(tag);
  if (className) node.className = className;
  for (const child of Array.isArray(content) ? content : [content]) {
    if (child != null) node.append(child instanceof Node ? child : String(child));
  }
  return node;
}

function message(text = "", error = false) {
  notice.textContent = text;
  notice.classList.toggle("error", error);
}

function resetSession() {
  token = null;
  account = null;
  sessionStorage.removeItem("food-token");
  sessionStorage.removeItem("food-role");
  cart.clear();
  merchantStore = "";
  merchantTab = "品項";
  adminTab = "店家";
  adminBatchFilters = {};
  adminOrderFilters = {};
  adminOverviewFilters = {};
  for (const key of Object.keys(mealFilters)) delete mealFilters[key];
}

async function api(path, { method = "GET", data, query } = {}) {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query ?? {})) {
    if (value !== "") params.set(key, value);
  }
  const url = `${API_URL}${path}${params.size ? `?${params}` : ""}`;
  const headers = {};
  const requestToken = token;
  if (requestToken) headers.Authorization = `Bearer ${requestToken}`;
  if (data) headers["Content-Type"] = "application/json";
  let response;
  try {
    response = await fetch(url, { method, headers, body: data && JSON.stringify(data) });
  } catch {
    throw new Error(`無法連上後端，請確認 API 已啟動（${API_URL}）`);
  }
  const result = await response.json().catch(() => null);
  if (!response.ok) {
    const error = new Error(result?.detail || `操作失敗（${response.status}）`);
    error.status = response.status;
    if (requestToken && token === requestToken &&
        (response.status === 401 || (response.status === 403 && result?.detail === "帳號已停用"))) {
      resetSession();
      show(authPage);
    }
    throw error;
  }
  if (result === null) throw new Error("後端沒有回傳預期的資料");
  return result;
}

function button(label, run, { secondary = false, disabled = false } = {}) {
  const control = element("button", label, secondary ? "secondary" : "");
  control.type = "button";
  control.disabled = disabled;
  control.addEventListener("click", run);
  return control;
}

function field(label, name, options = {}) {
  const { type = "text", value = "", choices, ...attributes } = options;
  const input = element(choices ? "select" : type === "textarea" ? "textarea" : "input");
  if (!choices && type !== "textarea") input.type = type;
  input.name = name;
  for (const [key, setting] of Object.entries(attributes)) input[key] = setting;
  if (choices) {
    for (const entry of choices) {
      const [key, text] = Array.isArray(entry) ? entry : [entry, entry];
      const option = element("option", text);
      option.value = key;
      input.append(option);
    }
  }
  input.value = value ?? "";
  input.id = `field-${++fieldId}`;
  const caption = element("label", label);
  caption.htmlFor = input.id;
  return element("div", [caption, input]);
}

function form(fields, label, submit) {
  const control = element("button", label);
  control.type = "submit";
  const feedback = element("p", null, "error");
  feedback.setAttribute("role", "alert");
  feedback.hidden = true;
  const node = element("form", [element("div", fields, "grid"), control, feedback]);
  node.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (control.disabled) return;
    control.disabled = true;
    control.textContent = "處理中…";
    feedback.hidden = true;
    const values = Object.fromEntries(new FormData(node));
    try {
      await submit(values, node);
    } catch (error) {
      if (node.isConnected) {
        feedback.textContent = error.message;
        feedback.hidden = false;
      } else if (!account) {
        message(error.message, true);
      }
    } finally {
      control.disabled = false;
      control.textContent = label;
    }
  });
  return node;
}

function details(label, ...children) {
  return element("details", [element("summary", label), ...children]);
}

function createPanel(label, ...children) {
  const panel = details(label, ...children);
  panel.classList.add("create-panel");
  return panel;
}

function listing(rows, render, empty = "沒有符合的資料。") {
  return rows.length ? rows.map(render) : [element("p", empty, "muted")];
}

function pager(count, offset, go) {
  if (!offset && count < PAGE_SIZE) return null;
  return element("div", [
    button("上一頁", () => go(Math.max(0, offset - PAGE_SIZE)), { secondary: true, disabled: offset === 0 }),
    element("span", `第 ${offset / PAGE_SIZE + 1} 頁`, "muted"),
    button("下一頁", () => go(offset + PAGE_SIZE), { secondary: true, disabled: count < PAGE_SIZE }),
  ], "row");
}

function table(headers, rows, total = null) {
  const line = (cells, tag = "td") => element("tr", cells.map((cell) => element(tag, cell)));
  return element("div", element("table", [
    element("thead", line(headers, "th")),
    element("tbody", rows.length ? rows.map((cells) => line(cells)) : line(["沒有資料"])),
    total ? element("tfoot", line(total)) : null,
  ]), "table-wrap");
}

function checkRange(from, to, label) {
  if (from && to && from > to) throw new Error(`${label}的開始不能晚於結束。`);
}

async function findUser(email, role) {
  const wanted = email.trim().toLowerCase();
  const users = await api("/admin/users", { query: { keyword: wanted } });
  const user = users.find((entry) => entry.email.toLowerCase() === wanted);
  if (!user) throw new Error(`找不到帳號 ${email.trim()}。`);
  if (role && !user.roles.includes(role)) throw new Error(`${user.email} 沒有「${role}」身分，請先到「帳號」授予角色。`);
  return user;
}

function drawNavigation() {
  navigation.replaceChildren();
  if (!account) return;
  const entries = [];
  if (hasRole("消費者") && sessionStorage.getItem("food-role") !== "平台營運人員") {
    entries.push(["找餐點", mealsPage], ["我的訂單", ordersPage]);
  }
  if (hasRole("商家人員")) entries.push(["商家管理", merchantPage]);
  if (hasRole("平台營運人員")) entries.push(["平台管理", adminPage]);
  entries.push(["我的帳號", accountPage]);
  for (const [label, page] of entries) {
    const control = button(label, () => show(page));
    if (currentPage === page) control.setAttribute("aria-current", "page");
    navigation.append(control);
  }
  navigation.append(button(`${account.user_name}｜登出`, () => {
    resetSession();
    show(authPage);
  }));
}

async function show(page, { keepMessage = false } = {}) {
  const version = ++renderVersion;
  currentPage = page;
  if (!keepMessage) message();
  drawNavigation();
  content.replaceChildren(element("p", "載入中…", "muted"));
  try {
    const view = await page();
    if (version === renderVersion) content.replaceChildren(view);
  } catch (error) {
    if (version !== renderVersion) return;
    content.replaceChildren(element("p", error.message, "error"),
      button("重新載入", () => show(page)));
  }
}

function homePage() {
  const preferredRole = sessionStorage.getItem("food-role");
  if (preferredRole === "商家人員" && hasRole(preferredRole)) return merchantPage;
  if (preferredRole === "平台營運人員" && hasRole(preferredRole)) return adminPage;
  if (hasRole("消費者")) return mealsPage;
  if (hasRole("商家人員")) return merchantPage;
  if (hasRole("平台營運人員")) return adminPage;
  return accountPage;
}

function authPage() {
  async function authenticate(path, data, role) {
    const { token: newToken, ...profile } = await api(path, { method: "POST", data });
    if (!profile.roles.includes(role)) {
      const roles = profile.roles.length ? profile.roles.join("、") : "無有效身分";
      throw new Error(`此帳號沒有「${role}」身分（目前身分：${roles}）。請改選身分或使用另一個帳號。`);
    }
    token = newToken;
    account = profile;
    sessionStorage.setItem("food-token", token);
    sessionStorage.setItem("food-role", role);
    show(homePage());
  }

  const credentials = (registration) => [
    field("Email", "email", { type: "email", required: true, maxLength: 50, autocomplete: "username" }),
    field("密碼", "password", { type: "password", required: true, maxLength: 72,
      minLength: registration ? 8 : 0, autocomplete: registration ? "new-password" : "current-password" }),
  ];
  const loginPanel = element("section", [
    element("h2", "登入"),
    element("p", "先選擇使用身分，再輸入帳號與密碼。", "muted"),
    form([
      field("登入身分", "role", {
        choices: ["消費者", "商家人員", "平台營運人員"], value: "消費者",
      }),
      ...credentials(false),
    ], "登入", ({ role, ...data }) => authenticate("/auth/login", data, role)),
    details("註冊新帳號", form([
      field("姓名", "user_name", { required: true, maxLength: 30, autocomplete: "name" }),
      ...credentials(true),
    ], "註冊", (data) => authenticate("/auth/register", data, "消費者"))),
  ], "auth-panel");
  const hero = element("img");
  hero.src = "meal-hero.jpg";
  hero.alt = "";
  const story = element("section", [hero,
    element("div", [
      element("h2", "校園惜食，線上預訂"),
      element("p", "查看供應時段，線上預訂，到店付款取餐。"),
    ]),
  ], "auth-story");
  return element("div", [story, loginPanel], "auth-layout");
}

async function accountPage() {
  account = await api("/me");
  drawNavigation();
  const changePassword = form([
    field("原密碼", "old_password", { type: "password", required: true, autocomplete: "current-password" }),
    field("新密碼", "new_password", { type: "password", required: true, minLength: 8, maxLength: 72,
      autocomplete: "new-password" }),
  ], "更新密碼", async (data, node) => {
    await api("/me/password", { method: "PUT", data });
    node.reset();
    message("密碼已更新。");
  });

  const identity = element("section", [
    element("h2", "臺大身分驗證"),
    element("p", "完成驗證後，有提供臺大價的批次會自動套用優惠。", "muted"),
  ]);
  if (account.ntu_identity) {
    identity.append(element("p", `已驗證：${account.ntu_identity}（${account.ntu_email}）`));
  } else {
    const codeArea = element("div");
    identity.append(element("p", "尚未驗證，預訂以原價計算。"), form([
      field("臺大信箱", "ntu_email", { type: "email", required: true, maxLength: 50 }),
      field("身分", "identity", { choices: ["學生", "教職員"], value: "學生" }),
    ], "取得驗證碼", async (data) => {
      const result = await api("/me/ntu/send-code", { method: "POST", data });
      codeArea.replaceChildren(
        element("p", result.dev_code
          ? `開發模式驗證碼：${result.dev_code}（10 分鐘內有效）`
          : "目前後端使用模擬寄信。請向後端執行者取得驗證碼，10 分鐘內有效。"),
        form([field("六位數驗證碼", "code", {
          required: true, inputMode: "numeric", pattern: "[0-9]{6}", autocomplete: "one-time-code",
        })], "確認驗證", async (code) => {
          const verified = await api("/me/ntu/verify", { method: "POST", data: code });
          message(verified.message);
          await show(accountPage, { keepMessage: true });
        }),
      );
    }), codeArea);
  }

  return element("div", [
    element("section", [element("h2", "我的帳號"), element("p", `${account.user_name}｜${account.email}`),
      element("p", account.roles.join("、")), details("修改密碼", changePassword)]),
    identity,
  ]);
}

function priceText(row) {
  return `原價 ${money(row.unit_price)}${row.member_price == null ? "" : `｜臺大價 ${money(row.member_price)}`}`;
}

async function mealsPage() {
  const [meals, stores, categories] = await Promise.all([
    api("/batches", { query: mealFilters }), api("/stores"), api("/categories"),
  ]);
  const cardArea = element("div", null, "grid cards");
  const cartArea = element("div");
  function viewCart() {
    cartArea.querySelector("h2")?.focus();
  }
  function renderCart() {
    cartArea.replaceChildren(orderCart(() => show(mealsPage), renderCart));
    for (const added of cardArea.querySelectorAll(".added")) {
      const entry = cart.get(Number(added.dataset.batchId));
      added.replaceChildren();
      if (entry) added.append(`預訂清單中有 ${entry.quantity} 份，尚未送出。 `,
        button("查看預訂清單", viewCart, { secondary: true }));
    }
  }
  renderCart();
  const filters = form([
    field("關鍵字", "keyword", { value: mealFilters.keyword }),
    field("店家", "store_id", { choices: [["", "全部"], ...asOptions(stores, "store_id", "store_name")], value: mealFilters.store_id }),
    field("分類", "category_id", { choices: [["", "全部"], ...asOptions(categories, "category_id", "category_name")], value: mealFilters.category_id }),
    field("供應日期", "supply_date", { type: "date", value: mealFilters.supply_date }),
    field("最低價（我要付的價格）", "min_price", { type: "number", min: 0, value: mealFilters.min_price }),
    field("最高價", "max_price", { type: "number", min: 0, value: mealFilters.max_price }),
    field("可取餐時間：從", "pickup_from", { type: "time", value: mealFilters.pickup_from }),
    field("可取餐時間：到", "pickup_to", { type: "time", value: mealFilters.pickup_to }),
  ], "搜尋", (data) => {
    if (data.min_price !== "" && data.max_price !== "" && Number(data.min_price) > Number(data.max_price)) {
      throw new Error("最低價不能高於最高價。");
    }
    if (data.pickup_from && data.pickup_to && data.pickup_from >= data.pickup_to) {
      throw new Error("可取餐時間的「從」要早於「到」。");
    }
    Object.assign(mealFilters, data);
    return show(mealsPage);
  });
  cardArea.append(...listing(meals, (row) => mealCard(row, renderCart, viewCart), "目前沒有符合條件的餐點。"));
  return element("div", [
    element("section", [
      element("h2", "找餐點"),
      element("p", "選餐並確認預訂後，憑取餐碼到店付款取餐。", "muted"),
      element("p", account.ntu_identity
        ? `已驗證臺大身分（${account.ntu_identity}）｜有臺大價時自動套用優惠。`
        : "目前以原價計算。臺大學生或教職員可到「我的帳號」完成驗證。", "muted"),
      filters,
    ], "search-panel"),
    cartArea, element("h2", `餐點列表（${meals.length}）`), cardArea,
  ]);
}

function mealCard(row, renderCart, viewCart) {
  const drawer = details(Number(row.available) > 0 ? "查看詳情與選份數" : "查看詳情");
  let loaded = false;
  let loading = false;
  drawer.addEventListener("toggle", async () => {
    if (!drawer.open || loaded || loading) return;
    loading = true;
    const body = element("div", "載入中…");
    drawer.append(body);
    try {
      const meal = await api(`/batches/${row.batch_id}`);
      const ownStore = account?.managed_stores.some((store) => store.store_id === meal.store_id);
      const available = Number(meal.available);
      body.replaceChildren(
        element("p", meal.description),
        element("p", meal.reminder),
        element("p", `取餐地址：${meal.pickup_address}`),
        element("p", `預訂截止：${meal.supply_date} ${time(meal.order_deadline)}`),
        element("p", `${priceText(meal)}｜剩餘 ${available} 份`),
      );
      if (!ownStore && available > 0) {
        const added = element("div", null, "added");
        added.dataset.batchId = meal.batch_id;
        added.setAttribute("aria-live", "polite");
        body.append(form([field("份數", "quantity", {
          type: "number", value: cart.get(meal.batch_id)?.quantity ?? 1,
          min: 1, max: Math.min(20, available), required: true,
        })], "加入預訂", ({ quantity }) => {
          const first = cart.values().next().value?.meal;
          if (first && (first.store_id !== meal.store_id || pickupTime(first) !== pickupTime(meal))) {
            throw new Error("同一張訂單的餐點必須來自同一家店，且取餐日期與時段相同。");
          }
          cart.set(meal.batch_id, { meal, quantity: Number(quantity) });
          renderCart();
        }), added);
        renderCart();
      } else {
        body.append(element("p", ownStore ? "無法向自己管理的店家預訂。" : "目前已售完。"));
      }
      loaded = true;
    } catch (error) {
      body.replaceChildren(element("p", error.message, "error"));
      drawer.addEventListener("toggle", () => body.remove(), { once: true });
    } finally {
      loading = false;
    }
  });
  const memberPrice = row.member_price == null ? null : element("span",
    `臺大價 ${money(row.member_price)}`, "category");
  const body = element("div", [
    element("p", row.category_name, "category"),
    element("h3", row.item_name),
    element("p", row.store_name, "meal-meta"),
    element("p", `取餐｜${pickupTime(row)}`, "meal-meta"),
    element("div", [element("strong", `原價 ${money(row.unit_price)}`), memberPrice], "price-line"),
    element("p", Number(row.available) > 0 ? `剩餘 ${row.available} 份` : "已售完", "stock"),
    drawer,
  ], "meal-content");
  const article = element("article", body, "meal-card");
  if (/^https?:\/\//i.test(row.photo ?? "")) {
    const photo = element("img", null, "meal-photo");
    photo.alt = "";
    photo.loading = "lazy";
    photo.addEventListener("error", () => photo.remove(), { once: true });
    photo.src = row.photo;
    article.prepend(photo);
  }
  return article;
}

function orderCart(refresh, renderCart) {
  if (!cart.size) return element("div");
  const entries = [...cart.values()];
  const total = entries.reduce((sum, { meal, quantity }) =>
    sum + quantity * (account.ntu_identity ? meal.member_price ?? meal.unit_price : meal.unit_price), 0);
  const lines = entries.map(({ meal, quantity }) => {
    const remove = button("移除", () => {
      cart.delete(meal.batch_id);
      renderCart();
    }, { secondary: true });
    return element("li", [`${meal.item_name} × ${quantity} `, remove]);
  });
  const submit = form([], "確認預訂", async () => {
    if (submittingOrder) throw new Error("上一筆預訂仍在處理中。");
    const checkoutToken = token;
    const items = entries.map(({ meal, quantity }) => ({ batch_id: meal.batch_id, quantity }));
    submittingOrder = true;
    try {
      const result = await api("/orders", { method: "POST", data: { items } });
      if (checkoutToken !== token) return;
      cart.clear();
      message(`預訂成功｜總額 ${money(result.total)}｜取餐碼 ${result.pickup_code}（到店付款）`);
      await show(() => orderPage(result.order_id, ordersPage), { keepMessage: true });
    } catch (error) {
      if (error.status !== 409) throw error;
      if (checkoutToken !== token) return;
      message(error.message, true);
      await show(mealsPage, { keepMessage: true });
    } finally {
      submittingOrder = false;
    }
  });
  const heading = element("h2", "預訂清單");
  heading.tabIndex = -1;
  const panel = element("section", [
    heading, element("p", `${entries[0].meal.store_name}｜${pickupTime(entries[0].meal)}`),
    element("ul", lines), element("p", `預估 ${money(total)}，到店付款`), submit,
    button("重新整理餐點", refresh, { secondary: true }),
  ], "cart-panel");
  return panel;
}

function orderOverview(order) {
  return [
    element("h3", `訂單 #${order.order_id}｜${order.status}`),
    element("p", `${order.store_name}｜${pickupTime(order)}｜${money(order.total)}`),
  ];
}

async function ordersPage(filters = {}, offset = 0) {
  const { status = "", date_from = "", date_to = "" } = filters;
  const orders = await api("/orders/mine", { query: { status, date_from, date_to, limit: PAGE_SIZE, offset } });
  const reload = (next, nextOffset = 0) => show(() => ordersPage(next, nextOffset));
  return element("div", [
    element("section", [element("h2", "我的訂單"),
      element("p", "這裡顯示您以消費者身分預訂的訂單。", "muted"),
      hasRole("商家人員") ? button("查看店家訂單", () => {
        merchantTab = "訂單";
        show(merchantPage);
      }, { secondary: true }) : null,
      button("更新訂單狀態", () => reload(filters, offset), { secondary: true }),
      form([
      field("訂單狀態", "status", { choices: [["", "全部"], ...statuses], value: status }),
      field("取餐日期：從", "date_from", { type: "date", value: date_from }),
      field("取餐日期：到", "date_to", { type: "date", value: date_to }),
    ], "篩選", (data) => {
      checkRange(data.date_from, data.date_to, "取餐日期");
      return reload(data);
    })]),
    ...listing(orders, (order) => element("article", [
      ...orderOverview(order),
      button("查看訂單", () => show(() => orderPage(order.order_id, () => ordersPage(filters, offset)))),
    ])),
    pager(orders.length, offset, (next) => reload(filters, next)),
  ]);
}

function cancelForm(path, afterCancel) {
  return details("取消訂單", form([
    field("取消原因", "reason", { type: "textarea", required: true, maxLength: 200 }),
  ], "確認取消整張訂單", async ({ reason }) => {
    if (!reason.trim()) throw new Error("請填寫取消原因。");
    const result = await api(path, { method: "POST", data: { reason: reason.trim() } });
    message(result.message || "訂單已取消。");
    await afterCancel();
  }));
}

async function orderPage(id, back, mode = "") {
  // mode：""＝消費者本人、"merchant"＝商家人員、"admin"＝平台營運人員（代商家取消）
  const order = await api(`/orders/${id}`);
  const owner = order.user_id === account.user_id && !mode;
  return element("section", [
    button("返回訂單列表", () => show(back), { secondary: true }),
    ...orderOverview(order),
    mode ? element("p", `訂購人：${order.user_name}`) : null,
    element("p", `取餐地址：${order.pickup_address}`),
    owner && order.pickup_code ? element("p", `取餐碼：${order.pickup_code}`, "pickup-code") : null,
    element("h3", "訂單明細"),
    element("ul", order.items.map((item) =>
      element("li", `${item.item_name} × ${item.quantity}｜成交單價 ${money(item.deal_price)}`))),
    element("h3", "狀態紀錄"),
    element("ul", order.history.map((entry) => element("li", [
      element("strong", entry.status),
      element("div", `時間：${dateTime(entry.change_time)}　操作人：${entry.operator}`, "muted"),
      entry.reason ? element("p", `取消原因：${entry.reason}`) : null,
    ])), "order-history"),
    order.status === "待取餐" && (owner || mode) ? cancelForm(
      `${mode ? `/${mode}` : ""}/orders/${id}/cancel`,
      () => show(() => orderPage(id, back, mode), { keepMessage: true }),
    ) : null,
  ]);
}

function tabs(labels, selected, switchTab) {
  const controls = labels.map((label) => {
    const control = button(label, () => switchTab(label), { secondary: true });
    control.setAttribute("aria-pressed", String(label === selected));
    return control;
  });
  return element("div", controls, "row");
}

async function save(path, data, method, label, page) {
  await api(path, { method, data });
  message(label);
  await show(page, { keepMessage: true });
}

function merchantPage() {
  return merchantPanel();
}

async function merchantPanel(selectedPath, filters) {
  const stores = await api("/merchant/stores");
  if (!stores.length) return element("section", [element("h2", "商家管理"), element("p", "目前沒有獲授權的店家。")]);
  if (!stores.some((store) => String(store.store_id) === merchantStore)) merchantStore = String(stores[0].store_id);
  const path = selectedPath ?? `/merchant/stores/${merchantStore}`;
  const chooseStore = field("管理店家", "store_id", {
    choices: stores.map((store) => [store.store_id, `${store.store_name}（${store.status}）`]),
    value: merchantStore,
  });
  chooseStore.addEventListener("change", (event) => {
    merchantStore = event.target.value;
    show(merchantPage);
  });
  const view = merchantTab === "品項" ? await merchantItems(path)
    : merchantTab === "供應批次" ? await merchantBatches(path)
    : merchantTab === "營運摘要" ? await merchantSummary(path, filters) : await merchantOrders(path, filters);
  return element("div", [element("section", [element("h2", "商家管理"), chooseStore,
    tabs(["品項", "供應批次", "訂單", "營運摘要"], merchantTab, (tab) => {
      merchantTab = tab;
      show(merchantPage);
    })]), view], "merchant-layout");
}

async function merchantItems(path) {
  const [items, categories] = await Promise.all([api(`${path}/items`), api("/categories")]);
  function itemForm(item) {
    return form([
      field("品項名稱", "item_name", { value: item?.item_name, required: true, maxLength: 50 }),
      field("分類", "category_id", { choices: asOptions(categories, "category_id", "category_name"),
        value: item?.category_id ?? categories[0]?.category_id, required: true }),
      field("品項說明", "description", { type: "textarea", value: item?.description, required: true, maxLength: 200 }),
      field("保存或食用提醒", "reminder", { value: item?.reminder, required: true, maxLength: 100 }),
      field("照片網址（選填）", "photo", { value: item?.photo, maxLength: 255 }),
      field("狀態", "status", { choices: ["上架", "下架"], value: item?.status ?? "上架" }),
    ], "儲存品項", (data) => save(item ? `/merchant/items/${item.item_id}` : `${path}/items`,
      { ...data, category_id: Number(data.category_id), photo: data.photo || null },
      item ? "PUT" : "POST", "品項已儲存。", merchantPage));
  }
  return element("div", [
    categories.length ? createPanel("新增品項", itemForm()) : element("p", "請先由平台新增餐點分類。"),
    element("h2", "現有品項"),
    ...listing(items, (item) => details([
      element("span", item.item_name, "item-title"),
      element("span", item.category_name, "tag"),
      element("span", item.status, item.status === "上架" ? "tag tag-active" : "tag"),
    ], itemForm(item))),
  ]);
}

async function merchantBatches(path, day = "") {
  const [batches, items] = await Promise.all([
    api(`${path}/batches`, { query: { supply_date: day } }), api(`${path}/items`),
  ]);
  const activeItems = items.filter((item) => item.status === "上架");
  const priceFields = (batch) => [
    field("供應總量", "total_qty", { type: "number", min: batch ? Number(batch.reserved) + Number(batch.completed) : 1,
      required: true, value: batch?.total_qty }),
    field("原價", "unit_price", { type: "number", min: 0, required: true, value: batch?.unit_price }),
    field("臺大價（選填）", "member_price", { type: "number", min: 0, value: batch?.member_price }),
  ];
  const numericPrices = (data) => {
    const prices = { ...data, total_qty: Number(data.total_qty), unit_price: Number(data.unit_price),
      member_price: data.member_price === "" ? null : Number(data.member_price) };
    if (prices.member_price !== null && prices.member_price > prices.unit_price) {
      throw new Error("臺大優惠價不能高於原價。");
    }
    return prices;
  };
  const create = activeItems.length ? createPanel("刊登供應批次", form([
    field("品項", "item_id", { choices: asOptions(activeItems, "item_id", "item_name"),
      value: activeItems[0].item_id, required: true }),
    field("供應日", "supply_date", { type: "date", required: true }),
    field("預訂截止", "order_deadline", { type: "time", required: true }),
    field("取餐開始", "pickup_start", { type: "time", required: true }),
    field("取餐結束", "pickup_end", { type: "time", required: true }),
    ...priceFields(),
  ], "刊登", (data) => {
    if (data.order_deadline > data.pickup_start || data.pickup_start >= data.pickup_end) {
      throw new Error("預訂截止須在取餐開始前或同時，取餐結束須晚於開始。");
    }
    return save(`${path}/batches`, { ...numericPrices(data), item_id: Number(data.item_id) },
      "POST", "批次已刊登。", merchantPage);
  })) : element("p", "先新增並上架品項，才能刊登批次。");
  const list = element("div", listing(batches, (batch) => details(
    `${batch.item_name}｜${pickupTime(batch)}｜${batch.status}`,
    element("p", `${priceText(batch)}｜總量 ${batch.total_qty}｜已預留 ${batch.reserved}｜已取 ${batch.completed}｜剩餘 ${batch.available}`),
    form([...priceFields(batch), field("狀態", "status", { choices: ["開放", "停止"], value: batch.status })],
      "更新批次", (data) => save(`/merchant/batches/${batch.batch_id}`, numericPrices(data),
        "PUT", "批次已更新。", merchantPage)),
  )));
  const panel = element("div", [create, element("section", [element("h2", "查詢既有批次"), form([
    field("供應日（留空顯示今天起）", "supply_date", { type: "date", value: day }),
  ], "查詢批次", async (data) => {
    const next = await merchantBatches(path, data.supply_date);
    panel.replaceWith(next);
  })]), element("h2", "供應批次清單"), list]);
  return panel;
}

async function merchantOrders(path, filters = {}) {
  const { supply_date = "", pickup_start = "", status = "", offset = 0 } = filters;
  const orders = await api(`${path}/orders`, { query: { supply_date, pickup_start, status, limit: PAGE_SIZE, offset } });
  function reload(next = filters, keepMessage = false) {
    return show(() => merchantPanel(path, next), { keepMessage });
  }
  return element("div", [
    element("section", [element("h2", "取餐核銷"), form([
      field("消費者出示的取餐碼", "pickup_code", { required: true, maxLength: 10 }),
    ], "確認取餐", async ({ pickup_code }) => {
      const result = await api(`${path}/pickup`, { method: "POST", data: { pickup_code } });
      message(`訂單 #${result.order_id} 已完成取餐。`);
      await reload(filters, true);
    })]),
    element("section", [element("h2", "店家訂單"),
      element("p", "查詢顧客向目前選取的店家預訂的訂單。", "muted"),
      form([
      field("供應日（預設今天）", "supply_date", { type: "date", value: supply_date }),
      field("取餐開始時間（選填）", "pickup_start", { type: "time", value: pickup_start }),
      field("狀態", "status", { choices: [["", "全部"], ...statuses], value: status }),
    ], "查詢訂單", (data) => reload(data))]),
    ...listing(orders, (order) => element("article", [
      ...orderOverview(order), element("p", `訂購人：${order.user_name}`),
      button("查看明細", () => show(() => orderPage(order.order_id, () => merchantPanel(path, filters), "merchant"))),
    ])),
    pager(orders.length, offset, (next) => reload({ ...filters, offset: next })),
  ]);
}

async function merchantSummary(path, filters = {}) {
  const { date_from = "", date_to = "" } = filters;
  const summary = await api(`${path}/summary`, { query: { date_from, date_to } });
  const numbers = (row) => [row.batches, row.supplied_qty, row.completed_qty, row.pending_qty,
    row.cancelled_qty, row.expired_qty, money(row.revenue)];
  return element("section", [
    element("h2", "營運摘要"),
    element("p", `${summary.date_from} ～ ${summary.date_to}（未指定時為近 7 天）｜份數以訂單明細計算，營收只算已完成`, "muted"),
    form([
      field("供應日：從", "date_from", { type: "date", value: date_from }),
      field("供應日：到", "date_to", { type: "date", value: date_to }),
    ], "查詢摘要", (data) => {
      checkRange(data.date_from, data.date_to, "日期");
      return show(() => merchantPanel(path, data));
    }),
    table(["品項", "批次數", "供應份數", "已完成", "待取餐", "取消", "逾時未取", "營收"],
      summary.items.map((row) => [row.item_name, ...numbers(row)]),
      summary.items.length ? ["合計", ...numbers(summary.total)] : null),
  ]);
}

async function adminPage() {
  const pages = { 店家: adminStores, 分類: adminCategories, 帳號: adminUsers,
    批次: adminBatches, 訂單: adminOrders, 平台概況: adminOverview };
  const view = await pages[adminTab]();
  return element("div", [
    element("section", [element("h2", "平台管理"), tabs(Object.keys(pages), adminTab, (tab) => {
      adminTab = tab;
      show(adminPage);
    })]), view,
  ]);
}

async function adminStores() {
  const stores = await api("/admin/stores");
  function storeForm(store) {
    return form([
      field("店名", "store_name", { value: store?.store_name, required: true, maxLength: 50 }),
      field("聯絡方式", "contact", { type: "tel", value: store?.contact, required: true, maxLength: 20 }),
      field("地址", "address", { value: store?.address, required: true, maxLength: 100 }),
      field("狀態", "status", { choices: ["營運中", "停用"], value: store?.status ?? "營運中" }),
      store ? null : field("第一位商家人員 Email（每家店至少要有一位）", "manager_email",
        { type: "email", required: true, maxLength: 50 }),
    ], "儲存店家", async ({ manager_email, ...data }) => {
      if (store) return save(`/admin/stores/${store.store_id}`, data, "PUT", "店家已儲存。", adminPage);
      const manager = await findUser(manager_email, "商家人員");
      return save("/admin/stores", { ...data, manager_user_id: manager.user_id }, "POST",
        `店家已新增，並授權 ${manager.user_name} 管理。`, adminPage);
    });
  }
  return element("div", [
    details("新增店家", storeForm()),
    ...listing(stores, (store) => element("article", [
      element("h3", `${store.store_name}｜${store.status}`),
      element("p", `${store.address}｜${store.contact}｜${store.manager_count} 位管理人員`),
      details("編輯店家", storeForm(store)),
      button("管理授權", () => show(() => managerPage(store))),
    ])),
  ]);
}

async function managerPage(store, keyword = "") {
  const path = `/admin/stores/${store.store_id}/managers`;
  const [history, users] = await Promise.all([api(path), api("/admin/users", { query: { keyword } })]);
  const reload = () => managerPage(store, keyword);
  const active = new Set(history.filter((row) => row.active).map((row) => row.user_id));
  const eligible = users.filter((user) =>
    user.status === "啟用" && user.roles.includes("商家人員") && !active.has(user.user_id));
  return element("section", [
    button("返回店家列表", () => show(adminPage), { secondary: true }),
    element("h2", `${store.store_name}｜店家授權`),
    form([field("搜尋可授權人員（姓名或 Email）", "keyword", { value: keyword })],
      "搜尋", (data) => show(() => managerPage(store, data.keyword))),
    eligible.length ? form([
      field("商家人員", "user_id", { choices: eligible.map((user) =>
        [user.user_id, `${user.user_name}（${user.email}）`]), value: eligible[0].user_id, required: true }),
    ], "授權管理店家", (data) => save(path, { user_id: Number(data.user_id) }, "POST", "店家授權已新增。", reload))
      : element("p", "沒有符合條件且尚未授權的商家人員。"),
    element("h3", "授權紀錄"),
    ...listing(history, (entry) => element("article", [
      element("p", `${entry.user_name}（${entry.email}）｜${entry.active ? "有效" : "已撤銷"}`),
      element("p", `授權 ${dateTime(entry.granted_at)}${entry.revoked_at ? `｜撤銷 ${dateTime(entry.revoked_at)}` : ""}`),
      entry.active ? form([], "撤銷店家授權", () => save(`${path}/${entry.user_id}/revoke`,
        undefined, "POST", "店家授權已撤銷。", reload)) : null,
    ])),
  ]);
}

async function adminCategories() {
  const categories = await api("/categories");
  function edit(category) {
    return form([field("分類名稱", "category_name", {
      value: category?.category_name, required: true, maxLength: 30,
    })], "儲存分類", (data) => save(category ? `/admin/categories/${category.category_id}` : "/admin/categories",
      data, category ? "PUT" : "POST", "分類已儲存。", adminPage));
  }
  return element("div", [
    createPanel("新增分類", edit()),
    element("h2", "現有分類"),
    ...listing(categories, (category) => details(category.category_name, edit(category))),
  ]);
}

async function adminUsers(keyword = "") {
  const users = await api("/admin/users", { query: { keyword } });
  return element("div", [
    element("section", [form([field("姓名或 Email", "keyword", { value: keyword })], "搜尋帳號",
      (data) => show(() => adminUsers(data.keyword)))]),
    ...listing(users, (user) => element("article", [
      element("h3", user.user_name), element("p", `${user.email}｜${user.status}｜${user.roles.join("、")}`),
      button("管理帳號與角色", () => show(() => userPage(user.user_id, keyword))),
    ])),
  ]);
}

async function userPage(userId, keyword) {
  const path = `/admin/users/${userId}`;
  const [users, history] = await Promise.all([api("/admin/users", { query: { keyword } }), api(`${path}/roles`)]);
  const user = users.find((entry) => entry.user_id === userId);
  const roles = ["消費者", "商家人員", "平台營運人員"];
  const granted = new Set(history.filter((entry) => !entry.revoked_at).map((entry) => entry.role));
  const available = roles.filter((role) => !granted.has(role) &&
    !(role === "商家人員" && granted.has("平台營運人員")) &&
    !(role === "平台營運人員" && granted.has("商家人員")));
  const reload = () => userPage(userId, keyword);
  return element("section", [
    button("返回帳號列表", () => show(() => adminUsers(keyword)), { secondary: true }),
    element("h2", user?.user_name ?? `帳號 #${userId}`), element("p", user?.email),
    user && userId !== account.user_id ? form([
      field("帳號狀態", "status", { choices: ["啟用", "停用"], value: user.status }),
    ], "更新狀態", (data) => save(`${path}/status`, data, "PUT", "帳號狀態已更新。", reload)) : null,
    available.length ? form([field("新增角色", "role", { choices: available, value: available[0] })],
      "授予角色", (data) => save(`${path}/roles`, data, "POST", "角色已授予。", reload)) : null,
    element("h3", "角色歷史"),
    ...listing(history, (entry) => element("article", [
      element("p", `${entry.role}｜授予 ${dateTime(entry.granted_at)}${entry.revoked_at ? `｜撤銷 ${dateTime(entry.revoked_at)}` : ""}`),
      !entry.revoked_at && !(userId === account.user_id && entry.role === "平台營運人員") ?
        form([], "撤銷此角色", () => save(`${path}/roles/revoke`, { role: entry.role },
          "POST", "角色已撤銷。", reload)) : null,
    ])),
  ]);
}

let adminBatchFilters = {};
let adminOrderFilters = {};
let adminOverviewFilters = {};

async function storeChoices() {
  const stores = await api("/admin/stores");
  return [["", "全部店家"], ...asOptions(stores, "store_id", "store_name")];
}

async function adminBatches() {
  const { store_id = "", supply_date = "", status = "" } = adminBatchFilters;
  const [choices, batches] = await Promise.all([storeChoices(),
    api("/admin/batches", { query: { store_id, supply_date, status } })]);
  return element("div", [
    element("section", [
      element("p", "查詢某天的批次（預設今天）。停止後不再接受新預訂，已成立的訂單照常處理。", "muted"),
      form([
        field("店家", "store_id", { choices, value: store_id }),
        field("供應日（預設今天）", "supply_date", { type: "date", value: supply_date }),
        field("狀態", "status", { choices: [["", "全部"], "開放", "停止"], value: status }),
      ], "查詢批次", (data) => {
        adminBatchFilters = data;
        return show(adminPage);
      }),
    ]),
    ...listing(batches, (batch) => element("article", [
      element("h3", `${batch.store_name}｜${batch.item_name}｜${batch.status}`),
      element("p", `${pickupTime(batch)}｜${priceText(batch)}`),
      element("p", `總量 ${batch.total_qty}｜已預留 ${batch.reserved}｜已取 ${batch.completed}｜剩餘 ${batch.available}`),
      form([], batch.status === "開放" ? "停止新預訂" : "重新開放", () => save(
        `/admin/batches/${batch.batch_id}/status`, { status: batch.status === "開放" ? "停止" : "開放" },
        "PUT", "批次狀態已更新。", adminPage)),
    ])),
  ]);
}

async function adminOrders() {
  const { store_id = "", consumer = "", user_id = "", status = "", date_from = "", date_to = "", offset = 0 } =
    adminOrderFilters;
  const [choices, orders] = await Promise.all([storeChoices(), api("/admin/orders",
    { query: { store_id, user_id, status, date_from, date_to, limit: PAGE_SIZE, offset } })]);
  const reload = (filters) => {
    adminOrderFilters = filters;
    return show(adminPage);
  };
  return element("div", [
    element("section", [
      element("p", "沒有指定消費者也沒有指定日期時，只列今天取餐的訂單。待取餐的訂單可代商家取消（取餐結束前）。", "muted"),
      form([
        field("店家", "store_id", { choices, value: store_id }),
        field("消費者 Email（選填）", "consumer", { type: "email", value: consumer }),
        field("狀態", "status", { choices: [["", "全部"], ...statuses], value: status }),
        field("取餐日期：從", "date_from", { type: "date", value: date_from }),
        field("取餐日期：到", "date_to", { type: "date", value: date_to }),
      ], "查詢訂單", async (data) => {
        checkRange(data.date_from, data.date_to, "取餐日期");
        const user = data.consumer ? await findUser(data.consumer) : null;
        return reload({ ...data, user_id: user?.user_id ?? "" });
      }),
    ]),
    ...listing(orders, (order) => element("article", [
      ...orderOverview(order), element("p", `訂購人：${order.user_name}`),
      button("查看明細", () => show(() => orderPage(order.order_id, adminPage, "admin"))),
    ])),
    pager(orders.length, offset, (next) => reload({ ...adminOrderFilters, offset: next })),
  ]);
}

async function adminOverview() {
  const { store_id = "", date_from = "", date_to = "" } = adminOverviewFilters;
  const [choices, overview] = await Promise.all([storeChoices(),
    api("/admin/overview", { query: { store_id, date_from, date_to } })]);
  const numbers = (row) => [row.batches, row.supplied_qty, row.completed_qty, row.orders,
    row.completed_orders, row.cancelled_orders, row.expired_orders, row.pending_orders];
  return element("section", [
    element("p", `${overview.date_from} ～ ${overview.date_to}（未指定時為近 7 天）`, "muted"),
    form([
      field("店家", "store_id", { choices, value: store_id }),
      field("供應日：從", "date_from", { type: "date", value: date_from }),
      field("供應日：到", "date_to", { type: "date", value: date_to }),
    ], "查詢概況", (data) => {
      checkRange(data.date_from, data.date_to, "日期");
      adminOverviewFilters = data;
      return show(adminPage);
    }),
    table(["日期", "店家", "批次", "供應份數", "完成取餐份數", "訂單", "已完成", "取消", "逾時未取", "待取餐"],
      overview.rows.map((row) => [row.supply_date, row.store_name, ...numbers(row)]),
      overview.rows.length ? ["合計", "", ...numbers(overview.total)] : null),
  ]);
}

async function start() {
  if (token) {
    message("正在確認登入狀態…");
    try {
      account = await api("/me");
      return show(homePage());
    } catch (error) {
      resetSession();
      message(error.message, true);
    }
  }
  return show(authPage, { keepMessage: true });
}

start();
