const ERROR_TEXT = {
  invalid: "Telegram could not confirm who you are. Nothing was opened.",
  expired: "That Telegram confirmation is too old. Try again.",
  not_allowed: "This Telegram account is not allowed to open the dashboard.",
  locked: "This page is locked.",
  sheet: "I could not read the Google Sheet just now. Nothing was changed. Try again in a moment.",
  scope: "Choose one person, or both.",
  cards: "Choose Andy or FX."
};

const state = {
  view: "recent",
  scope: "both",
  cards: "mine",
  cycle: 0,
  missingCategory: false,
  editingId: "",
  savedNote: "",
  saveError: "",
  pendingDelete: null,
  deleteError: "",
  deleting: false,
  saving: null,
  loading: false,
  payload: null,
  message: "",
  loggedOut: false,
  botUsername: "",
  loadSeq: 0,
  watching: false,
  watchBound: false,
  watchAbort: null,
  wake: null,
  retryDelay: 15000,
  refreshNote: "",
  evalPeriod: "",
  evalOpenId: "",
  evalOpenText: "",
  evalOpenFull: "",
  evalShowFull: false,
  evalOpenError: "",
  evalOpenDiagnosis: null,
  evalOpenPrompt: "",
  evalShowPrompt: false,
  evalActionError: "",
  evalBusy: "",
  evalOpenGroup: "",
  recentQuery: "",
  categoryFilter: "",
  categoryMenuOpen: false,
  pickedMonth: "",
  pickedYear: "",
  openCardKey: "",
  openMonthKey: "",
  spendChart: "this",
  monthReturnKey: "",
  monthReturnId: "",
  monthNotice: "",
  monthJump: 0,
  expenseText: "",
  expenseReplies: [],
  expenseBusy: false,
  expenseError: ""
};

const app = document.querySelector("#app");
let categoryMenuBound = false;

window.onTelegramAuth = function (user) {
  loginWithWidget(user);
};

window.addEventListener("load", boot);

function openOnSignedInPerson(label) {
  state.scope = label || "both";
}

function telegramInitData() {
  const telegram = window.Telegram && window.Telegram.WebApp;
  return telegram && telegram.initData ? telegram.initData : "";
}

async function boot() {
  const telegram = window.Telegram && window.Telegram.WebApp;
  if (telegram && telegram.ready) {
    telegram.ready();
    if (telegram.expand) telegram.expand();
  }
  try {
    const config = await fetch("/api/config", { credentials: "same-origin" }).then((response) => response.json());
    state.botUsername = config.bot_username || "";
  } catch (error) {
    state.botUsername = "";
  }
  if (!state.loggedOut && telegramInitData()) {
    const result = await postJson("/api/session/webapp", { init_data: telegramInitData() });
    if (result.ok) {
      openOnSignedInPerson(result.label);
      if (await loadDashboard()) watchChanges();
      return;
    }
    state.message = ERROR_TEXT[result.error] || ERROR_TEXT.locked;
    renderLogin();
    return;
  }
  const session = await fetch("/api/session", { credentials: "same-origin" });
  if (session.ok) {
    const body = await session.json().catch(() => ({}));
    openOnSignedInPerson(body.label);
    if (await loadDashboard()) watchChanges();
    return;
  }
  renderLogin();
}

async function loadDashboard(options) {
  const quiet = Boolean(options && options.quiet);
  const force = Boolean(options && options.force);
  const seq = ++state.loadSeq;
  if (!quiet) {
    state.loading = true;
    state.message = "";
    state.refreshNote = "";
    renderLoading();
  }
  try {
    return await applyDashboardLoad(quiet, seq, force);
  } finally {
    if (!quiet) {
      state.loading = false;
      wakeWatch();
    }
  }
}

async function applyDashboardLoad(quiet, seq, force) {
  let response;
  try {
    response = await fetch(dashboardPath(), {
      credentials: "same-origin",
      headers: telegramInitData() && !state.loggedOut ? { "X-Telegram-Init-Data": telegramInitData() } : {}
    });
  } catch (error) {
    if (seq !== state.loadSeq) return true;
    if (quiet && state.payload && !state.loggedOut) {
      state.refreshNote = "Could not refresh. The list on screen is unchanged.";
      keepScroll(() => render());
      return false;
    }
    if (quiet) return false;
    state.payload = null;
    state.message = ERROR_TEXT.sheet;
    renderMessage(state.message);
    return false;
  }
  const body = await response.json().catch(() => ({ ok: false, error: "sheet" }));
  if (seq !== state.loadSeq) return true;
  if (!response.ok) {
    if (response.status === 401) {
      stopWatching();
      state.payload = null;
      state.refreshNote = "";
      state.message = ERROR_TEXT[body.error] || ERROR_TEXT.locked;
      renderLogin();
      return false;
    }
    if (quiet && state.payload && !state.loggedOut) {
      state.refreshNote = "Could not refresh. The list on screen is unchanged.";
      keepScroll(() => render());
      return false;
    }
    if (quiet) return false;
    state.payload = null;
    state.message = ERROR_TEXT[body.error] || ERROR_TEXT.sheet;
    renderMessage(state.message);
    return false;
  }
  if (quiet && !force && !pageIsReady()) return false;
  state.payload = body;
  state.refreshNote = "";
  if (quiet) keepScroll(() => render());
  else render();
  return true;
}

async function loginWithWidget(user) {
  const result = await postJson("/api/session/widget", user);
  if (!result.ok) {
    state.message = ERROR_TEXT[result.error] || ERROR_TEXT.locked;
    renderLogin();
    return;
  }
  state.loggedOut = false;
  openOnSignedInPerson(result.label);
  state.cards = "mine";
  state.cycle = 0;
  state.missingCategory = false;
  state.recentQuery = "";
  state.categoryFilter = "";
  state.categoryMenuOpen = false;
  state.pickedMonth = "";
  state.pickedYear = "";
  state.openCardKey = "";
  state.openMonthKey = "";
  state.monthReturnKey = "";
  state.monthReturnId = "";
  state.monthNotice = "";
  state.monthJump += 1;
  state.editingId = "";
  state.pendingDelete = null;
  state.deleteError = "";
  state.deleting = false;
  state.view = "recent";
  state.saving = null;
  state.saveError = "";
  state.expenseText = "";
  state.expenseReplies = [];
  state.expenseBusy = false;
  state.expenseError = "";
  if (await loadDashboard()) watchChanges();
}

async function logout() {
  state.loadSeq += 1;
  stopWatching();
  await fetch("/api/session/logout", { method: "POST", credentials: "same-origin" });
  state.loggedOut = true;
  state.payload = null;
  state.pendingDelete = null;
  state.deleteError = "";
  state.deleting = false;
  state.saving = null;
  state.saveError = "";
  state.loading = false;
  state.refreshNote = "";
  state.recentQuery = "";
  state.categoryFilter = "";
  state.categoryMenuOpen = false;
  state.pickedMonth = "";
  state.pickedYear = "";
  state.openCardKey = "";
  state.openMonthKey = "";
  state.spendChart = "this";
  state.monthReturnKey = "";
  state.monthReturnId = "";
  state.monthNotice = "";
  state.monthJump += 1;
  state.cycle = 0;
  state.view = "recent";
  state.expenseText = "";
  state.expenseReplies = [];
  state.expenseBusy = false;
  state.expenseError = "";
  state.message = "Logged out. This browser has forgotten you.";
  renderLogin();
}

async function postJson(path, payload) {
  try {
    const response = await fetch(path, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload)
    });
    const body = await response.json();
    return { ok: response.ok && body.ok, error: body.error || "locked", label: body.label || "" };
  } catch (error) {
    return { ok: false, error: "sheet" };
  }
}

function renderLoading() {
  app.replaceChildren();
  const screen = el("div", "login-screen");
  const card = el("section", "login-card");
  card.append(mark(), el("h1", "", "TallyBot"), el("p", "lede", "Reading the sheet..."));
  screen.append(card);
  app.append(screen);
}

function renderMessage(text) {
  app.replaceChildren();
  const screen = el("div", "login-screen");
  const card = el("section", "login-card");
  card.append(mark(), el("h1", "", "TallyBot"), el("p", "notice", text));
  const retry = el("button", "primary", "Try again");
  retry.type = "button";
  retry.addEventListener("click", async () => {
    if (await loadDashboard()) watchChanges();
  });
  card.append(retry);
  screen.append(card);
  app.append(screen);
}

function renderLogin() {
  app.replaceChildren();
  const screen = el("div", "login-screen");
  const card = el("section", "login-card");
  card.append(mark());
  card.append(el("h1", "", "TallyBot"));
  card.append(el("p", "lede", "A private page for the two people who already use the Telegram bot."));
  const notice = el("div", "notice");
  notice.textContent = state.message || "This page is locked until Telegram confirms who you are.";
  card.append(notice);
  if (telegramInitData()) {
    const cont = el("button", "primary", "Continue in Telegram");
    cont.type = "button";
    cont.addEventListener("click", async () => {
      state.loggedOut = false;
      const result = await postJson("/api/session/webapp", { init_data: telegramInitData() });
      if (!result.ok) {
        state.message = ERROR_TEXT[result.error] || ERROR_TEXT.locked;
        renderLogin();
        return;
      }
      openOnSignedInPerson(result.label);
      if (await loadDashboard()) watchChanges();
    });
    card.append(cont);
  }
  const slot = el("div", "widget-slot");
  slot.id = "telegram-login";
  card.append(slot);
  if (!state.botUsername) {
    card.append(el("p", "sub", "Log in with Telegram will show here after the bot has connected. On a phone, use the Dashboard button in the chat."));
  }
  card.append(el("p", "fine", "On a computer, use Log in with Telegram. After it works, this browser remembers you for 30 days. Log out forgets it immediately. On a shared computer, log out when you are done."));
  screen.append(card);
  app.append(screen);
  mountWidget();
}

function mountWidget() {
  if (!state.botUsername) return;
  const slot = document.querySelector("#telegram-login");
  if (!slot) return;
  const script = document.createElement("script");
  script.async = true;
  script.src = "https://telegram.org/js/telegram-widget.js?22";
  script.setAttribute("data-telegram-login", state.botUsername);
  script.setAttribute("data-size", "large");
  script.setAttribute("data-radius", "12");
  script.setAttribute("data-onauth", "onTelegramAuth(user)");
  slot.append(script);
}

function render() {
  const liveExpense = document.querySelector('input[aria-label="Expense text"]');
  const expenseFocused = !!liveExpense && document.activeElement === liveExpense;
  const expenseCaret = expenseFocused ? liveExpense.selectionStart : null;
  const editorFocus = captureEditorFocus();
  app.replaceChildren();
  const shell = el("div");
  shell.append(renderTop());
  const main = el("main");
  const wrap = el("div", "wrap");
  wrap.append(renderExpenseBox());
  if (state.view === "recent") wrap.append(renderRecent());
  else if (state.view === "cards") wrap.append(renderCards());
  else if (state.view === "month") wrap.append(renderMonth());
  else if (state.view === "eval") wrap.append(renderEval());
  else wrap.append(renderRecent());
  main.append(wrap);
  shell.append(main);
  if (state.pendingDelete) shell.append(renderDeletePopup());
  app.append(shell);
  restoreExpenseFocus(expenseFocused, expenseCaret);
  restoreEditorFocus(editorFocus);
  wakeWatch();
}

function restoreExpenseFocus(focused, caret) {
  if (!focused) return;
  const input = document.querySelector('input[aria-label="Expense text"]');
  if (!input) return;
  input.focus();
  const pos = caret == null ? input.value.length : Math.min(caret, input.value.length);
  input.setSelectionRange(pos, pos);
}

