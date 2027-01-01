from __future__ import annotations

import base64
import json
import time
import unittest
from dataclasses import replace
from datetime import date
from datetime import datetime
from decimal import Decimal
from decimal import ROUND_HALF_UP
from zoneinfo import ZoneInfo

from getrichbot.cards import build_card_summary
from getrichbot.cards import parse_payment_config
from getrichbot.dashboard_http import DashboardApp
from getrichbot.dashboard_http import DashboardContext
from getrichbot.categories import configure_category_config
from getrichbot.email_mail import INCOME_MISC
from getrichbot.email_mail import REASON_BILL_DUE
from getrichbot.email_mail import REASON_BILL_PAYMENT
from getrichbot.email_mail import REASON_GIRO
from getrichbot.email_mail import REASON_MARKETING
from getrichbot.email_mail import REASON_NOT_PURCHASE
from getrichbot.email_mail import REASON_OWN_ACCOUNT
from getrichbot.email_mail import REASON_PARKING_HOLD
from getrichbot.email_mail import REASON_STATEMENT
from getrichbot.email_mail import REASON_UNKNOWN
from getrichbot.email_mail import REASON_UNSUCCESSFUL
from getrichbot.email_mail import skip_marker
from getrichbot.email_mail import REASON_FX_UNAVAILABLE
from getrichbot.email_mail import REASON_LOGGED
from getrichbot.email_mail import REASON_NO_CARD
from getrichbot.email_mail import REASON_NO_CARD_MATCH
from getrichbot.email_mail import MIXED_SHOP_ASK
from getrichbot.email_mail import REVERSAL_MISSING_TEXT
from getrichbot.email_mail import build_expense_row
from getrichbot.email_mail import category_from_keywords
from getrichbot.email_mail import decide_mail
from getrichbot.email_mail import email_logged_text
from getrichbot.email_mail import logged_notice_entry_id
from getrichbot.row_edits import category_for_linked_message
from getrichbot.row_edits import record_for_message_id
from getrichbot.sheets import expense_message_column
from getrichbot.shop_category import categorize_email_shop
from getrichbot.shop_category import shop_choice_state_key
from getrichbot.fx import clear_rate_cache
from getrichbot.gmail_api import parse_gmail_message
from getrichbot.gmail_watch import BACKLOG_KEY
from getrichbot.gmail_watch import FX_HOLD_KEY
from getrichbot.gmail_watch import HISTORY_KEY
from getrichbot.gmail_watch import BotEmailContext
from getrichbot.gmail_watch import EmailService
from getrichbot.gmail_watch import EmailSettings
from getrichbot.gmail_watch import WriteOutcome
from getrichbot.gmail_watch import decode_pubsub_notification
from getrichbot.models import PAYNOW_METHOD
from getrichbot.models import ExpenseRecord
from getrichbot.eval_diagnosis import diagnosis_key
from getrichbot.own_accounts import household_accounts
from getrichbot.own_accounts import reset_own_account_warning
from getrichbot.own_accounts import warn_if_own_accounts_blank
from getrichbot.parser import categorize_description

PURCHASE_SUBJECT = "UOB - Transaction Alert"
FOODPANDA_BODY = (
    "A transaction of SGD 18.50 was made with your UOB Card ending 1234 "
    "on 05/10/2026 at fp*Food Panda.\n"
)
REFUND_SUBJECT = "Your transaction has been refunded"
REFUND_BODY = "A refund of SGD 18.50 was credited on 05/10/2026 for the card ending 1234.\n"
STATEMENT_SUBJECT = "Your eStatement/eAdvice is ready for viewing"
PAYNOW_SUBJECT = "UOB-PayNow transfer received"
PAYNOW_BODY = "You received SGD 40.00 by PayNow on 05/10/2026.\n"
BANK_HELPER_BODY = "\n".join(
    (
        "Date & Time: 10 Oct 22:42 (SGT)",
        "Amount: SGD2301.30",
        "From: Sample Joint Account A/C ending 4444",
        "To: SAMPLE HELPER (UEN ending ABCD)",
    )
)
TODAY = date(2026, 10, 5)
SINGAPORE = ZoneInfo("Asia/Singapore")


def payment_rows(include_last4: bool, last4: str = "1234") -> list[list[str]]:
    if include_last4:
        return [
            ["Payment Method", "Owner", "Type", "Cycle Type", "Cycle Start Day", "Active", "Last 4"],
            ["UOB Sample Visa", "Me", "Credit Card", "Calendar", "1", "TRUE", last4],
            ["Cash", "Me", "Cash", "Calendar", "1", "TRUE", ""],
        ]
    return [
        ["Payment Method", "Owner", "Type", "Cycle Type", "Cycle Start Day", "Active"],
        ["UOB Sample Visa", "Me", "Credit Card", "Calendar", "1", "TRUE"],
        ["Cash", "Me", "Cash", "Calendar", "1", "TRUE"],
    ]


def limit_rows(*channels: str) -> list[list[str]]:
    rows = [["Payment Method", "Owner", "Category", "Payment Channel", "Limit Amount", "Active"]]
    for channel in channels:
        rows.append(["UOB Sample Visa", "Me", "All", channel, "500", "TRUE"])
    return rows


def config_with(channels: tuple[str, ...] = ("Online", "PayWave"), include_last4: bool = True, last4: str = "1234"):
    return parse_payment_config(payment_rows(include_last4, last4), limit_rows(*channels))


class Context:
    def __init__(self, config, categories: tuple[str, ...]):
        self.config = config
        self._categories = categories

    def methods(self):
        return self.config.payment_methods

    def categories(self):
        return self._categories

    def has_income_misc(self):
        wanted = INCOME_MISC.casefold()
        return any(str(name).casefold() == wanted for name in self._categories)

    def channels_for(self, owner, payment_method):
        return self.config.channel_options_for(owner, payment_method)

    def category_for(self, shop, logged_by, body=""):
        del body
        return category_from_keywords(shop, logged_by, "Me", "My wife")


class MemoryState:
    def __init__(self):
        self.values: dict[str, str] = {}

    def get(self, key: str):
        return self.values.get(key)

    def set(self, key: str, value: str) -> None:
        self.values[key] = value


class FakeMailbox:
    def __init__(self):
        self.watch_calls = 0
        self.stop_calls = 0
        self.history_calls = 0
        self.fetch_calls = 0
        self.recent_calls = 0
        self.recent: list[str] = []
        self.added: list[str] = []
        self.next_history = "200"
        self.messages: dict[str, tuple[str, str, tuple[str, ...]]] = {}

    def watch(self, topic: str) -> str:
        self.watch_calls += 1
        self.topic = topic
        return self.next_history

    def stop(self) -> None:
        self.stop_calls += 1

    def added_since(self, start_history_id: str):
        self.history_calls += 1
        self.start_history = start_history_id
        return list(self.added), self.next_history

    def recent_ids(self, limit: int = 20):
        self.recent_calls += 1
        return list(self.recent)

    def fetch(self, message_id: str):
        self.fetch_calls += 1
        return self.messages[message_id]


class FakeWriter:
    def __init__(self):
        self.rows = []
        self.updates = []

    def write(self, row):
        self.rows.append(row)
        return WriteOutcome(logged=True, text=f"logged {row.category}")


def active_settings() -> EmailSettings:
    return EmailSettings(
        enabled=True,
        client_id="your-client-id.apps.googleusercontent.com",
        client_secret="your-client-secret",
        refresh_token="your-refresh-token",
        topic="projects/your-project-id/topics/your-topic-name",
        audience="https://your-app.example.com/gmail/push",
        push_service_account="",
        forwarders={"person-a@example.com": "Me"},
        chat_id=-100,
        me_label="Me",
        wife_label="My wife",
    )


def service_for(config, categories: tuple[str, ...] = ("Food", "Groceries", INCOME_MISC)):
    mailbox = FakeMailbox()
    state = MemoryState()
    writer = FakeWriter()
    service = EmailService(
        active_settings(),
        mailbox,
        state,
        Context(config, categories),
        writer.write,
        authorize=lambda _headers: True,
        now=lambda: datetime(2026, 10, 5, 9, 0, tzinfo=SINGAPORE),
    )
    return service, mailbox, state, writer


def decide(
    subject: str,
    body: str,
    config,
    categories: tuple[str, ...] = ("Food", "Groceries", INCOME_MISC),
    fx_fetch=None,
    own_accounts=None,
    addresses=("person-a@example.com",),
):
    return decide_mail(
        subject,
        body,
        addresses,
        forwarders={"person-a@example.com": "Me"},
        methods=config.payment_methods,
        categories=categories,
        channels_for=config.channel_options_for,
        category_for=lambda shop, logged_by, body="": category_from_keywords(shop, logged_by, "Me", "My wife"),
        today=TODAY,
        fx_fetch=fx_fetch,
        own_accounts=own_accounts,
    )


