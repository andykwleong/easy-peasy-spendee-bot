from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_JS = ROOT / "getrichbot" / "dashboard.js"
DASHBOARD_CSS = ROOT / "getrichbot" / "dashboard.css"
DOT = " \u00b7 "

PURE_FUNCTIONS = (
    "categoryNameList",
    "categoryNameTaken",
    "categoryNameOf",
    "categoryLists",
    "categoryCount",
    "categoryFilterMenu",
    "categoryOptionText",
    "categoryFilterButtonText",
    "categoryRowMatches",
    "categoryRowKept",
    "categoryCents",
    "centsToAmount",
    "categoryTotals",
    "categorySummaryText",
    "categoryEmptyCopy",
    "categoryMonthLabel",
    "categorySummaryRows",
    "monthName",
    "money",
    "expenseCategoryIsBlank",
    "categoryLabel",
    "recentRowMatches",
)

MODEL_DRIVER = r"""
const choices = {
  expense_categories: ["Food", "Groceries", "Transport", "Rent or mortgage"],
  fixed_categories: ["Rent or mortgage"],
  income_categories: ["Income - misc"]
};
const rows = [
  {id: "a", description: "Sample noodles", amount: "10.00", category: "Food", kind: "expense", logged_by: "Alex"},
  {id: "b", description: "Sample cafe", amount: "20.50", category: "Food", kind: "expense", logged_by: "Sam"},
  {id: "c", description: "Sample mixed", amount: "15.00", category: "Food", kind: "income", logged_by: "Alex"},
  {id: "d", description: "Sample market", amount: "5.00", category: "Groceries", kind: "expense", logged_by: "Alex"},
  {id: "e", description: "Sample claim", amount: "8.00", category: "", kind: "card_only", logged_by: "Alex"},
  {id: "f", description: "Sample old", amount: "3.00", category: "Retired club", kind: "expense", logged_by: "Alex"},
  {id: "g", description: "Sample blank", amount: "2.00", category: "", kind: "expense", logged_by: "Alex"},
  {id: "h", description: "Sample lower", amount: "1.00", category: "food", kind: "expense", logged_by: "Alex"},
  {id: "i", description: "Sample pay", amount: "40.00", category: "Income - misc", kind: "income", logged_by: "Alex"}
];
const menu = categoryFilterMenu(choices, rows);
const food = rows.filter((row) => categoryRowMatches(row, "Food"));
const searched = categorySummaryRows(rows, "Food", "noodles");
const alex = rows.filter((row) => row.logged_by === "Alex");
const alexMenu = categoryFilterMenu(choices, alex);
const kept = rows.filter((row) => categoryRowKept(row, "Food", "d")).map((row) => row.id);
const claimKept = categoryRowKept(rows.find((row) => row.id === "e"), "Food", "e");
const report = {
  groups: menu.map((group) => group.name),
  expense: menu.find((group) => group.name === "Expense").options.map(categoryOptionText),
  income: menu.find((group) => group.name === "Income").options.map(categoryOptionText),
  old: menu.find((group) => group.name === "Old").options.map(categoryOptionText),
  fixed: menu.filter((group) => group.name === "Fixed").map((group) => group.options.length),
  foodSummary: categorySummaryText("Food", categoryTotals(food), "December 2026"),
  searchSummary: categorySummaryText("Food", categoryTotals(searched), "December 2026"),
  incomeSummary: categorySummaryText("Income - misc", categoryTotals(categorySummaryRows(rows, "Income - misc", "")), "December 2026"),
  emptySearch: categoryEmptyCopy("Food", "noodles", "December 2026"),
  emptyMonth: categoryEmptyCopy("Travel", "", "December 2026"),
  monthLabel: categoryMonthLabel({month: "12", year: "2026"}),
  oldButton: categoryFilterButtonText(menu, "Retired club"),
  allButton: categoryFilterButtonText(menu, ""),
  alexFood: alexMenu.find((group) => group.name === "Expense").options.find((option) => option.name === "Food").count,
  searchedIds: searched.map((row) => row.id),
  kept: kept,
  claimKept: claimKept
};
console.log(JSON.stringify(report));
"""


def _function_source(script: str, name: str) -> str:
    marker = f"function {name}("
    start = script.index(marker)
    nxt = script.find("\nfunction ", start + 1)
    if nxt == -1:
        nxt = len(script)
    return script[start:nxt]


