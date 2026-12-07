"""Titles for outgoing PayNow, NETS, and bank transfers.

Names and last-4 digits here are placeholders. The sentence shape matches
the bank alerts. A title is never left as "email:".
"""

from __future__ import annotations

import unittest
from datetime import date
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from getrichbot.cards import parse_payment_config
from getrichbot.email_mail import INCOME_MISC
from getrichbot.email_mail import build_expense_row
from getrichbot.email_mail import decide_mail

TODAY = date(2026, 10, 5)
SINGAPORE = ZoneInfo("Asia/Singapore")


def config_with():
    return parse_payment_config(
        [
            ["Payment Method", "Owner", "Type", "Cycle Type", "Cycle Start Day", "Active", "Last 4"],
            ["UOB Sample Visa", "Me", "Credit Card", "Calendar", "1", "TRUE", "1111"],
        ],
        [
            ["Payment Method", "Owner", "Category", "Payment Channel", "Limit Amount", "Active"],
            ["UOB Sample Visa", "Me", "All", "Online", "500", "TRUE"],
        ],
    )


def decide(subject: str, body: str, today: date = TODAY):
    config = config_with()
    return decide_mail(
        subject,
        body,
        ("person-a@example.com",),
        forwarders={"person-a@example.com": "Me"},
        methods=config.payment_methods,
        categories=("Food", "Groceries", INCOME_MISC),
        channels_for=config.channel_options_for,
        category_for=lambda shop, logged_by, body="": None,
        today=today,
    )


def titled_row(decision):
    return build_expense_row(
        decision,
        chat_id=-100,
        now=datetime(2026, 12, 6, 19, 24, tzinfo=SINGAPORE),
    )