class EmailMailTests(unittest.TestCase):
    def test_foodpanda_purchase_uses_keyword_category_and_last4(self):
        category, confidence = categorize_description("fp*Food Panda", "Me", "Me", "My wife")
        self.assertEqual(category, "Food")
        self.assertGreaterEqual(confidence, 0.7)

        decision = decide(PURCHASE_SUBJECT, FOODPANDA_BODY, config_with())
        self.assertEqual(decision.action, "log")
        self.assertEqual(decision.category, "Food")
        self.assertEqual(decision.shop, "fp*Food Panda")
        self.assertEqual(decision.amount, Decimal("18.50"))
        self.assertEqual(decision.last4, "1234")
        self.assertEqual(decision.payment_method, "UOB Sample Visa")
        self.assertEqual(decision.payment_owner, "Me")
        self.assertEqual(decision.logged_by, "Me")
        self.assertEqual(decision.payment_channel, "Online")

    def test_two_digit_uob_year_is_2026_and_keeps_the_shop(self):
        body = (
            "A transaction of SGD 5.99 was made with your UOB Card ending 1234 "
            "on 05/10/26 at fp*Food Panda."
        )
        decision = decide(PURCHASE_SUBJECT, body, config_with())
        self.assertEqual(decision.action, "log")
        self.assertEqual(decision.expense_date, date(2026, 10, 5))
        self.assertEqual(decision.shop, "fp*Food Panda")
        self.assertEqual(decision.amount, Decimal("5.99"))
        self.assertEqual(decision.last4, "1234")
        self.assertEqual(decision.category, "Food")
        self.assertEqual(decision.payment_channel, "Online")

    def test_clock_time_before_the_shop_is_still_one_purchase(self):
        bodies = (
            "A transaction of SGD 5.99 was made with your UOB Card ending 1234 on 05/10/26 at fp*Food Panda.",
            "A transaction of SGD 5.99 was made with your UOB Card ending 1234 on 05/10/26 14:22 at fp*Food Panda.",
            "A transaction of SGD 5.99 was made with your UOB Card ending 1234 on 05/10/26 2:22PM at fp*Food Panda.",
        )
        for body in bodies:
            decision = decide(PURCHASE_SUBJECT, body, config_with())
            self.assertEqual(decision.action, "log")
            self.assertEqual(decision.shop, "fp*Food Panda")
            self.assertEqual(decision.expense_date, date(2026, 10, 5))
            self.assertEqual(decision.amount, Decimal("5.99"))
            self.assertEqual(decision.last4, "1234")

    def test_extra_amount_and_card_outside_the_purchase_sentence_are_ignored(self):
        body = (
            "A transaction of SGD 5.99 was made with your UOB Card ending 1234 "
            "on 05/10/26 14:22 at fp*Food Panda. "
            "Available limit SGD 1,000.00. Card ending 5678."
        )
        decision = decide(PURCHASE_SUBJECT, body, config_with())
        self.assertEqual(decision.action, "log")
        self.assertEqual(decision.amount, Decimal("5.99"))
        self.assertEqual(decision.last4, "1234")
        self.assertEqual(decision.shop, "fp*Food Panda")
        self.assertEqual(decision.expense_date, date(2026, 10, 5))

    def test_refused_purchase_names_the_missing_piece(self):
        shop = decide(
            PURCHASE_SUBJECT,
            "A transaction of SGD 5.99 was made with your UOB Card ending 1234 on 05/10/26.",
            config_with(),
        )
        amount = decide(
            PURCHASE_SUBJECT,
            "A transaction was made with your UOB Card ending 1234 on 05/10/26 at fp*Food Panda.",
            config_with(),
        )
        card = decide(
            PURCHASE_SUBJECT,
            "A transaction of SGD 5.99 was made with your UOB Card on 05/10/26 at fp*Food Panda.",
            config_with(),
        )
        date_and_shop = decide(
            PURCHASE_SUBJECT,
            "A transaction of SGD 5.99 was made with your UOB Card ending 1234 at fp*Food Panda.",
            config_with(),
        )
        self.assertEqual(shop.action, "log")
        self.assertEqual(shop.amount, Decimal("5.99"))
        self.assertEqual(shop.last4, "1234")
        self.assertEqual(shop.expense_date, date(2026, 10, 5))
        self.assertEqual(shop.shop, "")
        self.assertEqual(amount.text, "I got a transaction, but the amount was missing. I have not logged it.")
        self.assertEqual(card.text, "I got a transaction, but the card was missing. I have not logged it.")
        self.assertEqual(date_and_shop.text, "I got a transaction, but the date was missing. I have not logged it.")
        for decision in (amount, card, date_and_shop):
            self.assertEqual(decision.action, "ask")
            self.assertNotIn("not one clear purchase", decision.text)
            self.assertNotIn("one amount, one shop, one date, and one card", decision.text)

    def test_refund_is_income_misc_and_does_not_touch_the_card(self):
        decision = decide(REFUND_SUBJECT, REFUND_BODY, config_with())
        self.assertEqual(decision.action, "log")
        self.assertEqual(decision.category, INCOME_MISC)
        self.assertEqual(decision.payment_method, "")
        self.assertEqual(decision.payment_owner, "")
        self.assertEqual(decision.payment_channel, "")
        row = build_expense_row(decision, chat_id=-100, now=datetime(2026, 10, 5, 9, 0, tzinfo=SINGAPORE))
        self.assertEqual(row.transaction_type, "Income")
        self.assertEqual(row.payment_method, "")
        self.assertNotEqual(row.category, "Income - A")
        self.assertNotEqual(row.category, "Income - fx")

    def test_refund_income_does_not_reduce_the_card_total(self):
        config = config_with()
        purchase = ExpenseRecord(
            row_number=2,
            entry_id="aaa111",
            timestamp="09:00:00",
            expense_date="2026-10-05",
            month="2026-10",
            logged_by="Me",
            raw_input="email: fp*Food Panda",
            amount=Decimal("18.50"),
            category="Food",
            description="fp*Food Panda",
            input_type="Email",
            status="Confirmed",
            transaction_type="Expense",
            payment_method="UOB Sample Visa",
            payment_owner="Me",
            payment_channel="Online",
        )
        refund = ExpenseRecord(
            row_number=3,
            entry_id="bbb222",
            timestamp="09:05:00",
            expense_date="2026-10-05",
            month="2026-10",
            logged_by="Me",
            raw_input="email: Refund",
            amount=Decimal("18.50"),
            category=INCOME_MISC,
            description="Refund",
            input_type="Email",
            status="Confirmed",
            transaction_type="Income",
            payment_method="",
            payment_owner="",
            payment_channel="",
        )
        items = build_card_summary(config, [purchase, refund], "Me", TODAY)
        self.assertEqual(items[0].total_spend, Decimal("18.50"))

    def test_uob_statement_is_skipped(self):
        with_amount = decide(STATEMENT_SUBJECT, "Your statement total is SGD 900.00.", config_with())
        without_amount = decide(STATEMENT_SUBJECT, "Your statement is ready for viewing.", config_with())
        self.assertEqual(with_amount.action, "skip")
        self.assertEqual(with_amount.reason, REASON_STATEMENT)
        self.assertEqual(with_amount.text, "")
        self.assertEqual(without_amount.action, "skip")
        self.assertEqual(without_amount.reason, REASON_STATEMENT)
        self.assertEqual(without_amount.text, "")

    def test_parking_pending_hold_is_skipped(self):
        decision = decide(
            "Transaction Alerts  (Credit Card)",
            parking_alert("PARKING.SG - PENDING"),
            config_with(last4="1111"),
        )
        self.assertEqual(decision.action, "skip")
        self.assertEqual(decision.reason, REASON_PARKING_HOLD)
        self.assertEqual(decision.text, "")

        service, mailbox, state, writer = service_for(config_with(last4="1111"))
        sent = []
        service._notify = sent.append
        service._notifier_bound = True
        state.set(HISTORY_KEY, "100")
        mailbox.added = ["hold"]
        mailbox.messages = {
            "hold": (
                "Transaction Alerts  (Credit Card)",
                parking_alert("PARKING.SG - PENDING"),
                ("person-a@example.com",),
            ),
        }
        service.process_notification("999")
        self.assertEqual(writer.rows, [])
        self.assertEqual(sent, [])
        self.assertEqual(state.get("gmail_message_id:hold"), "skipped:parking_hold")

    def test_parking_pending_hold_case_and_dash_variants_are_skipped(self):
        descriptions = (
            "parking.sg - pending",
            "PARKING.SG  -  PENDING",
            "PARKING.SG – PENDING",
            "PARKING.SG — PENDING",
            "PARKING.SG-PENDING",
        )
        for description in descriptions:
            with self.subTest(description=description):
                decision = decide(
                    "Transaction Alerts  (Credit Card)",
                    parking_alert(description),
                    config_with(last4="1111"),
                )
                self.assertEqual(decision.action, "skip", description)
                self.assertEqual(decision.reason, REASON_PARKING_HOLD, description)
                self.assertEqual(decision.text, "", description)

        citi = decide(
            "Citi Alerts - Credit Card Transaction",
            "\n".join(
                (
                    "Account number: XXXX-XXXX-XXXX-1111",
                    "Transaction date: 06/12/26",
                    "Transaction amount: SGD1.20",
                    "Transaction details: PARKING.SG - PENDING",
                )
            ),
            config_with(last4="1111"),
        )
        self.assertEqual(citi.action, "skip")
        self.assertEqual(citi.reason, REASON_PARKING_HOLD)

    def test_parking_bill_and_other_merchants_are_still_logged(self):
        bill = decide(
            "Transaction Alerts  (Credit Card)",
            parking_alert("PARKING.SG BILL DD8735"),
            config_with(last4="1111"),
        )
        bus = decide(
            "Transaction Alerts  (Credit Card)",
            parking_alert("BUS/MRT"),
            config_with(last4="1111"),
        )
        pending_elsewhere = decide(
            "Transaction Alerts  (Credit Card)",
            parking_alert("SAMPLE SHOP") + "\nThis pending amount is not a charge.\n",
            config_with(last4="1111"),
        )
        self.assertEqual(bill.action, "log")
        self.assertEqual(bill.shop, "PARKING.SG BILL DD8735")
        self.assertEqual(bill.amount, Decimal("1.20"))
        self.assertEqual(bus.action, "log")
        self.assertEqual(bus.shop, "BUS/MRT")
        self.assertEqual(pending_elsewhere.action, "log")
        self.assertEqual(pending_elsewhere.shop, "SAMPLE SHOP")

    def test_bank_statements_are_skipped_and_not_failed_mail(self):
        ocbc_charge = (
            "SGD59.08 was charged at 14:33 on 23-Nov-26 to your card (-1234) at SAMPLE SHOP"
        )
        skipped = (
            (STATEMENT_SUBJECT, "Your statement total is SGD 900.00.", "unialerts@uobgroup.com"),
            ("Your e-Statement is ready", "Please sign in to view your statement.", "documents@ocbc.com"),
            ("Your eStatement is ready for viewing", "No figures in this notice.", "person-a@example.com"),
            ("Your Electronic Wealth Report", "Log in to read it.", "alerts@example.com"),
            ("Documents for you", ocbc_charge, "estatement@ocbc.com"),
            ("Card alert", ocbc_charge, "Documents@OCBC.com"),
            ("Fwd: Your e-Statement is ready", ocbc_charge, "notifications@ocbc.com"),
        )
        for subject, body, sender in skipped:
            with self.subTest(subject=subject, sender=sender):
                decision = decide(subject, body, config_with(), addresses=bank_addresses(sender))
                self.assertEqual(decision.action, "skip", subject)
                self.assertEqual(decision.reason, REASON_STATEMENT, subject)
                self.assertEqual(decision.text, "", subject)

        service, mailbox, state, writer = service_for(config_with())
        recorded = []
        service.eval_log = recorded.append
        state.set(HISTORY_KEY, "100")
        mailbox.added = ["uob-statement", "ocbc-statement", "buy"]
        mailbox.messages = {
            "uob-statement": (STATEMENT_SUBJECT, "Statement total SGD 900.00", ("person-a@example.com",)),
            "ocbc-statement": (
                "Your e-Statement is ready",
                "Please sign in to view your statement.",
                ("documents@ocbc.com", "person-a@example.com"),
            ),
            "buy": (PURCHASE_SUBJECT, FOODPANDA_BODY, ("person-a@example.com",)),
        }
        service.process_notification("999")
        self.assertEqual([row[5] for row in recorded], [REASON_LOGGED])
        self.assertEqual([row.category for row in writer.rows], ["Food"])
        self.assertEqual(state.get("gmail_message_id:uob-statement"), "skipped:statement")
        self.assertEqual(state.get("gmail_message_id:ocbc-statement"), "skipped:statement")

    def test_ocbc_and_uob_purchase_alerts_still_log(self):
        ocbc_card = (
            "SGD59.08 was charged at 14:33 on 23-Nov-26 to your card (-1234) at SAMPLE SHOP\n"
            "See your eStatement online."
        )
        ocbc = decide(
            "Card alert",
            ocbc_card,
            config_with(),
            addresses=bank_addresses("notifications@ocbc.com"),
        )
        uob = decide(
            PURCHASE_SUBJECT,
            FOODPANDA_BODY,
            config_with(),
            addresses=bank_addresses("unialerts@uobgroup.com"),
        )
        paynow = decide(
            PAYNOW_SUBJECT,
            PAYNOW_BODY,
            config_with(),
            addresses=bank_addresses("unialerts@uobgroup.com"),
        )
        plain_statement_word = decide(
            "Your credit card statement is ready",
            "Please view it online.",
            config_with(),
            addresses=bank_addresses("statements@example.com"),
        )
        self.assertEqual(ocbc.action, "log")
        self.assertEqual(ocbc.amount, Decimal("59.08"))
        self.assertEqual(ocbc.payment_method, "UOB Sample Visa")
        self.assertEqual(ocbc.shop, "SAMPLE SHOP")
        self.assertEqual(uob.action, "log")
        self.assertEqual(uob.amount, Decimal("18.50"))
        self.assertEqual(uob.payment_method, "UOB Sample Visa")
        self.assertEqual(paynow.action, "log")
        self.assertEqual(paynow.category, INCOME_MISC)
        self.assertNotEqual(plain_statement_word.reason, REASON_STATEMENT)
        self.assertNotEqual(plain_statement_word.action, "log")

    def test_paynow_dividend_and_interest_are_income_misc(self):
        paynow = decide(PAYNOW_SUBJECT, PAYNOW_BODY, config_with())
        dividend = decide(
            "Dividend credited",
            "A dividend of SGD 12.00 was credited on 05/10/2026.",
            config_with(),
        )
        interest = decide(
            "Interest credited",
            "Interest of SGD 1.25 was credited on 05/10/2026.",
            config_with(),
        )
        for decision in (paynow, dividend, interest):
            self.assertEqual(decision.action, "log")
            self.assertEqual(decision.category, INCOME_MISC)
            self.assertEqual(decision.payment_method, "")

    def test_missing_income_misc_asks_and_does_not_invent_a_category(self):
        decision = decide(REFUND_SUBJECT, REFUND_BODY, config_with(), categories=("Food", "Income - A", "Income - fx"))
        self.assertEqual(decision.action, "ask")
        self.assertIn("Income - misc", decision.text)
        self.assertEqual(decision.category, "")
        self.assertNotIn("Income - A", decision.category)

    def test_unclear_mail_stays_silent_and_salary_still_asks(self):
        unclear = decide("Security alert", "We noticed a sign-in from a new device.", config_with())
        newsletter = decide("Weekly newsletter", "Hello from the bank.", config_with())
        salary = decide("Salary payment", "Salary of SGD 1000.00 was paid.", config_with())
        dated_only = decide("Security alert", "Something changed on 12/10/26.", config_with())
        for decision in (unclear, newsletter, dated_only):
            self.assertEqual(decision.action, "ignore")
            self.assertEqual(decision.text, "")
        self.assertEqual(salary.action, "ask")
        self.assertIn("salary", salary.text.casefold())
        self.assertNotEqual(salary.category, INCOME_MISC)

    def test_amount_without_date_or_card_still_names_the_missing_piece(self):
        decision = decide(
            "Card transaction",
            "Transaction amount SGD 40.00\nTransaction details SAMPLE SHOP\n",
            config_with(last4="1111"),
        )
        self.assertEqual(decision.action, "ask")
        self.assertIn("the date", decision.text)
        self.assertIn("the card", decision.text)
        self.assertNotIn("the amount", decision.text)

    def test_reversal_removes_the_matching_row_and_does_not_write_income(self):
        body = (
            "This is a reversal.\n"
            "Account number XXXX-XXXX-XXXX-1111\n"
            "Transaction date 12/10/26\n"
            "Transaction amount SGD165.00\n"
            "Transaction details SAMPLE SHOP\n"
        )
        decision = decide("Card transaction", body, config_with(last4="1111"))
        self.assertEqual(decision.action, "reverse")
        self.assertEqual(decision.amount, Decimal("165.00"))
        self.assertEqual(decision.last4, "1111")
        self.assertEqual(decision.shop, "SAMPLE SHOP")
        self.assertNotEqual(decision.category, INCOME_MISC)

        original = ExpenseRecord(
            row_number=2,
            entry_id="ab12cd",
            timestamp="09:00:00",
            expense_date="2026-10-12",
            month="2026-10",
            logged_by="Me",
            raw_input="email: SAMPLE SHOP",
            amount=Decimal("165.00"),
            category="Food",
            description="SAMPLE SHOP",
            input_type="Email",
            status="Confirmed",
            transaction_type="Expense",
            payment_method="UOB Sample Visa",
            payment_owner="Me",
            payment_channel="PayWave",
        )
        other = ExpenseRecord(
            row_number=3,
            entry_id="cd34ef",
            timestamp="09:05:00",
            expense_date="2026-10-12",
            month="2026-10",
            logged_by="Me",
            raw_input="email: SAMPLE SHOP",
            amount=Decimal("10.00"),
            category="Food",
            description="SAMPLE SHOP",
            input_type="Email",
            status="Confirmed",
            transaction_type="Expense",
            payment_method="UOB Sample Visa",
            payment_owner="Me",
            payment_channel="PayWave",
        )
        context = Context(config_with(last4="1111"), ("Food", "Groceries", INCOME_MISC))
        context.records = [original, other]
        context.deleted = []

        def expense_records():
            return list(context.records)

        def delete_expense(entry_id):
            context.deleted.append(entry_id)
            context.records = [record for record in context.records if record.entry_id != entry_id]
            return True

        context.expense_records = expense_records
        context.delete_expense = delete_expense
        mailbox = FakeMailbox()
        state = MemoryState()
        writer = FakeWriter()
        service = EmailService(
            active_settings(),
            mailbox,
            state,
            context,
            writer.write,
            authorize=lambda _headers: True,
            now=lambda: datetime(2026, 10, 12, 9, 0, tzinfo=SINGAPORE),
        )
        state.set(HISTORY_KEY, "100")
        mailbox.added = ["reverse"]
        mailbox.messages["reverse"] = ("Card transaction", body, ("person-a@example.com",))
        sent = []
        service._notify = sent.append
        service._notifier_bound = True
        service.process_notification("999")

        self.assertEqual(writer.rows, [])
        self.assertEqual(context.deleted, ["ab12cd"])
        self.assertEqual([record.entry_id for record in context.records], ["cd34ef"])
        self.assertEqual(len(sent), 1)
        self.assertIn("The original charge was reversed and removed.", sent[0])
        self.assertIn("SAMPLE SHOP", sent[0])
        self.assertIn("ab12cd", sent[0])
        self.assertNotIn("duplicate", sent[0].casefold())
        self.assertNotIn(INCOME_MISC, sent[0])

    def test_reversal_with_no_match_does_not_write_a_row(self):
        body = (
            "A reversal was posted.\n"
            "Account number XXXX-XXXX-XXXX-1111\n"
            "Transaction date 12/10/26\n"
            "Transaction amount SGD165.00\n"
            "Transaction details SAMPLE SHOP\n"
        )
        context = Context(config_with(last4="1111"), ("Food", INCOME_MISC))
        context.records = []
        context.expense_records = lambda: []
        context.delete_expense = lambda entry_id: False
        mailbox = FakeMailbox()
        state = MemoryState()
        writer = FakeWriter()
        service = EmailService(
            active_settings(),
            mailbox,
            state,
            context,
            writer.write,
            authorize=lambda _headers: True,
            now=lambda: datetime(2026, 10, 12, 9, 0, tzinfo=SINGAPORE),
        )
        state.set(HISTORY_KEY, "100")
        mailbox.added = ["reverse"]
        mailbox.messages["reverse"] = ("Card transaction", body, ("person-a@example.com",))
        sent = []
        service._notify = sent.append
        service._notifier_bound = True
        service.process_notification("999")
        self.assertEqual(writer.rows, [])
        self.assertEqual(sent, [REVERSAL_MISSING_TEXT])
        self.assertNotIn("duplicate", sent[0].casefold())

    def test_refund_subject_stays_income_when_the_body_says_reversal(self):
        body = REFUND_BODY + "The posting note says reversal.\n"
        decision = decide(REFUND_SUBJECT, body, config_with())
        self.assertEqual(decision.action, "log")
        self.assertEqual(decision.kind, "refund")
        self.assertEqual(decision.category, INCOME_MISC)
        original = ExpenseRecord(
            row_number=2,
            entry_id="ab12cd",
            timestamp="09:00:00",
            expense_date="2026-10-05",
            month="2026-10",
            logged_by="Me",
            raw_input="email: SAMPLE SHOP",
            amount=Decimal("18.50"),
            category="Food",
            description="SAMPLE SHOP",
            input_type="Email",
            status="Confirmed",
            transaction_type="Expense",
            payment_method="UOB Sample Visa",
            payment_owner="Me",
        )
        context = Context(config_with(), ("Food", INCOME_MISC))
        context.records = [original]
        context.deleted = []
        context.expense_records = lambda: list(context.records)
        context.delete_expense = lambda entry_id: context.deleted.append(entry_id) or False
        mailbox = FakeMailbox()
        state = MemoryState()
        writer = FakeWriter()
        service = EmailService(
            active_settings(),
            mailbox,
            state,
            context,
            writer.write,
            authorize=lambda _headers: True,
            now=lambda: datetime(2026, 10, 5, 9, 0, tzinfo=SINGAPORE),
        )
        state.set(HISTORY_KEY, "100")
        mailbox.added = ["refund"]
        mailbox.messages["refund"] = (REFUND_SUBJECT, body, ("person-a@example.com",))
        service.process_notification("999")
        self.assertEqual(context.deleted, [])
        self.assertEqual([record.entry_id for record in context.records], ["ab12cd"])
        self.assertEqual(writer.rows[0].category, INCOME_MISC)
        self.assertEqual(writer.rows[0].transaction_type, "Income")

    def test_unknown_shop_with_both_channels_is_logged_with_a_blank_channel(self):
        body = (
            "A transaction of SGD 22.00 was made with your UOB Card ending 1234 "
            "on 05/10/2026 at Sample Market.\n"
        )
        decision = decide(PURCHASE_SUBJECT, body, config_with())
        self.assertEqual(decision.action, "log")
        self.assertEqual(decision.payment_channel, "")
        self.assertEqual(decision.category, "Groceries")

    def test_restaurant_uses_paywave_and_one_channel_is_automatic(self):
        cafe = (
            "A transaction of SGD 9.00 was made with your UOB Card ending 1234 "
            "on 05/10/2026 at Sample Cafe.\n"
        )
        both = decide(PURCHASE_SUBJECT, cafe, config_with())
        self.assertEqual(both.action, "log")
        self.assertEqual(both.payment_channel, "PayWave")
        only = decide(PURCHASE_SUBJECT, cafe, config_with(("PayWave",)))
        self.assertEqual(only.payment_channel, "PayWave")

    def test_missing_last4_column_does_not_crash(self):
        config = config_with(include_last4=False)
        self.assertEqual(config.method_for("Me", "UOB Sample Visa").last4, "")
        self.assertEqual(config.method_for("Me", "Cash").name, "Cash")
        decision = decide(PURCHASE_SUBJECT, FOODPANDA_BODY, config)
        self.assertEqual(decision.action, "ask")
        self.assertNotEqual(decision.action, "log")

    def test_extra_last4_column_keeps_existing_cards(self):
        config = config_with()
        self.assertEqual(config.method_for("Me", "UOB Sample Visa").name, "UOB Sample Visa")
        self.assertEqual(config.method_for("Me", "UOB Sample Visa").last4, "1234")
        self.assertEqual(config.method_for("Me", "Cash").last4, "")

    def test_blank_last4_in_the_body_does_not_crash(self):
        body = "A transaction of SGD 18.50 was made with your UOB Card on 05/10/2026 at fp*Food Panda.\n"
        decision = decide(PURCHASE_SUBJECT, body, config_with())
        self.assertEqual(decision.action, "ask")

    def test_any_subject_with_amount_date_and_card_is_logged(self):
        body = (
            "Paid SGD 16.31 with your card ending 1234 "
            "on 08/10/2026 at Zzzqq Plug."
        )
        decision = decide("A note from the bank", body, config_with())
        self.assertEqual(decision.action, "log")
        self.assertEqual(decision.shop, "Zzzqq Plug")
        self.assertEqual(decision.amount, Decimal("16.31"))
        self.assertEqual(decision.last4, "1234")
        self.assertEqual(decision.expense_date, date(2026, 10, 8))
        self.assertEqual(decision.category, "")
        self.assertEqual(decision.payment_channel, "")
        row = build_expense_row(decision, chat_id=-100, now=datetime(2026, 10, 8, 11, 0, tzinfo=SINGAPORE))
        text = email_logged_text(row)
        lines = text.splitlines()
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith("Logged $16.31 at Zzzqq Plug - 8 October 2026 via UOB Sample Visa (All) ["))
        self.assertEqual(lines[1], "Category is missing. Reply to this message with the category.")
        self.assertNotIn("Income - A", text)
        self.assertNotIn("Income - fx", text)

    def test_missing_date_is_named_for_any_bank(self):
        decision = decide(
            "Card transaction",
            "Amount: SGD10.00\ncard ending 1111\nTo: SAMPLE SHOP\n",
            config_with(last4="1111"),
        )
        self.assertEqual(decision.action, "ask")
        self.assertEqual(decision.text, "I got a transaction, but the date was missing. I have not logged it.")
        self.assertNotIn("not one clear purchase", decision.text)

    def test_card_shapes_read_the_last_four_and_ignore_a_uen_or_a_long_number(self):
        stars = decide(
            "Card transaction",
            "Amount: SGD 8.00\ndated 09/10/2026\n****1111\nTo: SAMPLE DEPOT\n",
            config_with(last4="1111"),
        )
        bare_ending = decide(
            "Card transaction",
            "Amount: SGD 8.00\ndated 09/10/2026\nending 1111\nTo: SAMPLE DEPOT\n",
            config_with(last4="1111"),
        )
        for decision in (stars, bare_ending):
            self.assertEqual(decision.action, "log")
            self.assertEqual(decision.last4, "1111")
            self.assertEqual(decision.shop, "SAMPLE DEPOT")
            self.assertEqual(decision.expense_date, date(2026, 10, 9))
        uen = decide(
            "Payment sent",
            "Amount: SGD 3.50\nDate & Time: 05 Oct 11:26 (SGT)\nTo: SAMPLE COURIER (UEN ending ABCD)\n",
            config_with(last4="4444"),
        )
        reference = decide(
            "Card transaction",
            "Amount: SGD231.66\ndated 09/10/26\nTransaction Ref: REF000000000000009999\nTo: SAMPLE SHOP\n",
            config_with(last4="1111"),
        )
        for decision in (uen, reference):
            self.assertEqual(decision.action, "ask")
            self.assertIn("the card was missing", decision.text)

    def test_card_in_parentheses_matches_the_payment_methods_last4(self):
        body = "\n".join(
            (
                "Date: Thu, Nov 5, 2026 at 10:20 AM",
                "We wish to inform you that SGD12.30 was charged at 10:20 on 05-Nov-26 to",
                "your card (-1111) at SAMPLE SHOP.",
            )
        )
        decision = decide("Fwd: Card Transaction Alert", body, config_with(last4="1111"))
        self.assertEqual(decision.action, "log")
        self.assertEqual(decision.reason, REASON_LOGGED)
        self.assertEqual(decision.last4, "1111")
        self.assertEqual(decision.amount, Decimal("12.30"))
        self.assertEqual(decision.expense_date, date(2026, 11, 5))
        self.assertEqual(decision.payment_method, "UOB Sample Visa")
        self.assertEqual(decision.payment_owner, "Me")
        self.assertEqual(decision.shop, "SAMPLE SHOP")
        unmatched = decide("Fwd: Card Transaction Alert", body, config_with(last4="2222"))
        self.assertEqual(unmatched.action, "ask")
        self.assertEqual(unmatched.reason, REASON_NO_CARD_MATCH)
        self.assertIn("could not match one card", unmatched.text)
        not_a_card = decide(
            "Card transaction",
            "Amount: SGD12.30\ndated 05/11/2026\nnote (-1111)\nTo: SAMPLE SHOP\n",
            config_with(last4="1111"),
        )
        self.assertEqual(not_a_card.action, "ask")
        self.assertEqual(not_a_card.reason, REASON_NO_CARD)
        self.assertIn("the card was missing", not_a_card.text)

    def test_hyphen_day_month_year_is_the_purchase_date(self):
        body = (
            "We wish to inform you that SGD12.30 was charged at 16:52 on 05-Nov-26 to "
            "your card (-1111) at SAMPLE SHOP."
        )
        decision = decide("Card Transaction Alert", body, config_with(last4="1111"))
        self.assertEqual(decision.action, "log")
        self.assertEqual(decision.reason, REASON_LOGGED)
        self.assertEqual(decision.expense_date, date(2026, 11, 5))
        self.assertEqual(decision.amount, Decimal("12.30"))
        self.assertEqual(decision.last4, "1111")
        self.assertNotIn("date was missing", decision.text)

    def test_shop_after_the_card_reuses_the_category_already_used_for_that_shop(self):
        body = "\n".join(
            (
                "Date: Thu, Nov 5, 2026 at 10:20 AM",
                "We wish to inform you that SGD12.30 was charged at 10:20 on 05-Nov-26 to",
                "your card (-1111) at SAMPLE MARKET (Paym SI.",
            )
        )
        records = (
            ExpenseRecord(
                row_number=2,
                entry_id="aaa111",
                timestamp="09:00:00",
                expense_date="2026-10-01",
                month="2026-10",
                logged_by="Me",
                raw_input="email: SAMPLE MARKET",
                amount=Decimal("4.00"),
                category="Food",
                description="SAMPLE MARKET",
                input_type="Email",
                status="Confirmed",
            ),
        )
        looked_up = []
        decision = decide_mail(
            "Fwd: Card Transaction Alert",
            body,
            ("person-a@example.com",),
            forwarders={"person-a@example.com": "Me"},
            methods=config_with(last4="1111").payment_methods,
            categories=("Food", "Groceries", INCOME_MISC),
            channels_for=config_with(last4="1111").channel_options_for,
            category_for=lambda *args, **kwargs: looked_up.append(args),
            today=TODAY,
            expense_records=records,
        )
        self.assertEqual(decision.action, "log", decision.text)
        self.assertEqual(decision.shop, "SAMPLE MARKET")
        self.assertNotIn("Paym", decision.shop)
        self.assertEqual(decision.category, "Food")
        self.assertEqual(decision.last4, "1111")
        self.assertEqual(decision.amount, Decimal("12.30"))
        self.assertEqual(decision.expense_date, date(2026, 11, 5))
        self.assertEqual(looked_up, [])

    def test_shop_after_the_card_uses_a_keyword_and_does_not_invent_one(self):
        body = "\n".join(
            (
                "Date: Thu, Nov 5, 2026 at 10:20 AM",
                "We wish to inform you that SGD12.30 was charged at 10:20 on 05-Nov-26 to",
                "your card (-1111) at SAMPLE FOOD.",
            )
        )
        known = decide("Fwd: Card Transaction Alert", body, config_with(last4="1111"))
        self.assertEqual(known.action, "log", known.text)
        self.assertEqual(known.shop, "SAMPLE FOOD")
        self.assertEqual(known.category, "Food")
        self.assertEqual(known.last4, "1111")
        self.assertEqual(known.expense_date, date(2026, 11, 5))
        unknown = decide(
            "Fwd: Card Transaction Alert",
            body.replace("SAMPLE FOOD", "Zzzqq Plug"),
            config_with(last4="1111"),
        )
        self.assertEqual(unknown.shop, "Zzzqq Plug")
        self.assertEqual(unknown.category, "")

    def test_month_without_a_year_uses_another_date_in_the_same_mail(self):
        body = (
            "dated 09/10/27\n"
            "Date & Time: 09 OCT 23:25 (SGT)\n"
            "Amount: SGD10.00\n"
            "card ending 1111\n"
            "To: SAMPLE DEPOT\n"
        )
        decision = decide("Card transaction", body, config_with(last4="1111"))
        self.assertEqual(decision.action, "log")
        self.assertEqual(decision.expense_date, date(2027, 10, 9))
        self.assertEqual(decision.amount, Decimal("10.00"))

    def test_purchase_layouts_log_an_expense(self):
        layouts = (
            (
                "Card transaction",
                "\n".join(
                    (
                        "Transaction Ref: REF000000000000009999",
                        "dated 09/10/26",
                        "Date & Time: 09 OCT 23:25 (SGT)",
                        "Amount: SGD231.66",
                        "card ending 1111",
                        "To: SAMPLE SHOP",
                    )
                ),
                "1111",
                Decimal("231.66"),
                date(2026, 10, 9),
                "SAMPLE SHOP",
            ),
            (
                "Card transaction",
                "\n".join(
                    (
                        "Account number: XXXX-XXXX-XXXX-2222",
                        "Transaction date: 09/10/26",
                        "Transaction time: 13:33:34",
                        "Transaction amount: SGD36.76",
                        "Transaction details : SAMPLE MARKET",
                    )
                ),
                "2222",
                Decimal("36.76"),
                date(2026, 10, 9),
                "SAMPLE MARKET",
            ),
            (
                "Card transaction",
                "\n".join(
                    (
                        "Card Number",
                        "XXXX-XXXX-XXXX-3333",
                        "Transaction Date",
                        "08/OCT/2026",
                        "Transaction Time",
                        "18:50:38",
                        "Transaction Amount",
                        "SGD25.90",
                        "Description",
                        "SAMPLE CAFE",
                    )
                ),
                "3333",
                Decimal("25.90"),
                date(2026, 10, 8),
                "SAMPLE CAFE",
            ),
        )
        for subject, body, last4, amount, when, shop in layouts:
            decision = decide(subject, body, config_with(last4=last4))
            self.assertEqual(decision.action, "log", decision.text)
            self.assertEqual(decision.kind, "purchase")
            self.assertEqual(decision.amount, amount)
            self.assertEqual(decision.last4, last4)
            self.assertEqual(decision.expense_date, when)
            self.assertEqual(decision.shop, shop)
            self.assertFalse(decision.category.casefold().startswith("income"))
            row = build_expense_row(decision, chat_id=-100, now=datetime(2026, 10, 9, 12, 0, tzinfo=SINGAPORE))
            self.assertEqual(row.transaction_type, "Expense")
            self.assertNotEqual(row.category, INCOME_MISC)
            self.assertEqual(row.payment_method, "UOB Sample Visa")
            self.assertEqual(row.description, shop)

    def test_to_email_address_is_skipped_for_the_next_shop_line(self):
        saved = []
        body = "\n".join(
            (
                "To: <person@example.com>",
                "Transaction amount: SGD36.76",
                "Transaction date: 09/10/26",
                "Account number: XXXX-XXXX-XXXX-2222",
                "To: SAMPLE MARKET",
                "Note: Food",
            )
        )
        decision = decide_mail(
            "Card transaction",
            body,
            ("person-a@example.com",),
            forwarders={"person-a@example.com": "Me"},
            methods=config_with(channels=("Online",), last4="2222").payment_methods,
            categories=("Food", "Groceries", INCOME_MISC),
            channels_for=config_with(channels=("Online",), last4="2222").channel_options_for,
            category_for=lambda shop, logged_by, body="": None,
            today=TODAY,
            remember_category=lambda keyword, category: saved.append((keyword, category)),
        )
        self.assertEqual(decision.action, "log", decision.text)
        self.assertEqual(decision.shop, "SAMPLE MARKET")
        self.assertNotIn("person@example.com", decision.shop)
        self.assertEqual(saved, [("sample market", "Food")])
        self.assertFalse(any("@" in keyword for keyword, _category in saved))

    def test_body_category_is_used_and_the_shop_is_not_searched(self):
        calls = []
        saved = []

        def category_for(shop, logged_by, body=""):
            del logged_by, body
            calls.append(shop)
            return None

        decision = decide_mail(
            "Please file this",
            "Income Tax of SGD 16.31 on card ending 1234 on 08/10/2026 at Sample Office.",
            ("person-a@example.com",),
            forwarders={"person-a@example.com": "Me"},
            methods=config_with(("All",)).payment_methods,
            categories=("Food", "Income Tax", INCOME_MISC, "Income - A", "Income - fx"),
            channels_for=config_with(("All",)).channel_options_for,
            category_for=category_for,
            today=TODAY,
            remember_category=lambda keyword, category: saved.append((keyword, category)),
        )
        self.assertEqual(decision.action, "log")
        self.assertEqual(decision.category, "Income Tax")
        self.assertEqual(decision.payment_method, "UOB Sample Visa")
        self.assertEqual(calls, [])
        self.assertEqual(saved, [("sample office", "Income Tax")])
        self.assertNotEqual(decision.category, "Income - A")
        self.assertNotEqual(decision.category, "Income - fx")

    def test_card_ending_to_a_shop_is_an_expense_even_when_lookup_says_income(self):
        body = "\n".join(
            (
                "We refer to your card transaction request dated 13/10/26. We are pleased to confirm that the transaction was completed.",
                "",
                "Date & Time: 13 OCT 14:42 (SGT)",
                "Amount: SGD9.60",
                "From: DBS/POSB card ending 1111",
                "To: GPAY NETWORK (S) PTE L Singapore SGP",
            )
        )
        calls = []
        saved = []

        def category_for(shop, logged_by, body=""):
            del logged_by, body
            calls.append(shop)
            return "Income - misc"

        config = config_with(channels=("Online",), last4="1111")
        decision = decide_mail(
            "Card transaction",
            body,
            ("person-a@example.com",),
            forwarders={"person-a@example.com": "Me"},
            methods=config.payment_methods,
            categories=("Transport", "Food", "Income - misc"),
            channels_for=config.channel_options_for,
            category_for=category_for,
            today=TODAY,
            remember_category=lambda keyword, category: saved.append((keyword, category)),
        )

        self.assertEqual(calls, [])
        self.assertEqual(decision.action, "log", decision.text)
        self.assertEqual(decision.category, "Transport")
        self.assertEqual(decision.shop, "GPAY NETWORK (S) PTE L Singapore SGP")
        self.assertEqual(decision.amount, Decimal("9.60"))
        self.assertEqual(decision.last4, "1111")
        self.assertEqual(decision.expense_date, date(2026, 10, 13))
        self.assertEqual(decision.payment_method, "UOB Sample Visa")
        self.assertEqual(saved, [("gpay network (s) pte l singapore sgp", "Transport")])
        row = build_expense_row(decision, chat_id=-100, now=datetime(2026, 10, 13, 14, 42, tzinfo=SINGAPORE))
        self.assertEqual(row.transaction_type, "Expense")
        self.assertEqual(row.payment_method, "UOB Sample Visa")
        self.assertEqual(row.category, "Transport")

    def test_gpay_without_transport_logs_a_blank_expense(self):
        body = "\n".join(
            (
                "We refer to your card transaction request dated 13/10/26. We are pleased to confirm that the transaction was completed.",
                "",
                "Date & Time: 13 OCT 14:42 (SGT)",
                "Amount: SGD9.60",
                "From: DBS/POSB card ending 1111",
                "To: GPAY NETWORK (S) PTE L Singapore SGP",
            )
        )
        calls = []
        config = config_with(channels=("Online",), last4="1111")
        decision = decide_mail(
            "Card transaction",
            body,
            ("person-a@example.com",),
            forwarders={"person-a@example.com": "Me"},
            methods=config.payment_methods,
            categories=("Food", "Income - misc"),
            channels_for=config.channel_options_for,
            category_for=lambda shop, logged_by, body="": calls.append(shop) or "Income - misc",
            today=TODAY,
        )
        self.assertEqual(calls, [])
        self.assertEqual(decision.action, "log")
        self.assertEqual(decision.category, "")
        self.assertEqual(decision.payment_method, "UOB Sample Visa")
        self.assertEqual(decision.last4, "1111")
        row = build_expense_row(decision, chat_id=-100, now=datetime(2026, 10, 13, 14, 42, tzinfo=SINGAPORE))
        self.assertEqual(row.transaction_type, "Expense")
        self.assertEqual(row.payment_method, "UOB Sample Visa")
        self.assertIn("Category is missing", email_logged_text(row))

    def test_gpay_uses_the_category_whose_keyword_is_transport(self):
        from getrichbot import categories

        original = {
            "variable_categories": list(categories.VARIABLE_CATEGORIES),
            "fixed_categories": list(categories.FIXED_CATEGORIES),
            "category_keywords": {key: list(value) for key, value in categories.CATEGORY_KEYWORDS.items()},
            "priority_keywords": [
                {"category": category, "keywords": list(keywords)}
                for category, keywords in categories.BILL_PRIORITY_KEYWORDS
            ],
            "shopping_keywords": list(categories.SHOPPING_KEYWORDS),
            "shopping_categories": dict(categories.SHOPPING_CATEGORIES),
            "category_aliases": dict(categories.CATEGORY_ALIASES),
            "source": "test",
        }
        configure_category_config(
            {
                "variable_categories": ["Getting around", "Food"],
                "fixed_categories": ["Rent or mortgage"],
                "category_keywords": {"Getting around": ["transport"]},
                "priority_keywords": [],
                "shopping_keywords": [],
                "shopping_categories": {},
                "category_aliases": {},
                "source": "test",
            }
        )
        try:
            body = "\n".join(
                (
                    "Date & Time: 13 OCT 14:42 (SGT)",
                    "dated 13/10/26",
                    "Amount: SGD9.60",
                    "From: card ending 1111",
                    "To: GPAY NETWORK (S) PTE L Singapore SGP",
                )
            )
            config = config_with(channels=("Online",), last4="1111")
            decision = decide_mail(
                "Card transaction",
                body,
                ("person-a@example.com",),
                forwarders={"person-a@example.com": "Me"},
                methods=config.payment_methods,
                categories=("Getting around", "Food", "Income - misc"),
                channels_for=config.channel_options_for,
                category_for=lambda shop, logged_by, body="": "Income - misc",
                today=TODAY,
            )
            self.assertEqual(decision.category, "Getting around")
            self.assertEqual(decision.payment_method, "UOB Sample Visa")
            row = build_expense_row(decision, chat_id=-100, now=datetime(2026, 10, 13, 14, 42, tzinfo=SINGAPORE))
            self.assertEqual(row.transaction_type, "Expense")
        finally:
            configure_category_config(original)

    def test_other_card_to_shop_mail_drops_an_income_category_and_keeps_the_card(self):
        body = "\n".join(
            (
                "Date & Time: 13 OCT 14:42 (SGT)",
                "dated 13/10/26",
                "Amount: SGD9.60",
                "From: card ending 1111",
                "To: SAMPLE SHOP",
            )
        )
        config = config_with(channels=("Online",), last4="1111")
        decision = decide_mail(
            "Card transaction",
            body,
            ("person-a@example.com",),
            forwarders={"person-a@example.com": "Me"},
            methods=config.payment_methods,
            categories=("Food", "Transport", "Income - misc"),
            channels_for=config.channel_options_for,
            category_for=lambda shop, logged_by, body="": "Income - misc",
            today=TODAY,
        )
        self.assertEqual(decision.action, "log")
        self.assertEqual(decision.category, "")
        self.assertEqual(decision.shop, "SAMPLE SHOP")
        self.assertEqual(decision.payment_method, "UOB Sample Visa")
        self.assertEqual(decision.last4, "1111")
        row = build_expense_row(decision, chat_id=-100, now=datetime(2026, 10, 13, 14, 42, tzinfo=SINGAPORE))
        self.assertEqual(row.transaction_type, "Expense")
        self.assertEqual(row.payment_method, "UOB Sample Visa")
        self.assertIn("Category is missing", email_logged_text(row))

    def test_clock_time_is_optional_between_the_date_and_the_shop(self):
        body = (
            "A transaction of SGD 16.31 was made with your card ending 1234 "
            "on 08/10/2026 14:22 at Sample Cafe."
        )
        decision = decide("Receipt", body, config_with(("PayWave",)))
        self.assertEqual(decision.action, "log")
        self.assertEqual(decision.shop, "Sample Cafe")
        self.assertEqual(decision.expense_date, date(2026, 10, 8))
        self.assertEqual(decision.amount, Decimal("16.31"))

    def test_category_reply_uses_the_replied_message_or_the_previous_one(self):
        older = ExpenseRecord(
            row_number=2,
            entry_id="aaa111",
            timestamp="09:00:00",
            expense_date="2026-10-08",
            month="2026-10",
            logged_by="Me",
            raw_input="email: Sample Cafe",
            amount=Decimal("16.31"),
            category="",
            description="Sample Cafe",
            input_type="Email",
            status="Confirmed",
            payment_method="Sample Card",
            telegram_message_id="41",
        )
        newer = ExpenseRecord(
            row_number=3,
            entry_id="bbb222",
            timestamp="09:05:00",
            expense_date="2026-10-08",
            month="2026-10",
            logged_by="Me",
            raw_input="email: Sample Depot",
            amount=Decimal("9.00"),
            category="",
            description="Sample Depot",
            input_type="Email",
            status="Confirmed",
            payment_method="Sample Card",
            telegram_message_id="42",
        )
        bare = category_for_linked_message("Food", ("Food", "Groceries"), reply_message_id=None, last_bot_message_id="42")
        replied = category_for_linked_message("Groceries", ("Food", "Groceries"), reply_message_id="41", last_bot_message_id="42")
        self.assertEqual(bare, ("Food", "42"))
        self.assertEqual(replied, ("Groceries", "41"))
        self.assertEqual(record_for_message_id([older, newer], "42").entry_id, "bbb222")
        self.assertEqual(record_for_message_id([older, newer], "41").entry_id, "aaa111")
        self.assertIsNone(category_for_linked_message("dinner 20", ("Food",), reply_message_id=None, last_bot_message_id="42"))
        notice = "Logged $16.31 at Sample Cafe - 8 October 2026 via Sample Card (All) [e9e56c]\nCategory is missing. Reply to this message with the category."
        self.assertEqual(logged_notice_entry_id(notice), "e9e56c")
        self.assertIsNone(logged_notice_entry_id("Possible duplicate found:\nExisting [e9e56c]"))
        self.assertEqual(expense_message_column(True, True), "Q")
        self.assertEqual(expense_message_column(True, False), "P")
        self.assertEqual(expense_message_column(False, False), "O")

    def test_mixed_shop_mail_asks_and_stores_the_button_categories(self):
        categories = ("Shopping - Alex", "Home - Alex", "Baby bills - Alex", INCOME_MISC)
        service, mailbox, state, writer = service_for(config_with(("All",)), categories)
        records = (
            ExpenseRecord(
                row_number=2,
                entry_id="aaa111",
                timestamp="09:00:00",
                expense_date="2026-10-01",
                month="2026-10",
                logged_by="Me",
                raw_input="email: Sample Stall",
                amount=Decimal("4.00"),
                category="Shopping - Alex",
                description="Sample Stall",
                input_type="Email",
                status="Confirmed",
            ),
            ExpenseRecord(
                row_number=3,
                entry_id="bbb222",
                timestamp="09:00:00",
                expense_date="2026-10-02",
                month="2026-10",
                logged_by="Me",
                raw_input="email: Sample Stall",
                amount=Decimal("5.00"),
                category="Home - Alex",
                description="Sample Stall",
                input_type="Email",
                status="Confirmed",
            ),
        )
        calls = []
        stopped = []
        service.context.expense_records = lambda: records
        service.context.stop_shop_keyword = lambda shop: stopped.append(shop)
        service.context.category_for = lambda *args, **kwargs: calls.append(args)

        def write(row):
            writer.rows.append(row)
            return WriteOutcome(logged=True, text=email_logged_text(row))

        service.writer = write
        mailbox.messages["m1"] = (
            "Card alert",
            "A transaction of SGD 9.99 was made with your card ending 1234 on 05/10/2026 at Sample Stall.\n",
            ("person-a@example.com",),
        )

        notes = service._consume("m1")

        self.assertEqual(calls, [])
        self.assertEqual(stopped, ["Sample Stall"])
        self.assertEqual(writer.rows[0].category, "")
        self.assertEqual(writer.rows[0].description, "Sample Stall")
        self.assertIn(MIXED_SHOP_ASK, notes[0])
        self.assertNotIn("Category is missing", notes[0])
        stored = json.loads(state.values[shop_choice_state_key(writer.rows[0].entry_id)])
        self.assertEqual(stored, ["Shopping - Alex", "Home - Alex"])

    def test_bank_account_payment_is_logged_as_paynow_without_a_card(self):
        looked_up = []

        def channels_for(owner, payment_method):
            looked_up.append((owner, payment_method))
            return ("Online", "PayWave")

        config = config_with(last4="4444")
        decision = decide_mail(
            "Payment sent",
            BANK_HELPER_BODY,
            ("person-a@example.com",),
            forwarders={"person-a@example.com": "Me"},
            methods=config.payment_methods,
            categories=("Food", "Groceries", INCOME_MISC),
            channels_for=channels_for,
            category_for=lambda shop, logged_by, body="": None,
            today=TODAY,
        )

        self.assertEqual(decision.action, "log", decision.text)
        self.assertEqual(decision.kind, "purchase")
        self.assertEqual(decision.payment_method, "PayNow")
        self.assertEqual(decision.payment_owner, "")
        self.assertEqual(decision.payment_channel, "")
        self.assertEqual(decision.last4, "")
        self.assertEqual(decision.shop, "SAMPLE HELPER")
        self.assertEqual(decision.amount, Decimal("2301.30"))
        self.assertEqual(decision.expense_date, date(2026, 10, 10))
        self.assertFalse(decision.category.casefold().startswith("income"))
        self.assertEqual(looked_up, [])
        row = build_expense_row(decision, chat_id=-100, now=datetime(2026, 10, 10, 22, 42, tzinfo=SINGAPORE))
        self.assertEqual(row.transaction_type, "Expense")
        self.assertEqual(row.payment_method, "PayNow")
        self.assertEqual(row.payment_owner, "")
        self.assertEqual(row.payment_channel, "")
        self.assertEqual(row.description, "SAMPLE HELPER")
        self.assertEqual(row.amount, Decimal("2301.30"))
        sheet = row.to_sheet_row(include_payment_owner=True, include_payment_channel=True)
        self.assertEqual(sheet[9], "")
        self.assertEqual(sheet[10], "PayNow")
        self.assertEqual(sheet[11], "")
        record = ExpenseRecord(
            row_number=2,
            entry_id=row.entry_id,
            timestamp="22:42:00",
            expense_date="2026-10-10",
            month="2026-10",
            logged_by=row.logged_by,
            raw_input=row.raw_input,
            amount=row.amount,
            category=row.category,
            description=row.description,
            input_type="Email",
            status="Confirmed",
            transaction_type="Expense",
            payment_method=row.payment_method,
            payment_owner=row.payment_owner,
            payment_channel=row.payment_channel,
        )
        items = build_card_summary(config, [record], "Me", date(2026, 10, 10))
        self.assertEqual(items[0].total_spend, Decimal("0"))

    def test_account_ending_is_also_paynow_without_a_card(self):
        body = "\n".join(
            (
                "Date & Time: 10 Oct 22:42 (SGT)",
                "Amount: SGD40.00",
                "From: Sample Savings account ending 4444",
                "To: SAMPLE HELPER",
            )
        )
        decision = decide("Payment sent", body, config_with(last4="4444"))
        self.assertEqual(decision.action, "log", decision.text)
        self.assertEqual(decision.payment_method, "PayNow")
        self.assertEqual(decision.payment_owner, "")
        self.assertEqual(decision.last4, "")
        self.assertEqual(decision.shop, "SAMPLE HELPER")
        self.assertEqual(decision.expense_date, date(2026, 10, 10))

    def test_bank_payment_without_a_shop_still_logs(self):
        body = "\n".join(
            (
                "Date & Time: 10 Oct 22:42 (SGT)",
                "Amount: SGD40.00",
                "From: Sample Joint Account A/C ending 4444",
            )
        )
        decision = decide("Payment sent", body, config_with(last4="9999"))
        self.assertEqual(decision.action, "log", decision.text)
        self.assertEqual(decision.payment_method, "PayNow")
        self.assertEqual(decision.shop, "")
        self.assertEqual(decision.amount, Decimal("40.00"))
        self.assertEqual(decision.expense_date, date(2026, 10, 10))
        self.assertEqual(decision.payment_owner, "")
        self.assertEqual(decision.last4, "")

    def test_mixed_bank_shop_stays_blank_and_does_not_pin_a_keyword(self):
        saved = []
        looked_up = []
        records = (
            ExpenseRecord(
                row_number=2,
                entry_id="aaa111",
                timestamp="09:00:00",
                expense_date="2026-10-01",
                month="2026-10",
                logged_by="Me",
                raw_input="email: SAMPLE HELPER",
                amount=Decimal("4.00"),
                category="Food",
                description="SAMPLE HELPER",
                input_type="Email",
                status="Confirmed",
            ),
            ExpenseRecord(
                row_number=3,
                entry_id="bbb222",
                timestamp="09:00:00",
                expense_date="2026-10-02",
                month="2026-10",
                logged_by="Me",
                raw_input="email: SAMPLE HELPER",
                amount=Decimal("5.00"),
                category="Groceries",
                description="SAMPLE HELPER",
                input_type="Email",
                status="Confirmed",
            ),
        )
        decision = decide_mail(
            "Payment sent",
            BANK_HELPER_BODY,
            ("person-a@example.com",),
            forwarders={"person-a@example.com": "Me"},
            methods=config_with(last4="4444").payment_methods,
            categories=("Food", "Groceries", INCOME_MISC),
            channels_for=config_with(last4="4444").channel_options_for,
            category_for=lambda *args, **kwargs: looked_up.append(args),
            today=TODAY,
            remember_category=lambda keyword, category: saved.append((keyword, category)),
            expense_records=records,
        )
        self.assertEqual(decision.action, "log", decision.text)
        self.assertEqual(decision.payment_method, "PayNow")
        self.assertEqual(decision.category, "")
        self.assertEqual(decision.shop_choices, ("Food", "Groceries"))
        self.assertEqual(decision.shop, "SAMPLE HELPER")
        self.assertEqual(saved, [])
        self.assertEqual(looked_up, [])

    def test_unmatched_card_ending_is_not_logged(self):
        body = "\n".join(
            (
                "Date & Time: 10 Oct 22:42 (SGT)",
                "Amount: SGD18.50",
                "From: card ending 9999",
                "To: SAMPLE SHOP",
            )
        )
        decision = decide("Card transaction", body, config_with(last4="1111"))
        self.assertEqual(decision.action, "ask")
        self.assertNotEqual(decision.action, "log")
        self.assertEqual(
            decision.text,
            "I got a purchase but could not match one card from the Last 4 column. I have not logged it.",
        )

    def test_card_ending_still_uses_the_card_when_an_account_ending_is_also_present(self):
        body = "\n".join(
            (
                "Date & Time: 10 Oct 22:42 (SGT)",
                "Amount: SGD18.50",
                "From: card ending 1111",
                "Account A/C ending 4444",
                "To: SAMPLE SHOP",
            )
        )
        decision = decide("Card transaction", body, config_with(last4="1111"))
        self.assertEqual(decision.action, "log", decision.text)
        self.assertEqual(decision.payment_method, "UOB Sample Visa")
        self.assertEqual(decision.last4, "1111")
        self.assertEqual(decision.shop, "SAMPLE SHOP")

    def test_account_ending_with_mobile_ending_is_paynow_not_an_unmatched_card(self):
        looked_up = []

        def channels_for(owner, payment_method):
            looked_up.append((owner, payment_method))
            return ("Online", "PayWave")

        body = (
            "Dear Customer,\n"
            "\n"
            "We refer to your PAYNOW dated 19 Oct. We are pleased to confirm that the transaction was completed.\n"
            "\n"
            "Date & Time:\t19 Oct 10:16 (SGT)\n"
            "Amount:\tSGD188.00\n"
            "From:\tSample Joint Account A/C ending 1234\n"
            "To:\tSAMPLE NAME (MOBILE ending 5678)\n"
        )
        config = config_with(last4="1111")
        decision = decide_mail(
            "Payment sent",
            body,
            ("person-a@example.com",),
            forwarders={"person-a@example.com": "Me"},
            methods=config.payment_methods,
            categories=("Food", "Groceries", INCOME_MISC),
            channels_for=channels_for,
            category_for=lambda shop, logged_by, body="": None,
            today=TODAY,
        )

        self.assertEqual(decision.action, "log", decision.text)
        self.assertNotEqual(
            decision.text,
            "I got a purchase but could not match one card from the Last 4 column. I have not logged it.",
        )
        self.assertEqual(decision.payment_method, "PayNow")
        self.assertEqual(decision.payment_owner, "")
        self.assertEqual(decision.payment_channel, "")
        self.assertEqual(decision.last4, "")
        self.assertEqual(decision.amount, Decimal("188.00"))
        self.assertEqual(decision.expense_date, date(2026, 10, 19))
        self.assertIn(decision.shop, ("SAMPLE NAME", ""))
        self.assertEqual(decision.category, "")
        self.assertEqual(looked_up, [])

        card = decide(
            "Card transaction",
            "\n".join(
                (
                    "Date & Time: 19 Oct 10:16 (SGT)",
                    "Amount: SGD10.00",
                    "card ending 1111",
                    "To: SAMPLE SHOP",
                )
            ),
            config,
        )
        self.assertEqual(card.action, "log", card.text)
        self.assertEqual(card.payment_method, "UOB Sample Visa")
        self.assertEqual(card.last4, "1111")
        self.assertEqual(card.payment_owner, "Me")
        self.assertNotEqual(card.payment_method, "PayNow")

    def test_incoming_paynow_refund_dividend_and_interest_stay_income_with_an_account_ending(self):
        bankish = "\n".join(
            (
                BANK_HELPER_BODY,
                "From: Sample Joint Account A/C ending 4444",
            )
        )
        paynow = decide(PAYNOW_SUBJECT, bankish, config_with(last4="4444"))
        refund = decide(REFUND_SUBJECT, bankish, config_with(last4="4444"))
        dividend = decide(
            "Dividend credited",
            "A dividend of SGD 12.00 was credited on 05/10/2026.\nFrom: account ending 4444",
            config_with(last4="4444"),
        )
        interest = decide(
            "Interest credited",
            "Interest of SGD 1.25 was credited on 05/10/2026.\nFrom: A/C ending 4444",
            config_with(last4="4444"),
        )
        for decision in (paynow, refund, dividend, interest):
            self.assertEqual(decision.action, "log", decision.text)
            self.assertEqual(decision.category, INCOME_MISC)
            self.assertEqual(decision.payment_method, "")
            self.assertEqual(decision.payment_owner, "")
            self.assertNotEqual(decision.kind, "purchase")

    def test_forward_header_date_is_not_the_purchase_date(self):
        body = "\n".join(
            (
                "---------- Forwarded message ---------",
                "From: Sample Bank <alerts@bank.example>",
                "Date: Mon, Nov 9, 2026 at 8:15 AM",
                "Subject: Fwd: Card Transaction Alert",
                "To: person-a@example.com",
                "",
                "We wish to inform you that SGD12.30 was charged at 16:52 on 05-Nov-26 to",
                "your card (-1111) at SAMPLE SHOP.",
            )
        )
        decision = decide("Fwd: Card Transaction Alert", body, config_with(last4="1111"))
        self.assertEqual(decision.action, "log", decision.text)
        self.assertEqual(decision.expense_date, date(2026, 11, 5))
        self.assertEqual(decision.amount, Decimal("12.30"))
        self.assertEqual(decision.last4, "1111")
        self.assertEqual(decision.shop, "SAMPLE SHOP")
        self.assertEqual(decision.payment_method, "UOB Sample Visa")

        fwd_line = "\n".join(
            (
                "Fwd: Date: Mon, Nov 9, 2026 at 8:15 AM",
                "Amount: SGD18.50",
                "card ending 1111",
                "Transaction date",
                "05/10/2026",
                "To: SAMPLE SHOP",
            )
        )
        labeled = decide("Fwd: Card Transaction Alert", fwd_line, config_with(last4="1111"))
        self.assertEqual(labeled.action, "log", labeled.text)
        self.assertEqual(labeled.expense_date, date(2026, 10, 5))
        self.assertEqual(labeled.shop, "SAMPLE SHOP")

        header_only = "\n".join(
            (
                "---------- Forwarded message ---------",
                "From: Sample Bank <alerts@bank.example>",
                "Date: Mon, Nov 9, 2026 at 8:15 AM",
                "Subject: Fwd: Card Transaction Alert",
                "To: person-a@example.com",
                "",
                "Amount: SGD12.30",
                "card ending 1111",
                "To: SAMPLE SHOP",
            )
        )
        missing = decide("Fwd: Card Transaction Alert", header_only, config_with(last4="1111"))
        self.assertEqual(missing.action, "ask")
        self.assertEqual(missing.text, "I got a transaction, but the date was missing. I have not logged it.")

    def test_incoming_paynow_masked_account_is_income_and_not_a_card(self):
        body = "\n".join(
            (
                "You received $25.00 by PayNow on 05/10/2026.",
                "Account number XXXX-XXXX-XXXX-2525",
                "A/C ending 2525",
            )
        )
        decision = decide(PAYNOW_SUBJECT, body, config_with(last4="2525"))
        self.assertEqual(decision.action, "log", decision.text)
        self.assertEqual(decision.kind, "paynow")
        self.assertEqual(decision.category, INCOME_MISC)
        self.assertEqual(decision.amount, Decimal("25.00"))
        self.assertEqual(decision.expense_date, date(2026, 10, 5))
        self.assertEqual(decision.payment_method, "")
        self.assertEqual(decision.payment_owner, "")
        self.assertEqual(decision.payment_channel, "")
        self.assertEqual(decision.last4, "")
        self.assertNotIn("could not match one card", decision.text)
        row = build_expense_row(decision, chat_id=-100, now=datetime(2026, 10, 5, 9, 0, tzinfo=SINGAPORE))
        self.assertEqual(row.transaction_type, "Income")
        self.assertEqual(row.category, INCOME_MISC)
        self.assertEqual(row.amount, Decimal("25.00"))
        self.assertEqual(row.payment_method, "")
        self.assertEqual(row.payment_owner, "")
        self.assertEqual(row.payment_channel, "")

        compact = decide(
            PAYNOW_SUBJECT,
            "SGD 25.00 was credited on 05/10/2026.\nAccount XXXXXXXX2525\naccount ending 2525\n",
            config_with(last4="2525"),
        )
        self.assertEqual(compact.action, "log", compact.text)
        self.assertEqual(compact.category, INCOME_MISC)
        self.assertEqual(compact.amount, Decimal("25.00"))
        self.assertEqual(compact.last4, "")
        self.assertEqual(compact.payment_method, "")
        self.assertNotEqual(compact.kind, "purchase")

        missing_category = decide(
            PAYNOW_SUBJECT,
            body,
            config_with(last4="2525"),
            categories=("Food", "Income - A", "Income - fx"),
        )
        self.assertEqual(missing_category.action, "ask")
        self.assertIn("Income - misc", missing_category.text)
        self.assertEqual(missing_category.category, "")

    def test_income_misc_matches_the_sheet_spelling(self):
        decision = decide(
            PAYNOW_SUBJECT,
            PAYNOW_BODY,
            config_with(),
            categories=("Food", "Income - Misc"),
        )
        self.assertEqual(decision.action, "log", decision.text)
        self.assertEqual(decision.category, "Income - Misc")
        row = build_expense_row(decision, chat_id=-100, now=datetime(2026, 10, 5, 9, 0, tzinfo=SINGAPORE))
        self.assertEqual(row.category, "Income - Misc")
        self.assertEqual(row.transaction_type, "Income")