function captureEditorFocus() {
  const active = document.activeElement;
  if (!active || !active.closest) return null;
  const article = active.closest("article");
  if (!article || !article.id || !article.querySelector(".edit-box")) return null;
  return { articleId: article.id, label: active.getAttribute("aria-label") || "" };
}

function restoreEditorFocus(saved) {
  if (!saved) return;
  const article = document.getElementById(saved.articleId);
  if (!article) return;
  const box = article.querySelector(".edit-box");
  let target = null;
  if (saved.label) {
    article.querySelectorAll("[aria-label]").forEach((node) => {
      if (!target && node.getAttribute("aria-label") === saved.label && !node.disabled) target = node;
    });
  }
  if (!target) target = box;
  if (!target || !target.focus) return;
  if (target === box) box.tabIndex = -1;
  target.focus({ preventScroll: true });
}

function renderTop() {
  const header = el("header", "top");
  const wrap = el("div", "wrap");
  const row = el("div", "top-row");
  const brand = el("div");
  brand.append(mark());
  brand.append(el("div", "who", "Signed in as " + state.payload.viewer_label));
  const out = el("button", "signout", "Log out");
  out.type = "button";
  out.addEventListener("click", logout);
  row.append(brand, out);
  const nav = el("nav", "nav-row");
  nav.setAttribute("aria-label", "Dashboard sections");
  [
    ["recent", "Transactions"],
    ["cards", "Cards"],
    ["month", "Month"],
    ["eval", "Eval"]
  ].forEach(([id, label]) => {
    const button = el("button", "nav-btn" + (id === "later" ? " later" : ""), label);
    button.type = "button";
    if (state.view === id) button.setAttribute("aria-current", "page");
    button.addEventListener("click", () => {
      if (id !== "cards") state.openCardKey = "";
      if (id !== "month") state.openMonthKey = "";
      if (id !== "recent") state.categoryMenuOpen = false;
      state.monthJump += 1;
      state.monthReturnKey = "";
      state.monthReturnId = "";
      state.monthNotice = "";
      state.view = id;
      render();
    });
    nav.append(button);
  });
  wrap.append(row, nav);
  if (state.refreshNote) wrap.append(el("p", "sub", state.refreshNote));
  header.append(wrap);
  return header;
}

function scopeChip(id, label) {
  const chip = el("button", "chip", label);
  chip.type = "button";
  chip.setAttribute("aria-pressed", String(state.scope === id));
  chip.addEventListener("click", () => {
    if (state.scope === id) return;
    state.scope = id;
    loadDashboard();
  });
  return chip;
}

function renderExpenseBox() {
  const box = el("form", "expense-box");
  box.addEventListener("submit", onExpenseSubmit);
  box.append(el("p", "sub", "Add an expense"));
  const line = el("div", "expense-line");
  const input = document.createElement("input");
  input.type = "text";
  input.value = state.expenseText;
  input.placeholder = "lunch 23.40";
  input.setAttribute("aria-label", "Expense text");
  input.autocomplete = "off";
  input.readOnly = state.expenseBusy;
  input.addEventListener("input", (event) => {
    state.expenseText = event.target.value;
  });
  const send = el("button", "primary");
  send.type = "submit";
  send.setAttribute("aria-label", "Send expense");
  paintSendButton(send);
  line.append(input, send);
  box.append(line);
  if (state.expenseError) box.append(el("p", "expense-error", state.expenseError));
  const replies = el("div", "expense-replies");
  replies.setAttribute("aria-live", "polite");
  state.expenseReplies.forEach((reply, index) => {
    const block = el("div", "expense-reply");
    const head = el("div", "expense-reply-head");
    head.append(el("p", "expense-reply-text", reply.text || ""));
    const close = el("button", "text-btn expense-reply-close", "X");
    close.type = "button";
    close.setAttribute("aria-label", "Dismiss reply");
    close.addEventListener("click", () => {
      state.expenseReplies.splice(index, 1);
      render();
    });
    head.append(close);
    block.append(head);
    const buttons = Array.isArray(reply.buttons) ? reply.buttons : [];
    if (buttons.length) {
      const row = el("div", "expense-buttons");
      buttons.forEach((choice) => {
        if (!choice || !choice.label || !choice.callback) return;
        const button = el("button", "chip", choice.label);
        button.type = "button";
        button.disabled = state.expenseBusy;
        button.addEventListener("click", () => {
          sendExpense({ callback: choice.callback });
        });
        row.append(button);
      });
      block.append(row);
    }
    replies.append(block);
  });
  box.append(replies);
  return box;
}

function onExpenseSubmit(event) {
  event.preventDefault();
  const text = state.expenseText.trim();
  if (!text) {
    state.expenseError = "Type the expense the same way you would in Telegram.";
    state.expenseReplies = [];
    render();
    return;
  }
  sendExpense({ text: text });
}

function paintSendButton(send) {
  send.disabled = state.expenseBusy;
  send.classList.toggle("is-busy", state.expenseBusy);
  send.setAttribute("aria-busy", state.expenseBusy ? "true" : "false");
  send.replaceChildren();
  if (state.expenseBusy) {
    send.append(sendSpinner(), document.createTextNode("Sending..."));
    return;
  }
  send.textContent = "Send";
}

function sendSpinner() {
  const spin = deleteSpinner();
  spin.classList.add("send-spin");
  return spin;
}

function markExpenseBusy() {
  const box = document.querySelector(".expense-box");
  const input = box && box.querySelector('input[aria-label="Expense text"]');
  const send = box && box.querySelector('button[aria-label="Send expense"]');
  if (!box || !input || !send) {
    render();
    return;
  }
  input.readOnly = true;
  paintSendButton(send);
  const error = box.querySelector(".expense-error");
  if (error) error.remove();
}

async function sendExpense(payload) {
  if (state.expenseBusy) return;
  state.expenseBusy = true;
  state.expenseError = "";
  markExpenseBusy();
  const result = await postExpense(payload);
  if (result.status === 401) {
    state.expenseBusy = false;
    stopWatching();
    state.payload = null;
    state.expenseText = "";
    state.expenseReplies = [];
    state.expenseError = "";
    state.message = ERROR_TEXT[result.error] || ERROR_TEXT.locked;
    renderLogin();
    return;
  }
  if (!result.ok) {
    state.expenseBusy = false;
    state.expenseError = expenseErrorText(result.error);
    render();
    return;
  }
  state.expenseReplies = result.replies.length ? result.replies : [{ text: "No reply. Nothing was logged.", buttons: [] }];
  const sentText = Boolean(payload.text);
  await loadDashboard({ quiet: true, force: true });
  if (sentText) state.expenseText = "";
  state.expenseBusy = false;
  render();
  if (sentText) restoreExpenseFocus(true, 0);
}

function expenseErrorText(error) {
  if (error === "unavailable") return "The expense box is not connected yet.";
  if (error === "invalid") return "That message was not sent.";
  return "That expense was not sent. Check Recent before trying again.";
}

async function postExpense(payload) {
  try {
    const headers = { "Content-Type": "application/json" };
    if (telegramInitData() && !state.loggedOut) headers["X-Telegram-Init-Data"] = telegramInitData();
    const response = await fetch("/api/dashboard/expense", {
      method: "POST",
      credentials: "same-origin",
      headers: headers,
      body: JSON.stringify(payload)
    });
    const body = await response.json().catch(() => ({ ok: false, error: "sheet" }));
    return {
      ok: response.ok && body.ok,
      status: response.status,
      error: body.error || "sheet",
      replies: Array.isArray(body.replies) ? body.replies : []
    };
  } catch (error) {
    return { ok: false, status: 0, error: "sheet", replies: [] };
  }
}

function renderRecent() {
  const section = el("section");
  const head = el("div", "page-head recent-head");
  const title = el("div", "tx-title");
  title.append(el("h2", "", "Transactions"));
  const period = selectedTransactionPeriod();
  const tools = el("div", "tx-period");
  tools.append(transactionSelect("Month", monthChoices(), period.month));
  tools.append(transactionSelect("Year", yearChoices(), period.year));
  tools.append(categoryFilterControl());
  tools.append(recentSearchBox());
  title.append(tools);
  head.append(title, personFilterRow());
  section.append(head);
  const list = el("div", "recent-list");
  fillRecentList(list);
  section.append(list);
  return section;
}

function personFilterRow() {
  const filters = el("div", "filters");
  personFilters().forEach((person) => filters.append(scopeChip(person.scope, person.label)));
  filters.append(scopeChip("both", "Both"));
  const missing = el("button", "chip", "No category");
  missing.type = "button";
  missing.setAttribute("aria-pressed", String(state.missingCategory));
  missing.addEventListener("click", () => {
    state.missingCategory = !state.missingCategory;
    if (state.missingCategory) {
      state.categoryFilter = "";
      state.categoryMenuOpen = false;
    }
    loadDashboard();
  });
  filters.append(missing);
  return filters;
}

function recentSearchBox() {
  const label = el("label", "recent-search");
  const input = document.createElement("input");
  input.type = "search";
  input.value = state.recentQuery;
  input.placeholder = "Search shop, category, or amount";
  input.setAttribute("aria-label", "Search transactions");
  input.autocomplete = "off";
  input.spellcheck = false;
  input.addEventListener("input", onRecentSearch);
  input.addEventListener("search", onRecentSearch);
  label.append(input);
  return label;
}

function onRecentSearch(event) {
  state.recentQuery = event.target.value;
  const list = document.querySelector(".recent-list");
  if (list) fillRecentList(list);
}

function transactionSelect(label, choices, value) {
  const select = document.createElement("select");
  select.setAttribute("aria-label", label);
  choices.forEach((choice) => {
    const option = document.createElement("option");
    option.value = choice.value;
    option.textContent = choice.label;
    select.append(option);
  });
  if (value) select.value = value;
  select.addEventListener("change", onTransactionPeriod);
  return select;
}

function onTransactionPeriod(event) {
  const period = selectedTransactionPeriod();
  if (event.target.getAttribute("aria-label") === "Year") state.pickedYear = event.target.value;
  else state.pickedMonth = event.target.value;
  if (!state.pickedYear) state.pickedYear = period.year;
  if (!state.pickedMonth) state.pickedMonth = period.month;
  render();
}

function transactionCatalog() {
  const months = state.payload && state.payload.transaction_months;
  return Array.isArray(months) ? months : [];
}

function currentTransactionPeriod() {
  const current = String((state.payload && state.payload.transaction_current) || "");
  if (/^\d{4}-\d{2}$/.test(current)) return {year: current.slice(0, 4), month: current.slice(5)};
  const first = transactionCatalog()[0];
  return first ? {year: first.year, month: first.month} : {year: "", month: ""};
}

function selectedTransactionPeriod() {
  const current = currentTransactionPeriod();
  const year = state.pickedYear || current.year;
  const month = state.pickedMonth || current.month;
  return {year: year, month: month, id: year && month ? year + "-" + month : ""};
}

function yearChoices() {
  const years = [];
  transactionCatalog().forEach((item) => {
    if (item.year && years.indexOf(item.year) === -1) years.push(item.year);
  });
  const current = currentTransactionPeriod().year;
  if (current && years.indexOf(current) === -1) years.push(current);
  years.sort().reverse();
  return years.map((year) => ({value: year, label: year}));
}

function monthChoices() {
  const labels = {};
  transactionCatalog().forEach((item) => {
    if (item.month) labels[item.month] = item.label || monthName(item.month);
  });
  const current = currentTransactionPeriod().month;
  if (current && !labels[current]) labels[current] = monthName(current);
  return Object.keys(labels).sort().map((month) => ({value: month, label: labels[month]}));
}

function monthName(monthNumber) {
  const names = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
  return names[Number(monthNumber) - 1] || String(monthNumber || "");
}

function categoryNameList(value) {
  if (!Array.isArray(value)) return [];
  return value.map((item) => String(item || "").trim()).filter((item) => item);
}

