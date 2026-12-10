"""HTML bank mail is turned into lines before the shop label is read.

DBS alerts are HTML only. A tag replaced with a space left To: in the middle
of one long line, so the recipient name was missed. Names here are the masked
samples. No real household name is stored.
"""

from __future__ import annotations

import base64
import unittest
from datetime import date
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from getrichbot.cards import parse_payment_config
from getrichbot.email_mail import INCOME_MISC
from getrichbot.email_mail import build_expense_row
from getrichbot.email_mail import decide_mail
from getrichbot.gmail_api import parse_gmail_message

SINGAPORE = ZoneInfo("Asia/Singapore")
TODAY = date(2026, 12, 6)


def _encode(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode()


def _html_message(fragment: str) -> dict:
    return {
        "payload": {
            "mimeType": "text/html",
            "headers": [
                {"name": "Subject", "value": "iBanking Alerts"},
                {"name": "From", "value": "alerts@bank.example"},
            ],
            "body": {"data": _encode(fragment)},
        }
    }


def html_body(fragment: str) -> str:
    return parse_gmail_message(_html_message(fragment)).body


def _config():
    return parse_payment_config(
        [
            ["Payment Method", "Owner", "Type", "Cycle Type", "Cycle Start Day", "Active", "Last 4"],
            ["UOB Sample Visa", "Me", "Credit Card", "Calendar", "1", "TRUE", "1111"],
            ["OCBC Sample", "Me", "Credit Card", "Calendar", "1", "TRUE", "9639"],
        ],
        [
            ["Payment Method", "Owner", "Category", "Payment Channel", "Limit Amount", "Active"],
            ["UOB Sample Visa", "Me", "All", "Online", "500", "TRUE"],
            ["OCBC Sample", "Me", "All", "All", "", "TRUE"],
        ],
    )


def decide(subject: str, body: str):
    config = _config()
    return decide_mail(
        subject,
        body,
        ("person-a@example.com",),
        forwarders={"person-a@example.com": "Me"},
        methods=config.payment_methods,
        categories=("Food", "Groceries", "Entertainment", INCOME_MISC),
        channels_for=config.channel_options_for,
        category_for=lambda shop, logged_by, body="": None,
        today=TODAY,
    )


def titled(decision):
    return build_expense_row(
        decision,
        chat_id=-100,
        now=datetime(2026, 12, 5, 10, 34, tzinfo=SINGAPORE),
    )


def bank_table(to_value: str, amount: str, when: str) -> str:
    rows = (
        f"<tr><td>Date & Time:</td><td> {when}</td></tr>"
        f"<tr><td>Amount:</td><td> {amount}</td></tr>"
        "<tr><td>From:</td><td> JOINT NICKNAME Joint Account A/C ending 7926</td></tr>"
        f"<tr><td>To:</td><td> {to_value}</td></tr>"
    )
    return f"<html><head><style>body {{ color: #111; }}</style></head><body><table>{rows}</table></body></html>"


class HtmlMailTests(unittest.TestCase):
    def test_dbs_table_puts_to_and_amount_at_the_start_of_a_line(self):
        body = html_body(
            bank_table(
                "MELIXXX LEOXX LX MEX (MOBILE ending 8984)",
                "SGD26.00",
                "05 Dec 10:34 (SGT)",
            )
        )
        lines = body.splitlines()
        self.assertIn("Date & Time:\t 05 Dec 10:34 (SGT)", lines)
        self.assertIn("Amount:\t SGD26.00", lines)
        self.assertIn("From:\t JOINT NICKNAME Joint Account A/C ending 7926", lines)
        self.assertIn("To:\t MELIXXX LEOXX LX MEX (MOBILE ending 8984)", lines)
        self.assertTrue(any(line.startswith("To:") for line in lines))
        self.assertTrue(any(line.startswith("Amount:") for line in lines))

    def test_html_entities_are_cleaned(self):
        body = html_body("<div>Cafe &amp; Co&zwnj;&nbsp;Shop</div>")
        self.assertIn("Cafe & Co Shop", body.splitlines())
        self.assertNotIn("\u200c", body)
        self.assertNotIn("\u00a0", body)
        self.assertNotIn("&amp;", body)

    def test_style_block_to_is_not_a_recipient(self):
        fragment = (
            "<style>To: CSS ONLY { color: red; }</style>"
            "<!-- To: COMMENT ONLY -->"
            "<table><tr><td>To:</td><td> SAMPLE PERSON</td></tr></table>"
        )
        body = html_body(fragment)
        self.assertNotIn("CSS ONLY", body)
        self.assertNotIn("COMMENT ONLY", body)
        self.assertIn("To:\t SAMPLE PERSON", body.splitlines())

    def test_plain_and_html_parts_both_stay_in_the_parser_text(self):
        charge = "SGD 23.20 at SAMPLE SHOP"
        message = {
            "payload": {
                "mimeType": "multipart/alternative",
                "headers": [],
                "parts": [
                    {"mimeType": "text/plain", "headers": [], "body": {"data": _encode(charge)}},
                    {"mimeType": "text/html", "headers": [], "body": {"data": _encode("<p>" + charge + "</p>")}},
                ],
            }
        }
        body = parse_gmail_message(message).body
        self.assertGreaterEqual(body.count("SGD 23.20"), 2)
        self.assertGreaterEqual(body.count("SAMPLE SHOP"), 2)

    def test_plain_text_part_is_left_as_written(self):
        raw = "To: SAMPLE PERSON\n<td>not converted</td>"
        message = {
            "payload": {
                "mimeType": "text/plain",
                "headers": [],
                "body": {"data": _encode(raw)},
            }
        }
        self.assertEqual(parse_gmail_message(message).body, raw)

    def test_html_paynow_uses_the_name_not_the_mobile_fallback(self):
        body = html_body(
            bank_table(
                "MELIXXX LEOXX LX MEX (MOBILE ending 8984)",
                "SGD26.00",
                "05 Dec 10:34 (SGT)",
            )
        )
        decision = decide("iBanking Alerts", body)
        self.assertEqual(decision.action, "log", decision.text)
        self.assertEqual(decision.shop, "MELIXXX LEOXX LX MEX")
        self.assertNotEqual(decision.description, "PayNow to mobile ending 8984")
        self.assertEqual(decision.amount, Decimal("26.00"))
        self.assertEqual(decision.expense_date, date(2026, 12, 5))
        self.assertEqual(decision.payment_method, "PayNow")
        row = titled(decision)
        self.assertEqual(row.description, "MELIXXX LEOXX LX MEX")
        self.assertFalse(row.description.startswith("email:"))
        self.assertEqual(row.amount, Decimal("26.00"))

    def test_html_uen_shop_keeps_the_shop_name(self):
        body = html_body(bank_table("Superluck Restautant (UEN ending R8WL)", "SGD7.30", "04 Dec 12:00 (SGT)"))
        decision = decide("iBanking Alerts", body)
        self.assertEqual(decision.action, "log", decision.text)
        self.assertEqual(decision.shop, "Superluck Restautant")
        self.assertEqual(decision.amount, Decimal("7.30"))
        self.assertEqual(decision.expense_date, date(2026, 12, 4))
        self.assertEqual(titled(decision).description, "Superluck Restautant")

    def test_html_company_name_keeps_the_trailing_period(self):
        body = html_body(
            bank_table("SPEEDYDECOR.COM PTE. LTD. (UEN ending W99W)", "SGD132.48", "30 Nov 09:00 (SGT)")
        )
        decision = decide("iBanking Alerts", body)
        self.assertEqual(decision.action, "log", decision.text)
        self.assertEqual(decision.shop, "SPEEDYDECOR.COM PTE. LTD.")
        self.assertEqual(decision.amount, Decimal("132.48"))
        self.assertEqual(decision.expense_date, date(2026, 11, 30))
        self.assertEqual(titled(decision).description, "SPEEDYDECOR.COM PTE. LTD.")

    def test_html_fast_to_line_drops_the_account_tail(self):
        body = html_body(bank_table("PERSON A NAME A/C ending 1952", "SGD2000.00", "05 Dec 11:14 (SGT)"))
        decision = decide("iBanking Alerts", body)
        self.assertEqual(decision.action, "log", decision.text)
        self.assertEqual(decision.shop, "PERSON A NAME")
        self.assertNotIn("1952", decision.shop)
        self.assertEqual(decision.amount, Decimal("2000.00"))
        self.assertEqual(decision.expense_date, date(2026, 12, 5))
        self.assertEqual(decision.payment_method, "PayNow")
        row = titled(decision)
        self.assertEqual(row.description, "PERSON A NAME")
        self.assertFalse(row.description.startswith("email:"))

    def test_html_mobile_only_cell_uses_the_fallback(self):
        body = html_body(bank_table("(MOBILE ending 8255)", "SGD40.00", "05 Dec 10:34 (SGT)"))
        decision = decide("iBanking Alerts", body)
        self.assertEqual(decision.action, "log", decision.text)
        self.assertEqual(decision.shop, "")
        self.assertEqual(decision.description, "PayNow to mobile ending 8255")
        self.assertEqual(titled(decision).description, "PayNow to mobile ending 8255")

    def test_html_card_alert_matches_the_plain_text_copy(self):
        ocbc = (
            "SGD59.08 was charged at 14:33 on 23-Nov-26 to your card (-9639) "
            "at SHOPEE SG MP Singapore SG"
        )
        citi = "\n".join(
            (
                "Account number: XXXX-XXXX-XXXX-1111",
                "Transaction date: 27/11/26",
                "Transaction amount: SGD18.50",
                "Transaction details : GAIAS PREMIER SDN. BHD BATU PAHAT MYS",
            )
        )
        cases = (
            (ocbc, f"<p>{ocbc}</p>", "SHOPEE SG MP Singapore SG", Decimal("59.08"), date(2026, 11, 23), "9639", "OCBC Sample"),
            (
                citi,
                "".join(f"<div>{line}</div>" for line in citi.splitlines()),
                "GAIAS PREMIER SDN. BHD BATU PAHAT MYS",
                Decimal("18.50"),
                date(2026, 11, 27),
                "1111",
                "UOB Sample Visa",
            ),
        )
        for plain, fragment, shop, amount, when, last4, method in cases:
            plain_decision = decide("Card alert", plain)
            html_decision = decide("Card alert", html_body(fragment))
            self.assertEqual(plain_decision.action, "log", plain_decision.text)
            self.assertEqual(html_decision.action, "log", html_decision.text)
            self.assertEqual(html_decision.shop, plain_decision.shop)
            self.assertEqual(html_decision.amount, plain_decision.amount)
            self.assertEqual(html_decision.expense_date, plain_decision.expense_date)
            self.assertEqual(html_decision.last4, plain_decision.last4)
            self.assertEqual(html_decision.shop, shop)
            self.assertEqual(html_decision.amount, amount)
            self.assertEqual(html_decision.expense_date, when)
            self.assertEqual(html_decision.last4, last4)
            self.assertEqual(html_decision.payment_method, method)
