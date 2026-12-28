from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import datetime
from decimal import Decimal

from getrichbot.bot import SINGAPORE_TZ
from getrichbot.bot import FinanceBot
from getrichbot.cards import parse_payment_config
from getrichbot.email_mail import INCOME_MISC
from getrichbot.gmail_watch import HISTORY_KEY
from getrichbot.gmail_watch import EmailService
from getrichbot.models import ExpenseRow
from test_email_mail import Context
from test_email_mail import FakeMailbox
from test_email_mail import MemoryState
from test_email_mail import active_settings
from test_email_mail import bank_addresses


class Settings:
    raw_expenses_sheet = "Raw Expenses"
    monthly_summary_sheet = "Monthly Summary"
    bot_state_sheet = "Bot State"
    telegram_chat_id = -100

    def label_for_user(self, telegram_user_id):
        return "Me" if telegram_user_id == 123 else None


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

    def _service(self, last4: str = "1111"):
        config = parse_payment_config(
            [
                ["Payment Method", "Owner", "Type", "Cycle Type", "Cycle Start Day", "Active", "Last 4"],
                ["Sample Visa", "Me", "Credit Card", "Calendar", "1", "TRUE", last4],
            ],
            [
                ["Payment Method", "Owner", "Category", "Payment Channel", "Limit Amount", "Active"],
            ],
        )
        mailbox = FakeMailbox()
        state = MemoryState()
        sheets = Sheets()
        bot = FinanceBot(Settings(), sheets)
        context = Context(config, ("Food", "Groceries", INCOME_MISC))
        settings = replace(
            active_settings(),
            own_account_last4s="1111,2222",
            own_account_names="PERSON A NAME, PERSON B NAME",
        )
        service = EmailService(
            settings,
            mailbox,
            state,
            context,
            bot.log_email_row,
            now=lambda: datetime(2026, 12, 4, 9, 0, tzinfo=SINGAPORE_TZ),
        )
        sent = []
        service._notify = sent.append
        service._notifier_bound = True
        state.set(HISTORY_KEY, "100")
        return service, mailbox, state, sheets, sent

    def test_two_identical_forwarded_copies_log_once(self):
        service, mailbox, state, sheets, sent = self._service()
        body = "\n".join(
            (
                "You have received SGD 40.00 via PayNow on 04 Dec 2026 07:02 SGT.",
                "From: SAMPLE COMPANY",
                "To: Your DBS/ POSB account ending 1111",
                "Transaction Ref: REF1001",
            )
        )
        mailbox.added = ["copy-a", "copy-b"]
        mailbox.messages["copy-a"] = (
            "digibank Alerts - You've received a transfer",
            body,
            bank_addresses("ibanking.alert@dbs.com"),
        )
        mailbox.messages["copy-b"] = (
            "Fwd: digibank Alerts - You've received a transfer",
            body,
            ("ibanking.alert@dbs.com", "person-b@example.com"),
        )
        service.process_notification("200")
        self.assertEqual(len(sheets.rows), 1)
        self.assertEqual(sheets.rows[0].amount, Decimal("40.00"))
        self.assertEqual(state.get("gmail_message_id:copy-a"), "logged")
        self.assertEqual(state.get("gmail_message_id:copy-b"), "skipped:duplicate")
        self.assertEqual(len(sent), 1)
        self.assertNotIn("1111", "".join(state.values.values()))

    def test_two_paynow_receipts_with_a_different_ref_and_time_both_log(self):
        service, mailbox, state, sheets, sent = self._service()
        first = "\n".join(
            (
                "You have received SGD 40.00 via PayNow on 04 Dec 2026 07:02 SGT.",
                "From: SAMPLE COMPANY",
                "To: Your DBS/ POSB account ending 1111",
                "Transaction Ref: REF1001",
            )
        )
        second = "\n".join(
            (
                "You have received SGD 40.00 via PayNow on 04 Dec 2026 08:15 SGT.",
                "From: SAMPLE COMPANY",
                "To: Your DBS/ POSB account ending 1111",
                "Transaction Ref: REF1002",
            )
        )
        mailbox.added = ["pay-1", "pay-2"]
        mailbox.messages["pay-1"] = (
            "digibank Alerts - You've received a transfer",
            first,
            bank_addresses("ibanking.alert@dbs.com"),
        )
        mailbox.messages["pay-2"] = (
            "digibank Alerts - You've received a transfer",
            second,
            bank_addresses("ibanking.alert@dbs.com"),
        )
        service.process_notification("200")
        self.assertEqual(len(sheets.rows), 2)
        self.assertEqual([row.amount for row in sheets.rows], [Decimal("40.00"), Decimal("40.00")])
        self.assertEqual(state.get("gmail_message_id:pay-1"), "logged")
        self.assertEqual(state.get("gmail_message_id:pay-2"), "logged")
        self.assertEqual(len(sent), 2)

    def test_an_own_account_transfer_is_still_skipped(self):
        service, mailbox, state, sheets, sent = self._service()
        body = "\n".join(
            (
                "You have received SGD 25.50 via FAST transfer on 05 Dec 2026 11:12 SGT.",
                "From: PERSON B NAME",
                "To: Your DBS/ POSB account ending 1111",
                "Transaction Ref: REF2002",
            )
        )
        mailbox.added = ["own-a", "own-b"]
        mailbox.messages["own-a"] = (
            "digibank Alerts - You've received a transfer",
            body,
            bank_addresses("ibanking.alert@dbs.com"),
        )
        mailbox.messages["own-b"] = (
            "digibank Alerts - You've received a transfer",
            body,
            ("ibanking.alert@dbs.com", "person-b@example.com"),
        )
        service.process_notification("200")
        self.assertEqual(sheets.rows, [])
        self.assertEqual(sent, [])
        self.assertEqual(state.get("gmail_message_id:own-a"), "skipped:own_account")
        self.assertEqual(state.get("gmail_message_id:own-b"), "skipped:own_account")

    def test_a_uob_card_alert_on_the_same_day_and_amount_asks(self):
        service, mailbox, state, sheets, sent = self._service()
        body = (
            "A transaction of SGD 18.50 was made with your UOB Card ending 1111 "
            "on 05/10/2026 at SAMPLE SHOP."
        )
        mailbox.added = ["uob-a", "uob-b"]
        mailbox.messages["uob-a"] = (
            "UOB - Transaction Alert",
            body,
            bank_addresses("unialerts@uobgroup.com"),
        )
        mailbox.messages["uob-b"] = (
            "UOB - Transaction Alert",
            body,
            ("unialerts@uobgroup.com", "person-b@example.com"),
        )
        service.process_notification("200")
        self.assertEqual(len(sheets.rows), 1)
        self.assertEqual(state.get("gmail_message_id:uob-a"), "logged")
        self.assertEqual(state.get("gmail_message_id:uob-b"), "asked")
        self.assertIn("$18.50 at SAMPLE SHOP on 5 Oct 2026", sent[-1])
        self.assertIn("Reply to this message with log it", sent[-1])
        self.assertEqual(len(sent), 2)

    def test_two_payments_to_a_payee_starting_with_sp_both_log(self):
        service, mailbox, state, sheets, sent = self._service()
        first = "\n".join(
            (
                "We refer to your PAYNOW dated 04 Dec. We are pleased to confirm that the transaction was completed.",
                "Date & Time: 04 Dec 11:54 (SGT)",
                "Amount: SGD7.30",
                "From: Sample Joint Account A/C ending 1111",
                "To: SPEEDYDECOR.COM PTE. LTD. (UEN ending ABCD)",
            )
        )
        second = "\n".join(
            (
                "We refer to your PAYNOW dated 04 Dec. We are pleased to confirm that the transaction was completed.",
                "Date & Time: 04 Dec 16:20 (SGT)",
                "Amount: SGD18.40",
                "From: Sample Joint Account A/C ending 1111",
                "To: SPEEDYDECOR.COM PTE. LTD. (UEN ending ABCD)",
            )
        )
        mailbox.added = ["sp-1", "sp-2"]
        mailbox.messages["sp-1"] = ("PayLah! payment", first, bank_addresses("ibanking.alert@dbs.com"))
        mailbox.messages["sp-2"] = ("PayLah! payment", second, bank_addresses("ibanking.alert@dbs.com"))
        service.process_notification("200")
        self.assertEqual(len(sheets.rows), 2)
        self.assertEqual([row.amount for row in sheets.rows], [Decimal("7.30"), Decimal("18.40")])
        self.assertEqual(state.get("gmail_message_id:sp-1"), "logged")
        self.assertEqual(state.get("gmail_message_id:sp-2"), "logged")
        self.assertEqual(len(sent), 2)

    def test_same_alert_markers_still_match_after_a_restart(self):
        service, mailbox, state, sheets, sent = self._service()
        body = "\n".join(
            (
                "You have received SGD 40.00 via PayNow on 04 Dec 2026 07:02 SGT.",
                "From: SAMPLE COMPANY",
                "To: Your DBS/ POSB account ending 1111",
                "Transaction Ref: REF1001",
            )
        )
        mailbox.added = ["copy-a"]
        mailbox.messages["copy-a"] = (
            "digibank Alerts - You've received a transfer",
            body,
            bank_addresses("ibanking.alert@dbs.com"),
        )
        service.process_notification("200")
        self.assertEqual(len(sheets.rows), 1)
        restarted = EmailService(
            service.config,
            mailbox,
            state,
            service.context,
            service.writer,
            now=service._now,
        )
        restarted._notify = sent.append
        restarted._notifier_bound = True
        mailbox.added = ["copy-b"]
        mailbox.next_history = "300"
        mailbox.messages["copy-b"] = (
            "Fwd: digibank Alerts - You've received a transfer",
            body,
            ("ibanking.alert@dbs.com", "person-b@example.com"),
        )
        restarted.process_notification("300")
        self.assertEqual(len(sheets.rows), 1)
        self.assertEqual(state.get("gmail_message_id:copy-b"), "skipped:duplicate")
        self.assertEqual(len(sent), 1)

    def test_incoming_paynow_from_two_payers_both_log(self):
        service, mailbox, state, sheets, sent = self._service()
        first = "\n".join(
            (
                "You have received SGD 40.00 via PayNow on 04 Dec 2026 07:02 SGT.",
                "From: SAMPLE COMPANY",
                "To: Your DBS/ POSB account ending 1111",
            )
        )
        second = "\n".join(
            (
                "You have received SGD 40.00 via PayNow on 04 Dec 2026 07:02 SGT.",
                "From: OTHER COMPANY",
                "To: Your DBS/ POSB account ending 1111",
            )
        )
        mailbox.added = ["in-1", "in-2"]
        mailbox.messages["in-1"] = (
            "digibank Alerts - You've received a transfer",
            first,
            bank_addresses("ibanking.alert@dbs.com"),
        )
        mailbox.messages["in-2"] = (
            "digibank Alerts - You've received a transfer",
            second,
            bank_addresses("ibanking.alert@dbs.com"),
        )
        service.process_notification("200")
        self.assertEqual(len(sheets.rows), 2)
        self.assertEqual(state.get("gmail_message_id:in-1"), "logged")
        self.assertEqual(state.get("gmail_message_id:in-2"), "logged")

    def test_the_same_alert_keeps_the_seconds_the_bank_gave(self):
        service, mailbox, state, sheets, sent = self._service()
        first = "\n".join(
            (
                "Account number: XXXX-XXXX-XXXX-1111",
                "Transaction date: 27/11/26",
                "Transaction time: 23:20:48",
                "Transaction amount: SGD18.50",
                "Transaction details : SAMPLE SHOP",
            )
        )
        later = first.replace("23:20:48", "23:20:49")
        mailbox.added = ["citi-a", "citi-b", "citi-c"]
        mailbox.messages["citi-a"] = (
            "Citi Alerts - Credit Card Transaction",
            first,
            bank_addresses("alerts@citibank.com.sg"),
        )
        mailbox.messages["citi-b"] = (
            "Fwd: Citi Alerts - Credit Card Transaction",
            first,
            ("alerts@citibank.com.sg", "person-b@example.com"),
        )
        mailbox.messages["citi-c"] = (
            "Citi Alerts - Credit Card Transaction",
            later,
            bank_addresses("alerts@citibank.com.sg"),
        )
        service.process_notification("200")
        self.assertEqual(len(sheets.rows), 2)
        self.assertEqual(state.get("gmail_message_id:citi-a"), "logged")
        self.assertEqual(state.get("gmail_message_id:citi-b"), "skipped:duplicate")
        self.assertEqual(state.get("gmail_message_id:citi-c"), "logged")

    def test_a_uob_duplicate_can_be_logged_or_skipped(self):
        service, mailbox, state, sheets, sent = self._service()
        body = (
            "A transaction of SGD 18.50 was made with your UOB Card ending 1111 "
            "on 05/10/2026 at SAMPLE SHOP."
        )
        mailbox.added = ["uob-a", "uob-b"]
        mailbox.messages["uob-a"] = (
            "UOB - Transaction Alert",
            body,
            bank_addresses("unialerts@uobgroup.com"),
        )
        mailbox.messages["uob-b"] = (
            "UOB - Transaction Alert",
            body,
            ("unialerts@uobgroup.com", "person-b@example.com"),
        )
        service.process_notification("200")
        self.assertEqual(len(sheets.rows), 1)
        self.assertEqual(state.get("gmail_message_id:uob-b"), "asked")
        reply = service.complete_uob_duplicate_reply("log it")
        self.assertEqual(len(sheets.rows), 2)
        self.assertEqual(state.get("gmail_message_id:uob-b"), "logged")
        self.assertIn("18.50", reply or "")
        self.assertIsNone(service.complete_uob_duplicate_reply("log it"))

        service, mailbox, state, sheets, sent = self._service()
        mailbox.added = ["uob-c", "uob-d"]
        mailbox.messages["uob-c"] = (
            "UOB - Transaction Alert",
            body,
            bank_addresses("unialerts@uobgroup.com"),
        )
        mailbox.messages["uob-d"] = (
            "UOB - Transaction Alert",
            body,
            ("unialerts@uobgroup.com", "person-b@example.com"),
        )
        service.process_notification("200")
        self.assertEqual(len(sheets.rows), 1)
        skipped = service.complete_uob_duplicate_reply("skip")
        self.assertEqual(len(sheets.rows), 1)
        self.assertEqual(state.get("gmail_message_id:uob-d"), "skipped:duplicate")
        self.assertIn("not logged", skipped or "")

    def _amex_body(self, amount: str, clock: str) -> str:
        return (
            "Card ending: ##991111\n"
            "A transaction of SGD"
            + amount
            + " has been approved on your American Express Card "
            "ending in ##991111 at SAMPLE SHOP on 6 Dec 2026 "
            + clock
            + "."
        )

    def test_two_amex_payments_at_different_hours_both_log(self):
        service, mailbox, state, sheets, sent = self._service()
        mailbox.added = ["amex-pm-8", "amex-pm-3"]
        mailbox.messages["amex-pm-8"] = (
            "Card Transaction Update",
            self._amex_body("5.00", "8:15:46 PM"),
            bank_addresses("AmericanExpress@welcome.americanexpress.com"),
        )
        mailbox.messages["amex-pm-3"] = (
            "Card Transaction Update",
            self._amex_body("5.00", "3:15:46 PM"),
            bank_addresses("AmericanExpress@welcome.americanexpress.com"),
        )
        service.process_notification("200")
        self.assertEqual(len(sheets.rows), 2)
        self.assertEqual(state.get("gmail_message_id:amex-pm-8"), "logged")
        self.assertEqual(state.get("gmail_message_id:amex-pm-3"), "logged")
        self.assertEqual(len(sent), 2)

    def test_two_amex_payments_am_and_pm_both_log(self):
        service, mailbox, state, sheets, sent = self._service()
        mailbox.added = ["amex-am", "amex-pm"]
        mailbox.messages["amex-am"] = (
            "Card Transaction Update",
            self._amex_body("5.00", "8:15:46 AM"),
            bank_addresses("AmericanExpress@welcome.americanexpress.com"),
        )
        mailbox.messages["amex-pm"] = (
            "Card Transaction Update",
            self._amex_body("5.00", "8:15:46 PM"),
            bank_addresses("AmericanExpress@welcome.americanexpress.com"),
        )
        service.process_notification("200")
        self.assertEqual(len(sheets.rows), 2)
        self.assertEqual(state.get("gmail_message_id:amex-am"), "logged")
        self.assertEqual(state.get("gmail_message_id:amex-pm"), "logged")
        self.assertEqual(len(sent), 2)

    def test_two_open_uob_questions_answer_the_right_payment(self):
        service, mailbox, state, sheets, sent = self._service()
        first = (
            "A transaction of SGD 18.50 was made with your UOB Card ending 1111 "
            "on 05/10/2026 at SAMPLE SHOP."
        )
        second = (
            "A transaction of SGD 22.00 was made with your UOB Card ending 1111 "
            "on 05/10/2026 at OTHER SHOP."
        )
        mailbox.added = ["uob-a", "uob-b", "uob-c", "uob-d"]
        mailbox.messages["uob-a"] = (
            "UOB - Transaction Alert",
            first,
            bank_addresses("unialerts@uobgroup.com"),
        )
        mailbox.messages["uob-b"] = (
            "UOB - Transaction Alert",
            first,
            ("unialerts@uobgroup.com", "person-b@example.com"),
        )
        mailbox.messages["uob-c"] = (
            "UOB - Transaction Alert",
            second,
            bank_addresses("unialerts@uobgroup.com"),
        )
        mailbox.messages["uob-d"] = (
            "UOB - Transaction Alert",
            second,
            ("unialerts@uobgroup.com", "person-b@example.com"),
        )
        service.process_notification("200")
        self.assertEqual(len(sheets.rows), 2)
        self.assertEqual(state.get("gmail_message_id:uob-b"), "asked")
        self.assertEqual(state.get("gmail_message_id:uob-d"), "asked")
        asks = [text for text in sent if "UOB card alert" in text]
        self.assertEqual(len(asks), 2)
        self.assertIn("$18.50 at SAMPLE SHOP", asks[0])
        self.assertIn("$22.00 at OTHER SHOP", asks[1])
        service.remember_uob_question_message(asks[0], 101)
        service.remember_uob_question_message(asks[1], 102)
        bare = service.complete_uob_duplicate_reply("log it")
        self.assertIn("Reply to the UOB question", bare or "")
        self.assertEqual(len(sheets.rows), 2)
        logged = service.complete_uob_duplicate_reply("log it", 101)
        self.assertEqual(len(sheets.rows), 3)
        self.assertEqual(state.get("gmail_message_id:uob-b"), "logged")
        self.assertEqual(state.get("gmail_message_id:uob-d"), "asked")
        self.assertIn("18.50", logged or "")
        skipped = service.complete_uob_duplicate_reply("skip", 102)
        self.assertEqual(len(sheets.rows), 3)
        self.assertEqual(state.get("gmail_message_id:uob-d"), "skipped:duplicate")
        self.assertIn("not logged", skipped or "")