function categoryNameTaken(names, name) {
  const key = String(name || "").trim().toLowerCase();
  return names.some((item) => item.toLowerCase() === key);
}

function categoryNameOf(row) {
  return String((row && row.category) || "").trim();
}

function categoryLists(choices) {
  const source = choices || {};
  const expense = categoryNameList(source.expense_categories);
  const fixed = categoryNameList(source.fixed_categories).filter((name) => !categoryNameTaken(expense, name));
  const income = categoryNameList(source.income_categories).filter((name) => (
    !categoryNameTaken(expense, name) && !categoryNameTaken(fixed, name)
  ));
  return [
    {name: "Expense", names: expense},
    {name: "Fixed", names: fixed},
    {name: "Income", names: income}
  ];
}

function categoryCount(rows, name) {
  let count = 0;
  (rows || []).forEach((row) => {
    if (!row || row.kind === "card_only") return;
    if (categoryNameOf(row) === name) count += 1;
  });
  return count;
}

function categoryFilterMenu(choices, rows) {
  const known = {};
  const groups = [];
  categoryLists(choices).forEach((group) => {
    const options = group.names.map((name) => {
      known[name] = true;
      return {name: name, count: categoryCount(rows, name), old: false};
    });
    if (options.length) groups.push({name: group.name, options: options});
  });
  const old = [];
  (rows || []).forEach((row) => {
    if (!row || row.kind === "card_only") return;
    const name = categoryNameOf(row);
    if (!name || known[name]) return;
    known[name] = true;
    old.push({name: name, count: categoryCount(rows, name), old: true});
  });
  if (old.length) groups.push({name: "Old", options: old});
  return groups;
}

function categoryOptionText(option) {
  const name = option.old ? option.name + " (old)" : option.name;
  return name + " · " + option.count;
}

function categoryFilterButtonText(groups, filter) {
  if (!filter) return "All categories";
  let old = false;
  groups.forEach((group) => {
    group.options.forEach((option) => {
      if (option.name === filter && option.old) old = true;
    });
  });
  return old ? filter + " (old)" : filter;
}

function categoryRowMatches(row, filter) {
  if (!filter) return true;
  if (!row || row.kind === "card_only") return false;
  return categoryNameOf(row) === filter;
}

function categoryRowKept(row, filter, editingId) {
  if (!filter) return true;
  if (!row || row.kind === "card_only") return false;
  if (categoryNameOf(row) === filter) return true;
  return Boolean(editingId) && row.id === editingId;
}

function categoryCents(amount) {
  const raw = String(amount == null ? "0" : amount).replace(/[$,]/g, "").trim();
  if (!raw) return 0;
  const negative = raw.startsWith("-");
  const parts = raw.replace("-", "").split(".");
  if (!/^\d+$/.test(parts[0] || "0")) return 0;
  const whole = Number(parts[0] || "0");
  const frac = ((parts[1] || "") + "00").slice(0, 2);
  if (!/^\d\d$/.test(frac)) return 0;
  const cents = whole * 100 + Number(frac);
  return negative ? -cents : cents;
}

function centsToAmount(cents) {
  const negative = cents < 0;
  const abs = Math.abs(cents);
  const whole = String(Math.floor(abs / 100));
  const frac = String(abs % 100).padStart(2, "0");
  return (negative ? "-" : "") + whole + "." + frac;
}

function categoryTotals(rows) {
  let spending = 0;
  let income = 0;
  let spendingCount = 0;
  let incomeCount = 0;
  (rows || []).forEach((row) => {
    const cents = categoryCents(row.amount);
    if (row.kind === "income") {
      income += cents;
      incomeCount += 1;
    } else {
      spending += cents;
      spendingCount += 1;
    }
  });
  return {
    count: spendingCount + incomeCount,
    spending: spending,
    income: income,
    spendingCount: spendingCount,
    incomeCount: incomeCount,
    mixed: spendingCount > 0 && incomeCount > 0
  };
}

function categorySummaryText(name, totals, monthLabel) {
  const noun = totals.count === 1 ? "transaction" : "transactions";
  const head = name + " · " + totals.count + " " + noun + " · " + monthLabel;
  if (totals.mixed) {
    return head + " · Spending " + money(centsToAmount(totals.spending)) + " · Income " + money(centsToAmount(totals.income));
  }
  const cents = totals.incomeCount > 0 ? totals.income : totals.spending;
  return head + " · " + money(centsToAmount(cents));
}

function categoryEmptyCopy(name, query, monthLabel) {
  if (query) return "No " + name + " transactions match that search.";
  return "No " + name + " transactions in " + monthLabel + ".";
}

function categoryMonthLabel(period) {
  const month = monthName(period && period.month);
  const year = period && period.year ? String(period.year) : "";
  return (month + " " + year).trim();
}

function categorySummaryRows(rows, filter, query) {
  return (rows || []).filter((row) => categoryRowMatches(row, filter) && recentRowMatches(row, query));
}

function fillRecentList(list) {
  list.replaceChildren();
  const recent = state.payload && state.payload.recent ? state.payload.recent : [];
  const period = selectedTransactionPeriod();
  const inMonth = period.id
    ? recent.filter((row) => String(row.date || "").slice(0, 7) === period.id)
    : [];
  const filter = state.categoryFilter;
  const query = recentQueryText();
  if (filter) list.append(categorySummary(inMonth, filter, query, period));
  const rows = inMonth.filter((row) => recentRowMatches(row, query) && categoryRowKept(row, filter, state.editingId));
  if (!rows.length) {
    list.append(recentEmpty(inMonth, filter, query, period));
    return;
  }
  rows.forEach((row) => list.append(renderTransaction(row)));
}

function recentEmpty(inMonth, filter, query, period) {
  if (filter) return categoryEmptyLine(categoryEmptyCopy(filter, query, categoryMonthLabel(period)));
  if (!inMonth.length) {
    const available = transactionCatalog().some((item) => item.id === period.id);
    const empty = state.missingCategory && available && !query
      ? "No rows are missing a category."
      : "No transactions found";
    return el("p", "empty", empty);
  }
  return el("p", "empty", "No rows match that search.");
}

function categoryEmptyLine(copy) {
  const line = el("p", "empty");
  line.append(document.createTextNode(copy + " "));
  const clear = document.createElement("a");
  clear.className = "text-btn";
  clear.href = "#transactions";
  clear.textContent = "Clear";
  clear.addEventListener("click", (event) => {
    event.preventDefault();
    clearCategoryFilter();
  });
  line.append(clear);
  return line;
}

function categorySummary(rows, filter, query, period) {
  const totals = categoryTotals(categorySummaryRows(rows, filter, query));
  const bar = el("div", "category-summary");
  bar.setAttribute("role", "status");
  bar.append(el("p", "category-summary-text", categorySummaryText(filter, totals, categoryMonthLabel(period))));
  const clear = el("button", "text-btn", "Clear");
  clear.type = "button";
  clear.addEventListener("click", () => clearCategoryFilter());
  bar.append(clear);
  return bar;
}

function clearCategoryFilter() {
  state.categoryFilter = "";
  state.categoryMenuOpen = false;
  render();
}

function pickCategoryFilter(name) {
  const next = name || "";
  const reload = Boolean(next) && state.missingCategory;
  state.categoryFilter = next;
  state.categoryMenuOpen = false;
  if (reload) state.missingCategory = false;
  if (reload) {
    loadDashboard();
    return;
  }
  render();
}

function categoryCountRows() {
  const recent = state.payload && state.payload.recent ? state.payload.recent : [];
  const period = selectedTransactionPeriod();
  if (!period.id) return [];
  return recent.filter((row) => String(row.date || "").slice(0, 7) === period.id);
}

function bindCategoryMenu() {
  if (categoryMenuBound) return;
  categoryMenuBound = true;
  document.addEventListener("click", () => {
    if (!state.categoryMenuOpen) return;
    state.categoryMenuOpen = false;
    render();
  });
}

function categoryFilterControl() {
  bindCategoryMenu();
  const rows = categoryCountRows();
  const choices = (state.payload && state.payload.edit_choices) || {};
  const groups = categoryFilterMenu(choices, rows);
  const wrap = el("div", "category-filter");
  const button = el("button", state.categoryFilter ? "category-filter-btn category-on" : "category-filter-btn");
  button.type = "button";
  button.setAttribute("aria-label", "Transaction category");
  button.setAttribute("aria-haspopup", "listbox");
  button.setAttribute("aria-expanded", String(state.categoryMenuOpen));
  button.textContent = categoryFilterButtonText(groups, state.categoryFilter);
  button.addEventListener("click", (event) => {
    event.stopPropagation();
    state.categoryMenuOpen = !state.categoryMenuOpen;
    render();
  });
  wrap.append(button);
  if (state.categoryMenuOpen) wrap.append(categoryFilterPopup(groups));
  return wrap;
}

function categoryFilterPopup(groups) {
  const menu = el("div", "category-menu");
  menu.setAttribute("role", "listbox");
  menu.setAttribute("aria-label", "Transaction categories");
  menu.append(categoryOptionButton("", "All categories", state.categoryFilter === ""));
  groups.forEach((group) => {
    const block = el("div", "category-group");
    block.setAttribute("role", "group");
    block.setAttribute("aria-label", group.name);
    block.append(el("p", "group-label", group.name));
    group.options.forEach((option) => {
      const button = categoryOptionButton(option.name, categoryOptionText(option), option.name === state.categoryFilter);
      if (option.count === 0) button.classList.add("category-zero");
      block.append(button);
    });
    menu.append(block);
  });
  return menu;
}

function categoryOptionButton(name, label, selected) {
  const button = el("button", "category-option", label);
  button.type = "button";
  button.setAttribute("role", "option");
  button.setAttribute("aria-selected", String(selected));
  button.addEventListener("click", (event) => {
    event.stopPropagation();
    pickCategoryFilter(name);
  });
  return button;
}

function recentQueryText() {
  return state.recentQuery.trim().toLowerCase();
}

function recentRowMatches(row, query) {
  if (!query) return true;
  const shop = String(row.description || "No description").toLowerCase();
  const category = categoryLabel(row).toLowerCase();
  const shown = money(row.amount).toLowerCase();
  const raw = String(row.amount == null ? "" : row.amount).toLowerCase();
  if (shop.includes(query) || category.includes(query) || shown.includes(query) || raw.includes(query)) return true;
  const compact = query.replace(/[$,]/g, "");
  if (!compact || compact === query) return false;
  return shown.replace(/[$,]/g, "").includes(compact) || raw.replace(/[$,]/g, "").includes(compact);
}

