"""The title of a PayNow transfer that has no shop line.

The recipient is the existing `To:` line. This file does not add a new mail
layout. A transfer with no `To:` line still has no name to use.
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


def decide(subject: str, body: str):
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
        today=TODAY,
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
