from __future__ import annotations

import unittest
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from getrichbot.email_mail import INCOME_MISC
from getrichbot.email_mail import REASON_NOTICE
from getrichbot.email_mail import skip_marker
from getrichbot.gmail_watch import HISTORY_KEY
from getrichbot.gmail_watch import EmailService
from test_email_mail import OWN
from test_email_mail import Context
from test_email_mail import FakeMailbox
from test_email_mail import FakeWriter
from test_email_mail import MemoryState
from test_email_mail import active_settings
from test_email_mail import bank_addresses
from test_email_mail import config_with
from test_email_mail import decide
from test_email_mail import sample_card

SINGAPORE = ZoneInfo("Asia/Singapore")

NOTICE_CASES = (
    (
        "Your Card is Removed from Apple Pay",
        "Your card was removed from Apple Pay.\nPlease quote SPS0FYI304.\n",
        "AmericanExpress@welcome.americanexpress.com",
    ),
    (
        "UOB-Card Wallet Removal",
        "Your UOB card ending with 1111 has been removed from your Apple Pay at 8:23PM SGT, 30 Nov 2026.",
        "unialerts@uobgroup.com",
    ),
    (
        "Please provide your feedback",
        "Tell us how we did. No purchase is in this mail.",
        "alerts@citibank.com.sg",
    ),
    (
        "Rewards Redemption confirmed",
        "Your rewards redemption is complete.",
        "AmericanExpress@welcome.americanexpress.com",
    ),
    (
        "Frequent Flyer Miles update",
        "Your miles balance has changed.",
        "AmericanExpress@welcome.americanexpress.com",
    ),
    (
        "A note from DBS",
        "This is a service notice with no purchase.",
        "serviceinfo@dbs.com",
    ),
)

REAL_ALERTS = (
    (
        "Transaction Alerts",
        "\n".join(
            (
                "We refer to your card transaction dated 06 Dec. We are pleased to confirm that the transaction was completed.",
                "Amount:",
                "SGD18.50",
                "From:",
                "DBS/POSB Card ending 1111",
                "To:",
                "SAMPLE SHOP",
            )
        ),
        "DBSAlert@dbs.com",
        Decimal("18.50"),
    ),
    (
        "PayLah! payment",
        "\n".join(
            (
                "We refer to your PAYNOW dated 04 Dec. We are pleased to confirm that the transaction was completed.",
                "Date & Time: 04 Dec 11:54 (SGT)",
                "Amount: SGD7.30",
                "From: Sample Joint Account A/C ending 1111",
                "To: SAMPLE SHOP (UEN ending ABCD)",
            )
        ),
        "ibanking.alert@dbs.com",
        Decimal("7.30"),
    ),
    (
        "digibank Alerts - You've received a transfer",
        "\n".join(
            (
                "You have received SGD 40.00 via PayNow on 04 Dec 2026 07:02 SGT.",
                "From: SAMPLE COMPANY",
                "To: Your DBS/ POSB account ending 1111",
                "Transaction Ref: REF1001",
            )
        ),
        "ibanking.alert@dbs.com",
        Decimal("40.00"),
    ),
    (
        "UOB - Transaction Alert",
        "A transaction of SGD 18.50 was made with your UOB Card ending 1111 on 05/10/2026 at SAMPLE SHOP.",
        "unialerts@uobgroup.com",
        Decimal("18.50"),
    ),
    (
        "Citi Alerts - Credit Card Transaction",
        "\n".join(
            (
                "Account number: XXXX-XXXX-XXXX-1111",
                "Transaction date: 27/11/26",
                "Transaction time: 23:20:48",
                "Transaction amount: SGD18.50",
                "Transaction details : SAMPLE SHOP",
            )
        ),
        "alerts@citibank.com.sg",
        Decimal("18.50"),
    ),
    (
        "HSBC credit card transaction",
        "\n".join(
            (
                "Please note there was a transaction made on your HSBC credit card.",
                "Card Number",
                "XXXX-XXXX-XXXX-1111",
                "Transaction Date",
                "14/NOV/2026",
                "Transaction Time",
                "15:23:14",
                "Transaction Amount",
                "SGD18.50",
                "Description",
                "SAMPLE SHOP",
            )
        ),
        "alerts@hsbc.com.sg",
        Decimal("18.50"),
    ),
    (
        "Card Transaction Update",
        (
            "Card ending: ##991111\n"
            "A transaction of SGD36.45 has been approved on your American Express Card "
            "ending in ##991111 at SAMPLE SHOP on 6 Dec 2026 8:15:46 PM."
        ),
        "AmericanExpress@welcome.americanexpress.com",
        Decimal("36.45"),
    ),
)