function renderTransaction(row) {
  const pending = expenseCategoryIsBlank(row);
  const article = el("article", pending ? "tx needs-category" : "tx");
  if (row.id) article.id = "tx-" + row.id;
  const line = el("div", "tx-line");
  const shop = el("div", "tx-shop");
  shop.append(el("div", "merchant", row.description || "No description"));
  shop.append(el("div", "tx-date", prettyDate(row.date)));
  const mark = messageMark(row);
  if (mark) shop.append(mark);
  const category = el("div", "tx-category");
  const tag = el("span", pending ? "tag needs-category" : "tag", categoryLabel(row));
  category.append(tag);
  const logged = el("div", "tx-logged", "Logged by " + displayLoggedBy(row.logged_by));
  const moneySide = el("div", "tx-money");
  moneySide.append(el("div", "amount", money(row.amount)));
  if (row.kind === "income") moneySide.append(el("div", "tx-card", "No card · income is household"));
  else moneySide.append(el("div", "tx-card", cardLine(row)));
  line.append(shop, category, logged, moneySide);
  article.append(line);
  const actions = el("div", "tx-actions");
  actions.append(deleteButton(row));
  const open = state.editingId === row.id;
  if (open) actions.append(closeFixButton());
  const fix = el("button", "text-btn", open ? "Save" : "Fix tagging");
  fix.type = "button";
  fix.setAttribute("aria-expanded", String(open));
  if (open && state.saving && state.saving.id === row.id) fix.disabled = true;
  fix.addEventListener("click", () => {
    if (!open) {
      state.editingId = row.id;
      state.savedNote = "";
      state.saveError = "";
      render();
      return;
    }
    if (state.saving && state.saving.id === row.id) return;
    const article = fix.closest("article");
    const titleInput = article.querySelector('input[aria-label="Title"]');
    const title = finishedTitle(titleInput, row);
    const amount = finishedAmount(article.querySelector('input[aria-label="Amount"]'), row);
    if (titleInput) {
      const typed = titleInput.value.trim();
      if (!typed) {
        state.savedNote = "Type a title. An empty title was not saved.";
        state.saveError = "";
        render();
        return;
      }
      if (typed.length > 80) {
        state.savedNote = "A title can be 80 characters at most. Nothing was saved.";
        state.saveError = "";
        render();
        return;
      }
    }
    if (title) {
      saveEdit(row, "title", title, "", true);
      return;
    }
    if (amount) {
      saveEdit(row, "amount", amount, "", true);
      return;
    }
    state.editingId = "";
    state.savedNote = "";
    state.saveError = "";
    render();
  });
  actions.append(fix);
  article.append(actions);
  if (open) article.append(renderEditor(row));
  return article;
}

function closeFixButton() {
  const close = el("button", "text-btn", "X");
  close.type = "button";
  close.setAttribute("aria-label", "Close");
  if (state.saving && state.saving.id === state.editingId) close.disabled = true;
  close.addEventListener("mousedown", (event) => {
    // Keep the amount field from blurring, which would save it.
    event.preventDefault();
  });
  close.addEventListener("click", () => {
    if (state.saving && state.saving.id === state.editingId) return;
    state.editingId = "";
    state.savedNote = "";
    state.saveError = "";
    render();
  });
  return close;
}

function deleteButton(row) {
  const button = el("button", "text-btn danger-text", "Delete");
  button.type = "button";
  button.setAttribute("aria-label", "Delete " + (row.description || "this row"));
  button.addEventListener("click", () => askDelete(row));
  return button;
}

function deleteSpinner() {
  const spin = el("div", "delete-spin");
  spin.setAttribute("aria-hidden", "true");
  return spin;
}

function askDelete(row) {
  if (state.deleting) return;
  state.pendingDelete = {
    id: row.id,
    source: row.source,
    shop: row.description || "No description",
    amount: row.amount,
    date: row.date
  };
  state.deleteError = "";
  state.deleting = false;
  render();
}

function cancelDelete() {
  if (state.deleting) return;
  state.pendingDelete = null;
  state.deleteError = "";
  render();
}

function renderDeletePopup() {
  const pending = state.pendingDelete;
  const back = el("div", "modal-back");
  const dialog = el("div", "modal");
  dialog.setAttribute("role", "dialog");
  dialog.setAttribute("aria-modal", "true");
  dialog.setAttribute("aria-labelledby", "delete-title");
  if (state.deleting) dialog.setAttribute("aria-busy", "true");
  const title = el("h3", "", "Delete this row?");
  title.id = "delete-title";
  dialog.append(title);
  dialog.append(el("div", "modal-shop", pending.shop));
  dialog.append(el("div", "modal-amount", money(pending.amount)));
  dialog.append(el("div", "modal-date", prettyDate(pending.date)));
  if (state.deleteError) dialog.append(el("p", "banner", state.deleteError));
  const actions = el("div", "modal-actions");
  const cancel = el("button", "text-btn", "Cancel");
  cancel.type = "button";
  cancel.addEventListener("click", cancelDelete);
  actions.append(cancel);
  if (state.deleting) {
    actions.append(deleteSpinner());
  } else {
    const confirm = el("button", "primary danger", "Delete");
    confirm.type = "button";
    confirm.addEventListener("click", confirmDelete);
    actions.append(confirm);
  }
  dialog.append(actions);
  back.addEventListener("click", (event) => {
    if (event.target === back) cancelDelete();
  });
  dialog.addEventListener("keydown", (event) => {
    if (event.key === "Escape") cancelDelete();
  });
  back.append(dialog);
  return back;
}

async function confirmDelete() {
  const pending = state.pendingDelete;
  if (!pending || state.deleting) return;
  const seq = ++state.loadSeq;
  state.deleting = true;
  state.deleteError = "";
  render();
  const headers = { "Content-Type": "application/json" };
  if (telegramInitData() && !state.loggedOut) headers["X-Telegram-Init-Data"] = telegramInitData();
  try {
    const response = await fetch("/api/dashboard/delete", {
      method: "POST",
      credentials: "same-origin",
      headers: headers,
      body: JSON.stringify({
        id: pending.id,
        source: pending.source,
        confirm: true,
        scope: state.scope,
        cards: state.cards,
        cycle: state.cycle,
        missing: state.missingCategory
      })
    });
    const body = await response.json().catch(() => ({ ok: false }));
    if (seq !== state.loadSeq) {
      state.deleting = false;
      return;
    }
    if (!response.ok || !body.ok) {
      state.deleting = false;
      state.deleteError = body.message || "I could not delete that row just now. It is still there.";
      render();
      return;
    }
    state.payload = body;
    state.pendingDelete = null;
    state.deleting = false;
    state.deleteError = "";
    if (state.editingId === pending.id) {
      state.editingId = "";
      state.savedNote = "";
    }
    render();
  } catch (error) {
    if (seq !== state.loadSeq) {
      state.deleting = false;
      return;
    }
    state.deleting = false;
    state.deleteError = "I could not delete that row just now. It is still there.";
    render();
  }
}

function renderEditor(row) {
  const box = el("div", "edit-box");
  if (rowSaving(row)) {
    box.setAttribute("aria-busy", "true");
    box.tabIndex = -1;
  }
  const back = backToMonthButton(row);
  if (back) box.append(back);
  const fields = fieldsFor(row);
  if (fields.indexOf("title") !== -1) box.append(editTitle(row));
  if (row.kind === "card_only") {
    const wrap = el("span", "edit-control");
    wrap.append(claimButton(row, "Add a category - not claimable", "expense"));
    box.append(editField("Category", wrap));
  } else if (fields.indexOf("category") !== -1) {
    box.append(categoryEditor(row));
  }
  if (fields.indexOf("amount") !== -1) box.append(editAmount(row));
  if (fields.indexOf("card") !== -1) box.append(editCard(row));
  if (fields.indexOf("channel") !== -1) {
    const channel = editChannel(row);
    if (channel) box.append(channel);
  }
  if (state.saveError) box.append(el("p", "save-error", state.saveError));
  else if (state.savedNote) box.append(el("p", "saved-note", state.savedNote));
  return box;
}

function fieldsFor(row) {
  if (row.kind === "card_only") return ["title", "amount", "card", "channel"];
  if (row.kind === "income" || row.kind === "fixed") return ["title", "category", "amount"];
  return ["title", "category", "amount", "card", "channel"];
}

function categoryEditor(row) {
  const current = pendingField(row, "category", row.category);
  const select = buildSelect("Category", categoryChoices(row), current, (value) => {
    if (value !== row.category) saveEdit(row, "category", value);
  });
  lockControl(select, row);
  if (row.kind !== "expense") return editField("Category", markSaving(row, "category", select));
  if (!expenseHasCard(row)) {
    const field = el("div", "");
    field.append(editField("Category", markSaving(row, "category", select)));
    field.append(el("p", "claim-note", claimNote(row)));
    return field;
  }
  const wrap = el("span", "edit-control");
  wrap.append(select, claimButton(row, "Claim", "claim"));
  const saving = rowSaving(row);
  if (saving && saving.field === "category") wrap.append(savingMark());
  return editField("Category", wrap);
}

function backToMonthButton(row) {
  if (!state.monthReturnKey || state.editingId !== row.id || state.monthReturnId !== row.id) return null;
  const back = el("button", "text-btn", "Back to Month");
  back.type = "button";
  back.addEventListener("click", () => {
    state.view = "month";
    state.openMonthKey = state.monthReturnKey;
    state.editingId = "";
    state.savedNote = "";
    state.saveError = "";
    render();
  });
  return back;
}

function claimButton(row, label, direction) {
  const saving = state.saving;
  if (saving && saving.id === row.id && saving.field === "claim") return deleteSpinner();
  const button = el("button", "text-btn", label);
  button.type = "button";
  if (saving && saving.id === row.id) button.disabled = true;
  button.addEventListener("click", () => {
    if (state.saving && state.saving.id === row.id) return;
    saveEdit(row, "claim", direction);
  });
  return button;
}

function expenseHasCard(row) {
  if (!row.payment_method) return false;
  const choices = (state.payload && state.payload.edit_choices) || {};
  const cards = choices.cards || [];
  const owner = row.payment_owner || row.logged_by;
  return cards.some((card) => (
    card.credit_card
    && sameText(card.name, row.payment_method)
    && sameText(card.owner, owner)
  ));
}

function claimNote(row) {
  const choices = (state.payload && state.payload.edit_choices) || {};
  if (row.payment_method && choices.cards_loaded === false) {
    return "I could not read the card list just now. Nothing was changed.";
  }
  return "This purchase has no card, so it cannot be a claim.";
}

function sameText(left, right) {
  return String(left || "").trim().toLowerCase() === String(right || "").trim().toLowerCase();
}

function categoryChoices(row) {
  const choices = state.payload.edit_choices || {};
  if (row.kind === "fixed") return choices.fixed_categories || [];
  if (row.kind === "income" || row.kind === "expense") {
    const base = choices.category_picker && choices.category_picker.length
      ? choices.category_picker.slice()
      : (choices.expense_categories || []).concat(choices.income_categories || []);
    if (row.kind !== "expense") return base;
    const seen = {};
    base.forEach((name) => {
      seen[String(name).toLowerCase()] = true;
    });
    const fixed = (choices.fixed_categories || []).filter((name) => !seen[String(name).toLowerCase()]);
    if (!fixed.length) return base;
    return base.concat([{ group: "Fixed", items: fixed }]);
  }
  return choices.expense_categories || [];
}

function editCard(row) {
  const cards = (state.payload.edit_choices && state.payload.edit_choices.cards) || [];
  const saving = rowSaving(row);
  const current = saving && saving.field === "card"
    ? cardKey(saving.owner, saving.value)
    : cardKey(row.payment_owner, row.payment_method);
  const select = buildSelect("Card", cards.map((card) => ({
    value: cardKey(card.owner, card.name),
    label: card.owner + " · " + card.name
  })), current, (value) => {
    const picked = cards.find((card) => cardKey(card.owner, card.name) === value);
    if (!picked || (picked.name === row.payment_method && picked.owner === row.payment_owner)) return;
    saveEdit(row, "card", picked.name, picked.owner);
  });
  lockControl(select, row);
  return editField("Card", markSaving(row, "card", select));
}

function editChannel(row) {
  const cards = (state.payload.edit_choices && state.payload.edit_choices.cards) || [];
  const card = cards.find((item) => item.name === row.payment_method && item.owner === row.payment_owner);
  const channels = card ? card.channels : [];
  if (!channels.length) return null;
  if (channels.length === 1) return editField("Channel", el("span", "", channels[0]));
  const current = pendingField(row, "channel", row.payment_channel);
  const select = buildSelect("Channel", channels, current, (value) => {
    if (value && value !== row.payment_channel) saveEdit(row, "channel", value);
  });
  lockControl(select, row);
  return editField("Channel", markSaving(row, "channel", select));
}

