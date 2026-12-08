from __future__ import annotations

import unittest
from datetime import datetime
from decimal import Decimal

from getrichbot.bot import SINGAPORE_TZ
from getrichbot.bot import FinanceBot
from getrichbot.cards import parse_payment_config
from getrichbot.gmail_watch import HISTORY_KEY
from getrichbot.gmail_watch import EmailService
from getrichbot.models import ExpenseRow
from test_email_mail import Context
from test_email_mail import FakeMailbox
from test_email_mail import MemoryState
from test_email_mail import active_settings


class Settings:
    raw_expenses_sheet = "Raw Expenses"
    monthly_summary_sheet = "Monthly Summary"
    bot_state_sheet = "Bot State"
    telegram_chat_id = -100


class Sheets:
    def __init__(self):
        self.rows = []

    def append_expense(self, sheet_name, row):
        self.rows.append(row)

    def get_expense_records(self, sheet_name, timeout_seconds=None):
        return []

    def update_monthly_summary(self, sheet_name, rows, timeout_seconds=None):
        self.summary = rows


def email_row(entry_id: str) -> ExpenseRow:
    return ExpenseRow(
        entry_id=entry_id,
        timestamp=datetime(2026, 10, 5, 12, 0, tzinfo=SINGAPORE_TZ),
        logged_by="Me",
        raw_input="email: Sample Shop",
        amount=Decimal("18.50"),
        category="Food",
        description="Sample Shop",
        input_type="Email",
        status="Confirmed",
        telegram_chat_id="email",
        telegram_message_id="email",
        transaction_type="Expense",
        payment_method="Sample Visa",
        payment_owner="Me",
    )


class EmailDuplicateTests(unittest.TestCase):
    def test_two_emails_with_the_same_date_amount_and_category_both_log(self):
        sheets = Sheets()
        bot = FinanceBot(Settings(), sheets)

        first = bot.log_email_row(email_row("mail01"))
        second = bot.log_email_row(email_row("mail02"))

        self.assertTrue(first.logged)
        self.assertTrue(second.logged)
        self.assertNotIn("duplicate", first.text.casefold())
        self.assertNotIn("duplicate", second.text.casefold())
        self.assertEqual([row.entry_id for row in sheets.rows], ["mail01", "mail02"])
        self.assertEqual(bot.pending_duplicates, {})
        if bot._summary_timer is not None:
            bot._summary_timer.cancel()

    def test_the_same_gmail_message_id_logs_once(self):
        config = parse_payment_config(
            [
                ["Payment Method", "Owner", "Type", "Cycle Type", "Cycle Start Day", "Active", "Last 4"],
                ["Sample Visa", "Me", "Credit Card", "Calendar", "1", "TRUE", "1111"],
            ],
            [
                ["Payment Method", "Owner", "Category", "Payment Channel", "Limit Amount", "Active"],
            ],
        )
        mailbox = FakeMailbox()
        mailbox.added = ["same-mail"]
        mailbox.messages["same-mail"] = (
            "card transaction alert",
            "A transaction of SGD 18.50 was made with your card ending 1111 "
            "on 05/10/2026 at Sample Shop.\n",
            ("person-a@example.com",),
        )
        state = MemoryState()
        state.set(HISTORY_KEY, "100")
        sheets = Sheets()
        bot = FinanceBot(Settings(), sheets)
        service = EmailService(
            active_settings(),
            mailbox,
            state,
            Context(config, ("Food",)),
            bot.log_email_row,
            now=lambda: datetime(2026, 10, 5, 9, 0, tzinfo=SINGAPORE_TZ),
        )

        service.process_notification("200")
        service.process_notification("200")

        self.assertEqual(len(sheets.rows), 1)
        self.assertEqual(sheets.rows[0].amount, Decimal("18.50"))
        self.assertEqual(state.get("gmail_message_id:same-mail"), "logged")
        if bot._summary_timer is not None:
            bot._summary_timer.cancel()