def _model_report() -> dict:
    script = DASHBOARD_JS.read_text(encoding="utf-8")
    parts = [_function_source(script, name) for name in PURE_FUNCTIONS]
    program = "\n".join(parts) + "\n" + MODEL_DRIVER
    completed = subprocess.run(
        ["node", "-e", program],
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(completed.stdout)


class CategoryFilterModelTests(unittest.TestCase):
    def test_counts_totals_and_empty_copy(self):
        report = _model_report()

        self.assertEqual(report["groups"], ["Expense", "Income", "Old"])
        self.assertEqual(report["fixed"], [])
        self.assertEqual(
            report["expense"],
            ["Food" + DOT + "3", "Groceries" + DOT + "1", "Transport" + DOT + "0", "Rent or mortgage" + DOT + "0"],
        )
        self.assertEqual(report["income"], ["Income - misc" + DOT + "1"])
        self.assertEqual(report["old"], ["Retired club (old)" + DOT + "1", "food (old)" + DOT + "1"])
        self.assertEqual(
            report["foodSummary"],
            "Food · 3 transactions · December 2026 · Spending $30.50 · Income $15.00",
        )
        self.assertNotIn("45.50", report["foodSummary"])
        self.assertEqual(report["searchSummary"], "Food · 1 transaction · December 2026 · $10.00")
        self.assertEqual(report["searchedIds"], ["a"])
        self.assertEqual(report["incomeSummary"], "Income - misc · 1 transaction · December 2026 · $40.00")
        self.assertNotIn("Spending", report["incomeSummary"])
        self.assertEqual(report["emptySearch"], "No Food transactions match that search.")
        self.assertEqual(report["emptyMonth"], "No Travel transactions in December 2026.")
        self.assertEqual(report["monthLabel"], "December 2026")
        self.assertEqual(report["oldButton"], "Retired club (old)")
        self.assertEqual(report["allButton"], "All categories")
        self.assertEqual(report["alexFood"], 2)
        self.assertEqual(report["kept"], ["a", "b", "c", "d"])
        self.assertFalse(report["claimKept"])


HARNESS = r"""<!DOCTYPE html>
<html>
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <link rel="stylesheet" href="/dashboard.css">
</head>
<body>
  <div id="app"></div>
  <script>
    const realAdd = window.addEventListener.bind(window);
    window.addEventListener = function (type, fn, options) {
      if (type === "load") return;
      return realAdd(type, fn, options);
    };
  </script>
  <script src="/dashboard.js"></script>
  <script>
    const held = [];
    const urls = [];
    let boostNoodles = false;
    let failNext = false;

    function jsonResponse(body, status) {
      return Promise.resolve(new Response(JSON.stringify(body), {
        status: status || 200,
        headers: {"Content-Type": "application/json"}
      }));
    }

    function row(id, shop, amount, category, kind, person, date) {
      return {
        id: id,
        source: kind === "card_only" ? "card_usage" : "expense",
        description: shop,
        date: date,
        amount: amount,
        category: category,
        kind: kind,
        logged_by: person,
        payment_method: kind === "income" ? "" : "Sample Visa",
        payment_owner: kind === "income" ? "" : person,
        payment_channel: kind === "income" ? "" : "Online",
        status: "Confirmed"
      };
    }

    function allRows() {
      return [
        row("noodles", "Sample noodles", boostNoodles ? "11.00" : "10.00", "Food", "expense", "Alex", "2026-12-02"),
        row("cafe", "Sample cafe", "20.50", "Food", "expense", "Sam", "2026-12-03"),
        row("market", "Sample market", "5.00", "Groceries", "expense", "Alex", "2026-12-01"),
        row("pay", "Sample pay", "40.00", "Income - misc", "income", "Alex", "2026-12-04"),
        row("rent", "Sample rent", "100.00", "Rent or mortgage", "fixed", "Alex", "2026-12-31"),
        row("claim", "Sample claim", "8.00", "", "card_only", "Alex", "2026-12-05"),
        row("old", "Sample old", "3.00", "Retired club", "expense", "Alex", "2026-12-06"),
        row("blank", "Sample blank", "2.00", "", "expense", "Alex", "2026-12-07"),
        row("mixed", "Sample mixed", "15.00", "Food", "income", "Alex", "2026-12-08")
      ];
    }

    function fullPayload() {
      return {
        viewer_label: "Alex",
        transaction_current: "2026-12",
        transaction_months: [
          {id: "2026-11", year: "2026", month: "11", label: "November"},
          {id: "2026-12", year: "2026", month: "12", label: "December"}
        ],
        person_filters: [{label: "Andy", scope: "Alex"}, {label: "FX", scope: "Sam"}],
        recent: allRows(),
        months: [],
        cards: {
          title: "Card summary",
          capped: [],
          uncapped: [],
          showing: "Alex",
          viewer_label: "Alex",
          other_label: "Sam"
        },
        edit_choices: {
          expense_categories: ["Food", "Groceries", "Transport"],
          income_categories: ["Income - misc"],
          fixed_categories: ["Rent or mortgage"],
          category_picker: ["Food", "Groceries", "Transport", "Income - misc"],
          cards_loaded: true,
          cards: [{owner: "Alex", name: "Sample Visa", credit_card: true, channels: ["Online"]}]
        }
      };
    }

    function payloadFor(url) {
      const params = new URLSearchParams(String(url).split("?")[1] || "");
      const body = fullPayload();
      const scope = params.get("scope") || "both";
      if (scope !== "both") body.recent = body.recent.filter((item) => item.logged_by === scope);
      if (params.get("missing") === "1") {
        body.recent = body.recent.filter((item) => item.kind === "expense" && !String(item.category || "").trim());
      }
      body.scope = scope;
      body.ok = true;
      return body;
    }

    window.fetch = function (url) {
      const target = String(url);
      if (target.indexOf("/api/session/logout") !== -1) return jsonResponse({});
      if (target.indexOf("/api/session/widget") !== -1) return jsonResponse({ok: true, label: "Alex"});
      if (target.indexOf("/api/dashboard/edit") !== -1) {
        return new Promise(function (resolve, reject) {
          held.push({resolve: resolve, reject: reject});
        });
      }
      if (target.indexOf("/api/dashboard/changes") !== -1) return jsonResponse({ok: true, mark: "0"});
      if (target.indexOf("/api/dashboard") !== -1) {
        urls.push(target);
        if (failNext) {
          failNext = false;
          return Promise.reject(new TypeError("Failed to fetch"));
        }
        return jsonResponse(payloadFor(target));
      }
      return Promise.reject(new Error("unexpected " + target));
    };

    function respond(status, payload) {
      const pending = held.shift();
      if (!pending) throw new Error("no held edit");
      pending.resolve(new Response(JSON.stringify(payload), {
        status: status,
        headers: {"Content-Type": "application/json"}
      }));
    }

    function setup() {
      boostNoodles = false;
      failNext = false;
      state.loggedOut = false;
      state.scope = "both";
      state.view = "recent";
      state.categoryFilter = "";
      state.categoryMenuOpen = false;
      state.missingCategory = false;
      state.recentQuery = "";
      state.pickedMonth = "";
      state.pickedYear = "";
      state.editingId = "";
      state.saving = null;
      state.savedNote = "";
      state.saveError = "";
      state.refreshNote = "";
      state.loading = false;
      state.pendingDelete = null;
      state.deleting = false;
      state.monthReturnKey = "";
      state.monthReturnId = "";
      state.monthNotice = "";
      state.openMonthKey = "";
      state.cards = "mine";
      state.cycle = 0;
      state.payload = fullPayload();
      render();
    }

    function flat(value) {
      return String(value || "").replace(/\s+/g, " ").trim();
    }

    function shops() {
      return [...document.querySelectorAll(".recent-list .merchant")].map((node) => node.textContent);
    }

    function summary() {
      const node = document.querySelector(".category-summary-text");
      return node ? flat(node.textContent) : "";
    }

    function buttonText() {
      const node = document.querySelector(".category-filter-btn");
      return node ? flat(node.textContent) : "";
    }

    function emptyText() {
      const node = document.querySelector(".recent-list .empty");
      return node ? flat(node.innerText || node.textContent) : "";
    }

    function clickRole(role, name) {
      const accessibleName = (el) => flat(el.getAttribute("aria-label") || el.innerText || el.textContent);
      const implicitRole = (el) => {
        const explicit = el.getAttribute("role");
        if (explicit) return explicit;
        const tag = el.tagName.toLowerCase();
        if (tag === "button") return "button";
        if (tag === "a") return "link";
        return "";
      };
      const matches = [...document.querySelectorAll("button, a, [role]")].filter((el) => {
        return implicitRole(el) === role && accessibleName(el) === name;
      });
      if (matches.length !== 1) throw new Error(role + " " + name + " count " + matches.length);
      matches[0].click();
    }

    function openMenu() {
      const button = document.querySelector(".category-filter-btn");
      if (!button) throw new Error("missing category button");
      if (button.getAttribute("aria-expanded") !== "true") button.click();
    }

    function optionNames(group) {
      const block = [...document.querySelectorAll(".category-group")].find((el) => el.getAttribute("aria-label") === group);
      if (!block) return [];
      return [...block.querySelectorAll("[role='option']")].map((el) => flat(el.textContent));
    }

    function clickOption(name) {
      openMenu();
      clickRole("option", name);
    }

    function choose(label, value) {
      const select = [...document.querySelectorAll("select")].find((el) => el.getAttribute("aria-label") === label);
      if (!select) throw new Error("missing select " + label);
      select.value = value;
      select.dispatchEvent(new Event("change", {bubbles: true}));
    }

    function tick(ms) {
      return new Promise(function (resolve) { window.setTimeout(resolve, ms); });
    }

    async function waitFor(pred) {
      const start = Date.now();
      while (Date.now() - start < 3000) {
        if (pred()) return true;
        await tick(15);
      }
      return false;
    }

    function readSave() {
      const article = document.getElementById("tx-noodles");
      const mark = article ? article.querySelector(".saving-mark") : null;
      const amount = article ? article.querySelector('input[aria-label="Amount"]') : null;
      const category = article ? article.querySelector('select[aria-label="Category"]') : null;
      const title = article ? article.querySelector('input[aria-label="Title"]') : null;
      const error = article ? article.querySelector(".save-error") : null;
      return {
        savingText: mark ? flat(mark.textContent) : "",
        busy: mark ? mark.getAttribute("aria-busy") : "",
        amountDisabled: !!(amount && amount.disabled),
        categoryDisabled: !!(category && category.disabled),
        titleDisabled: !!(title && title.disabled),
        categoryValue: category ? category.value : "",
        errorText: error ? flat(error.textContent) : ""
      };
    }

    function openNoodles() {
      const fix = [...document.querySelectorAll("#tx-noodles button")].find((el) => flat(el.textContent) === "Fix tagging");
      if (!fix) throw new Error("no fix tagging");
      fix.click();
    }

    function pickCategory(value) {
      const article = document.getElementById("tx-noodles");
      const select = [...article.querySelectorAll("select")].find((el) => el.getAttribute("aria-label") === "Category");
      if (!select) throw new Error("no category select");
      select.value = value;
      select.dispatchEvent(new Event("change", {bubbles: true}));
    }

    function savedBody(category) {
      const body = fullPayload();
      const found = body.recent.find((item) => item.id === "noodles");
      found.category = category;
      body.ok = true;
      body.message = "Saved.";
      return body;
    }

    async function run() {
      const out = {};
      out.initialFilter = state.categoryFilter;
      setup();
      openMenu();
      out.groups = [...document.querySelectorAll(".category-group")].map((el) => el.getAttribute("aria-label"));
      out.expense = optionNames("Expense");
      out.fixed = optionNames("Fixed");
      out.income = optionNames("Income");
      out.old = optionNames("Old");
      const transport = [...document.querySelectorAll("[role='option']")].find((el) => flat(el.textContent) === "Transport" + " \u00b7 " + "0");
      out.transportColor = getComputedStyle(transport).color;
      out.transportDisabled = !!transport.disabled;
      clickOption("Food" + " \u00b7 " + "3");
      out.green = getComputedStyle(document.querySelector(".category-filter-btn")).backgroundColor;
      out.greenOn = document.querySelector(".category-filter-btn").classList.contains("category-on");
      out.foodSummary = summary();
      out.foodShops = shops();
      out.foodButton = buttonText();
      const search = document.querySelector('input[aria-label="Search transactions"]');
      search.value = "zzzz";
      search.dispatchEvent(new Event("input", {bubbles: true}));
      out.searchEmpty = emptyText();
      search.value = "";
      search.dispatchEvent(new Event("input", {bubbles: true}));
      out.searchBack = shops();
      clickRole("button", "Clear");
      out.clearedButton = buttonText();
      out.clearedSummary = summary();
      out.clearedShops = shops();
      clickOption("Transport" + " \u00b7 " + "0");
      out.transportEmpty = emptyText();
      out.transportSummary = summary();
      clickRole("link", "Clear");
      out.afterTransport = shops();
      clickOption("Retired club (old)" + " \u00b7 " + "1");
      out.oldButton = buttonText();
      out.oldShops = shops();
      out.oldSummary = summary();
      clickRole("button", "Clear");
      clickOption("Income - misc" + " \u00b7 " + "1");
      out.incomeSummary = summary();
      out.incomeShops = shops();
      clickRole("button", "Clear");
      clickOption("Rent or mortgage" + " \u00b7 " + "1");
      out.rentSummary = summary();
      clickRole("button", "Clear");

      clickOption("Food" + " \u00b7 " + "3");
      clickRole("button", "Andy");
      out.alexWait = await waitFor(() => summary().indexOf("$10.00") !== -1);
      out.alexSummary = summary();
      out.alexShops = shops();
      out.alexUrl = urls[urls.length - 1] || "";
      openMenu();
      out.alexExpense = optionNames("Expense");
      document.body.click();
      clickRole("button", "FX");
      out.samWait = await waitFor(() => summary().indexOf("$20.50") !== -1);
      out.samSummary = summary();
      out.samShops = shops();
      out.samUrl = urls[urls.length - 1] || "";

      setup();
      clickOption("Food" + " \u00b7 " + "3");
      const typed = document.querySelector('input[aria-label="Search transactions"]');
      typed.value = "noodles";
      typed.dispatchEvent(new Event("input", {bubbles: true}));
      out.beforeRefresh = summary();
      if (document.activeElement && document.activeElement.blur) document.activeElement.blur();
      boostNoodles = true;
      out.refreshOk = await loadDashboard({quiet: true});
      out.refreshSummary = summary();
      out.refreshQuery = document.querySelector('input[aria-label="Search transactions"]').value;
      out.refreshFilter = state.categoryFilter;
      out.refreshShops = shops();
      failNext = true;
      out.refreshFailed = await loadDashboard({quiet: true});
      out.failedNote = state.refreshNote;
      out.failedSummary = summary();
      out.failedFilter = state.categoryFilter;
      out.failedQuery = state.recentQuery;

      setup();
      clickOption("Food" + " \u00b7 " + "3");
      const urlCount = urls.length;
      choose("Month", "11");
      out.november = emptyText();
      out.novemberSummary = summary();
      out.novemberFilter = state.categoryFilter;
      out.novemberFetched = urls.length !== urlCount;
      choose("Month", "12");
      out.decemberShops = shops();

      clickRole("button", "Month");
      out.monthHeading = document.querySelector("h2") ? document.querySelector("h2").textContent : "";
      clickRole("button", "Transactions");
      out.tabFilter = state.categoryFilter;
      out.tabShops = shops();
      clickRole("button", "Cards");
      out.cardsHeading = document.querySelector("h2") ? document.querySelector("h2").textContent : "";
      clickRole("button", "Transactions");
      out.cardsFilter = state.categoryFilter;
      out.cardsShops = shops();

      setup();
      clickOption("Food" + " \u00b7 " + "3");
      openNoodles();
      pickCategory("Groceries");
      out.saveFailDuring = readSave();
      respond(400, {ok: false, message: "The sheet did not save that."});
      out.saveFailWait = await waitFor(() => {
        const node = document.querySelector("#tx-noodles .save-error");
        return !!(node && node.textContent.indexOf("did not save") !== -1);
      });
      out.saveFailAfter = readSave();
      out.saveFailFilter = state.categoryFilter;
      out.saveFailShops = shops();

      setup();
      clickOption("Food" + " \u00b7 " + "3");
      openNoodles();
      pickCategory("Groceries");
      out.saveDuring = readSave();
      respond(200, savedBody("Groceries"));
      out.saveWait = await waitFor(() => !state.saving && summary().indexOf("$20.50") !== -1);
      out.saveAfterSummary = summary();
      out.saveAfterShops = shops();
      out.saveAfterFilter = state.categoryFilter;
      out.saveEditor = !!document.querySelector("#tx-noodles .edit-box");
      document.querySelector('#tx-noodles button[aria-label="Close"]').click();
      out.saveClosedShops = shops();
      out.saveClosedThere = !!document.getElementById("tx-noodles");

      setup();
      clickOption("Food" + " \u00b7 " + "3");
      clickRole("button", "No category");
      out.missingWait = await waitFor(() => state.categoryFilter === "" && shops().indexOf("Sample blank") !== -1);
      out.missingFilter = state.categoryFilter;
      out.missingShops = shops();
      out.missingButton = buttonText();
      out.missingUrl = urls[urls.length - 1] || "";
      clickOption("Food" + " \u00b7 " + "0");
      out.restoreWait = await waitFor(() => shops().indexOf("Sample noodles") !== -1);
      out.restoreFilter = state.categoryFilter;
      out.restoreMissing = state.missingCategory;
      out.restoreShops = shops();
      out.restoreUrl = urls[urls.length - 1] || "";

      setup();
      clickOption("Groceries" + " \u00b7 " + "1");
      out.beforeTap = shops();
      await openMonthTransaction({id: "noodles", date: "2026-12-02"}, {start: "2026-12-01"});
      out.tapFilter = state.categoryFilter;
      out.tapQuery = state.recentQuery;
      out.tapMissing = state.missingCategory;
      out.tapScope = state.scope;
      out.tapShops = shops();
      out.tapEditor = !!document.querySelector("#tx-noodles .edit-box");

      setup();
      clickOption("Food" + " \u00b7 " + "3");
      await logout();
      out.logoutFilter = state.categoryFilter;
      out.logoutText = document.body.innerText.indexOf("Logged out") !== -1;
      state.categoryFilter = "Food";
      await loginWithWidget({id: 1});
      out.loginFilter = state.categoryFilter;
      out.categoryParam = urls.some((url) => url.indexOf("category=") !== -1 || url.indexOf("categoryFilter") !== -1);
      out.urls = urls.slice();
      return out;
    }

    run().then(function (result) {
      window.__result = result;
    }).catch(function (error) {
      window.__result = {fatal: String(error && error.stack || error)};
    });
  </script>
</body>
</html>
"""


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/dashboard.js":
            body = DASHBOARD_JS.read_bytes()
            content_type = "text/javascript; charset=utf-8"
        elif path == "/dashboard.css":
            body = DASHBOARD_CSS.read_bytes()
            content_type = "text/css; charset=utf-8"
        elif path in ("/", "/harness.html"):
            body = HARNESS.encode()
            content_type = "text/html; charset=utf-8"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt: str, *args) -> None:
        return