function titleHint(row) {
  const method = String(row.payment_method || "").trim();
  if (method.toLowerCase() === "paynow") return "PayNow transfer";
  if (method) return method + " payment";
  return "Title";
}

function editTitle(row) {
  const input = document.createElement("input");
  input.type = "text";
  input.maxLength = 80;
  const currentTitle = String(row.description || "").trim();
  input.value = pendingField(row, "title", currentTitle);
  lockControl(input, row);
  input.placeholder = currentTitle ? "Title" : titleHint(row);
  input.setAttribute("aria-label", "Title");
  const commit = () => {
    const cleaned = input.value.trim();
    const current = String(row.description || "").trim();
    if (cleaned === current) return;
    if (!cleaned) {
      state.savedNote = "Type a title. An empty title was not saved.";
      state.saveError = "";
      render();
      return;
    }
    if (cleaned.length > 80) {
      state.savedNote = "A title can be 80 characters at most. Nothing was saved.";
      state.saveError = "";
      render();
      return;
    }
    saveEdit(row, "title", cleaned);
  };
  input.addEventListener("change", commit);
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      input.blur();
    }
  });
  return editField("Title", markSaving(row, "title", input));
}

function editAmount(row) {
  const input = document.createElement("input");
  input.type = "text";
  input.inputMode = "decimal";
  input.value = pendingField(row, "amount", row.amount);
  lockControl(input, row);
  input.setAttribute("aria-label", "Amount");
  const commit = () => {
    const cleaned = input.value.trim().replace(/[$,]/g, "");
    if (cleaned === String(row.amount) || Number(cleaned).toFixed(2) === Number(row.amount).toFixed(2)) return;
    if (!/^\d+(?:\.\d{1,2})?$/.test(cleaned) || Number(cleaned) <= 0) {
      state.savedNote = "Finish the amount, such as 23.20. Nothing was saved yet.";
      state.saveError = "";
      render();
      return;
    }
    saveEdit(row, "amount", cleaned);
  };
  input.addEventListener("change", commit);
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      input.blur();
    }
  });
  return editField("Amount", markSaving(row, "amount", input));
}

function choiceItem(choice) {
  return typeof choice === "string" ? { value: choice, label: choice } : choice;
}

function appendOptions(parent, items, current) {
  items.forEach((item) => {
    const option = document.createElement("option");
    option.value = item.value;
    option.textContent = item.label;
    if (item.value === current) option.selected = true;
    parent.append(option);
  });
}

function buildSelect(label, choices, current, onPick) {
  const select = document.createElement("select");
  select.setAttribute("aria-label", label);
  const items = [];
  const groups = [];
  choices.forEach((choice) => {
    if (choice && typeof choice === "object" && Object.prototype.hasOwnProperty.call(choice, "group")) {
      groups.push(choice);
      return;
    }
    items.push(choiceItem(choice));
  });
  const values = items.map((item) => item.value);
  groups.forEach((group) => {
    (group.items || []).forEach((item) => values.push(choiceItem(item).value));
  });
  if (!values.some((value) => value === current)) {
    const blank = document.createElement("option");
    blank.value = "";
    blank.textContent = "Choose";
    blank.selected = true;
    select.append(blank);
  }
  appendOptions(select, items, current);
  groups.forEach((group) => {
    const optgroup = document.createElement("optgroup");
    optgroup.label = group.group;
    appendOptions(optgroup, (group.items || []).map(choiceItem), current);
    select.append(optgroup);
  });
  select.addEventListener("change", () => {
    if (select.value) onPick(select.value);
  });
  return select;
}

function editField(label, control) {
  const field = el("div", "edit-row");
  field.append(el("span", "", label), control);
  return field;
}

function cardKey(owner, name) {
  return (owner || "") + "\n" + (name || "");
}

function rowSaving(row) {
  if (!state.saving || state.saving.id !== row.id) return null;
  return state.saving;
}

function pendingField(row, field, saved) {
  const saving = rowSaving(row);
  if (saving && saving.field === field) return saving.value;
  return saved;
}

function lockControl(control, row) {
  if (rowSaving(row)) control.disabled = true;
  return control;
}

function savingMark() {
  const mark = el("span", "saving-mark");
  mark.setAttribute("aria-busy", "true");
  mark.append(sendSpinner(), document.createTextNode("Saving..."));
  return mark;
}

function markSaving(row, field, control) {
  const saving = rowSaving(row);
  if (!saving || saving.field !== field) return control;
  const wrap = el("span", "edit-control");
  wrap.append(control, savingMark());
  return wrap;
}

async function saveEdit(row, field, value, owner, closeOnSuccess) {
  if (state.saving && state.saving.id === row.id) return;
  const seq = ++state.loadSeq;
  state.saving = {
    id: row.id,
    field: field,
    value: value,
    owner: owner || "",
    closeOnSuccess: Boolean(closeOnSuccess),
    seq: seq
  };
  state.savedNote = "";
  state.saveError = "";
  keepScroll(() => render());
  const payload = {
    id: row.id,
    source: row.source,
    field: field,
    value: value,
    scope: state.scope,
    cards: state.cards,
    cycle: state.cycle,
    missing: state.missingCategory
  };
  if (owner) payload.owner = owner;
  const headers = { "Content-Type": "application/json" };
  if (telegramInitData() && !state.loggedOut) headers["X-Telegram-Init-Data"] = telegramInitData();
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), 30000);
  try {
    const response = await fetch("/api/dashboard/edit", {
      method: "POST",
      credentials: "same-origin",
      headers: headers,
      body: JSON.stringify(payload),
      signal: controller.signal
    });
    const body = await response.json().catch(() => ({ ok: false }));
    if (seq !== state.loadSeq) return;
    const close = state.saving && state.saving.closeOnSuccess;
    state.saving = null;
    if (!response.ok || !body.ok) {
      state.savedNote = "";
      state.saveError = body.message || ERROR_TEXT.sheet;
      keepScroll(() => render());
      return;
    }
    state.payload = body;
    state.saveError = "";
    state.savedNote = close ? "" : (body.message || "Saved.");
    if (close && state.editingId === row.id) state.editingId = "";
    keepScroll(() => render());
  } catch (error) {
    if (seq !== state.loadSeq) return;
    state.saving = null;
    state.savedNote = "";
    state.saveError = error && error.name === "AbortError"
      ? "That save took too long. Refresh to check whether it saved."
      : ERROR_TEXT.sheet;
    keepScroll(() => render());
  } finally {
    window.clearTimeout(timer);
    if (state.saving && state.saving.seq === seq) {
      state.saving = null;
      keepScroll(() => render());
    }
    wakeWatch();
  }
}

function renderCards() {
  const section = el("section");
  const cards = state.payload.cards;
  const head = el("div", "page-head");
  head.append(el("h2", "", cards.title || "Card summary"));
  const filters = el("div", "filters");
  filters.append(cycleChip(0, "Current"), cycleChip(-1, "Previous"));
  const people = personFilters();
  if (people.length > 1) {
    people.forEach((person) => {
      const chip = el("button", "chip", person.label);
      chip.type = "button";
      chip.setAttribute("aria-pressed", String(cardsPersonPressed(person)));
      chip.addEventListener("click", () => {
        if (cardsPersonPressed(person)) return;
        state.openCardKey = "";
        state.cards = person.scope;
        loadDashboard();
      });
      filters.append(chip);
    });
  }
  head.append(filters);
  section.append(head);
  const totals = renderPersonTotals();
  if (totals) section.append(totals);
  if (cards.error) section.append(el("p", "banner", cards.error));
  section.append(el("p", "group-label", "Capped"));
  if (!cards.capped.length) section.append(el("p", "sub", "No capped cards."));
  else section.append(cardGrid(cards.capped));
  section.append(el("p", "group-label", "Uncapped"));
  if (!cards.uncapped.length) section.append(el("p", "sub", "No uncapped cards. A card with no limit still shows here when one exists."));
  else section.append(cardGrid(cards.uncapped));
  return section;
}

function cycleChip(offset, label) {
  const chip = el("button", "chip", label);
  chip.type = "button";
  chip.setAttribute("aria-pressed", String(state.cycle === offset));
  chip.addEventListener("click", () => {
    if (state.cycle === offset) return;
    state.cycle = offset;
    state.openCardKey = "";
    loadDashboard();
  });
  return chip;
}

function renderPersonTotals() {
  const totals = visiblePersonTotals();
  if (!totals.length) return null;
  const line = el("div", "person-totals");
  totals.forEach((person) => {
    const item = el("p", "person-total");
    item.append(el("span", "", person.label), el("strong", "", money(person.spent)));
    line.append(item);
  });
  return line;
}

function visiblePersonTotals() {
  const totals = state.payload && state.payload.person_totals;
  if (!Array.isArray(totals) || !totals.length) return [];
  const people = personFilters();
  if (people.length <= 1) {
    if (people.length === 1) {
      const matched = totals.filter((total) => sameCardsPerson(people[0], total));
      if (matched.length) return matched;
    }
    return totals;
  }
  const selected = people.filter((person) => cardsPersonPressed(person));
  return totals.filter((total) => selected.some((person) => sameCardsPerson(person, total)));
}

function sameCardsPerson(person, total) {
  if (person.scope && total.scope) return person.scope === total.scope;
  return person.label === total.label;
}

function cardGrid(cards) {
  const grid = el("div", "card-grid");
  cards.forEach((card) => grid.append(renderCard(card)));
  return grid;
}

function renderCard(card) {
  const open = cardIsOpen(card);
  const article = el("article", open ? "money-card open" : "money-card");
  const toggle = el("button", "card-toggle");
  toggle.type = "button";
  toggle.setAttribute("aria-label", card.name);
  toggle.setAttribute("aria-expanded", String(open));
  const header = el("header");
  header.append(el("h3", "", card.name));
  if (!card.limits.length) header.append(el("strong", "", "No cap"));
  toggle.append(header);
  toggle.append(el("div", "sub", prettyDate(card.period_start) + " to " + prettyDate(card.period_end)));
  if (!card.limits.length) {
    toggle.append(el("div", "uncapped-spent", money(card.spent) + " this period"));
    toggle.append(el("div", "sub", "No spending limit"));
  } else {
    card.limits.forEach((limit) => {
      const block = el("div", "limit-block");
      const title = el("div", "tx-top");
      title.append(el("span", "", limit.label));
      title.append(el("strong", "", limit.percent_label + "%"));
      const bar = el("div", "bar");
      const fill = el("span", "fill-" + limit.band);
      const width = Math.min(Number(limit.percent) || 0, 100);
      fill.style.width = width + "%";
      bar.append(fill);
      block.append(title, bar);
      block.append(el("div", "", money(limit.spent) + " of " + money(limit.limit)));
      toggle.append(block);
    });
  }
  toggle.addEventListener("click", () => toggleCard(card));
  article.append(toggle);
  if (open) {
    const list = renderCardTransactions(card);
    toggle.setAttribute("aria-controls", list.id);
    article.append(list);
  }
  return article;
}

function cardOpenKey(card) {
  const owner = state.payload && state.payload.cards ? state.payload.cards.owner : "";
  return owner + "\n" + card.name;
}

function cardIsOpen(card) {
  return state.openCardKey === cardOpenKey(card);
}

function toggleCard(card) {
  const key = cardOpenKey(card);
  state.openCardKey = state.openCardKey === key ? "" : key;
  render();
}

function renderCardTransactions(card) {
  const list = el("div", "card-tx");
  const slug = cardOpenKey(card).toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
  list.id = "card-tx-" + (slug || "card");
  list.setAttribute("role", "region");
  list.setAttribute("aria-label", "Transactions on " + card.name);
  const rows = Array.isArray(card.transactions) ? card.transactions : [];
  if (!rows.length) {
    list.append(el("p", "sub", "No transactions on this card."));
    return list;
  }
  rows.forEach((row) => {
    const line = el("div", "card-tx-row");
    const shop = el("div", "card-tx-shop");
    shop.append(el("div", "merchant", row.shop || "No description"));
    shop.append(el("div", "tx-date", prettyDate(row.date)));
    line.append(shop, el("div", "amount", money(row.amount)));
    list.append(line);
  });
  return list;
}