FIXTURE_A = """Dear Valued Customer,

We would like to inform you that there is a charge made on your Citi Rewards Card:

Account number: XXXX-XXXX-XXXX-1111
Transaction date: 27/11/26
Transaction time: 23:20:48
Transaction amount: MYR427.95
Transaction details : GAIAS PREMIER SDN. BHD BATU PAHAT MYS

If you did not make this request, please call our hotline immediately.

Thank you for banking with Citi.
"""

FIXTURE_B = """Dear Customer

Please note there was a transaction made on your HSBC credit card.

Card Number

XXXX-XXXX-XXXX-2222

Transaction Date

14/NOV/2026

Transaction Time

15:23:14

Transaction Amount

THB3220.00

Description

BEAM*inguskin
"""


def fx_cards():
    return parse_payment_config(
        [
            ["Payment Method", "Owner", "Type", "Cycle Type", "Cycle Start Day", "Active", "Last 4"],
            ["Citi Rewards", "Me", "Credit Card", "Calendar", "1", "TRUE", "1111"],
            ["HSBC Visa", "Me", "Credit Card", "Calendar", "1", "TRUE", "2222"],
        ],
        [["Payment Method", "Owner", "Category", "Payment Channel", "Limit Amount", "Active"]],
    )


def _estimate(amount: str, rate: str) -> Decimal:
    value = Decimal(amount) * Decimal(rate) * Decimal("1.0325")
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _rates(url: str) -> str:
    if "/myr/" in url and "date=2026-11-27" in url:
        return '{"date":"2026-11-27","base":"MYR","quote":"SGD","rate":0.31325}'
    if "/thb/" in url and "date=2026-11-14" in url:
        return '{"date":"2026-11-14","base":"THB","quote":"SGD","rate":0.037996}'
    raise AssertionError(url)


