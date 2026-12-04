"""The Cards spent line follows the Andy or FX chip that is selected."""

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
    addEventListener() {},
    querySelector(selector) {
      return findNode(this, selector, false);
    },
    querySelectorAll(selector) {
      const found = [];
      collectNodes(this, selector, found);
      return found;
    }
  };
}

function classNames(node) {
  return String(node.className || "").split(/\s+/).filter(Boolean);
}

function nodeMatches(node, selector) {
  if (!node || !node.tag) return false;
  if (selector.charAt(0) === ".") return classNames(node).indexOf(selector.slice(1)) !== -1;
  return node.tag === selector;
}

function findNode(node, selector, includeSelf) {
  if (includeSelf && nodeMatches(node, selector)) return node;
  const children = node.children || [];
  for (let i = 0; i < children.length; i += 1) {
    const hit = findNode(children[i], selector, true);
    if (hit) return hit;
  }
  return null;
}

function collectNodes(node, selector, found) {
  const children = node.children || [];
  for (let i = 0; i < children.length; i += 1) {
    if (nodeMatches(children[i], selector)) found.push(children[i]);
    collectNodes(children[i], selector, found);
  }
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
function shownCards() {
  const section = renderCards();
  const line = section.querySelector(".person-totals");
  const totals = [];
  if (line) {
    line.querySelectorAll(".person-total").forEach((item) => {
      totals.push({
        label: item.querySelector("span").textContent,
        spent: item.querySelector("strong").textContent
      });
    });
  }
  const pressed = [];
  section.querySelectorAll(".chip").forEach((chip) => {
    if (chip.attrs["aria-pressed"] === "true") pressed.push(chip.textContent);
  });
  const cards = [];
  section.querySelectorAll("h3").forEach((card) => cards.push(card.textContent));
  return {
    totals: totals,
    pressed: pressed,
    cards: cards,
    payload: state.payload.person_totals.map((person) => person.label)
  };
}
"""


def render_cards(payload: dict, cards: str) -> dict:
    script = "\n".join([
        DOM,
        DASHBOARD_JS.read_text(encoding="utf-8"),
        HARNESS,
        "state.payload = " + json.dumps(payload) + ";",
        "state.cards = " + json.dumps(cards) + ";",
        "state.cycle = 0;",
        "state.openCardKey = '';",
        "console.log(JSON.stringify(shownCards()));",
    ])
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "render-cards.js"
        path.write_text(script, encoding="utf-8")
        result = subprocess.run(
            ["node", str(path)],
            check=True,
            capture_output=True,
            text=True,
        )
    return json.loads(result.stdout)


def cards_payload(people: list[dict], totals: list[dict], *, viewer: str = "Alex", other: str = "Sam") -> dict:
    return {
        "viewer_label": viewer,
        "person_filters": people,
        "person_totals": totals,
        "cards": {
            "title": "Card summary",
            "owner": viewer,
            "other_label": other,
            "error": None,
            "capped": [],
            "uncapped": [
                {
                    "name": "Sample Visa",
                    "period_start": "2026-09-01",
                    "period_end": "2026-09-30",
                    "spent": "18.50",
                    "limits": [],
                    "transactions": [],
                }
            ],
        },
    }


class SelectedPersonTotalTests(unittest.TestCase):
    def setUp(self):
        self.people = [
            {"scope": "Alex", "label": "Andy"},
            {"scope": "Sam", "label": "FX"},
        ]
        self.totals = [
            {"label": "Andy", "scope": "Alex", "spent": "40.00"},
            {"label": "FX", "scope": "Sam", "spent": "12.50"},
        ]
        self.payload = cards_payload(self.people, self.totals)

    def test_andy_chip_shows_only_andys_total(self):
        shown = render_cards(self.payload, "Alex")

        self.assertEqual(shown["totals"], [{"label": "Andy", "spent": "$40.00"}])
        self.assertIn("Andy", shown["pressed"])
        self.assertNotIn("FX", shown["pressed"])
        self.assertEqual(shown["payload"], ["Andy", "FX"])
        self.assertEqual(shown["cards"], ["Sample Visa"])

    def test_fx_chip_shows_only_fxs_total(self):
        shown = render_cards(self.payload, "Sam")

        self.assertEqual(shown["totals"], [{"label": "FX", "spent": "$12.50"}])
        self.assertIn("FX", shown["pressed"])
        self.assertNotIn("Andy", shown["pressed"])
        self.assertEqual(shown["payload"], ["Andy", "FX"])
        self.assertEqual(shown["cards"], ["Sample Visa"])

    def test_mine_and_other_use_the_same_selected_person(self):
        mine = render_cards(self.payload, "mine")
        other = render_cards(self.payload, "other")

        self.assertEqual(mine["totals"], [{"label": "Andy", "spent": "$40.00"}])
        self.assertEqual(other["totals"], [{"label": "FX", "spent": "$12.50"}])
        self.assertIn("Current", mine["pressed"])
        self.assertNotIn("Previous", mine["pressed"])

    def test_a_person_with_no_cards_still_shows_zero(self):
        payload = cards_payload(self.people, [
            {"label": "Andy", "scope": "Alex", "spent": "40.00"},
            {"label": "FX", "scope": "Sam", "spent": "0.00"},
        ])

        shown = render_cards(payload, "Sam")

        self.assertEqual(shown["totals"], [{"label": "FX", "spent": "$0.00"}])

    def test_one_configured_person_shows_that_total(self):
        payload = cards_payload(
            [{"scope": "Alex", "label": "Andy"}],
            [
                {"label": "Andy", "scope": "Alex", "spent": "0.00"},
                {"label": "FX", "scope": "Sam", "spent": "12.50"},
            ],
            other="",
        )

        shown = render_cards(payload, "mine")

        self.assertEqual(shown["totals"], [{"label": "Andy", "spent": "$0.00"}])
        self.assertNotIn("Andy", shown["pressed"])
        self.assertNotIn("FX", shown["pressed"])
        self.assertEqual(shown["payload"], ["Andy", "FX"])


if __name__ == "__main__":
    unittest.main()