class PayNowTitleTests(unittest.TestCase):
    def test_paynow_without_a_merchant_uses_the_recipient_name(self):
        body = "\n".join(
            (
                "Date & Time: 10 Oct 22:42 (SGT)",
                "Amount: SGD40.00",
                "From: Sample Joint Account A/C ending 4444",
                "To: SAMPLE PERSON",
            )
        )
        decision = decide("Payment sent", body)
        self.assertEqual(decision.action, "log", decision.text)
        self.assertEqual(decision.payment_method, "PayNow")
        self.assertEqual(decision.shop, "SAMPLE PERSON")
        self.assertEqual(decision.amount, Decimal("40.00"))
        self.assertEqual(decision.expense_date, date(2026, 10, 10))

        row = build_expense_row(decision, chat_id=-100, now=datetime(2026, 10, 10, 22, 42, tzinfo=SINGAPORE))
        shown = row.description or row.raw_input
        self.assertEqual(row.description, "SAMPLE PERSON")
        self.assertEqual(shown, "SAMPLE PERSON")
        self.assertFalse(shown.startswith("email:"))
        self.assertEqual(row.amount, Decimal("40.00"))
        self.assertEqual(row.timestamp.date(), date(2026, 10, 10))
        self.assertEqual(row.payment_method, "PayNow")
        self.assertTrue(row.raw_input.startswith("email: SAMPLE PERSON"))

    def test_dbs_to_line_keeps_a_shop_name_after_a_uen(self):
        body = "\n".join(
            (
                "To:   SAMPLE SHOP (UEN ending ABCD)",
                "Amount: SGD18.50",
                "Date & Time: 10 Oct 22:42 (SGT)",
                "From: Sample Joint Account A/C ending 4634",
            )
        )
        decision = decide("iBanking Alerts", body)
        self.assertEqual(decision.action, "log", decision.text)
        self.assertEqual(decision.shop, "SAMPLE SHOP")
        self.assertEqual(titled_row(decision).description, "SAMPLE SHOP")

    def test_dbs_to_line_keeps_a_person_name_after_a_mobile(self):
        body = "\n".join(
            (
                "To:   SAMPLE PERSON (MOBILE ending 2222)",
                "Amount: SGD18.50",
                "Date & Time: 10 Oct 22:42 (SGT)",
                "From: Sample Joint Account A/C ending 4634",
            )
        )
        decision = decide("iBanking Alerts", body)
        self.assertEqual(decision.action, "log", decision.text)
        self.assertEqual(decision.shop, "SAMPLE PERSON")
        self.assertEqual(titled_row(decision).description, "SAMPLE PERSON")

    def test_dbs_fast_to_line_drops_the_account_tail(self):
        body = "\n".join(
            (
                "To:   SAMPLE PERSON A/C ending 2222",
                "Amount: SGD40.00",
                "Date & Time: 10 Oct 22:42 (SGT)",
                "From: Sample Joint Account A/C ending 4634",
            )
        )
        decision = decide("iBanking Alerts", body)
        self.assertEqual(decision.action, "log", decision.text)
        self.assertEqual(decision.payment_method, "PayNow")
        self.assertEqual(decision.shop, "SAMPLE PERSON")
        self.assertNotIn("2222", decision.shop)
        row = titled_row(decision)
        self.assertEqual(row.description, "SAMPLE PERSON")
        self.assertFalse(row.description.startswith("email:"))
        self.assertEqual(row.amount, Decimal("40.00"))

    def test_nets_qr_payment_uses_the_name_after_to(self):
        body = (
            "You made a NETS QR payment of SGD 9.00 to SAMPLE SHOP "
            "on your a/c ending 4634 at 7:24PM SGT, 06 Dec 26."
        )
        decision = decide("UOB - NETS QR payment made", body, today=date(2025, 1, 1))
        self.assertEqual(decision.action, "log", decision.text)
        self.assertEqual(decision.kind, "purchase")
        self.assertEqual(decision.shop, "SAMPLE SHOP")
        self.assertEqual(decision.amount, Decimal("9.00"))
        self.assertEqual(decision.expense_date, date(2026, 12, 6))
        self.assertEqual(decision.payment_method, "PayNow")
        self.assertEqual(decision.last4, "")
        self.assertEqual(decision.category, "")
        row = titled_row(decision)
        self.assertEqual(row.description, "SAMPLE SHOP")
        self.assertFalse(row.description.startswith("email:"))
        self.assertEqual(row.amount, Decimal("9.00"))
        self.assertEqual(row.timestamp.date(), date(2026, 12, 6))

    def test_funds_transfer_keeps_the_destination_account_in_the_title(self):
        body = (
            "You made/scheduled a funds transfer(s) of SGD 2550.00 to SAMPLE BANK LTD "
            "a/c ending 2222 from your a/c ending 4634 at 11:12AM SGT, 5 Dec 26."
        )
        decision = decide(
            "UOB Personal Internet Banking Notification Alerts",
            body,
            today=date(2025, 1, 1),
        )
        self.assertEqual(decision.action, "log", decision.text)
        self.assertEqual(decision.kind, "purchase")
        self.assertEqual(decision.shop, "SAMPLE BANK LTD (a/c ending 2222)")
        self.assertEqual(decision.amount, Decimal("2550.00"))
        self.assertEqual(decision.expense_date, date(2026, 12, 5))
        self.assertEqual(decision.payment_method, "PayNow")
        self.assertEqual(decision.last4, "")
        self.assertEqual(decision.category, "")
        row = titled_row(decision)
        self.assertEqual(row.description, "SAMPLE BANK LTD (a/c ending 2222)")
        self.assertFalse(row.description.startswith("email:"))
        self.assertEqual(row.amount, Decimal("2550.00"))

    def test_fast_status_without_an_amount_is_not_logged(self):
        body = "UOB-Your FAST funds transfer to SAMPLE PERSON on 05-Dec-2026 is successful"
        decision = decide("UOB-FAST Funds Transfer Status", body, today=date(2025, 1, 1))
        self.assertNotEqual(decision.action, "log")
        self.assertIsNone(decision.amount)

    def test_mobile_only_recipient_uses_the_mobile_fallback(self):
        body = "\n".join(
            (
                "To: (MOBILE ending 4634)",
                "Amount: SGD40.00",
                "Date & Time: 10 Oct 22:42 (SGT)",
                "From: Sample Joint Account A/C ending 1111",
            )
        )
        decision = decide("iBanking Alerts", body)
        self.assertEqual(decision.action, "log", decision.text)
        self.assertEqual(decision.shop, "")
        self.assertEqual(decision.description, "PayNow to mobile ending 4634")
        row = titled_row(decision)
        self.assertEqual(row.description, "PayNow to mobile ending 4634")
        self.assertFalse(row.description.startswith("email:"))
        self.assertEqual(row.amount, Decimal("40.00"))
        self.assertEqual(row.category, decision.category)

    def test_uen_only_recipient_uses_the_uen_fallback(self):
        body = "\n".join(
            (
                "To: (UEN ending ABCD)",
                "Amount: SGD40.00",
                "Date & Time: 10 Oct 22:42 (SGT)",
                "From: Sample Joint Account A/C ending 4634",
            )
        )
        decision = decide("iBanking Alerts", body)
        self.assertEqual(decision.action, "log", decision.text)
        self.assertEqual(decision.shop, "")
        self.assertEqual(decision.description, "PayNow to UEN ending ABCD")
        self.assertEqual(titled_row(decision).description, "PayNow to UEN ending ABCD")

    def test_paynow_with_no_recipient_is_titled_paynow_transfer(self):
        body = "\n".join(
            (
                "Date & Time: 10 Oct 22:42 (SGT)",
                "Amount: SGD40.00",
                "From: Sample Joint Account A/C ending 4634",
            )
        )
        decision = decide("Payment sent", body)
        self.assertEqual(decision.action, "log", decision.text)
        self.assertEqual(decision.payment_method, "PayNow")
        self.assertEqual(decision.shop, "")
        self.assertEqual(decision.description, "PayNow transfer")
        row = titled_row(decision)
        self.assertEqual(row.description, "PayNow transfer")
        self.assertFalse(row.description.startswith("email:"))
        self.assertEqual(row.amount, Decimal("40.00"))
        self.assertEqual(row.category, "")

    def test_card_mail_with_no_shop_uses_the_card_name(self):
        body = "\n".join(
            (
                "Amount: SGD18.50",
                "card ending 1111",
                "Transaction date: 05/10/2026",
            )
        )
        decision = decide("Card transaction", body)
        self.assertEqual(decision.action, "log", decision.text)
        self.assertEqual(decision.shop, "")
        self.assertEqual(decision.payment_method, "UOB Sample Visa")
        self.assertEqual(decision.description, "UOB Sample Visa payment")
        self.assertEqual(decision.amount, Decimal("18.50"))
        self.assertEqual(decision.expense_date, date(2026, 10, 5))
        self.assertEqual(decision.category, "")
        row = titled_row(decision)
        self.assertEqual(row.description, "UOB Sample Visa payment")
        self.assertFalse(row.description.startswith("email:"))
        self.assertEqual(row.amount, Decimal("18.50"))
