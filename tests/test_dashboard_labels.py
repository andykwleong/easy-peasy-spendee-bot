"""Transactions payment labels and the order of mail that was not logged."""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_JS = ROOT / "getrichbot" / "dashboard.js"

DOM = r"""
function makeNode(tag) {
  return {
    tag: tag || "",
    className: "",
    textContent: "",
    type: "",
    children: [],
    attrs: {},
    append() {
      for (let i = 0; i < arguments.length; i += 1) {
        const node = arguments[i];
        if (node !== null && node !== undefined) this.children.push(node);
      }
    },
    setAttribute(name, value) {
      this.attrs[name] = String(value);
    },
    addEventListener() {}
  };
}
const document = {
  hidden: false,
  querySelector() { return makeNode("div"); },
  createElement(tag) { return makeNode(tag); },
  createTextNode(text) { return { textContent: String(text), children: [] }; },
  addEventListener() {}
};
const window = {
  addEventListener() {},
  scrollX: 0,
  scrollY: 0,
  scrollTo() {},
  setTimeout() { return 0; },
  clearTimeout() {}
};
globalThis.document = document;
globalThis.window = window;
globalThis.navigator = {};
"""

HARNESS = r"""
function titlesIn(node, found) {
  if (!node) return;
  if (String(node.className || "").split(/\s+/).indexOf("eval-card-title") !== -1) {
    found.push(node.textContent);
  }
  (node.children || []).forEach((child) => titlesIn(child, found));
}

function shown(rows) {
  const lines = {};
  rows.forEach((row) => {
    lines[row.payment_method + "|" + row.payment_owner + "|" + row.logged_by] = cardLine(row);
  });
  const info = {
    today: "2026-09-26",
    emails: [
      {date: "2026-09-25", subject: "Sheet start", sender: "a@example.com", result: "fail", reason: "No amount", message_id: "old"},
      {date: "2026-09-20", subject: "Sample cafe", sender: "b@example.com", result: "pass", reason: "Logged", message_id: "cafe"},
      {date: "2026-08-02", subject: "August miss", sender: "d@example.com", result: "fail", reason: "No amount", message_id: "aug"},
      {date: "2026-09-12", subject: "Quiet note", sender: "c@example.com", result: "fail", reason: "No amount", message_id: "quiet"}
    ]
  };
  const september = [];
  const allTime = [];
  titlesIn(renderEmailEval(info, "2026-09"), september);
  titlesIn(renderEmailEval(info, "all"), allTime);
  return {lines: lines, september: september, allTime: allTime, months: evalMonths(info)};
}
"""


def render_labels(rows: list[dict]) -> dict:
    script = "\n".join([
        DOM,
        DASHBOARD_JS.read_text(encoding="utf-8"),
        HARNESS,
        "console.log(JSON.stringify(shown(" + json.dumps(rows) + ")));",
    ])
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "labels.js"
        path.write_text(script, encoding="utf-8")
        result = subprocess.run(["node", str(path)], check=True, capture_output=True, text=True)
    return json.loads(result.stdout)


class DashboardLabelTests(unittest.TestCase):
    def test_cash_and_paynow_are_not_labeled_as_cards(self):
        shown = render_labels([
            {"payment_method": "PayNow", "payment_owner": "Alex", "logged_by": "Sam"},
            {"payment_method": "paynow", "payment_owner": "", "logged_by": "Sam"},
            {"payment_method": " Cash/PayNow ", "payment_owner": "Alex", "logged_by": "Sam"},
            {"payment_method": "cash/paynow", "payment_owner": "", "logged_by": "Alex"},
            {"payment_method": "Sample Visa", "payment_owner": "Alex", "logged_by": "Sam"},
            {"payment_method": "Sample Visa", "payment_owner": "", "logged_by": "Sam"},
            {"payment_method": "Cash", "payment_owner": "Alex", "logged_by": "Sam"},
            {"payment_method": "", "payment_owner": "", "logged_by": "Alex"},
        ])
        lines = shown["lines"]
        self.assertEqual(lines["PayNow|Alex|Sam"], "Cash/PayNow · Alex’s")
        self.assertEqual(lines["paynow||Sam"], "Cash/PayNow · Sam’s")
        self.assertEqual(lines[" Cash/PayNow |Alex|Sam"], "Cash/PayNow · Alex’s")
        self.assertEqual(lines["cash/paynow||Alex"], "Cash/PayNow · Alex’s")
        self.assertEqual(lines["Sample Visa|Alex|Sam"], "Card Sample Visa · Alex’s")
        self.assertEqual(lines["Sample Visa||Sam"], "Card Sample Visa")
        self.assertEqual(lines["Cash|Alex|Sam"], "Card Cash · Alex’s")
        self.assertEqual(lines["||Alex"], "No card")

    def test_unlogged_mail_is_newest_append_first_and_month_chips_stay(self):
        shown = render_labels([
            {"payment_method": "Sample Visa", "payment_owner": "Alex", "logged_by": "Alex"},
        ])
        self.assertEqual(shown["september"], ["Quiet note", "Sheet start"])
        self.assertEqual(shown["allTime"], ["Quiet note", "August miss", "Sheet start"])
        self.assertEqual(shown["months"], ["2026-09", "2026-08"])