def _fx_down(_url: str) -> str:
    raise RuntimeError("offline")


class ForeignEmailTests(unittest.TestCase):
    def setUp(self):
        clear_rate_cache()

    def test_fixture_a_logs_myr_as_an_sgd_estimate(self):
        calls = []

        def fetch(url):
            calls.append(url)
            return _rates(url)

        decision = decide("Card charge", FIXTURE_A, fx_cards(), fx_fetch=fetch)
        self.assertEqual(decision.action, "log", decision.text)
        self.assertEqual(decision.amount, Decimal("138.41"))
        self.assertEqual(decision.amount, _estimate("427.95", "0.31325"))
        self.assertEqual(decision.last4, "1111")
        self.assertEqual(decision.expense_date, date(2026, 11, 27))
        self.assertEqual(decision.shop, "GAIAS PREMIER SDN. BHD BATU PAHAT MYS")
        self.assertEqual(decision.payment_method, "Citi Rewards")
        self.assertIn("MYR 427.95 at 0.31325 + 3.25% fee (estimate)", decision.fx_note)
        self.assertEqual(calls, ["https://api.frankfurter.dev/v2/rate/myr/sgd?date=2026-11-27"])
        row = build_expense_row(decision, chat_id=-100, now=datetime(2026, 11, 27, 23, 20, tzinfo=SINGAPORE))
        self.assertEqual(row.amount, Decimal("138.41"))
        self.assertIn(decision.fx_note, row.description)
        self.assertIn(decision.fx_note, row.raw_input)
        self.assertIn(decision.fx_note, email_logged_text(row))

    def test_a_currency_code_against_the_digits_keeps_its_currency(self):
        cases = (
            ("100THB", "THB", "100.00", "2026-11-27", "0.037996"),
            ("12.00GBP", "GBP", "12.00", "2026-11-27", "1.7000"),
            ("5USD", "USD", "5.00", "2026-11-27", "1.2900"),
        )
        for token, currency, amount, when, rate in cases:
            with self.subTest(token=token):
                clear_rate_cache()

                def fetch(url, currency=currency, when=when, rate=rate):
                    self.assertIn(f"/{currency.casefold()}/", url)
                    self.assertIn(f"date={when}", url)
                    return json.dumps(
                        {"date": when, "base": currency, "quote": "SGD", "rate": rate}
                    )

                body = "\n".join(
                    (
                        "Transaction date: 27/11/26",
                        f"Transaction amount: {token}",
                        "Account number: XXXX-XXXX-XXXX-1111",
                        "Transaction details: SAMPLE SHOP",
                    )
                )
                decision = decide("Card charge", body, fx_cards(), fx_fetch=fetch)
                self.assertEqual(decision.action, "log", decision.text)
                self.assertEqual(decision.original_currency, currency)
                self.assertEqual(decision.original_amount, Decimal(amount))
                self.assertEqual(decision.amount, _estimate(amount, rate))
                self.assertIn(f"{currency} {amount}", decision.fx_note)

    def test_fixture_b_logs_thb_as_an_sgd_estimate(self):
        decision = decide("Card charge", FIXTURE_B, fx_cards(), fx_fetch=_rates)
        self.assertEqual(decision.action, "log", decision.text)
        self.assertEqual(decision.amount, Decimal("126.32"))
        self.assertEqual(decision.amount, _estimate("3220.00", "0.037996"))
        self.assertEqual(decision.last4, "2222")
        self.assertEqual(decision.expense_date, date(2026, 11, 14))
        self.assertEqual(decision.shop, "BEAM*inguskin")
        self.assertEqual(decision.payment_method, "HSBC Visa")
        self.assertIn("THB 3220.00 at 0.037996 + 3.25% fee (estimate)", decision.fx_note)

    def test_fixtures_log_as_sgd_when_the_amount_is_already_sgd(self):
        def fetch(url):
            raise AssertionError(url)

        myr = decide("Card charge", FIXTURE_A.replace("MYR427.95", "SGD427.95"), fx_cards(), fx_fetch=fetch)
        thb = decide("Card charge", FIXTURE_B.replace("THB3220.00", "SGD3220.00"), fx_cards(), fx_fetch=fetch)
        self.assertEqual(myr.action, "log")
        self.assertEqual(myr.amount, Decimal("427.95"))
        self.assertEqual(myr.fx_note, "")
        self.assertEqual(thb.action, "log")
        self.assertEqual(thb.amount, Decimal("3220.00"))
        self.assertEqual(thb.fx_note, "")

    def test_us_dollar_email_is_not_read_as_sgd(self):
        body = "\n".join(
            (
                "Transaction date: 27/11/26",
                "Transaction amount: US$20.00",
                "Account number: XXXX-XXXX-XXXX-1111",
                "Transaction details: SAMPLE SHOP",
            )
        )

        def fetch(url):
            self.assertIn("/usd/", url)
            self.assertIn("date=2026-11-27", url)
            return '{"date":"2026-11-27","base":"USD","quote":"SGD","rate":1.29}'

        decision = decide("Card charge", body, fx_cards(), fx_fetch=fetch)
        self.assertEqual(decision.action, "log")
        self.assertEqual(decision.amount, _estimate("20.00", "1.29"))
        self.assertNotEqual(decision.amount, Decimal("20.00"))
        self.assertIn("USD 20.00", decision.fx_note)

    def test_fixtures_ask_once_when_the_rate_is_down(self):
        for body, currency, amount, shop in (
            (FIXTURE_A, "MYR", "427.95", "GAIAS PREMIER SDN. BHD BATU PAHAT MYS"),
            (FIXTURE_B, "THB", "3220.00", "BEAM*inguskin"),
        ):
            clear_rate_cache()
            service, mailbox, state, writer = service_for(fx_cards())
            service.fx_fetch = _fx_down
            evals = []
            service.eval_log = evals.append
            mailbox.messages["m1"] = ("Card charge", body, ("person-a@example.com",))
            notes = service._consume("m1")
            self.assertEqual(writer.rows, [])
            self.assertEqual(len(notes), 1)
            self.assertIn(f"{currency} {amount}", notes[0])
            self.assertIn(shop, notes[0])
            self.assertIn("Reply with the SGD amount, for example: 26.70", notes[0])
            self.assertEqual(evals[0][5], REASON_FX_UNAVAILABLE)
            stored = state.values[FX_HOLD_KEY]
            self.assertNotIn("Dear", stored)
            self.assertNotIn("XXXX", stored)

    def test_reply_with_an_sgd_amount_logs_the_held_purchase(self):
        service, mailbox, state, writer = service_for(fx_cards())
        service.fx_fetch = _fx_down
        mailbox.messages["m1"] = ("Card charge", FIXTURE_A, ("person-a@example.com",))
        service._consume("m1")
        service.complete_fx_reply("26.70")
        self.assertEqual(len(writer.rows), 1)
        row = writer.rows[0]
        self.assertEqual(row.amount, Decimal("26.70"))
        self.assertEqual(row.payment_method, "Citi Rewards")
        self.assertIn("MYR 427.95 entered as SGD 26.70 (estimate)", row.description)
        self.assertEqual(state.values[FX_HOLD_KEY], "")

    def test_us_dollar_refund_is_not_logged_as_that_many_sgd(self):
        body = "A refund of US$18.50 was credited on 05/10/2026 for the card ending 1111.\n"
        decision = decide(REFUND_SUBJECT, body, fx_cards())
        self.assertNotEqual(decision.action, "log")
        self.assertNotEqual(decision.amount, Decimal("18.50"))