function renderMonth() {
  const section = el("section");
  const head = el("div", "page-head");
  head.append(el("h2", "", "Monthly summary"));
  section.append(head);
  if (state.monthNotice) section.append(el("p", "banner", state.monthNotice));
  const months = state.payload.months;
  section.append(renderMonthSummary(months));
  section.append(renderSpendChart(months));
  const panel = el("div", "panel scroll");
  panel.append(el("h3", "", "From the raw rows"));
  const table = el("table");
  const tableHead = el("thead");
  const headRow = el("tr");
  headRow.append(el("th", "", ""));
  months.forEach((month) => headRow.append(el("th", "num", month.label)));
  tableHead.append(headRow);
  table.append(tableHead);
  const body = el("tbody");
  monthRows(months).forEach((row) => body.append(row));
  table.append(body);
  panel.append(table);
  section.append(panel);
  return section;
}

const SPEND_COLOURS = ["#1b6b45", "#e07a2f", "#1c2430", "#c4a035", "#c44747", "#5e6872", "#8a6a12", "#a33b3b"];

function selectedMonth(months) {
  return state.spendChart === "this" ? months[1] : months[0];
}

function renderMonthSummary(months) {
  const month = selectedMonth(months);
  const row = el("div", "month-summary");
  row.setAttribute("role", "group");
  row.setAttribute("aria-label", "Month totals");
  row.append(
    monthSummaryCard("Income", month && month.total_income, "money in", false),
    monthSummaryCard("Spent", month && month.total_expenses, "money out", false),
    monthSummaryCard("Left over", month && month.net, "income - spent", true)
  );
  return row;
}

function monthSummaryCard(label, amount, caption, leftover) {
  const raw = amount == null || amount === "" ? "0.00" : String(amount);
  const card = el("div", "panel month-summary-card");
  card.append(el("div", "month-summary-label", label));
  const value = el("strong", "month-summary-value", money(raw));
  if (leftover) value.classList.add(raw.startsWith("-") ? "is-negative" : "is-positive");
  card.append(value, el("div", "month-summary-caption", caption));
  return card;
}

function renderSpendChart(months) {
  const month = selectedMonth(months);
  const panel = el("div", "panel spend-panel");
  const head = el("div", "spend-head");
  head.append(el("h3", "", "Spending by category"));
  const chips = el("div", "filters");
  chips.append(spendChartChip("last", "Last month"), spendChartChip("this", "This month"));
  head.append(chips);
  panel.append(head);
  if (!month || !month.chart) return panel;
  const chart = month.chart;
  panel.append(el("p", "sub", month.label));
  if (chart.empty) {
    panel.append(el("p", "empty", "No spending logged"));
  } else {
    const body = el("div", "spend-body");
    body.append(spendDonut(chart), spendLegend(chart, month));
    panel.append(body);
  }
  if (Number(chart.left_out) < 0) panel.append(el("p", "sub", "Left out of the chart: " + money(chart.left_out)));
  return panel;
}

function spendChartChip(id, label) {
  const chip = el("button", "chip", label);
  chip.type = "button";
  chip.setAttribute("aria-pressed", String(state.spendChart === id));
  chip.addEventListener("click", () => {
    if (state.spendChart === id) return;
    state.spendChart = id;
    render();
  });
  return chip;
}

function spendColour(index) {
  return SPEND_COLOURS[index % SPEND_COLOURS.length];
}

function spendDonut(chart) {
  const ring = el("div", "spend-donut");
  ring.setAttribute("role", "img");
  ring.setAttribute("aria-label", "Spent " + money(chart.spent) + ", " + chart.change_label);
  ring.style.background = spendGradient(chart.slices);
  const hole = el("div", "spend-hole");
  hole.append(el("strong", "", money(chart.spent)), el("span", "", chart.change_label));
  ring.append(hole);
  return ring;
}

function spendGradient(slices) {
  const whole = slices.reduce((sum, slice) => sum + Number(slice.amount), 0);
  let at = 0;
  const stops = slices.map((slice, index) => {
    const from = at;
    at = index === slices.length - 1 ? 100 : at + (Number(slice.amount) / whole) * 100;
    return spendColour(index) + " " + from + "% " + at + "%";
  });
  return "conic-gradient(" + stops.join(", ") + ")";
}

function spendLegend(chart, month) {
  const list = el("ul", "spend-legend");
  chart.slices.forEach((slice, index) => {
    const item = el("li");
    const button = el("button", "spend-key");
    button.type = "button";
    button.setAttribute("aria-label", slice.category + " on the spending chart");
    const swatch = el("span", "swatch");
    swatch.style.background = spendColour(index);
    button.append(
      swatch,
      el("span", "spend-name", slice.category),
      el("span", "spend-amount", money(slice.amount)),
      el("span", "spend-percent", slice.percent + "%")
    );
    button.addEventListener("click", () => toggleMonth(slice.category, "expenses", month));
    item.append(button);
    list.append(item);
  });
  return list;
}

function monthRows(months) {
  const rows = [];
  const incomeNames = uniqueNames(months, "income");
  const expenseNames = uniqueNames(months, "expenses");
  incomeNames.forEach((name) => pushAmountRows(rows, name, months, "income"));
  rows.push(totalRow("Total income", months, "total_income", "total"));
  expenseNames.forEach((name) => pushAmountRows(rows, name, months, "expenses"));
  rows.push(totalRow("Total expenses", months, "total_expenses", "total"));
  rows.push(totalRow("Net", months, "net", "net"));
  return rows;
}

function pushAmountRows(rows, name, months, key) {
  rows.push(amountRow(name, months, key, ""));
  const open = openMonthItem(name, key, months);
  if (open) rows.push(monthDetailRow(open.item, open.month, months.length));
}

function amountRow(name, months, key, kind) {
  const row = el("tr", kind);
  row.append(el("td", "", name));
  months.forEach((month) => {
    const found = (month[key] || []).find((item) => item.category === name);
    const cell = el("td", "num");
    if (found) {
      const open = state.openMonthKey === monthOpenKey(name, key, month);
      const button = el("button", "amount-btn", money(found.amount));
      button.type = "button";
      button.setAttribute("aria-expanded", String(open));
      button.setAttribute("aria-label", name + " in " + month.label);
      button.addEventListener("click", () => toggleMonth(name, key, month));
      cell.append(button);
    }
    row.append(cell);
  });
  return row;
}

function monthOpenKey(name, key, month) {
  return key + "\n" + name + "\n" + (month.start || "");
}

function toggleMonth(name, key, month) {
  const id = monthOpenKey(name, key, month);
  state.openMonthKey = state.openMonthKey === id ? "" : id;
  state.monthNotice = "";
  render();
}

function openMonthItem(name, key, months) {
  for (let index = 0; index < months.length; index += 1) {
    const month = months[index];
    if (state.openMonthKey !== monthOpenKey(name, key, month)) continue;
    const found = (month[key] || []).find((item) => item.category === name);
    if (!found) return null;
    return { item: found, month: month };
  }
  return null;
}

function monthDetailRow(item, month, monthCount) {
  const row = el("tr", "month-detail");
  const cell = el("td");
  cell.colSpan = monthCount + 1;
  cell.append(renderMonthTransactions(item, month));
  row.append(cell);
  return row;
}

function renderMonthTransactions(item, month) {
  const list = el("div", "card-tx");
  list.setAttribute("role", "region");
  list.setAttribute("aria-label", item.category + " in " + month.label);
  const rows = Array.isArray(item.transactions) ? item.transactions : [];
  if (!rows.length) {
    list.append(el("p", "sub", "No transactions in this total."));
    return list;
  }
  rows.forEach((entry) => {
    const line = el("button", "card-tx-row month-tx");
    line.type = "button";
    const shopName = entry.shop || "No description";
    line.setAttribute("aria-label", shopName + ", " + monthDateLine(entry) + ", " + money(entry.amount));
    const shop = el("div", "card-tx-shop");
    shop.append(el("div", "merchant", shopName));
    shop.append(el("div", "tx-date", monthDateLine(entry)));
    line.append(shop, el("div", "amount", money(entry.amount)));
    line.addEventListener("click", () => {
      openMonthTransaction(entry, month);
    });
    list.append(line);
  });
  return list;
}

function monthDateLine(entry) {
  const when = prettyDate(entry.date);
  const card = String((entry && entry.payment_method) || "").trim();
  if (!card) return when;
  return when + " · " + card;
}

function monthTapRow(recent, entryId) {
  const rows = Array.isArray(recent) ? recent : [];
  return rows.find((row) => row && row.id === entryId) || null;
}

async function openMonthTransaction(entry, month) {
  const jump = ++state.monthJump;
  const entryId = entry && entry.id ? String(entry.id) : "";
  const returnKey = state.openMonthKey;
  if (!entryId) {
    state.view = "month";
    state.openMonthKey = returnKey;
    state.editingId = "";
    state.monthNotice = "That transaction was deleted or changed.";
    render();
    return;
  }
  state.monthNotice = "";
  state.recentQuery = "";
  state.categoryFilter = "";
  state.categoryMenuOpen = false;
  const when = String((entry && entry.date) || (month && month.start) || "");
  const match = /^(\d{4})-(\d{2})/.exec(when);
  if (match) {
    state.pickedYear = match[1];
    state.pickedMonth = match[2];
  }
  const needsLoad = state.scope !== "both" || state.missingCategory;
  state.scope = "both";
  state.missingCategory = false;
  if (needsLoad) {
    const ok = await loadDashboard();
    if (jump !== state.monthJump) return;
    if (!ok || !state.payload) {
      state.view = "month";
      state.openMonthKey = returnKey;
      state.editingId = "";
      state.monthNotice = "That transaction was deleted or changed.";
      render();
      return;
    }
  }
  if (jump !== state.monthJump) return;
  const recent = state.payload && state.payload.recent ? state.payload.recent : [];
  const row = monthTapRow(recent, entryId);
  if (!row) {
    state.view = "month";
    state.openMonthKey = returnKey;
    state.editingId = "";
    state.monthReturnKey = "";
    state.monthReturnId = "";
    state.monthNotice = "That transaction was deleted or changed.";
    render();
    return;
  }
  state.view = "recent";
  state.openMonthKey = returnKey;
  state.monthReturnKey = returnKey;
  state.monthReturnId = row.id;
  state.editingId = row.id;
  state.savedNote = "";
  state.saveError = "";
  state.monthNotice = "";
  render();
  const card = document.getElementById("tx-" + row.id);
  if (card && card.scrollIntoView) card.scrollIntoView({ block: "center" });
}

function totalRow(name, months, key, kind) {
  const row = el("tr", kind);
  row.append(el("td", "", name));
  months.forEach((month) => row.append(el("td", "num", money(month[key]))));
  return row;
}

function personFilters() {
  const people = state.payload && state.payload.person_filters;
  return Array.isArray(people) ? people : [];
}

function displayLoggedBy(name) {
  const person = personFilters().find((item) => item && item.scope === name && item.label);
  return person ? person.label : name;
}

function cardsPersonPressed(person) {
  if (state.cards === person.scope) return true;
  if (state.cards === "mine" && person.scope === state.payload.viewer_label) return true;
  const other = state.payload.cards && state.payload.cards.other_label;
  return state.cards === "other" && person.scope === other;
}