class EmailIntakeTests(unittest.TestCase):
    def test_notice_subjects_and_dbs_service_mail_are_skipped(self):
        for subject, body, sender in NOTICE_CASES:
            with self.subTest(subject=subject, sender=sender):
                decision = decide(
                    subject,
                    body,
                    sample_card("1111"),
                    own_accounts=OWN,
                    addresses=bank_addresses(sender),
                )
                self.assertEqual(decision.action, "skip", subject)
                self.assertEqual(decision.reason, REASON_NOTICE, subject)
                self.assertEqual(decision.text, "", subject)
                self.assertEqual(skip_marker(decision.reason), "skipped:notice")

    def test_an_apple_pay_footer_code_does_not_ask_about_currency(self):
        decision = decide(
            "Your Card is Removed from Apple Pay",
            "Your card was removed from Apple Pay.\nPlease quote SPS0FYI304.\n",
            sample_card("1111"),
            addresses=bank_addresses("AmericanExpress@welcome.americanexpress.com"),
        )
        self.assertEqual(decision.action, "skip")
        self.assertNotIn("FYI", decision.text)
        self.assertNotIn("currency", decision.text.casefold())

    def test_real_transaction_alerts_are_not_caught_by_the_notice_skips(self):
        for subject, body, sender, amount in REAL_ALERTS:
            with self.subTest(subject=subject, sender=sender):
                decision = decide(
                    subject,
                    body,
                    config_with(last4="1111"),
                    own_accounts=OWN,
                    addresses=bank_addresses(sender),
                    categories=("Food", "Groceries", INCOME_MISC),
                )
                self.assertNotEqual(decision.action, "skip", subject)
                self.assertNotEqual(decision.reason, REASON_NOTICE, subject)
                self.assertEqual(decision.action, "log", decision.text)
                self.assertEqual(decision.amount, amount, subject)

    def test_notice_mail_is_recorded_as_skipped_and_telegram_stays_quiet(self):
        mailbox = FakeMailbox()
        state = MemoryState()
        writer = FakeWriter()
        sent = []
        service = EmailService(
            active_settings(),
            mailbox,
            state,
            Context(sample_card("1111"), ("Food", INCOME_MISC)),
            writer.write,
            now=lambda: datetime(2026, 10, 5, 9, 0, tzinfo=SINGAPORE),
        )
        service._notify = sent.append
        service._notifier_bound = True
        state.set(HISTORY_KEY, "100")
        mailbox.added = ["apple-pay"]
        mailbox.messages["apple-pay"] = (
            "Your Card is Removed from Apple Pay",
            "Your card was removed from Apple Pay.\nPlease quote SPS0FYI304.\n",
            bank_addresses("AmericanExpress@welcome.americanexpress.com"),
        )
        service.process_notification("200")
        self.assertEqual(writer.rows, [])
        self.assertEqual(sent, [])
        self.assertEqual(state.get("gmail_message_id:apple-pay"), "skipped:notice")

    def test_income_misc_sheet_spelling_logs_through_the_mail_service(self):
        mailbox = FakeMailbox()
        state = MemoryState()
        writer = FakeWriter()
        service = EmailService(
            active_settings(),
            mailbox,
            state,
            Context(config_with(), ("Food", "Income - Misc")),
            writer.write,
            now=lambda: datetime(2026, 10, 5, 9, 0, tzinfo=SINGAPORE),
        )
        state.set(HISTORY_KEY, "100")
        mailbox.added = ["paynow-in"]
        mailbox.messages["paynow-in"] = (
            "UOB-PayNow transfer received",
            "You received SGD 40.00 by PayNow on 05/10/2026.\n",
            bank_addresses("unialerts@uobgroup.com"),
        )
        service.process_notification("200")
        self.assertEqual(len(writer.rows), 1)
        self.assertEqual(writer.rows[0].category, "Income - Misc")
        self.assertEqual(state.get("gmail_message_id:paynow-in"), "logged")
