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

EDITOR_CONTROLS = ("Category", "Title", "Amount", "Card", "Channel", "Claim", "Save", "Close")
SHEET_ERROR = "I could not read the Google Sheet just now. Nothing was changed. Try again in a moment."
TIMEOUT_ERROR = "That save took too long. Refresh to check whether it saved."

HARNESS = r"""<!DOCTYPE html>
<html>
<head>
  <meta charset="utf-8">
  <link rel="stylesheet" href="/dashboard.css">
</head>
<body>
  <div id="app"></div>
  <div id="spacer" style="height:4000px"></div>
  <script>
    const realAdd = window.addEventListener.bind(window);
    window.addEventListener = function (type, fn, options) {
      if (type === "load") return;
      return realAdd(type, fn, options);
    };
    const scheduled = [];
    const realSetTimeout = window.setTimeout.bind(window);
    window.setTimeout = function (fn, ms) {
      const delay = Number(ms);
      scheduled.push(delay);
      const extra = Array.prototype.slice.call(arguments, 2);
      const shortened = delay >= 30000 ? 400 : delay;
      return realSetTimeout.apply(null, [fn, shortened].concat(extra));
    };
  </script>
  <script src="/dashboard.js"></script>
  <script>
    const held = [];
    let lastEdit = null;
    window.fetch = function (url, opts) {
      const target = String(url);
      if (target.indexOf("/api/dashboard/delete") !== -1) {
        const requested = opts && opts.body ? JSON.parse(opts.body) : {};
        const body = JSON.parse(JSON.stringify(state.payload));
        body.ok = true;
        body.recent = (body.recent || []).filter(function (row) { return row.id !== requested.id; });
        return Promise.resolve(new Response(JSON.stringify(body), {
          status: 200,
          headers: {"Content-Type": "application/json"}
        }));
      }
      if (target.indexOf("/api/dashboard/edit") === -1) {
        return Promise.reject(new Error("unexpected " + target));
      }
      lastEdit = {
        body: opts && opts.body ? JSON.parse(opts.body) : null,
        hasSignal: !!(opts && opts.signal)
      };
      return new Promise(function (resolve, reject) {
        const signal = opts && opts.signal;
        const rejectAbort = function () {
          reject(new DOMException("The operation was aborted.", "AbortError"));
        };
        if (signal) {
          if (signal.aborted) {
            rejectAbort();
            return;
          }
          signal.addEventListener("abort", rejectAbort);
        }
        held.push({resolve: resolve, reject: reject});
      });
    };

    function basePayload() {
      return {
        viewer_label: "Alex",
        transaction_current: "2026-09",
        transaction_months: [{id: "2026-09", year: "2026", month: "09", label: "September"}],
        person_filters: [{label: "Andy", scope: "Alex"}, {label: "FX", scope: "Sam"}],
        recent: [
          {
            id: "aa1001",
            source: "expense",
            description: "Sample cafe",
            date: "2026-09-20",
            amount: "18.50",
            category: "Food",
            kind: "expense",
            logged_by: "Alex",
            payment_method: "Sample Visa",
            payment_owner: "Alex",
            payment_channel: "Online",
            status: "Confirmed"
          },
          {
            id: "bb2002",
            source: "expense",
            description: "Sample market",
            date: "2026-09-18",
            amount: "12.40",
            category: "Groceries",
            kind: "expense",
            logged_by: "Sam",
            payment_method: "Sample Mastercard",
            payment_owner: "Sam",
            payment_channel: "PayWave",
            status: "Confirmed"
          }
        ],
        edit_choices: {
          expense_categories: ["Food", "Groceries"],
          income_categories: ["Income - misc"],
          fixed_categories: [],
          category_picker: ["Food", "Groceries", "Income - misc"],
          cards_loaded: true,
          cards: [
            {owner: "Alex", name: "Sample Visa", credit_card: true, channels: ["Online", "PayWave"]},
            {owner: "Sam", name: "Sample Mastercard", credit_card: true, channels: ["Online", "PayWave"]}
          ]
        }
      };
    }

    function settleHeld() {
      while (held.length) {
        held.shift().reject(new DOMException("The operation was aborted.", "AbortError"));
      }
    }

    function tick(ms) {
      return new Promise(function (resolve) { realSetTimeout(resolve, ms); });
    }

    async function setup() {
      settleHeld();
      await tick(20);
      state.saving = null;
      state.savedNote = "";
      state.saveError = "";
      state.editingId = "aa1001";
      state.view = "recent";
      state.scope = "Alex";
      state.loggedOut = true;
      state.payload = basePayload();
      document.documentElement.style.height = "4000px";
      document.body.style.minHeight = "4000px";
      render();
      window.scrollTo(0, 900);
    }

    function read() {
      const article = document.getElementById("tx-aa1001");
      const other = document.getElementById("tx-bb2002");
      const box = article ? article.querySelector(".edit-box") : null;
      const controls = article ? [...article.querySelectorAll("select, input, button")].map(function (el) {
        return {
          name: (el.getAttribute("aria-label") || el.textContent || "").replace(/\s+/g, " ").trim(),
          disabled: !!el.disabled,
          value: "value" in el ? el.value : ""
        };
      }) : [];
      const mark = article ? article.querySelector(".saving-mark") : null;
      const error = article ? article.querySelector(".save-error") : null;
      const note = article ? article.querySelector(".saved-note") : null;
      const otherFix = other && [...other.querySelectorAll("button")].find(function (el) {
        return (el.textContent || "").replace(/\s+/g, " ").trim() === "Fix tagging";
      });
      const active = document.activeElement;
      const colorOf = function (node) {
        if (!node) return "";
        return window.getComputedStyle(node).color;
      };
      const field = function (selector) {
        const node = article && article.querySelector(selector);
        return node ? node.value : "";
      };
      return {
        scrollY: window.scrollY,
        shop: article && article.querySelector(".merchant") ? article.querySelector(".merchant").textContent : "",
        focusInside: !!(active && active.closest && active.closest("#tx-aa1001")),
        category: field('select[aria-label="Category"]'),
        title: field('input[aria-label="Title"]'),
        amount: field('input[aria-label="Amount"]'),
        card: field('select[aria-label="Card"]'),
        channel: field('select[aria-label="Channel"]'),
        savingText: mark ? mark.textContent.replace(/\s+/g, " ").trim() : "",
        markBusy: mark ? mark.getAttribute("aria-busy") : "",
        boxBusy: box ? box.getAttribute("aria-busy") : "",
        spins: article ? [...article.querySelectorAll(".delete-spin")].map(function (el) { return el.className; }) : [],
        spinWidth: article && article.querySelector(".delete-spin") ? window.getComputedStyle(article.querySelector(".delete-spin")).width : "",
        errorText: error ? error.textContent : "",
        errorColor: colorOf(error),
        noteText: note ? note.textContent : "",
        noteColor: colorOf(note),
        controls: controls,
        otherDisabled: otherFix ? !!otherFix.disabled : null,
        editorOpen: !!box,
        request: lastEdit
      };
    }

    function okBody(patch) {
      const body = JSON.parse(JSON.stringify(state.payload));
      body.ok = true;
      body.message = "Saved.";
      Object.assign(body.recent[0], patch);
      return body;
    }

    function respond(status, payload) {
      const pending = held.shift();
      pending.resolve(new Response(JSON.stringify(payload), {
        status: status,
        headers: {"Content-Type": "application/json"}
      }));
    }

    async function waitFor(pred) {
      const start = Date.now();
      while (Date.now() - start < 1500) {
        if (pred()) return true;
        await tick(15);
      }
      return false;
    }

    function staleSaved(patch) {
      const body = JSON.parse(JSON.stringify(state.payload));
      body.ok = true;
      body.message = "Saved.";
      Object.assign(body.recent[0], patch);
      return body;
    }

    function saveSnapshot() {
      const category = document.querySelector('#tx-aa1001 select[aria-label="Category"]');
      const shop = document.querySelector("#tx-aa1001 .merchant");
      return {
        saving: state.saving ? state.saving.id : null,
        savingText: (document.body.innerText || "").indexOf("Saving") !== -1,
        cafeThere: !!document.getElementById("tx-aa1001"),
        marketThere: !!document.getElementById("tx-bb2002"),
        editingId: state.editingId,
        cafeOpen: !!document.querySelector("#tx-aa1001 .edit-box"),
        marketOpen: !!document.querySelector("#tx-bb2002 .edit-box"),
        category: category ? category.value : "",
        cafeShop: shop ? shop.textContent : ""
      };
    }

    async function deleteShop(shop) {
      const opener = [...document.querySelectorAll("button")].find(function (el) {
        return (el.getAttribute("aria-label") || "") === "Delete " + shop;
      });
      if (!opener) throw new Error("no delete button for " + shop);
      opener.click();
      const confirm = [...document.querySelectorAll("button")].find(function (el) {
        return el.classList.contains("danger") && !el.classList.contains("danger-text");
      });
      if (!confirm) throw new Error("no confirm delete");
      confirm.click();
      const closed = await waitFor(function () { return !document.querySelector(".modal"); });
      if (!closed) throw new Error("delete dialog stayed open");
    }

    function pick(selector, value) {
      const select = document.querySelector(selector);
      select.focus();
      window.scrollTo(0, 1200);
      select.value = value;
      select.dispatchEvent(new Event("change", {bubbles: true}));
      return select;
    }

    async function run() {
      const out = {};
      await setup();
      pick('#tx-aa1001 select[aria-label="Category"]', "Groceries");
      out.categoryDuring = read();
      respond(400, {ok: false, message: "The sheet did not save that."});
      out.categoryErrorWait = await waitFor(function () {
        return !!document.querySelector("#tx-aa1001 .save-error, #tx-aa1001 .saved-note");
      });
      out.categoryError = read();

      await setup();
      const timeoutMarks = scheduled.length;
      pick('#tx-aa1001 select[aria-label="Category"]', "Groceries");
      out.timeoutDuring = read();
      out.timeoutWait = await waitFor(function () {
        const node = document.querySelector("#tx-aa1001 .save-error");
        return !!(node && node.textContent.indexOf("too long") !== -1);
      });
      out.timeoutAfter = read();
      out.timeoutDelays = scheduled.slice(timeoutMarks);

      await setup();
      pick('#tx-aa1001 select[aria-label="Category"]', "Groceries");
      held.shift().reject(new TypeError("Failed to fetch"));
      out.networkWait = await waitFor(function () {
        return !!document.querySelector("#tx-aa1001 .save-error, #tx-aa1001 .saved-note");
      });
      out.network = read();

      await setup();
      pick('#tx-aa1001 select[aria-label="Category"]', "Groceries");
      respond(200, okBody({category: "Groceries"}));
      out.successWait = await waitFor(function () {
        const note = document.querySelector("#tx-aa1001 .saved-note");
        return !!(note && note.textContent === "Saved.");
      });
      out.success = read();

      await setup();
      const title = document.querySelector('#tx-aa1001 input[aria-label="Title"]');
      title.focus();
      title.value = "Night market";
      title.dispatchEvent(new Event("change", {bubbles: true}));
      out.titleDuring = read();

      await setup();
      const amount = document.querySelector('#tx-aa1001 input[aria-label="Amount"]');
      amount.focus();
      amount.value = "23.20";
      amount.dispatchEvent(new Event("change", {bubbles: true}));
      out.amountDuring = read();

      await setup();
      pick('#tx-aa1001 select[aria-label="Card"]', "Sam\nSample Mastercard");
      out.cardDuring = read();

      await setup();
      pick('#tx-aa1001 select[aria-label="Channel"]', "PayWave");
      out.channelDuring = read();

      await setup();
      const claim = [...document.querySelectorAll("#tx-aa1001 button")].find(function (el) {
        return (el.textContent || "").trim() === "Claim";
      });
      claim.click();
      out.claimDuring = read();

      await setup();
      const titleInput = document.querySelector('#tx-aa1001 input[aria-label="Title"]');
      titleInput.value = "Night market";
      const save = [...document.querySelectorAll("#tx-aa1001 button")].find(function (el) {
        return (el.textContent || "").trim() === "Save";
      });
      save.click();
      out.saveDuring = read();
      if (held.length) {
        respond(200, okBody({description: "Night market"}));
        await waitFor(function () { return !document.querySelector("#tx-aa1001 .edit-box"); });
      }
      out.saveAfter = read();

      await setup();
      pick('#tx-aa1001 select[aria-label="Category"]', "Groceries");
      const staleOther = staleSaved({category: "Groceries"});
      await deleteShop("Sample market");
      respond(200, staleOther);
      out.deleteOtherWait = await waitFor(function () { return !state.saving; });
      out.deleteOther = saveSnapshot();

      await setup();
      pick('#tx-aa1001 select[aria-label="Category"]', "Groceries");
      const staleSame = staleSaved({category: "Groceries"});
      await deleteShop("Sample cafe");
      respond(200, staleSame);
      out.deleteSameWait = await waitFor(function () { return !state.saving; });
      out.deleteSame = saveSnapshot();

      await setup();
      const switchTitle = document.querySelector('#tx-aa1001 input[aria-label="Title"]');
      switchTitle.value = "Night market";
      const switchSave = [...document.querySelectorAll("#tx-aa1001 button")].find(function (el) {
        return (el.textContent || "").trim() === "Save";
      });
      switchSave.click();
      const otherFix = [...document.querySelectorAll("#tx-bb2002 button")].find(function (el) {
        return (el.textContent || "").trim() === "Fix tagging";
      });
      otherFix.click();
      respond(200, staleSaved({description: "Night market"}));
      out.switchWait = await waitFor(function () { return !state.saving; });
      out.switchAfter = saveSnapshot();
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
    raise unittest.SkipTest("Chrome is not installed, so the editor cannot be driven.")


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
    profile = Path(os.environ.get("TMPDIR", "/tmp")) / f"getrichbot-edit-saving-{port}"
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
            deadline = time.time() + 15
            result = None
            while time.time() < deadline:
                result = helper._evaluate(cdp, "window.__result || null")
                if result:
                    break
                time.sleep(0.05)
        if not result:
            raise RuntimeError("The editor harness did not finish.")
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


def _control(snap: dict, name: str) -> dict:
    matches = [item for item in snap["controls"] if item["name"] == name]
    if len(matches) != 1:
        raise AssertionError(f"{name} appeared {len(matches)} times in {json.dumps(snap, indent=2)}")
    return matches[0]


def _redder_than_green(color: str) -> bool:
    parts = [int(piece) for piece in color.replace("rgb(", "").replace(")", "").split(",")[:3]]
    return len(parts) == 3 and parts[0] > parts[1] and parts[0] > parts[2]


def _greener_than_red(color: str) -> bool:
    parts = [int(piece) for piece in color.replace("rgb(", "").replace(")", "").split(",")[:3]]
    return len(parts) == 3 and parts[1] > parts[0]


class FixTaggingSaveUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.result = _run_harness()

    def test_harness_finished(self) -> None:
        self.assertNotIn("fatal", self.result, self.result.get("fatal"))

    def test_category_save_shows_spinner_and_keeps_the_choice(self) -> None:
        snap = self.result["categoryDuring"]
        self.assertEqual(snap["category"], "Groceries", json.dumps(snap, indent=2))
        self.assertEqual(snap["savingText"], "Saving...")
        self.assertEqual(snap["markBusy"], "true")
        self.assertEqual(snap["boxBusy"], "true")
        self.assertEqual(snap["spins"], ["delete-spin send-spin"])
        self.assertEqual(snap["spinWidth"], "16px")
        self.assertGreaterEqual(snap["scrollY"], 1100, snap["scrollY"])
        self.assertTrue(snap["focusInside"], snap.get("focusInside"))
        self.assertFalse(snap["otherDisabled"])
        self.assertTrue(snap["request"]["hasSignal"])
        self.assertEqual(snap["request"]["body"]["field"], "category")
        self.assertEqual(snap["request"]["body"]["value"], "Groceries")
        for name in EDITOR_CONTROLS:
            self.assertTrue(_control(snap, name)["disabled"], name)
        self.assertFalse(_control(snap, "Delete Sample cafe")["disabled"])

    def test_failed_save_reverts_and_uses_a_red_warning(self) -> None:
        snap = self.result["categoryError"]
        self.assertTrue(self.result["categoryErrorWait"], json.dumps(snap, indent=2))
        self.assertEqual(snap["category"], "Food")
        self.assertEqual(snap["errorText"], "The sheet did not save that.")
        self.assertEqual(snap["noteText"], "")
        self.assertTrue(_redder_than_green(snap["errorColor"]), snap["errorColor"])
        self.assertEqual(snap["savingText"], "")
        self.assertEqual(snap["spins"], [])
        self.assertFalse(_control(snap, "Category")["disabled"])
        self.assertFalse(snap["otherDisabled"])

    def test_timeout_reverts_to_the_last_saved_category(self) -> None:
        snap = self.result["timeoutAfter"]
        self.assertIn(30000, self.result["timeoutDelays"], self.result["timeoutDelays"])
        self.assertTrue(self.result["timeoutWait"], json.dumps(snap, indent=2))
        self.assertEqual(self.result["timeoutDuring"]["category"], "Groceries")
        self.assertEqual(snap["category"], "Food")
        self.assertEqual(snap["errorText"], TIMEOUT_ERROR)
        self.assertEqual(snap["noteText"], "")
        self.assertTrue(_redder_than_green(snap["errorColor"]), snap["errorColor"])
        self.assertEqual(snap["savingText"], "")
        self.assertFalse(_control(snap, "Category")["disabled"])

    def test_network_failure_reverts_without_the_green_note(self) -> None:
        snap = self.result["network"]
        self.assertTrue(self.result["networkWait"], json.dumps(snap, indent=2))
        self.assertEqual(snap["category"], "Food")
        self.assertEqual(snap["errorText"], SHEET_ERROR)
        self.assertEqual(snap["noteText"], "")
        self.assertTrue(_redder_than_green(snap["errorColor"]), snap["errorColor"])
        self.assertFalse(_control(snap, "Category")["disabled"])

    def test_successful_save_stays_green(self) -> None:
        snap = self.result["success"]
        self.assertTrue(self.result["successWait"], json.dumps(snap, indent=2))
        self.assertEqual(snap["category"], "Groceries")
        self.assertEqual(snap["noteText"], "Saved.")
        self.assertEqual(snap["errorText"], "")
        self.assertTrue(_greener_than_red(snap["noteColor"]), snap["noteColor"])
        self.assertEqual(snap["savingText"], "")
        self.assertFalse(_control(snap, "Category")["disabled"])

    def test_title_amount_card_and_channel_keep_the_new_value(self) -> None:
        title = self.result["titleDuring"]
        amount = self.result["amountDuring"]
        card = self.result["cardDuring"]
        channel = self.result["channelDuring"]
        self.assertEqual(title["title"], "Night market", json.dumps(title, indent=2))
        self.assertEqual(title["savingText"], "Saving...")
        self.assertTrue(_control(title, "Title")["disabled"])
        self.assertTrue(_control(title, "Close")["disabled"])
        self.assertEqual(amount["amount"], "23.20", json.dumps(amount, indent=2))
        self.assertEqual(amount["savingText"], "Saving...")
        self.assertTrue(_control(amount, "Amount")["disabled"])
        self.assertEqual(card["card"], "Sam\nSample Mastercard", json.dumps(card, indent=2))
        self.assertEqual(card["savingText"], "Saving...")
        self.assertTrue(_control(card, "Card")["disabled"])
        self.assertEqual(channel["channel"], "PayWave", json.dumps(channel, indent=2))
        self.assertEqual(channel["savingText"], "Saving...")
        self.assertTrue(_control(channel, "Channel")["disabled"])
        self.assertFalse(title["otherDisabled"])

    def test_claim_spinner_stays_and_the_row_locks(self) -> None:
        snap = self.result["claimDuring"]
        self.assertEqual(snap["spins"], ["delete-spin"], json.dumps(snap, indent=2))
        self.assertEqual(snap["spinWidth"], "40px")
        self.assertEqual(snap["savingText"], "")
        self.assertEqual(snap["category"], "Food")
        self.assertEqual(snap["boxBusy"], "true")
        self.assertTrue(_control(snap, "Category")["disabled"])
        self.assertTrue(_control(snap, "Save")["disabled"])
        self.assertTrue(_control(snap, "Close")["disabled"])
        self.assertFalse(_control(snap, "Delete Sample cafe")["disabled"])
        self.assertFalse(snap["otherDisabled"])

    def test_save_button_keeps_the_editor_until_the_sheet_answers(self) -> None:
        during = self.result["saveDuring"]
        after = self.result["saveAfter"]
        self.assertTrue(during["editorOpen"], json.dumps(during, indent=2))
        self.assertEqual(during["title"], "Night market")
        self.assertEqual(during["savingText"], "Saving...")
        self.assertTrue(_control(during, "Save")["disabled"])
        self.assertFalse(after["editorOpen"], json.dumps(after, indent=2))
        self.assertEqual(after["shop"], "Night market")

    def test_delete_during_a_save_clears_saving(self) -> None:
        other = self.result["deleteOther"]
        same = self.result["deleteSame"]
        self.assertTrue(self.result["deleteOtherWait"], json.dumps(other, indent=2))
        self.assertIsNone(other["saving"])
        self.assertFalse(other["savingText"])
        self.assertFalse(other["marketThere"])
        self.assertTrue(other["cafeThere"])
        self.assertEqual(other["category"], "Food")
        self.assertTrue(self.result["deleteSameWait"], json.dumps(same, indent=2))
        self.assertIsNone(same["saving"])
        self.assertFalse(same["savingText"])
        self.assertFalse(same["cafeThere"])
        self.assertTrue(same["marketThere"])

    def test_save_does_not_close_a_different_open_row(self) -> None:
        after = self.result["switchAfter"]
        self.assertTrue(self.result["switchWait"], json.dumps(after, indent=2))
        self.assertEqual(after["editingId"], "bb2002")
        self.assertTrue(after["marketOpen"])
        self.assertFalse(after["cafeOpen"])
        self.assertIsNone(after["saving"])
        self.assertEqual(after["cafeShop"], "Night market")


if __name__ == "__main__":
    unittest.main()