OWN = household_accounts("1111,2222", "PERSON A NAME, PERSON B NAME")


def _uob(amount: str, last4: str = "1111") -> str:
    return (
        f"A transaction of {amount} was made with your UOB Card ending {last4} "
        "on 20 May 2026 at SAMPLE SHOP."
    )


class BankIntakeTests(unittest.TestCase):
    def test_a_leading_dot_amount_logs_as_cents(self):
        config = config_with(last4="1111")
        for amount in ("SGD .95", "S$.95", "SGD.95"):
            decision = decide(PURCHASE_SUBJECT, _uob(amount), config)
            self.assertEqual(decision.action, "log", amount)
            self.assertEqual(decision.amount, Decimal("0.95"), amount)
            self.assertEqual(decision.shop, "SAMPLE SHOP", amount)
            self.assertEqual(decision.last4, "1111", amount)
            self.assertEqual(decision.expense_date, date(2026, 5, 20), amount)
            self.assertNotEqual(decision.amount, Decimal("95.00"), amount)

    def test_a_plain_95_stays_95_dollars(self):
        decision = decide(PURCHASE_SUBJECT, _uob("SGD 95"), config_with(last4="1111"))
        self.assertEqual(decision.action, "log")
        self.assertEqual(decision.amount, Decimal("95.00"))

    def test_amex_card_ending_in_a_longer_number_uses_the_last_4(self):
        rows = [
            ["Payment Method", "Owner", "Type", "Cycle Type", "Cycle Start Day", "Active", "Last 4"],
            ["Sample Card", "Me", "Credit Card", "Calendar", "1", "TRUE", "4634"],
        ]
        limits = [
            ["Payment Method", "Owner", "Category", "Payment Channel", "Limit Amount", "Active"],
            ["Sample Card", "Me", "All", "PayWave", "500", "TRUE"],
        ]
        config = parse_payment_config(rows, limits)
        body = (
            "A transaction of SGD36.45 has been made on your Card ending in 99994634 "
            "at SAMPLE SHOP on 6 Dec 2026 8:15:46 PM."
        )
        decision = decide("Card Transaction Update", body, config)
        self.assertEqual(decision.action, "log")
        self.assertEqual(decision.amount, Decimal("36.45"))
        self.assertEqual(decision.shop, "SAMPLE SHOP")
        self.assertEqual(decision.last4, "4634")
        self.assertEqual(decision.expense_date, date(2026, 12, 6))
        self.assertEqual(decision.payment_method, "Sample Card")
        self.assertEqual(decision.payment_owner, "Me")
        self.assertNotEqual(decision.last4, "9999")

    def test_nets_scan_and_pay_logs_the_account_purchase(self):
        body = "\n".join(
            (
                "Your NETS Scan & Pay transaction on 25 Nov 11:54 SGT was successful.",
                "*Date & Time: *25 Nov 11:54 SGT",
                "*Amount: *S$1.80",
                "*From: *DBS/POSB Account ending 1111",
                "*To: *SAMPLE CAFE",
                "June 2023",
            )
        )
        decision = decide("digibank Alert - Successful NETS Scan & Pay", body, config_with(last4="1111"))
        self.assertEqual(decision.action, "log")
        self.assertEqual(decision.amount, Decimal("1.80"))
        self.assertEqual(decision.shop, "SAMPLE CAFE")
        self.assertEqual(decision.expense_date, date(2026, 11, 25))
        self.assertEqual(decision.payment_method, PAYNOW_METHOD)
        self.assertEqual(decision.last4, "")
        self.assertNotEqual(decision.expense_date, date(2023, 11, 25))

    def test_an_unsuccessful_nets_payment_is_skipped(self):
        body = "\n".join(
            (
                "Your NETS Scan & Pay transaction on 25 Nov 11:54 SGT was unsuccessful.",
                "*Amount: *S$1.80",
                "*From: *DBS/POSB Account ending 1111",
                "*To: *SAMPLE CAFE",
            )
        )
        decision = decide("Card transaction", body, config_with(last4="1111"), own_accounts=OWN)
        self.assertEqual(decision.action, "skip")
        self.assertEqual(decision.reason, REASON_UNSUCCESSFUL)
        self.assertEqual(skip_marker(decision.reason), "skipped:unsuccessful")

    def test_a_giro_deduction_is_skipped_and_income_tax_is_not(self):
        deduction = "\n".join(
            (
                "Your GIRO deduction is successful.",
                "From: DBS/POSB A/C ending 1111",
                "Paying to: SAMPLE BROKER",
                "Payment amount: SGD 50.00",
            )
        )
        skipped = decide(
            "digibank Alerts - Successful GIRO deduction",
            deduction,
            config_with(last4="1111"),
            own_accounts=OWN,
        )
        self.assertEqual(skipped.action, "skip")
        self.assertEqual(skipped.reason, REASON_GIRO)
        tax = (
            "A transaction of SGD27.59 was debited from your a/c XXXXXX3333 "
            "at 05:37PM 6-Nov-2026, SGT. Ref: Inward DR - GIRO, IRAS, TAXS, Income Tax."
        )
        logged = decide(
            "UOB Transaction Alert",
            tax,
            config_with(last4="1111"),
            categories=("Food", "Income tax", INCOME_MISC),
            own_accounts=OWN,
            addresses=bank_addresses("unialerts@uobgroup.com"),
        )
        self.assertEqual(logged.action, "log")
        self.assertEqual(logged.amount, Decimal("27.59"))
        self.assertEqual(logged.expense_date, date(2026, 11, 6))
        self.assertEqual(logged.payment_method, PAYNOW_METHOD)
        self.assertEqual(logged.last4, "")
        self.assertEqual(logged.category, "Income tax")
        self.assertNotEqual(logged.reason, REASON_GIRO)
        self.assertNotEqual(logged.reason, REASON_NO_CARD_MATCH)

    def test_a_transfer_between_own_accounts_is_skipped_both_ways(self):
        def body(source: str, destination: str) -> str:
            return "\n".join(
                (
                    "We refer to your FAST Interbank Funds Transfer transaction dated 05 Dec. "
                    "We are pleased to confirm that the transaction was completed.",
                    "Date & Time: 05 Dec 11:14 (SGT)",
                    "Amount: SGD2000.00",
                    f"From: Sample Joint Account A/C ending {source}",
                    f"To: Sample Person A/C ending {destination}",
                )
            )

        config = config_with(last4="1111")
        for source, destination in (("1111", "2222"), ("2222", "1111")):
            decision = decide("iBanking Alerts", body(source, destination), config, own_accounts=OWN)
            self.assertEqual(decision.action, "skip", (source, destination))
            self.assertEqual(decision.reason, REASON_OWN_ACCOUNT, (source, destination))

    def test_a_transfer_is_not_skipped_when_the_account_list_is_blank(self):
        body = "\n".join(
            (
                "We refer to your FAST Interbank Funds Transfer transaction dated 05 Dec.",
                "Date & Time: 05 Dec 11:14 (SGT)",
                "Amount: SGD20.00",
                "From: Sample Joint Account A/C ending 1111",
                "To: Sample Person A/C ending 2222",
            )
        )
        blank = household_accounts("", "")
        decision = decide(
            "iBanking Alerts",
            body,
            config_with(last4="1111"),
            own_accounts=blank,
            addresses=bank_addresses("ibanking.alert@dbs.com"),
        )
        self.assertEqual(decision.action, "review")
        self.assertEqual(decision.reason, REASON_UNKNOWN)
        self.assertNotEqual(decision.action, "log")

    def test_paynow_to_someone_else_stays_an_expense(self):
        body = "\n".join(
            (
                "We refer to your PAYNOW dated 05 Dec. We are pleased to confirm that the transaction was completed.",
                "Date & Time: 05 Dec 10:34 (SGT)",
                "Amount: SGD26.00",
                "From: Sample Joint Account A/C ending 1111",
                "To: SAMPLE PERSON (MOBILE ending 3333)",
            )
        )
        decision = decide("iBanking Alerts", body, config_with(last4="1111"), own_accounts=OWN)
        self.assertEqual(decision.action, "log")
        self.assertEqual(decision.payment_method, PAYNOW_METHOD)
        self.assertEqual(decision.shop, "SAMPLE PERSON")
        self.assertEqual(decision.amount, Decimal("26.00"))
        self.assertNotEqual(decision.category, INCOME_MISC)

    def test_paynow_received_from_someone_else_stays_income(self):
        body = "\n".join(
            (
                "You have received SGD 40.00 via PayNow on 04 Dec 2026 07:02 SGT.",
                "From: SAMPLE COMPANY",
                "To: Your DBS/ POSB account ending 1111",
            )
        )
        decision = decide(
            "digibank Alerts - You've received a transfer",
            body,
            config_with(last4="1111"),
            own_accounts=OWN,
        )
        self.assertEqual(decision.action, "log")
        self.assertEqual(decision.kind, "paynow")
        self.assertEqual(decision.category, INCOME_MISC)
        self.assertEqual(decision.amount, Decimal("40.00"))
        self.assertEqual(decision.payment_method, "")
        self.assertEqual(decision.expense_date, date(2026, 12, 4))

    def test_paynow_received_from_the_other_person_is_skipped(self):
        body = "\n".join(
            (
                "You have received SGD 40.00 via PayNow on 04 Dec 2026 07:02 SGT.",
                "From: PERSON B NAME",
                "To: Your DBS/ POSB account ending 1111",
            )
        )
        decision = decide(
            "digibank Alerts - You've received a transfer",
            body,
            config_with(last4="1111"),
            own_accounts=OWN,
        )
        self.assertEqual(decision.action, "skip")
        self.assertEqual(decision.reason, REASON_OWN_ACCOUNT)

    def test_a_note_that_is_not_a_purchase_is_not_logged(self):
        decision = decide(
            "Card Transaction Update",
            "Thank you for being a customer. We have news for you.",
            config_with(last4="4634"),
        )
        self.assertEqual(decision.action, "ignore")
        self.assertNotEqual(decision.action, "log")

    def test_a_skip_is_stored_without_the_mail_or_a_telegram_message(self):
        service, mailbox, state, writer = service_for(config_with(last4="1111"))
        service.config = replace(service.config, own_account_last4s="1111,2222")
        saved = []
        service.eval_log = saved.append
        service.diagnosis_enabled = True

        def ask(*_args):
            raise AssertionError("model")

        service.ask_model = ask
        state.set(HISTORY_KEY, "100")
        mailbox.added = ["giro-mail"]
        mailbox.messages["giro-mail"] = (
            "digibank Alerts - Successful GIRO deduction",
            "\n".join(
                (
                    "Your GIRO deduction is successful.",
                    "From: DBS/POSB A/C ending 1111",
                    "Paying to: SAMPLE BROKER",
                    "Payment amount: SGD 50.00",
                )
            ),
            ("person-a@example.com",),
        )
        sent = []
        service._notify = sent.append
        service._notifier_bound = True
        service.process_notification("200")
        service.process_notification("200")
        self.assertEqual(writer.rows, [])
        self.assertEqual(sent, [])
        self.assertEqual(saved, [])
        self.assertEqual(state.values["gmail_message_id:giro-mail"], "skipped:giro")
        self.assertNotIn("50.00", state.values["gmail_message_id:giro-mail"])
        self.assertNotIn("1111", state.values["gmail_message_id:giro-mail"])