function messageMark(row) {
  if (row.message_status !== "Message sent" && row.message_status !== "message fail") return null;
  const mark = el("div", "msg-mark");
  const dot = el("i", row.message_status === "Message sent" ? "dot dot-green" : "dot dot-red");
  dot.setAttribute("aria-hidden", "true");
  mark.append(dot, document.createTextNode(row.message_status));
  return mark;
}

function renderEval() {
  const section = el("section");
  const info = (state.payload && state.payload.agent_eval) || {};
  const period = selectedEvalPeriod(info);
  const head = el("div", "page-head");
  const text = el("div");
  text.append(el("h2", "", "Eval"));
  text.append(el("p", "sub", "Mail and categories use the day the mail was handled. Group notes use the expense date."));
  head.append(text);
  section.append(head);
  section.append(evalPeriodChips(info, period));
  section.append(renderEmailEval(info, period));
  section.append(renderCategoryEval(info, period));
  section.append(renderGroupEval(info, period));
  return section;
}

function selectedEvalPeriod(info) {
  if (state.evalPeriod) return state.evalPeriod;
  const today = String(info.today || "");
  return today.length >= 7 ? today.slice(0, 7) : "all";
}

function evalPeriodChips(info, period) {
  const filters = el("div", "filters eval-periods");
  evalMonths(info).forEach((month) => {
    filters.append(evalPeriodChip(month, monthLabel(month), period));
  });
  filters.append(evalPeriodChip("all", "All time", period));
  return filters;
}

function evalPeriodChip(id, label, period) {
  const chip = el("button", "chip", label);
  chip.type = "button";
  chip.setAttribute("aria-pressed", String(period === id));
  chip.addEventListener("click", () => {
    if (state.evalPeriod === id) return;
    state.evalPeriod = id;
    closeOpenedMail();
    state.evalOpenGroup = "";
    render();
  });
  return chip;
}

function evalMonths(info) {
  const months = new Set();
  const today = String(info.today || "");
  if (today.length >= 7) months.add(today.slice(0, 7));
  ["emails", "purchases", "group_messages"].forEach((key) => {
    (info[key] || []).forEach((row) => {
      const month = String(row.date || "").slice(0, 7);
      if (/^\d{4}-\d{2}$/.test(month)) months.add(month);
    });
  });
  return Array.from(months).sort().reverse();
}

function monthLabel(month) {
  const names = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
  const parts = String(month || "").split("-");
  const name = names[Number(parts[1]) - 1];
  if (!name || !parts[0]) return month;
  return name + " " + parts[0];
}

function inEvalPeriod(dateText, period) {
  if (period === "all") return true;
  return String(dateText || "").slice(0, 7) === period;
}

function periodPhrase(period) {
  return period === "all" ? "all time" : monthLabel(period);
}

function wholePercent(part, whole) {
  if (!whole) return null;
  return Math.floor((part * 100 + Math.floor(whole / 2)) / whole);
}

function evalHealthBand(percent) {
  if (percent >= 95) return "green";
  if (percent >= 80) return "orange";
  if (percent >= 60) return "yellow";
  return "red";
}

function evalCount(percent) {
  return el("p", "eval-count tone-" + evalHealthBand(percent), percent + "%");
}

function renderEmailEval(info, period) {
  const block = el("div", "eval-block");
  block.append(el("h3", "", "Email successfully logged"));
  const rows = (info.emails || []).filter((row) => inEvalPeriod(row.date, period));
  const logged = rows.filter((row) => row.result === "pass");
  const missed = rows.filter((row) => row.result !== "pass");
  const percent = wholePercent(logged.length, rows.length);
  if (percent === null) {
    block.append(el("p", "", "No mail for " + periodPhrase(period) + "."));
    return block;
  }
  block.append(evalCount(percent));
  block.append(el("p", "", "logged"));
  block.append(el("p", "", logged.length + " logged"));
  block.append(el("p", "", missed.length + " not logged"));
  if (!missed.length) {
    block.append(el("p", "sub", "Every mail in this view was logged."));
    return block;
  }
  const list = el("div", "eval-list");
  const newestAppended = missed.slice().reverse();
  newestAppended.forEach((row) => list.append(renderFailedMail(row)));
  block.append(list);
  return block;
}

function renderFailedMail(row) {
  const open = state.evalOpenId === row.message_id;
  const item = el("div", "eval-card" + (open ? " open" : ""));
  const top = el("button", "eval-card-top");
  top.type = "button";
  top.setAttribute("aria-label", row.subject || "(no subject)");
  top.setAttribute("aria-expanded", String(open));
  top.addEventListener("click", () => toggleFailedMail(row.message_id));
  const titles = el("div");
  titles.append(el("p", "eval-card-title", row.subject || "(no subject)"));
  titles.append(el("p", "sub", shortDate(row.date) + " · " + (row.sender || "Unknown sender")));
  top.append(titles);
  top.append(el("p", "sub eval-card-aside", row.reason || "Not logged"));
  item.append(top);
  if (open) item.append(failedMailDetail(row));
  return item;
}

function closeOpenedMail() {
  state.evalOpenId = "";
  state.evalOpenText = "";
  state.evalOpenFull = "";
  state.evalShowFull = false;
  state.evalOpenError = "";
  state.evalOpenDiagnosis = null;
  state.evalOpenPrompt = "";
  state.evalShowPrompt = false;
  state.evalActionError = "";
}

function failedMailDetail(row) {
  const detail = el("div", "eval-detail");
  const diagnosis = state.evalOpenDiagnosis || row.diagnosis || null;
  if (diagnosis) detail.append(evalDiagnosisBlock(row, diagnosis));
  detail.append(failedMailBody());
  if (state.evalActionError) detail.append(el("p", "sub", state.evalActionError));
  return detail;
}

function failedMailBody() {
  const wrap = el("div");
  const note = el("pre", "eval-mail");
  const showingFull = state.evalShowFull && state.evalOpenFull;
  if (showingFull) note.classList.add("is-full");
  if (state.evalOpenError) note.textContent = state.evalOpenError;
  else if (showingFull) note.textContent = state.evalOpenFull;
  else if (state.evalOpenText) note.textContent = state.evalOpenText;
  else note.textContent = "Reading that mail...";
  wrap.append(note);
  if (!state.evalOpenError && state.evalOpenFull && state.evalOpenFull !== state.evalOpenText) {
    const toggle = el("button", "ghost", showingFull ? "Hide full email" : "Show full email");
    toggle.type = "button";
    toggle.setAttribute("aria-expanded", String(Boolean(showingFull)));
    toggle.addEventListener("click", () => {
      state.evalShowFull = !state.evalShowFull;
      render();
    });
    wrap.append(toggle);
  }
  return wrap;
}

function evalDiagnosisBlock(row, diagnosis) {
  const block = el("div", "eval-diagnosis");
  block.append(el("p", "eval-label", "What went wrong"));
  block.append(el("p", "", diagnosis.what_went_wrong || "I could not check this mail just now."));
  block.append(el("p", "eval-label", "What I will do"));
  block.append(el("p", "", diagnosis.what_i_will_do || "I will not log this mail."));
  block.append(el("p", "eval-label", "Why it failed"));
  block.append(el("p", "", diagnosis.why_it_failed || diagnosis.failed_check || "This mail was not logged."));
  if (diagnosis.failed_check) block.append(el("p", "sub", diagnosis.failed_check));
  if (diagnosis.data_fix) {
    block.append(el("p", "", diagnosis.data_fix));
  } else if (state.evalOpenPrompt) {
    const open = Boolean(state.evalShowPrompt);
    const toggle = el("button", "ghost", open ? "Hide the Cursor prompt" : "Fix it in Cursor");
    toggle.type = "button";
    toggle.setAttribute("aria-expanded", String(open));
    toggle.addEventListener("click", () => {
      state.evalShowPrompt = !state.evalShowPrompt;
      render();
    });
    block.append(toggle);
    if (open) {
      const box = el("textarea", "eval-prompt");
      box.readOnly = true;
      box.value = state.evalOpenPrompt;
      const copy = el("button", "ghost eval-copy", "Copy");
      copy.type = "button";
      copy.addEventListener("click", () => copyEvalPrompt(copy, box));
      block.append(box, copy);
    }
  }
  const status = diagnosis.status || "";
  if (status === "dismissed") {
    block.append(el("p", "", "Dismissed. I did not log this mail."));
    return block;
  }
  if (status === "approved") {
    block.append(el("p", "", "Already approved. I did not log it again."));
    return block;
  }
  if (status !== "proposed") return block;
  const actions = el("div", "eval-actions");
  if (diagnosis.approve) {
    const approve = el("button", "primary", "Approve");
    approve.type = "button";
    approve.disabled = state.evalBusy === row.message_id;
    approve.addEventListener("click", () => settleEval(row.message_id, "approve"));
    actions.append(approve);
  }
  const dismiss = el("button", "ghost", "Dismiss");
  dismiss.type = "button";
  dismiss.disabled = state.evalBusy === row.message_id;
  dismiss.addEventListener("click", () => settleEval(row.message_id, "dismiss"));
  actions.append(dismiss);
  block.append(actions);
  return block;
}

function copyEvalPrompt(button, box) {
  const text = box.value || "";
  const markCopied = () => {
    button.textContent = "Copied";
  };
  const selectText = () => {
    box.focus();
    box.select();
  };
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).then(markCopied).catch(selectText);
  } else {
    selectText();
  }
}

function settleEval(messageId, action) {
  if (state.evalBusy) return;
  state.evalBusy = messageId;
  state.evalActionError = "";
  render();
  const headers = { "Content-Type": "application/json" };
  if (telegramInitData() && !state.loggedOut) headers["X-Telegram-Init-Data"] = telegramInitData();
  fetch("/api/dashboard/eval-diagnosis", {
    method: "POST",
    credentials: "same-origin",
    headers: headers,
    body: JSON.stringify({
      id: messageId,
      action: action,
      scope: state.scope,
      cards: state.cards,
      missing: state.missingCategory
    })
  }).then((response) => response.json().catch(() => ({ ok: false }))).then((body) => {
    state.evalBusy = "";
    if (!body || !body.ok) {
      state.evalActionError = (body && body.message) || "I could not update that mail. I did not log it.";
      render();
      return;
    }
    if (body.agent_eval) {
      state.payload = body;
      closeOpenedMail();
    }
    state.message = body.message || "";
    render();
  }).catch(() => {
    state.evalBusy = "";
    state.evalActionError = "I could not update that mail. I did not log it.";
    render();
  });
}

function toggleFailedMail(messageId) {
  if (state.evalOpenId === messageId) {
    closeOpenedMail();
    render();
    return;
  }
  closeOpenedMail();
  state.evalOpenId = messageId;
  render();
  revealOpenedMail();
  const headers = telegramInitData() && !state.loggedOut ? { "X-Telegram-Init-Data": telegramInitData() } : {};
  fetch("/api/dashboard/eval-mail?id=" + encodeURIComponent(messageId), {
    credentials: "same-origin",
    headers: headers
  }).then((response) => response.json().catch(() => ({ ok: false }))).then((body) => {
    if (state.evalOpenId !== messageId) return;
    if (!body || !body.ok) state.evalOpenError = (body && body.message) || "I could not read that mail.";
    else {
      state.evalOpenText = body.body || "That mail had no text.";
      state.evalOpenFull = body.full_body || state.evalOpenText;
      state.evalShowFull = false;
      state.evalOpenDiagnosis = body.diagnosis || null;
      state.evalOpenPrompt = body.cursor_prompt || "";
      state.evalShowPrompt = false;
    }
    render();
    revealOpenedMail();
  }).catch(() => {
    if (state.evalOpenId !== messageId) return;
    state.evalOpenError = "I could not read that mail.";
    render();
    revealOpenedMail();
  });
}