class UobReplyUserTests(unittest.IsolatedAsyncioTestCase):
    async def test_an_unrecognised_user_cannot_log_or_skip_a_uob_question(self):
        helper = EmailDuplicateTests()
        service, mailbox, state, sheets, sent = helper._service()
        body = (
            "A transaction of SGD 18.50 was made with your UOB Card ending 1111 "
            "on 05/10/2026 at SAMPLE SHOP."
        )
        mailbox.added = ["uob-a", "uob-b"]
        mailbox.messages["uob-a"] = (
            "UOB - Transaction Alert",
            body,
            bank_addresses("unialerts@uobgroup.com"),
        )
        mailbox.messages["uob-b"] = (
            "UOB - Transaction Alert",
            body,
            ("unialerts@uobgroup.com", "person-b@example.com"),
        )
        service.process_notification("200")
        bot = FinanceBot(Settings(), sheets)
        bot.email_service = service
        update = type("Update", (), {})()
        update.message = type("Message", (), {"text": "log it", "replies": []})()

        async def reply_text(text, **kwargs):
            update.message.replies.append(text)

        update.message.reply_text = reply_text
        update.effective_user = type("User", (), {"id": 999})()
        update.effective_chat = type("Chat", (), {"id": -100})()
        handled = await bot._answer_uob_duplicate(update)
        self.assertTrue(handled)
        self.assertEqual(update.message.replies, ["I do not recognize this Telegram user ID yet."])
        self.assertEqual(len(sheets.rows), 1)
        self.assertEqual(state.get("gmail_message_id:uob-b"), "asked")
