"""Uncapped cards show the period spend without a limit bar."""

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
    style: {},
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
  activeElement: null,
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
function classNames(node) {
  return String(node.className || "").split(/\s+/).filter(Boolean);
}

function inspect(card) {
  const article = renderCard(card);
  const texts = [];
  const bars = [];
  function walk(node) {
    if (!node || typeof node !== "object") return;
    if (classNames(node).indexOf("bar") !== -1) {
      const fill = (node.children || [])[0] || {};
      bars.push({
        fill: String(fill.className || ""),
        width: fill.style ? String(fill.style.width || "") : ""
      });
    }
    const children = node.children || [];
    if (node.textContent && !children.length) texts.push(node.textContent);
    children.forEach(walk);
  }
  walk(article);
  return { texts: texts, bars: bars };
}
"""


def render_pair() -> dict:
    script = "\n".join([
        DOM,
        DASHBOARD_JS.read_text(encoding="utf-8"),
        HARNESS,
        "state.payload = " + json.dumps({"cards": {"owner": "Alex"}}) + ";",
        "state.openCardKey = '';",
        "const uncapped = inspect(" + json.dumps({
            "name": "Sample Cashback",
            "period_start": "2026-09-01",
            "period_end": "2026-09-30",
            "spent": "12.00",
            "limits": [],
            "transactions": [],
        }) + ");",
        "const capped = inspect(" + json.dumps({
            "name": "Sample Visa",
            "period_start": "2026-09-01",
            "period_end": "2026-09-30",
            "spent": "18.50",
            "limits": [{
                "label": "All spending",
                "spent": "18.50",
                "limit": "100.00",
                "percent": "18.5000",
                "percent_label": "18",
                "band": "green",
            }],
            "transactions": [],
        }) + ");",
        "console.log(JSON.stringify({uncapped: uncapped, capped: capped}));",
    ])
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "render-card-bar.js"
        path.write_text(script, encoding="utf-8")
        result = subprocess.run(
            ["node", str(path)],
            check=True,
            capture_output=True,
            text=True,
        )
    return json.loads(result.stdout)


class CardBarTests(unittest.TestCase):
    def test_uncapped_cards_have_no_bar_and_capped_cards_keep_one(self):
        shown = render_pair()
        uncapped = shown["uncapped"]
        capped = shown["capped"]

        self.assertEqual(uncapped["bars"], [])
        self.assertIn("No cap", uncapped["texts"])
        self.assertIn("1 Sep 2026 to 30 Sep 2026", uncapped["texts"])
        self.assertIn("$12.00 this period", uncapped["texts"])
        self.assertIn("No spending limit", uncapped["texts"])
        self.assertNotIn("No limit set · still shown", uncapped["texts"])

        self.assertEqual(capped["bars"], [{"fill": "fill-green", "width": "18.5%"}])
        self.assertIn("All spending", capped["texts"])
        self.assertIn("18%", capped["texts"])
        self.assertIn("$18.50 of $100.00", capped["texts"])
        self.assertNotIn("No cap", capped["texts"])
        self.assertNotIn("No spending limit", capped["texts"])