function revealOpenedMail() {
  const open = document.querySelector(".eval-card.open");
  const mail = open && open.querySelector(".eval-mail");
  if (!open || !mail) return;
  const header = document.querySelector(".top");
  const offset = header ? header.getBoundingClientRect().height + 8 : 0;
  const mailBox = mail.getBoundingClientRect();
  const cardBox = open.getBoundingClientRect();
  if (mailBox.bottom <= window.innerHeight && cardBox.top >= offset) return;
  window.scrollTo(0, Math.max(0, cardBox.top + window.scrollY - offset));
}

function renderCategoryEval(info, period) {
  const block = el("div", "eval-block");
  block.append(el("h3", "", "Categories successfully matched"));
  const rows = (info.purchases || []).filter((row) => inEvalPeriod(row.date, period));
  const changed = rows.filter((row) => row.changed);
  const kept = rows.length - changed.length;
  const percent = wholePercent(kept, rows.length);
  if (percent === null) {
    block.append(el("p", "", "No email purchases for " + periodPhrase(period) + "."));
    return block;
  }
  block.append(evalCount(percent));
  block.append(el("p", "", "unchanged after logging"));
  block.append(el("p", "", kept + " left as logged"));
  block.append(el("p", "", changed.length + " changed later"));
  if (!changed.length) {
    block.append(el("p", "sub", "No email purchase was given a different category after it was logged."));
    return block;
  }
  const list = el("div", "eval-list");
  changed.forEach((row) => {
    const item = el("div", "eval-card");
    const shop = row.shop ? row.shop + ": " : "";
    item.append(el("p", "eval-card-title", shop + (row.first_category || "blank") + ", then " + (row.final_category || "blank")));
    item.append(el("p", "sub", shortDate(row.date)));
    list.append(item);
  });
  block.append(list);
  return block;
}

function renderGroupEval(info, period) {
  const block = el("div", "eval-block");
  block.append(el("h3", "", "Telegram message successfully sent"));
  const rows = (info.group_messages || []).filter((row) => inEvalPeriod(row.date, period));
  const sent = rows.filter((row) => row.sent);
  const missed = rows.filter((row) => !row.sent);
  const percent = wholePercent(sent.length, rows.length);
  if (percent === null) {
    block.append(el("p", "", "No group notes for " + periodPhrase(period) + "."));
    return block;
  }
  block.append(evalCount(percent));
  block.append(el("p", "", "sent"));
  block.append(el("p", "", sent.length + " sent"));
  block.append(el("p", "", missed.length + " not sent"));
  if (!missed.length) {
    block.append(el("p", "sub", "Telegram accepted every group note in this view."));
    return block;
  }
  const list = el("div", "eval-list");
  missed.forEach((row, index) => list.append(renderFailedGroup(row, index)));
  block.append(list);
  return block;
}

function renderFailedGroup(row, index) {
  const key = [index, row.date, row.shop, row.amount, row.logged_by].join("|");
  const open = state.evalOpenGroup === key;
  const item = el("button", "eval-card" + (open ? " open" : ""));
  item.type = "button";
  item.setAttribute("aria-expanded", String(open));
  item.addEventListener("click", () => {
    state.evalOpenGroup = open ? "" : key;
    render();
  });
  const top = el("div", "eval-card-top");
  const titles = el("div");
  titles.append(el("p", "eval-card-title", (row.shop || "Unknown shop") + " · $" + row.amount));
  titles.append(el("p", "sub", shortDate(row.date) + " · logged by " + (row.logged_by || "unknown")));
  top.append(titles);
  top.append(el("p", "sub eval-card-aside", "message fail"));
  item.append(top);
  if (open) {
    item.append(el("p", "eval-note", "The purchase is on the sheet. Telegram did not accept the group note."));
  }
  return item;
}

function shortDate(iso) {
  const names = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(iso || ""));
  if (!match) return String(iso || "");
  return Number(match[3]) + " " + names[Number(match[2]) - 1] + " " + match[1];
}

function legend() {
  const box = el("div", "legend");
  [
    ["green", "Green", "Under 60%"],
    ["yellow", "Yellow", "60% to 79%"],
    ["orange", "Orange", "80% to 94%"],
    ["red", "Red", "95% or more"]
  ].forEach(([key, name, range]) => {
    const item = el("div");
    const title = el("strong", "");
    title.append(el("i", "swatch band-" + key));
    title.append(document.createTextNode(name));
    item.append(title, el("div", "sub", range));
    box.append(item);
  });
  return box;
}

function pageHead(title, subtitle) {
  const head = el("div", "page-head");
  const text = el("div");
  text.append(el("h2", "", title));
  text.append(el("p", "sub", subtitle));
  head.append(text);
  return head;
}

function mark() {
  const node = el("div", "mark");
  node.append(el("i"));
  node.append(document.createTextNode("TallyBot"));
  return node;
}

function watchChanges() {
  if (state.watching) return;
  if (!state.payload || typeof state.payload.change_mark !== "string" || !state.payload.change_mark) return;
  state.watching = true;
  state.retryDelay = 15000;
  if (!state.watchBound) {
    state.watchBound = true;
    document.addEventListener("visibilitychange", () => {
      if (document.hidden && state.watchAbort) {
        state.watchAbort.abort();
        state.watchAbort = null;
      }
      wakeWatch();
    });
    document.addEventListener("focusout", () => wakeWatch());
  }
  runWatch();
}

function stopWatching() {
  state.watching = false;
  if (state.watchAbort) {
    state.watchAbort.abort();
    state.watchAbort = null;
  }
  wakeWatch();
}

function wakeWatch() {
  const wake = state.wake;
  state.wake = null;
  if (typeof wake === "function") wake();
}

async function runWatch() {
  while (state.watching) {
    await untilReady();
    if (!state.watching) return;
    if (!state.payload || typeof state.payload.change_mark !== "string" || !state.payload.change_mark) {
      stopWatching();
      return;
    }
    const since = state.payload.change_mark;
    const result = await waitForMark(since);
    if (!state.watching) return;
    if (!result || result.aborted) continue;
    if (result.failed) {
      await pause(state.retryDelay);
      if (!state.watching) return;
      state.retryDelay = Math.min(state.retryDelay * 2, 120000);
      continue;
    }
    if (!state.payload || result.mark === state.payload.change_mark) continue;
    await untilReady();
    if (!state.watching || !state.payload) return;
    if (result.mark === state.payload.change_mark) continue;
    const applied = await loadDashboard({ quiet: true });
    if (!state.watching) return;
    if (applied) {
      state.retryDelay = 15000;
      continue;
    }
    if (!pageIsReady()) continue;
    await pause(state.retryDelay);
    if (!state.watching) return;
    state.retryDelay = Math.min(state.retryDelay * 2, 120000);
  }
}

function pageIsReady() {
  if (document.hidden || state.loggedOut || !state.payload) return false;
  if (state.editingId || state.pendingDelete || state.deleting || state.saving || state.loading) return false;
  const active = document.activeElement;
  if (!active || !active.closest || !active.closest("#app")) return true;
  return active.tagName !== "INPUT" && active.tagName !== "SELECT";
}

async function untilReady() {
  while (state.watching && !pageIsReady()) {
    if (state.watchAbort) {
      state.watchAbort.abort();
      state.watchAbort = null;
    }
    await new Promise((resolve) => {
      state.wake = resolve;
    });
  }
}

async function waitForMark(since) {
  if (state.watchAbort) state.watchAbort.abort();
  const abort = new AbortController();
  state.watchAbort = abort;
  try {
    const response = await fetch("/api/dashboard/changes?since=" + encodeURIComponent(since), {
      credentials: "same-origin",
      signal: abort.signal,
      headers: telegramInitData() && !state.loggedOut ? { "X-Telegram-Init-Data": telegramInitData() } : {}
    });
    if (!state.watching || abort.signal.aborted) return { aborted: true };
    if (response.status === 401) {
      stopWatching();
      state.payload = null;
      state.refreshNote = "";
      state.message = ERROR_TEXT.locked;
      renderLogin();
      return { aborted: true };
    }
    if (response.status === 503) {
      stopWatching();
      return { aborted: true };
    }
    if (response.status === 429 || !response.ok) return { failed: true };
    const body = await response.json().catch(() => null);
    if (!body || !body.ok || typeof body.mark !== "string") return { failed: true };
    return { mark: body.mark };
  } catch (error) {
    if (error && error.name === "AbortError") return { aborted: true };
    return { failed: true };
  } finally {
    if (state.watchAbort === abort) state.watchAbort = null;
  }
}

function keepScroll(paint) {
  const x = window.scrollX;
  const y = window.scrollY;
  paint();
  window.scrollTo(x, y);
}

function pause(ms) {
  return new Promise((resolve) => {
    const timer = window.setTimeout(() => {
      if (state.wake === finish) state.wake = null;
      resolve();
    }, ms);
    function finish() {
      window.clearTimeout(timer);
      resolve();
    }
    state.wake = finish;
  });
}

function dashboardPath() {
  let path = "/api/dashboard?scope=" + encodeURIComponent(state.scope) + "&cards=" + encodeURIComponent(state.cards);
  path += "&cycle=" + encodeURIComponent(state.cycle);
  if (state.missingCategory) path += "&missing=1";
  return path;
}

function expenseCategoryIsBlank(row) {
  if (String(row.category || "").trim()) return false;
  if (row.kind) return row.kind === "expense";
  const type = String(row.type || "Expense").toLowerCase();
  const status = String(row.status || "Confirmed").toLowerCase();
  return type === "expense" && status === "confirmed";
}

function categoryLabel(row) {
  if (row.kind === "card_only") return "Claimable - Added to card expense only";
  if (expenseCategoryIsBlank(row)) return "No category";
  return row.category || row.kind;
}

function finishedTitle(input, row) {
  if (!input) return "";
  const cleaned = input.value.trim();
  const current = String(row.description || "").trim();
  if (!cleaned || cleaned === current || cleaned.length > 80) return "";
  return cleaned;
}

function finishedAmount(input, row) {
  if (!input) return "";
  const cleaned = input.value.trim().replace(/[$,]/g, "");
  if (!cleaned || cleaned === String(row.amount) || Number(cleaned).toFixed(2) === Number(row.amount).toFixed(2)) return "";
  if (!/^\d+(?:\.\d{1,2})?$/.test(cleaned) || Number(cleaned) <= 0) return "";
  return cleaned;
}

function cashPaynowMethod(method) {
  const name = String(method || "").trim().toLowerCase();
  return name === "paynow" || name === "cash/paynow";
}

function cardLine(row) {
  if (!row.payment_method) return "No card";
  if (cashPaynowMethod(row.payment_method)) {
    const owner = String(row.payment_owner || row.logged_by || "").trim();
    return owner ? "Cash/PayNow · " + owner + "’s" : "Cash/PayNow";
  }
  const owner = row.payment_owner ? " · " + row.payment_owner + "’s" : "";
  return "Card " + row.payment_method + owner;
}

function bandText(band) {
  if (band === "green") return "Green · under 60%";
  if (band === "yellow") return "Yellow · 60% to 79%";
  if (band === "orange") return "Orange · 80% to 94%";
  return "Red · 95% or more";
}

function uniqueNames(months, key) {
  const names = [];
  months.forEach((month) => {
    month[key].forEach((item) => {
      if (!names.includes(item.category)) names.push(item.category);
    });
  });
  return names;
}

function money(text) {
  const raw = String(text);
  const negative = raw.startsWith("-");
  const parts = raw.replace("-", "").split(".");
  const whole = parts[0].replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  const frac = (parts[1] || "00").slice(0, 2).padEnd(2, "0");
  return (negative ? "-$" : "$") + whole + "." + frac;
}

function prettyDate(iso) {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso || "");
  if (!match) return iso || "";
  const months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  return Number(match[3]) + " " + months[Number(match[2]) - 1] + " " + match[1];
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}