def parking_alert(description: str) -> str:
    return "\n".join(
        (
            "Please note there was a transaction made on your credit card.",
            "Card Number",
            "XXXX-XXXX-XXXX-1111",
            "Transaction Date",
            "06/DEC/2026",
            "Transaction Amount",
            "SGD1.20",
            "Description",
            description,
        )
    )


def bank_addresses(sender: str) -> tuple[str, ...]:
    return (sender, "person-a@example.com")


def sample_card(last4: str):
    rows = [
        ["Payment Method", "Owner", "Type", "Cycle Type", "Cycle Start Day", "Active", "Last 4"],
        ["Sample Card", "Me", "Credit Card", "Calendar", "1", "TRUE", last4],
    ]
    limits = [
        ["Payment Method", "Owner", "Category", "Payment Channel", "Limit Amount", "Active"],
        ["Sample Card", "Me", "All", "PayWave", "500", "TRUE"],
    ]
    return parse_payment_config(rows, limits)


class SampleRowTests(unittest.TestCase):
    def test_l1_leading_dot_uob_purchase_logs(self):
        body = (
            "A transaction of SGD .95 was made with your UOB Card ending 1111 "
            "on 04/12/26 at SAMPLE SHOP."
        )
        decision = decide(
            "UOB - Transaction Alert",
            body,
            config_with(last4="1111"),
            own_accounts=OWN,
            addresses=bank_addresses("unialerts@uobgroup.com"),
        )
        self.assertEqual(decision.action, "log")
        self.assertEqual(decision.amount, Decimal("0.95"))
        self.assertEqual(decision.last4, "1111")
        self.assertEqual(decision.shop, "SAMPLE SHOP")
        self.assertEqual(decision.expense_date, date(2026, 12, 4))

    def test_l2_amex_card_ending_in_logs_the_last_4(self):
        body = (
            "Card ending: ##991006\n"
            "A transaction of SGD36.45 has been approved on your American Express Card "
            "ending in ##991006 at SAMPLE SHOP on 6 Dec 2026 8:15:46 PM."
        )
        decision = decide(
            "Card Transaction Update",
            body,
            sample_card("1006"),
            own_accounts=OWN,
            addresses=bank_addresses("AmericanExpress@welcome.americanexpress.com"),
        )
        self.assertEqual(decision.action, "log")
        self.assertEqual(decision.amount, Decimal("36.45"))
        self.assertEqual(decision.last4, "1006")
        self.assertEqual(decision.shop, "SAMPLE SHOP")
        self.assertEqual(decision.expense_date, date(2026, 12, 6))
        self.assertEqual(decision.payment_method, "Sample Card")

    def test_l3_nets_scan_and_pay_logs(self):
        body = "\n".join(
            (
                "Your NETS Scan & Pay transaction on 25 Nov 11:54 SGT was successful.",
                "*Date & Time: *25 Nov 11:54 SGT",
                "*Amount: *S$1.80",
                "*From: *DBS/POSB Account ending 1111",
                "*To: *SAMPLE CAFE",
            )
        )
        decision = decide(
            "digibank Alert - Successful NETS Scan & Pay",
            body,
            config_with(last4="1111"),
            own_accounts=OWN,
            addresses=bank_addresses("ibanking.alert@dbs.com"),
        )
        self.assertEqual(decision.action, "log")
        self.assertEqual(decision.amount, Decimal("1.80"))
        self.assertEqual(decision.shop, "SAMPLE CAFE")
        self.assertEqual(decision.payment_method, PAYNOW_METHOD)
        self.assertEqual(decision.expense_date, date(2026, 11, 25))

    def test_l4_dbs_card_alert_with_the_value_on_the_next_line_logs(self):
        body = "\n".join(
            (
                "We refer to your card transaction dated 06 Dec. We are pleased to confirm that the transaction was completed.",
                "Amount:",
                "SGD100.00",
                "From:",
                "DBS/POSB Card ending 1111",
                "To:",
                "NETS VCC",
            )
        )
        decision = decide(
            "Transaction Alerts",
            body,
            config_with(last4="1111"),
            own_accounts=OWN,
            addresses=bank_addresses("DBSAlert@dbs.com"),
        )
        self.assertEqual(decision.action, "log")
        self.assertEqual(decision.amount, Decimal("100.00"))
        self.assertEqual(decision.last4, "1111")
        self.assertEqual(decision.shop, "NETS VCC")
        self.assertEqual(decision.expense_date, date(2026, 12, 6))

    def test_l5_nets_qr_shop_is_the_name_before_the_account(self):
        body = (
            "You made a NETS QR payment of SGD 9.00 to SAMPLE SHOP "
            "on your a/c ending 1111 at 7:24PM SGT, 06 Dec 26."
        )
        decision = decide(
            "UOB - NETS QR payment made",
            body,
            config_with(last4="2222"),
            own_accounts=OWN,
            addresses=bank_addresses("unialerts@uobgroup.com"),
        )
        self.assertEqual(decision.action, "log")
        self.assertEqual(decision.amount, Decimal("9.00"))
        self.assertEqual(decision.shop, "SAMPLE SHOP")
        self.assertEqual(decision.payment_method, PAYNOW_METHOD)
        self.assertEqual(decision.expense_date, date(2026, 12, 6))

    def test_l6_paynow_to_a_shop_logs(self):
        body = "\n".join(
            (
                "We refer to your PAYNOW dated 04 Dec. We are pleased to confirm that the transaction was completed.",
                "Date & Time: 04 Dec 11:54 (SGT)",
                "Amount: SGD7.30",
                "From: Sample Joint Account A/C ending 1111",
                "To: SAMPLE SHOP (UEN ending ABCD)",
            )
        )
        decision = decide(
            "iBanking Alerts",
            body,
            config_with(last4="1111"),
            own_accounts=OWN,
            addresses=bank_addresses("ibanking.alert@dbs.com"),
        )
        self.assertEqual(decision.action, "log")
        self.assertEqual(decision.amount, Decimal("7.30"))
        self.assertEqual(decision.shop, "SAMPLE SHOP")
        self.assertEqual(decision.payment_method, PAYNOW_METHOD)

    def test_s1_unsuccessful_subject_is_skipped(self):
        body = (
            "Your NETS Scan & Pay transaction on 06 Dec 19:20 SGT of S$9.00 "
            "from A/C ending 1111 to SAMPLE SHOP was unsuccessful."
        )
        decision = decide(
            "digibank Alert - Unsuccessful NETS Scan & Pay",
            body,
            config_with(last4="1111"),
            own_accounts=OWN,
            addresses=bank_addresses("ibanking.alert@dbs.com"),
        )
        self.assertEqual(decision.action, "skip")
        self.assertEqual(decision.reason, REASON_UNSUCCESSFUL)

    def test_s2_fast_between_own_accounts_is_skipped(self):
        body = "\n".join(
            (
                "We refer to your FAST Interbank Funds Transfer transaction dated 05 Dec. "
                "We are pleased to confirm that the transaction was completed.",
                "Date & Time: 05 Dec 11:14 (SGT)",
                "Amount: SGD20.00",
                "From: Sample Joint Account A/C ending 1111",
                "To: PERSON A NAME A/C ending 2222",
            )
        )
        decision = decide(
            "iBanking Alerts",
            body,
            config_with(last4="1111"),
            own_accounts=OWN,
            addresses=bank_addresses("ibanking.alert@dbs.com"),
        )
        self.assertEqual(decision.action, "skip")
        self.assertEqual(decision.reason, REASON_OWN_ACCOUNT)

    def test_s3_uob_funds_transfer_between_own_accounts_is_skipped(self):
        body = (
            "You made/scheduled a funds transfer(s) of SGD 25.50 to SAMPLE BANK LTD "
            "a/c ending 2222 from your a/c ending 1111 at 11:12AM SGT, 5 Dec 26."
        )
        decision = decide(
            "UOB Personal Internet Banking Notification Alerts",
            body,
            config_with(last4="1111"),
            own_accounts=OWN,
            addresses=bank_addresses("unialerts@uobgroup.com"),
        )
        self.assertEqual(decision.action, "skip")
        self.assertEqual(decision.reason, REASON_OWN_ACCOUNT)

    def test_s5_and_s6_received_from_a_household_name_is_skipped(self):
        for sender_name in ("PERSON A NAME", "PERSON B NAME"):
            body = "\n".join(
                (
                    "You have received SGD 25.50 via FAST transfer on 05 Dec 2026 11:12 SGT.",
                    f"From: {sender_name}",
                    "To: Your DBS/ POSB account ending 1111",
                )
            )
            decision = decide(
                "digibank Alerts - You've received a transfer",
                body,
                config_with(last4="1111"),
                own_accounts=OWN,
                addresses=bank_addresses("ibanking.alert@dbs.com"),
            )
            self.assertEqual(decision.action, "skip", sender_name)
            self.assertEqual(decision.reason, REASON_OWN_ACCOUNT, sender_name)

    def test_a_short_label_does_not_skip_a_longer_name_or_a_cafe(self):
        accounts = household_accounts("1111", "ALEX,ME")
        paynow = "\n".join(
            (
                "We refer to your PAYNOW dated 04 Dec. We are pleased to confirm that the transaction was completed.",
                "Date & Time: 04 Dec 11:54 (SGT)",
                "Amount: SGD7.30",
                "From: Sample Joint Account A/C ending 1111",
                "To: ALEX TAN (MOBILE ending 1234)",
            )
        )
        cafe = "\n".join(
            (
                "We refer to your PAYNOW dated 04 Dec. We are pleased to confirm that the transaction was completed.",
                "Date & Time: 04 Dec 11:54 (SGT)",
                "Amount: SGD8.00",
                "From: Sample Joint Account A/C ending 1111",
                "To: ME & U CAFE (UEN ending 12AB)",
            )
        )
        for body, shop in ((paynow, "ALEX TAN"), (cafe, "ME & U CAFE")):
            decision = decide("iBanking Alerts", body, config_with(last4="1111"), own_accounts=accounts)
            self.assertEqual(decision.action, "log", shop)
            self.assertEqual(decision.shop, shop)
            self.assertNotEqual(decision.reason, REASON_OWN_ACCOUNT)

    def test_a_listed_mobile_last_4_is_household(self):
        accounts = household_accounts("1111", "PERSON A NAME", "1234")
        body = "\n".join(
            (
                "We refer to your PAYNOW dated 04 Dec. We are pleased to confirm that the transaction was completed.",
                "Date & Time: 04 Dec 11:54 (SGT)",
                "Amount: SGD7.30",
                "From: Sample Joint Account A/C ending 1111",
                "To: MASKED NAME (MOBILE ending 1234)",
            )
        )
        decision = decide("iBanking Alerts", body, config_with(last4="1111"), own_accounts=accounts)
        self.assertEqual(decision.action, "skip")
        self.assertEqual(decision.reason, REASON_OWN_ACCOUNT)

    def test_s7_amex_payment_received_is_skipped(self):
        body = (
            "Account ending: ##991006\n"
            "Thank you for your payment of S$12.31 on your Sample Card ending in ##991006. "
            "This has been credited to your Account."
        )
        decision = decide(
            "Your Payment Received alert",
            body,
            sample_card("1006"),
            addresses=bank_addresses("AmericanExpress@welcome.americanexpress.com"),
        )
        self.assertEqual(decision.action, "skip")
        self.assertEqual(decision.reason, REASON_BILL_PAYMENT)

    def test_s8_amex_payment_due_is_skipped(self):
        body = (
            "This is a reminder that a payment of S$12.31 is due to be deducted by GIRO on 23/11/26 "
            "for your Sample Card ending in ##991006. The full balance is S$12.31."
        )
        decision = decide(
            "Payment Due alert",
            body,
            sample_card("1006"),
            addresses=bank_addresses("AmericanExpress@welcome.americanexpress.com"),
        )
        self.assertEqual(decision.action, "skip")
        self.assertEqual(decision.reason, REASON_BILL_DUE)

    def test_s9_and_s10_amex_statement_and_marketing_are_skipped(self):
        statement = decide(
            "Your latest online statement is now ready to view",
            "Your monthly Card Account statement is now available online.",
            sample_card("1006"),
            addresses=bank_addresses("AmericanExpress@welcome.americanexpress.com"),
        )
        marketing = decide(
            "Servicing mail from American Express",
            "Account ending: #1006 Member since: 2018 Our Commitment to You",
            sample_card("1006"),
            addresses=bank_addresses("AmericanExpress@email.americanexpress.com"),
        )
        self.assertEqual(statement.action, "skip")
        self.assertEqual(statement.reason, REASON_STATEMENT)
        self.assertEqual(marketing.action, "skip")
        self.assertEqual(marketing.reason, REASON_MARKETING)

    def test_s11_citi_payment_received_is_skipped_with_either_dash(self):
        body = "\n".join(
            (
                "we have received the following Credit payment on your Sample Card:",
                "Card Number : XXXX-XXXX-XXXX-4634",
                "Transaction Date : 30/11/2026",
                "Transaction Amount : SGD 18.19",
                "Transaction Details : via Giro/Interbank Transfer",
            )
        )
        for subject in (
            "Citi Alerts - Credit Card/Ready Credit Payment Received",
            "Citi Alerts – Credit Card /Ready Credit Payment Received",
        ):
            decision = decide(
                subject,
                body,
                sample_card("4634"),
                addresses=bank_addresses("alerts@citibank.com.sg"),
            )
            self.assertEqual(decision.action, "skip", subject)
            self.assertEqual(decision.reason, REASON_BILL_PAYMENT, subject)

    def test_s13_payment_to_another_banks_card_is_skipped(self):
        body = "\n".join(
            (
                "You've successfully made a payment for your other bank's credit card.",
                "Amount: SGD 12.98",
                "From: Sample Joint Account (A/C ending 1111)",
                "To: Other bank's card ending 2222",
            )
        )
        decision = decide(
            "digibank Alert - Successful payment to another bank's card",
            body,
            sample_card("2222"),
            own_accounts=OWN,
            addresses=bank_addresses("ibanking.alert@dbs.com"),
        )
        self.assertEqual(decision.action, "skip")
        self.assertEqual(decision.reason, REASON_BILL_PAYMENT)

    def test_s14_dbs_giro_deduction_is_skipped(self):
        for payee, amount in (("SAMPLE BROKER", "50.00"), ("SAMPLE BROKER TWO", "20.00")):
            body = "\n".join(
                (
                    "Your GIRO deduction is successful.",
                    "From: DBS/POSB A/C ending 1111",
                    f"Paying to: {payee}",
                    f"Payment amount: SGD {amount}",
                )
            )
            decision = decide(
                "digibank Alerts - Successful GIRO deduction",
                body,
                config_with(last4="1111"),
                own_accounts=OWN,
                addresses=bank_addresses("ibanking.alert@dbs.com"),
            )
            self.assertEqual(decision.action, "skip", payee)
            self.assertEqual(decision.reason, REASON_GIRO, payee)

    def test_s15_uob_income_tax_giro_is_logged(self):
        body = (
            "A transaction of SGD27.59 was debited from your a/c XXXXXX3333 "
            "at 05:37PM 6-Nov-2026, SGT. Ref: Inward DR - GIRO, IRAS, TAXS, Income Tax."
        )
        decision = decide(
            "UOB Transaction Alert",
            body,
            config_with(last4="1111"),
            categories=("Food", "Income tax", INCOME_MISC),
            own_accounts=OWN,
            addresses=bank_addresses("unialerts@uobgroup.com"),
        )
        self.assertEqual(decision.action, "log")
        self.assertEqual(decision.amount, Decimal("27.59"))
        self.assertEqual(decision.expense_date, date(2026, 11, 6))
        self.assertEqual(decision.payment_method, PAYNOW_METHOD)
        self.assertEqual(decision.last4, "")
        self.assertEqual(decision.category, "Income tax")
        self.assertEqual(decision.description, "IRAS")
        self.assertNotEqual(decision.reason, REASON_GIRO)
        self.assertNotEqual(decision.reason, REASON_NO_CARD_MATCH)
        self.assertNotIn("could not match one card", decision.text)
        notice = email_logged_text(
            build_expense_row(decision, chat_id=-100, now=datetime(2026, 11, 6, 17, 37, tzinfo=SINGAPORE))
        )
        self.assertIn("Logged $27.59 at IRAS to Income tax", notice)
        self.assertIn("PayNow", notice)
        for shape in (
            "debited from your account XXXXXX3333 at 05:37PM 6-Nov-2026",
            "debited from your a/c ending 3333 at 05:37PM 6-Nov-2026",
            "debited from your account ending 3333 at 05:37PM 6-Nov-2026",
        ):
            other = decide(
                "UOB Transaction Alert",
                f"A transaction of SGD27.59 was {shape}, SGT. Ref: Inward DR - GIRO, IRAS, TAXS, Income Tax.",
                config_with(last4="1111"),
                categories=("Food", "Income tax", INCOME_MISC),
                addresses=bank_addresses("unialerts@uobgroup.com"),
            )
            self.assertEqual(other.action, "log", shape)
            self.assertEqual(other.payment_method, PAYNOW_METHOD, shape)
            self.assertEqual(other.last4, "", shape)

    def test_s16_spend_limit_update_is_skipped(self):
        body = "\n".join(
            (
                "Monthly spend limit for your card ending 1111 has been updated.",
                "Previous Spend Limit: SGD1,050.00",
                "New Spend Limit: SGD1,200.00",
            )
        )
        decision = decide(
            "Payment Controls Alerts",
            body,
            sample_card("1111"),
            addresses=bank_addresses("serviceinfo@dbs.com"),
        )
        self.assertEqual(decision.action, "skip")
        self.assertEqual(decision.reason, REASON_NOT_PURCHASE)

    def test_s17_marketing_subject_and_sender_are_skipped(self):
        body = "From 18 November 2026 to 25 February 2027, get a bonus when you convert points."
        adv = decide(
            "<ADV> Extra bonus",
            body,
            sample_card("1111"),
            addresses=bank_addresses("person@example.com"),
        )
        sender = decide(
            "A note from the bank",
            body,
            sample_card("1111"),
            addresses=bank_addresses("news@marketing.citibank.com.sg"),
        )
        services = decide(
            "A note from the bank",
            body,
            sample_card("1111"),
            addresses=bank_addresses("news@services.citibank.com.sg"),
        )
        for decision in (adv, sender, services):
            self.assertEqual(decision.action, "skip")
            self.assertEqual(decision.reason, REASON_MARKETING)

    def test_quiet_rows_stay_quiet(self):
        rows = (
            (
                "UOB-FAST Funds Transfer Status",
                "UOB-Your FAST funds transfer to SAMPLE BANK on 05-Dec-2026 is successful",
                "unialerts@uobgroup.com",
            ),
            (
                "Citi Alerts - Credit Card /Ready Credit Payment Due",
                "payment for your Sample Card bill is due in 7 days.",
                "alerts@citibank.com.sg",
            ),
            (
                "Your eDocument(s) are ready for viewing",
                "Your eDocument(s) are ready for viewing: Consolidated Statement",
                "ibanking.alert@dbs.com",
            ),
            (
                "Your December 2026 Citibank Credit Card statement is ready for viewing",
                "Your December Credit Card statement is ready for viewing on the mobile app.",
                "statements@citibank.com.sg",
            ),
            (
                "Your eStatement/eAdvice is ready for viewing",
                "your Credit Card eStatement is ready for viewing.",
                "unialerts@uobgroup.com",
            ),
            (
                "UOB-Card Wallet Removal",
                "Your UOB card ending with 1111 has been removed from your Apple Pay at 8:23PM SGT, 30 Nov 2026.",
                "unialerts@uobgroup.com",
            ),
            (
                "Successful Push Notification Registration",
                "Your push notification has been successfully registered.",
                "notifications@ocbc.com",
            ),
        )
        for subject, body, sender in rows:
            decision = decide(
                subject,
                body,
                sample_card("1111"),
                own_accounts=OWN,
                addresses=bank_addresses(sender),
            )
            self.assertNotEqual(decision.action, "log", subject)
            self.assertNotEqual(decision.action, "ask", subject)
            self.assertIn(decision.action, {"ignore", "skip"}, subject)

    def test_i1_i2_and_i3_stay_income(self):
        incoming = (
            (
                "UOB-PayNow transfer received",
                "You have received SGD 250.00 in your PayNow-linked account ending 1111 on 02-DEC-2026 05:20PM.",
                "unialerts@uobgroup.com",
                Decimal("250.00"),
            ),
            (
                "digibank Alerts - You've received a transfer",
                "\n".join(
                    (
                        "You have received SGD 40.00 via PayNow on 04 Dec 2026 07:02 SGT.",
                        "From: SAMPLE COMPANY",
                        "To: Your DBS/ POSB account ending 1111",
                    )
                ),
                "ibanking.alert@dbs.com",
                Decimal("40.00"),
            ),
            (
                "digibank Alerts - You've received a transfer",
                "\n".join(
                    (
                        "You have received SGD 20.00 via PayNow on 01 Dec 2026 21:05 SGT.",
                        "From: SOMEONE ELSE",
                        "To: Your DBS/ POSB account ending 1111",
                    )
                ),
                "ibanking.alert@dbs.com",
                Decimal("20.00"),
            ),
        )
        for subject, body, sender, amount in incoming:
            decision = decide(
                subject,
                body,
                config_with(last4="1111"),
                own_accounts=OWN,
                addresses=bank_addresses(sender),
            )
            self.assertEqual(decision.action, "log", subject)
            self.assertEqual(decision.kind, "paynow", subject)
            self.assertEqual(decision.category, INCOME_MISC, subject)
            self.assertEqual(decision.amount, amount, subject)

    def test_an_unknown_bank_mail_is_not_auto_logged(self):
        body = "This note is not a purchase template. SGD 12.30 on 1 Dec 2026. card ending 1111."
        decision = decide(
            "A note from the bank",
            body,
            config_with(last4="1111"),
            own_accounts=OWN,
            addresses=bank_addresses("ibanking.alert@dbs.com"),
        )
        self.assertEqual(decision.action, "review")
        self.assertEqual(decision.reason, REASON_UNKNOWN)
        self.assertEqual(decision.amount, Decimal("12.30"))
        known = decide(
            "UOB - Transaction Alert",
            "A transaction of SGD .95 was made with your UOB Card ending 1111 on 04/12/26 at SAMPLE SHOP.",
            config_with(last4="1111"),
            addresses=bank_addresses("unialerts@uobgroup.com"),
        )
        self.assertEqual(known.action, "log")

    def test_unknown_bank_mail_waits_for_approval_without_a_telegram_or_model_call(self):
        service, mailbox, state, writer = service_for(config_with(last4="1111"))
        service.diagnosis_enabled = True
        calls = []

        def ask(*_args):
            calls.append("model")
            raise AssertionError("model")

        service.ask_model = ask
        state.set(HISTORY_KEY, "100")
        mailbox.added = ["unknown-mail"]
        mailbox.messages["unknown-mail"] = (
            "A note from the bank",
            "This note is not a purchase template. SGD 12.30 on 1 Dec 2026. card ending 1111.",
            bank_addresses("ibanking.alert@dbs.com"),
        )
        sent = []
        service._notify = sent.append
        service._notifier_bound = True
        service.process_notification("200")
        service._diagnosis_queue.join()
        self.assertEqual(writer.rows, [])
        self.assertEqual(sent, [])
        self.assertEqual(calls, [])
        self.assertEqual(state.values["gmail_message_id:unknown-mail"], "review")
        stored = json.loads(state.values[diagnosis_key("unknown-mail")])
        self.assertTrue(stored["approve"])
        self.assertEqual(stored["proposal"]["sgd_amount"], "12.30")

    def test_masked_account_digits_are_paynow_even_when_that_last_4_is_also_a_card(self):
        body = (
            "A transaction of SGD27.59 was debited from your a/c XXXXXX1111 "
            "at 05:37PM 6-Nov-2026, SGT. Ref: Inward DR - GIRO, IRAS, TAXS, Income Tax."
        )
        decision = decide(
            "UOB Transaction Alert",
            body,
            config_with(last4="1111"),
            categories=("Food", "Income tax", INCOME_MISC),
            addresses=bank_addresses("unialerts@uobgroup.com"),
        )
        self.assertEqual(decision.action, "log")
        self.assertEqual(decision.payment_method, PAYNOW_METHOD)
        self.assertEqual(decision.last4, "")
        self.assertNotEqual(decision.payment_method, "UOB Sample Visa")

    def test_income_tax_debit_does_not_ask_in_telegram(self):
        service, mailbox, state, writer = service_for(
            config_with(last4="1111"),
            ("Food", "Income tax", INCOME_MISC),
        )
        service.diagnosis_enabled = True

        def ask(*_args):
            raise AssertionError("model")

        service.ask_model = ask
        state.set(HISTORY_KEY, "100")
        mailbox.added = ["tax-mail"]
        mailbox.messages["tax-mail"] = (
            "UOB Transaction Alert",
            "A transaction of SGD27.59 was debited from your a/c XXXXXX3333 "
            "at 05:37PM 6-Nov-2026, SGT. Ref: Inward DR - GIRO, IRAS, TAXS, Income Tax.",
            bank_addresses("unialerts@uobgroup.com"),
        )
        sent = []
        service._notify = sent.append
        service._notifier_bound = True
        service.process_notification("200")
        self.assertEqual(len(writer.rows), 1)
        self.assertEqual(writer.rows[0].amount, Decimal("27.59"))
        self.assertEqual(writer.rows[0].payment_method, PAYNOW_METHOD)
        self.assertEqual(writer.rows[0].category, "Income tax")
        self.assertEqual(writer.rows[0].description, "IRAS")
        self.assertIn("Logged $27.59 at IRAS to Income tax", email_logged_text(writer.rows[0]))
        self.assertIn("PayNow", email_logged_text(writer.rows[0]))
        self.assertNotIn("could not match one card", " ".join(sent))
        self.assertNotIn("was missing", " ".join(sent))

    def test_html_only_fast_transfer_skips_own_account(self):
        html = (
            "<html><body><p>We refer to your FAST Interbank Funds Transfer transaction dated 05 Dec. "
            "We are pleased to confirm that the transaction was completed.</p><table>"
            "<tr><td>Date &amp; Time:</td><td>05 Dec 11:14 (SGT)</td></tr>"
            "<tr><td>Amount:</td><td>SGD 20.00</td></tr>"
            "<tr><td>From:</td><td>Sample Joint Account A/C ending 2222</td></tr>"
            "<tr><td>To:</td><td>PERSON A NAME A/C ending 3333</td></tr>"
            "</table></body></html>"
        )
        encoded = base64.urlsafe_b64encode(html.encode()).decode().rstrip("=")
        fetched = parse_gmail_message(
            {
                "payload": {
                    "mimeType": "text/html",
                    "headers": [
                        {"name": "Subject", "value": "iBanking Alerts"},
                        {"name": "From", "value": "ibanking.alert@dbs.com"},
                    ],
                    "body": {"data": encoded},
                    "parts": [],
                }
            }
        )
        decision = decide(
            fetched.subject,
            fetched.body,
            config_with(last4="1111"),
            own_accounts=household_accounts("2222,3333", "PERSON A NAME, PERSON B NAME"),
            addresses=fetched.addresses or bank_addresses("ibanking.alert@dbs.com"),
        )
        self.assertEqual(decision.action, "skip")
        self.assertEqual(decision.reason, REASON_OWN_ACCOUNT)

    def test_unknown_citi_and_hsbc_mail_waits_for_approval(self):
        body = "This note is not a purchase template. SGD 12.30 on 1 Dec 2026. card ending 1111."
        for sender in ("alerts@citibank.com.sg", "cards@notification.hsbc.com.hk", "news@hsbc.com.sg"):
            decision = decide(
                "A note from the bank",
                body,
                config_with(last4="1111"),
                addresses=bank_addresses(sender),
            )
            self.assertEqual(decision.action, "review", sender)
            self.assertEqual(decision.reason, REASON_UNKNOWN, sender)
        citi = "\n".join(
            (
                "We would like to inform you that there is a charge made on your Sample Card:",
                "Account number: XXXX-XXXX-XXXX-1111",
                "Transaction date: 27/11/26",
                "Transaction amount: SGD18.50",
                "Transaction details : SAMPLE SHOP",
            )
        )
        logged = decide(
            "Citi Alerts - Credit Card Transaction",
            citi,
            config_with(last4="1111"),
            addresses=bank_addresses("alerts@citibank.com.sg"),
        )
        self.assertEqual(logged.action, "log")
        self.assertEqual(logged.amount, Decimal("18.50"))
        self.assertEqual(logged.last4, "1111")
        hsbc = "\n".join(
            (
                "Please note there was a transaction made on your credit card.",
                "Card Number",
                "XXXX-XXXX-XXXX-1111",
                "Transaction Date",
                "06/DEC/2026",
                "Transaction Amount",
                "SGD18.50",
                "Description",
                "SAMPLE SHOP",
            )
        )
        hsbc_logged = decide(
            "Transaction Alerts",
            hsbc,
            config_with(last4="1111"),
            addresses=bank_addresses("alerts@notification.hsbc.com.hk"),
        )
        self.assertEqual(hsbc_logged.action, "log")
        self.assertEqual(hsbc_logged.shop, "SAMPLE SHOP")
        marketing = decide(
            "A bonus offer",
            body,
            config_with(last4="1111"),
            addresses=bank_addresses("news@marketing.citibank.com.sg"),
        )
        self.assertEqual(marketing.action, "skip")
        self.assertEqual(marketing.reason, REASON_MARKETING)

    def test_unknown_citi_mail_does_not_write_or_call_the_model(self):
        service, mailbox, state, writer = service_for(config_with(last4="1111"))
        service.diagnosis_enabled = True
        calls = []

        def ask(*_args):
            calls.append("model")
            raise AssertionError("model")

        service.ask_model = ask
        state.set(HISTORY_KEY, "100")
        mailbox.added = ["citi-unknown"]
        mailbox.messages["citi-unknown"] = (
            "A note from the bank",
            "This note is not a purchase template. SGD 12.30 on 1 Dec 2026. card ending 1111.",
            bank_addresses("alerts@citibank.com.sg"),
        )
        sent = []
        service._notify = sent.append
        service._notifier_bound = True
        service.process_notification("200")
        service._diagnosis_queue.join()
        self.assertEqual(writer.rows, [])
        self.assertEqual(sent, [])
        self.assertEqual(calls, [])
        self.assertEqual(state.values["gmail_message_id:citi-unknown"], "review")
        stored = json.loads(state.values[diagnosis_key("citi-unknown")])
        self.assertTrue(stored["approve"])
        self.assertEqual(stored["proposal"]["sgd_amount"], "12.30")

    def test_a_loose_account_ending_note_waits_for_approval(self):
        body = "Please note SGD 88.00 was taken on 1 Dec 2026 from A/C ending 2222 for REFERENCE ONLY."
        decision = decide(
            "A note from the bank",
            body,
            config_with(last4="1111"),
            own_accounts=OWN,
            addresses=bank_addresses("ibanking.alert@dbs.com"),
        )
        self.assertEqual(decision.action, "review")
        self.assertEqual(decision.reason, REASON_UNKNOWN)
        self.assertEqual(decision.payment_method, PAYNOW_METHOD)
        self.assertNotEqual(decision.action, "log")
        service, mailbox, state, writer = service_for(config_with(last4="1111"))
        service.diagnosis_enabled = True
        calls = []

        def ask(*_args):
            calls.append("model")
            raise AssertionError("model")

        service.ask_model = ask
        state.set(HISTORY_KEY, "100")
        mailbox.added = ["loose-account"]
        mailbox.messages["loose-account"] = (
            "A note from the bank",
            body,
            bank_addresses("ibanking.alert@dbs.com"),
        )
        sent = []
        service._notify = sent.append
        service._notifier_bound = True
        service.process_notification("200")
        service._diagnosis_queue.join()
        self.assertEqual(writer.rows, [])
        self.assertEqual(sent, [])
        self.assertEqual(calls, [])
        self.assertEqual(state.values["gmail_message_id:loose-account"], "review")
        stored = json.loads(state.values[diagnosis_key("loose-account")])
        self.assertTrue(stored["approve"])
        self.assertEqual(stored["proposal"]["sgd_amount"], "88.00")

    def test_citi_payment_due_with_an_amount_is_skipped(self):
        body = "Transaction Amount : SGD 18.19\nWe will write again when there is more to say."
        for subject in (
            "Citi Alerts - Credit Card/Ready Credit Payment Due",
            "Citi Alerts – Credit Card /Ready Credit Payment Due",
        ):
            decision = decide(
                subject,
                body,
                sample_card("4634"),
                addresses=bank_addresses("alerts@citibank.com.sg"),
            )
            self.assertEqual(decision.action, "skip", subject)
            self.assertEqual(decision.reason, REASON_BILL_DUE, subject)
            self.assertNotEqual(decision.action, "ask", subject)

    def test_blank_own_account_lists_warn_once(self):
        reset_own_account_warning()
        with self.assertLogs("getrichbot.own_accounts", level="WARNING") as caught:
            warn_if_own_accounts_blank("", "")
            warn_if_own_accounts_blank("", "")
        self.assertEqual(len(caught.output), 1)
        self.assertIn("OWN_ACCOUNT_LAST4S", caught.output[0])
        self.assertIn("OWN_ACCOUNT_NAMES", caught.output[0])


if __name__ == "__main__":
    unittest.main()