def _chrome_bin() -> str:
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found:
            return found
    raise unittest.SkipTest("Chrome is not installed, so the category filter cannot be driven.")


def _devtools_port(profile: Path, proc: subprocess.Popen) -> int:
    marker = profile / "DevToolsActivePort"
    deadline = time.time() + 15
    while time.time() < deadline:
        if proc.poll() is not None:
            detail = (profile / "chrome.log").read_text(encoding="utf-8", errors="replace")[-1500:]
            raise RuntimeError(f"Chrome stopped before its debug port opened.\n{detail}")
        if marker.exists():
            port_text = marker.read_text(encoding="utf-8").splitlines()[0].strip()
            if port_text.isdigit():
                return int(port_text)
        time.sleep(0.05)
    raise RuntimeError("Chrome did not open a debug port.")


def _run_harness() -> dict:
    import importlib.util

    script = ROOT / ".cursor" / "skills" / "verify-getrichbot" / "scripts" / "verify_dashboard.py"
    spec = importlib.util.spec_from_file_location("verify_dashboard_cdp", script)
    if spec is None or spec.loader is None:
        raise RuntimeError("The dashboard verification helper is missing.")
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    profile = Path(os.environ.get("TMPDIR", "/tmp")) / f"getrichbot-category-filter-{port}"
    if profile.exists():
        shutil.rmtree(profile)
    profile.mkdir(parents=True)
    log_path = profile / "chrome.log"
    log_file = log_path.open("w")
    proc = subprocess.Popen(
        [
            _chrome_bin(),
            "--headless=new",
            "--no-sandbox",
            "--disable-gpu",
            "--disable-dev-shm-usage",
            "--disable-extensions",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-sync",
            "--window-size=1280,900",
            "--remote-debugging-port=0",
            "--remote-allow-origins=*",
            f"--user-data-dir={profile}",
            "about:blank",
        ],
        stdout=log_file,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    try:
        debug_port = _devtools_port(profile, proc)
        with helper._Cdp(debug_port) as cdp:
            cdp.call("Page.enable")
            cdp.call("Page.navigate", {"url": f"http://127.0.0.1:{port}/"})
            deadline = time.time() + 20
            result = None
            while time.time() < deadline:
                result = helper._evaluate(cdp, "window.__result || null")
                if result:
                    break
                time.sleep(0.05)
            if not result:
                raise RuntimeError("The category filter harness did not finish.")
            if not result.get("fatal"):
                cdp.call(
                    "Emulation.setDeviceMetricsOverride",
                    {"width": 390, "height": 844, "deviceScaleFactor": 1, "mobile": True},
                )
                result["phone"] = helper._evaluate(
                    cdp,
                    """(() => {
                      const period = document.querySelector(".tx-period");
                      const filter = document.querySelector(".category-filter");
                      const month = document.querySelector('select[aria-label="Month"]');
                      const year = document.querySelector('select[aria-label="Year"]');
                      const search = document.querySelector(".recent-search");
                      const button = document.querySelector(".category-filter-btn");
                      if (!period || !filter || !month || !year || !search || !button) return {ok: false};
                      const filterWidth = filter.getBoundingClientRect().width;
                      const periodWidth = period.getBoundingClientRect().width;
                      const filterTop = filter.getBoundingClientRect().top;
                      const monthTop = month.getBoundingClientRect().top;
                      const yearTop = year.getBoundingClientRect().top;
                      const searchTop = search.getBoundingClientRect().top;
                      button.click();
                      const menu = document.querySelector(".category-menu");
                      const menuWidth = menu ? menu.getBoundingClientRect().width : 0;
                      return {ok: true, filterWidth, periodWidth, filterTop, monthTop, yearTop, searchTop, menuWidth};
                    })()""",
                )
        return result
    finally:
        server.shutdown()
        server.server_close()
        log_file.close()
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
        shutil.rmtree(profile, ignore_errors=True)


class CategoryFilterPageTests(unittest.TestCase):
    def test_filter_on_the_transactions_page(self):
        result = _run_harness()
        if result.get("fatal"):
            self.fail(result["fatal"])

        self.assertEqual(result["initialFilter"], "")
        self.assertEqual(result["groups"], ["Expense", "Fixed", "Income", "Old"])
        self.assertEqual(result["expense"], ["Food" + DOT + "3", "Groceries" + DOT + "1", "Transport" + DOT + "0"])
        self.assertEqual(result["fixed"], ["Rent or mortgage" + DOT + "1"])
        self.assertEqual(result["income"], ["Income - misc" + DOT + "1"])
        self.assertEqual(result["old"], ["Retired club (old)" + DOT + "1"])
        self.assertIn("94, 104, 114", result["transportColor"])
        self.assertFalse(result["transportDisabled"])
        self.assertIn("27, 107, 69", result["green"])
        self.assertTrue(result["greenOn"])
        self.assertEqual(result["foodButton"], "Food")
        self.assertEqual(
            result["foodSummary"],
            "Food · 3 transactions · December 2026 · Spending $30.50 · Income $15.00",
        )
        self.assertNotIn("45.50", result["foodSummary"])
        self.assertEqual(result["foodShops"], ["Sample noodles", "Sample cafe", "Sample mixed"])
        self.assertEqual(result["searchEmpty"], "No Food transactions match that search. Clear")
        self.assertEqual(result["searchBack"], ["Sample noodles", "Sample cafe", "Sample mixed"])
        self.assertEqual(result["clearedButton"], "All categories")
        self.assertEqual(result["clearedSummary"], "")
        self.assertIn("Sample claim", result["clearedShops"])
        self.assertIn("Sample market", result["clearedShops"])
        self.assertEqual(result["transportEmpty"], "No Transport transactions in December 2026. Clear")
        self.assertEqual(result["transportSummary"], "Transport · 0 transactions · December 2026 · $0.00")
        self.assertIn("Sample claim", result["afterTransport"])
        self.assertEqual(result["oldButton"], "Retired club (old)")
        self.assertEqual(result["oldShops"], ["Sample old"])
        self.assertEqual(result["oldSummary"], "Retired club · 1 transaction · December 2026 · $3.00")
        self.assertEqual(result["incomeSummary"], "Income - misc · 1 transaction · December 2026 · $40.00")
        self.assertNotIn("Spending", result["incomeSummary"])
        self.assertEqual(result["incomeShops"], ["Sample pay"])
        self.assertEqual(result["rentSummary"], "Rent or mortgage · 1 transaction · December 2026 · $100.00")
        self.assertNotIn("Income", result["rentSummary"])

        self.assertTrue(result["alexWait"])
        self.assertEqual(
            result["alexSummary"],
            "Food · 2 transactions · December 2026 · Spending $10.00 · Income $15.00",
        )
        self.assertNotIn("25.00", result["alexSummary"])
        self.assertEqual(result["alexShops"], ["Sample noodles", "Sample mixed"])
        self.assertIn("scope=Alex", result["alexUrl"])
        self.assertNotIn("missing=1", result["alexUrl"])
        self.assertEqual(result["alexExpense"], ["Food" + DOT + "2", "Groceries" + DOT + "1", "Transport" + DOT + "0"])
        self.assertTrue(result["samWait"])
        self.assertEqual(result["samSummary"], "Food · 1 transaction · December 2026 · $20.50")
        self.assertEqual(result["samShops"], ["Sample cafe"])
        self.assertIn("scope=Sam", result["samUrl"])

        self.assertEqual(result["beforeRefresh"], "Food · 1 transaction · December 2026 · $10.00")
        self.assertTrue(result["refreshOk"])
        self.assertEqual(result["refreshSummary"], "Food · 1 transaction · December 2026 · $11.00")
        self.assertEqual(result["refreshQuery"], "noodles")
        self.assertEqual(result["refreshFilter"], "Food")
        self.assertEqual(result["refreshShops"], ["Sample noodles"])
        self.assertFalse(result["refreshFailed"])
        self.assertEqual(result["failedNote"], "Could not refresh. The list on screen is unchanged.")
        self.assertEqual(result["failedSummary"], "Food · 1 transaction · December 2026 · $11.00")
        self.assertEqual(result["failedFilter"], "Food")
        self.assertEqual(result["failedQuery"], "noodles")

        self.assertEqual(result["november"], "No Food transactions in November 2026. Clear")
        self.assertEqual(result["novemberSummary"], "Food · 0 transactions · November 2026 · $0.00")
        self.assertEqual(result["novemberFilter"], "Food")
        self.assertFalse(result["novemberFetched"])
        self.assertEqual(result["decemberShops"], ["Sample noodles", "Sample cafe", "Sample mixed"])
        self.assertEqual(result["monthHeading"], "Monthly summary")
        self.assertEqual(result["tabFilter"], "Food")
        self.assertEqual(result["tabShops"], ["Sample noodles", "Sample cafe", "Sample mixed"])
        self.assertEqual(result["cardsHeading"], "Card summary")
        self.assertEqual(result["cardsFilter"], "Food")
        self.assertEqual(result["cardsShops"], ["Sample noodles", "Sample cafe", "Sample mixed"])

        during_fail = result["saveFailDuring"]
        self.assertEqual(during_fail["savingText"], "Saving...")
        self.assertEqual(during_fail["busy"], "true")
        self.assertTrue(during_fail["amountDisabled"])
        self.assertTrue(during_fail["categoryDisabled"])
        self.assertTrue(during_fail["titleDisabled"])
        self.assertEqual(during_fail["categoryValue"], "Groceries")
        self.assertTrue(result["saveFailWait"])
        after_fail = result["saveFailAfter"]
        self.assertEqual(after_fail["savingText"], "")
        self.assertEqual(after_fail["categoryValue"], "Food")
        self.assertIn("did not save", after_fail["errorText"])
        self.assertEqual(result["saveFailFilter"], "Food")
        self.assertIn("Sample noodles", result["saveFailShops"])

        during = result["saveDuring"]
        self.assertEqual(during["savingText"], "Saving...")
        self.assertEqual(during["busy"], "true")
        self.assertTrue(during["amountDisabled"])
        self.assertTrue(during["categoryDisabled"])
        self.assertTrue(during["titleDisabled"])
        self.assertTrue(result["saveWait"])
        self.assertEqual(
            result["saveAfterSummary"],
            "Food · 2 transactions · December 2026 · Spending $20.50 · Income $15.00",
        )
        self.assertNotIn("35.50", result["saveAfterSummary"])
        self.assertEqual(result["saveAfterShops"], ["Sample noodles", "Sample cafe", "Sample mixed"])
        self.assertEqual(result["saveAfterFilter"], "Food")
        self.assertTrue(result["saveEditor"])
        self.assertEqual(result["saveClosedShops"], ["Sample cafe", "Sample mixed"])
        self.assertFalse(result["saveClosedThere"])

        self.assertTrue(result["missingWait"])
        self.assertEqual(result["missingFilter"], "")
        self.assertEqual(result["missingButton"], "All categories")
        self.assertEqual(result["missingShops"], ["Sample blank"])
        self.assertIn("missing=1", result["missingUrl"])
        self.assertTrue(result["restoreWait"])
        self.assertEqual(result["restoreFilter"], "Food")
        self.assertFalse(result["restoreMissing"])
        self.assertEqual(result["restoreShops"], ["Sample noodles", "Sample cafe", "Sample mixed"])
        self.assertNotIn("missing=1", result["restoreUrl"])

        self.assertEqual(result["beforeTap"], ["Sample market"])
        self.assertEqual(result["tapFilter"], "")
        self.assertEqual(result["tapQuery"], "")
        self.assertFalse(result["tapMissing"])
        self.assertEqual(result["tapScope"], "both")
        self.assertIn("Sample pay", result["tapShops"])
        self.assertIn("Sample noodles", result["tapShops"])
        self.assertIn("Sample market", result["tapShops"])
        self.assertTrue(result["tapEditor"])

        self.assertEqual(result["logoutFilter"], "")
        self.assertTrue(result["logoutText"])
        self.assertEqual(result["loginFilter"], "")
        self.assertFalse(result["categoryParam"])

        phone = result.get("phone") or {}
        self.assertTrue(phone.get("ok"), phone)
        self.assertGreaterEqual(phone["filterWidth"], phone["periodWidth"] - 2)
        self.assertGreater(phone["filterTop"], phone["monthTop"] + 8)
        self.assertGreater(phone["filterTop"], phone["yearTop"] + 8)
        self.assertGreater(phone["searchTop"], phone["filterTop"])
        self.assertGreaterEqual(phone["menuWidth"], phone["filterWidth"] - 2)


if __name__ == "__main__":
    unittest.main()
