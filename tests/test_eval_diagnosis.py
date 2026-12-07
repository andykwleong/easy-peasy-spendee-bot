from __future__ import annotations

import base64
import json
import threading
import time
import unittest
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from getrichbot.cards import PaymentMethod
from getrichbot.email_mail import REASON_DUPLICATE
from getrichbot.email_mail import REASON_NO_AMOUNT
from getrichbot.email_mail import REASON_NO_CARD
from getrichbot.email_mail import REASON_NO_CARD_MATCH
from getrichbot.email_mail import REASON_NO_DATE
from getrichbot.email_mail import REASON_NOT_FOUND
from getrichbot.email_mail import REASON_REVERSAL
from getrichbot.email_mail import REASON_SALARY
from getrichbot.email_mail import REASON_STATEMENT
from getrichbot.fx import clear_rate_cache
from getrichbot.fx import estimate_sgd
from getrichbot.email_mail import email_logged_text
from getrichbot.eval_diagnosis import CODE_FIXES
from getrichbot.eval_diagnosis import MAIL_GONE
from getrichbot.eval_diagnosis import OPENAI_UNAVAILABLE
from getrichbot.eval_diagnosis import KANJI_AMOUNT_MARK
from getrichbot.eval_diagnosis import NEARBY_FOREIGN
from getrichbot.eval_diagnosis import YEN_SIGN_UNCLEAR
from getrichbot.eval_diagnosis import amount_in_text
from getrichbot.own_accounts import household_accounts
from getrichbot.eval_diagnosis import cursor_prompt
from getrichbot.eval_diagnosis import diagnose_unlogged
from getrichbot.eval_diagnosis import diagnosis_key
from getrichbot.eval_diagnosis import fixed_eval_cells
from getrichbot.eval_log import parse_eval_rows
from getrichbot.gmail_watch import HISTORY_KEY
from getrichbot.gmail_watch import WriteOutcome
from getrichbot.shop_category import category_from_keywords
from test_dashboard_http import app_for
from test_dashboard_http import body_json
from test_dashboard_http import sign_webapp
from test_email_mail import FIXTURE_A
from test_email_mail import FIXTURE_B
from test_email_mail import fx_cards
from test_email_mail import FOODPANDA_BODY
from test_email_mail import PURCHASE_SUBJECT
from test_email_mail import STATEMENT_SUBJECT
from test_email_mail import _rates
from test_email_mail import config_with
from test_email_mail import fx_cards
from test_email_mail import service_for

TODAY = date(2026, 11, 30)
HERRING = "BLUE-HERRING-SENTENCE"
PASSING_MAIL = f"26.70 at STARBUCKS on 21 Nov 2026 card ending 1234 {HERRING}"


def _read(**overrides) -> dict:
    values = {
        "what_went_wrong": "The amount rules missed this charge.",
        "amount": "26.70",
        "currency": "SGD",
        "expense_date": "2026-11-21",
        "shop": "STARBUCKS",
        "card_last4": "1234",
        "category": "Food",
        "confidence": 0.8,
    }
    values.update(overrides)
    return values


def _offline(_url: str) -> str:
    raise RuntimeError("offline")


def _diagnose(
    mail: str,
    read: dict,
    methods=None,
    categories=("Food", "Income - misc"),
    reason=REASON_NO_AMOUNT,
    fx_fetch=_offline,
    own_accounts=None,
):
    config = config_with()
    calls = []

    def ask(text, names):
        calls.append((text, names))
        if isinstance(read, Exception):
            raise read
        return read

    outcome = diagnose_unlogged(
        reason_code=reason,
        subject="Card transaction",
        body=mail,
        addresses=("person-a@example.com",),
        forwarders={"person-a@example.com": "Me"},
        methods=tuple(config.payment_methods if methods is None else methods),
        categories=categories,
        channels_for=config.channel_options_for,
        category_for=lambda shop, logged_by, body="": category_from_keywords(shop, logged_by, "Me", "My wife"),
        today=TODAY,
        ask_model=ask,
        fx_fetch=fx_fetch,
        own_accounts=own_accounts,
    )
    return outcome, calls


def _two_cards():
    return (
        PaymentMethod("UOB One", "Me", "Credit Card", "Calendar", 1, "1234"),
        PaymentMethod("UOB Two", "My wife", "Credit Card", "Calendar", 1, "1234"),
    )


class CheckTests(unittest.TestCase):
    def test_amount_must_appear_in_the_mail(self):
        outcome, _calls = _diagnose(
            "Paid STARBUCKS on 21 Nov 2026 card ending 1234",
            _read(amount="99.00"),
        )
        diagnosis = outcome.diagnosis
        self.assertIsNotNone(diagnosis)
        self.assertFalse(diagnosis.approve)
        self.assertIn("The amount is not in the mail", diagnosis.failed_check)
        self.assertEqual(diagnosis.what_i_will_do, "I will not log this mail.")

    def test_card_must_match_exactly_one_payment_method(self):
        missing, _calls = _diagnose(
            "26.70 at STARBUCKS on 21 Nov 2026 card ending 9999",
            _read(card_last4="9999"),
        )
        self.assertIn("exactly one Payment Method", missing.diagnosis.failed_check)
        self.assertFalse(missing.diagnosis.approve)

        shared, _calls = _diagnose(PASSING_MAIL, _read(), methods=_two_cards())
        self.assertIn("exactly one Payment Method", shared.diagnosis.failed_check)
        self.assertFalse(shared.diagnosis.approve)

    def test_category_must_be_on_the_list(self):
        outcome, _calls = _diagnose(PASSING_MAIL, _read(category="Spaceship"))
        self.assertIn("not on the list", outcome.diagnosis.failed_check)
        self.assertFalse(outcome.diagnosis.approve)

    def test_date_must_parse(self):
        outcome, _calls = _diagnose(PASSING_MAIL, _read(expense_date="not-a-date"))
        self.assertIn("date could not be read", outcome.diagnosis.failed_check)
        self.assertFalse(outcome.diagnosis.approve)

    def test_foreign_amount_is_not_treated_as_singapore_dollars(self):
        outcome, _calls = _diagnose(
            "USD 20.00 at STARBUCKS on 21 Nov 2026 card ending 1234",
            _read(amount="20.00", currency="USD"),
        )
        diagnosis = outcome.diagnosis
        self.assertFalse(diagnosis.approve)
        self.assertIn("cannot convert", diagnosis.failed_check)
        self.assertIn("USD", diagnosis.failed_check)
        self.assertEqual(diagnosis.proposal.sgd_amount, "")
        self.assertNotIn("S$20.00", diagnosis.what_i_will_do)
        self.assertEqual(diagnosis.prompt_reason, "fx_unavailable")

    def test_a_proposal_that_passes_every_check_can_be_approved(self):
        outcome, calls = _diagnose(PASSING_MAIL, _read())
        diagnosis = outcome.diagnosis
        self.assertEqual(len(calls), 1)
        self.assertNotIn("person-a@example.com", calls[0][0])
        self.assertTrue(diagnosis.approve)
        self.assertIn("S$26.70", diagnosis.what_i_will_do)
        self.assertIn("STARBUCKS", diagnosis.what_i_will_do)
        self.assertIn("21 Nov", diagnosis.what_i_will_do)
        self.assertIn("UOB Sample Visa", diagnosis.what_i_will_do)
        self.assertIn("...1234", diagnosis.what_i_will_do)
        self.assertIn("Food (estimate)", diagnosis.what_i_will_do)
        stored = diagnosis.to_json()
        self.assertNotIn(HERRING, stored)
        self.assertNotIn('"body"', stored)
        self.assertNotIn("4111111111111111", stored)

    def test_today_rules_skip_the_model_and_keep_that_row(self):
        outcome, calls = _diagnose(
            FOODPANDA_BODY,
            _read(amount="1.00"),
            reason=REASON_NO_AMOUNT,
        )
        self.assertEqual(calls, [])
        diagnosis = outcome.diagnosis
        self.assertEqual(diagnosis.what_went_wrong, "Today's rules can read this mail.")
        self.assertTrue(diagnosis.approve)
        self.assertEqual(diagnosis.proposal.amount, "18.50")
        self.assertEqual(diagnosis.proposal.category, "Food")
        self.assertEqual(diagnosis.proposal.payment_method, "UOB Sample Visa")
        self.assertNotIn("(estimate)", diagnosis.what_i_will_do)
        self.assertEqual(diagnosis.prompt_reason, "")

    def test_a_currency_glued_to_the_amount_is_not_read_as_singapore_dollars(self):
        samples = (
            ("MYR427.95 at STARBUCKS card ending 1234", "MYR", "427.95"),
            ("THB3220.00 at STARBUCKS card ending 1234", "THB", "3220.00"),
        )
        for mail, code, amount in samples:
            outcome, calls = _diagnose(mail, _read(amount=amount, currency="", expense_date=""))
            diagnosis = outcome.diagnosis
            self.assertEqual(len(calls), 1)
            self.assertEqual(diagnosis.proposal.currency, code)
            self.assertNotEqual(diagnosis.proposal.sgd_amount, amount)
            self.assertNotIn(f"S${amount}", diagnosis.what_i_will_do)
            self.assertFalse(diagnosis.approve)

    def test_the_model_saying_sgd_does_not_override_a_foreign_code_in_the_mail(self):
        outcome, _calls = _diagnose(
            "MYR427.95 at STARBUCKS card ending 1234",
            _read(amount="427.95", currency="SGD", expense_date=""),
        )
        self.assertEqual(outcome.diagnosis.proposal.currency, "MYR")
        self.assertNotEqual(outcome.diagnosis.proposal.sgd_amount, "427.95")
        self.assertFalse(outcome.diagnosis.approve)

    def test_citi_myr_fixture_proposes_the_stubbed_singapore_dollar_estimate(self):
        clear_rate_cache()
        fetched = []

        def fetch(url):
            fetched.append(url)
            return _rates(url)

        outcome, calls = _diagnose(
            FIXTURE_A,
            _read(amount="1.00"),
            methods=fx_cards().payment_methods,
            fx_fetch=fetch,
        )
        diagnosis = outcome.diagnosis
        self.assertEqual(calls, [])
        self.assertTrue(diagnosis.approve)
        self.assertEqual(diagnosis.proposal.sgd_amount, "138.41")
        self.assertEqual(diagnosis.proposal.currency, "MYR")
        self.assertIn("S$138.41", diagnosis.what_i_will_do)
        self.assertIn("GAIAS PREMIER SDN. BHD BATU PAHAT MYS", diagnosis.what_i_will_do)
        self.assertTrue(fetched)
        self.assertIn("date=2026-11-27", fetched[0])

    def test_a_yen_sign_is_not_guessed_as_jpy_or_cny(self):
        mail = "¥1,200.00 at STARBUCKS on 21 Nov 2026 card ending 1234"
        for currency in ("CNY", ""):
            outcome, calls = _diagnose(
                mail,
                _read(amount="1200.00", currency=currency, expense_date="2026-11-21"),
            )
            diagnosis = outcome.diagnosis
            self.assertEqual(len(calls), 1)
            self.assertIsNotNone(diagnosis)
            self.assertFalse(diagnosis.approve)
            self.assertEqual(diagnosis.failed_check, YEN_SIGN_UNCLEAR)
            self.assertEqual(diagnosis.what_went_wrong, YEN_SIGN_UNCLEAR)
            self.assertNotIn("S$", diagnosis.what_i_will_do)

    def test_a_written_yen_code_is_used_and_the_amount_is_not_singapore_dollars(self):
        clear_rate_cache()
        methods = (PaymentMethod("Sample Visa", "Me", "Credit Card", "Calendar", 1, "4634"),)
        mails = (
            ("Card ending 4634. Amount: ¥1,200.00 CNY at SHANGHAI MART", "CNY"),
            ("Card ending 4634. CNY ¥1,200.00 at SHANGHAI MART", "CNY"),
            ("Card ending 4634. ¥1,200.00 (CNY) at SHANGHAI MART", "CNY"),
            ("Card ending 4634. JPY ¥1,200 at SHANGHAI MART", "JPY"),
            ("Card ending 4634. ¥1,200 JPY at SHANGHAI MART", "JPY"),
        )

        def fetch(url):
            if "/jpy/" in url:
                return '{"date":"2026-11-21","base":"JPY","quote":"SGD","rate":0.0091}'
            if "/cny/" in url:
                return '{"date":"2026-11-21","base":"CNY","quote":"SGD","rate":0.19}'
            raise AssertionError(url)

        for mail, code in mails:
            wrong = "JPY" if code == "CNY" else "CNY"
            expected = estimate_sgd(
                Decimal("1200.00"),
                code,
                date(2026, 11, 21),
                fetch=fetch,
                with_fee=True,
            )
            for stated in ("", "SGD", wrong):
                outcome, _calls = _diagnose(
                    mail,
                    _read(
                        amount="1200.00",
                        currency=stated,
                        expense_date="2026-11-21",
                        shop="SHANGHAI MART",
                        card_last4="4634",
                    ),
                    methods=methods,
                    fx_fetch=fetch,
                )
                diagnosis = outcome.diagnosis
                self.assertEqual(diagnosis.proposal.currency, code, mail)
                self.assertEqual(diagnosis.proposal.sgd_amount, f"{expected.amount:.2f}", mail)
                self.assertNotEqual(diagnosis.proposal.sgd_amount, "1200.00", mail)
                self.assertNotIn("S$1200.00", diagnosis.what_i_will_do)
                self.assertTrue(diagnosis.approve, mail)

    def test_both_yen_codes_show_no_approve(self):
        mail = "Card ending 4634. ¥1,200.00 JPY CNY at SHANGHAI MART"
        for stated in ("", "SGD", "JPY", "CNY"):
            outcome, _calls = _diagnose(
                mail,
                _read(amount="1200.00", currency=stated, expense_date="2026-11-21", card_last4="4634"),
            )
            diagnosis = outcome.diagnosis
            self.assertFalse(diagnosis.approve, stated)
            self.assertEqual(diagnosis.failed_check, YEN_SIGN_UNCLEAR)
            self.assertNotIn("S$1200.00", diagnosis.what_i_will_do)

    def test_a_yen_code_counts_only_beside_the_proposed_amount(self):
        clear_rate_cache()
        methods = (PaymentMethod("Sample Visa", "Me", "Credit Card", "Calendar", 1, "4634"),)
        bare = (
            "Card ending 4634. Amount: ¥1,200 at SHOP.\n\nFor help with CNY payments call us.",
            "Card ending 4634. Amount: ¥1,200 at CNY MART",
        )
        for mail in bare:
            stated = "JPY" if "CNY MART" in mail else ""
            outcome, _calls = _diagnose(
                mail,
                _read(amount="1200.00", currency=stated, expense_date="2026-11-21", card_last4="4634"),
                methods=methods,
            )
            diagnosis = outcome.diagnosis
            self.assertFalse(diagnosis.approve, mail)
            self.assertEqual(diagnosis.failed_check, YEN_SIGN_UNCLEAR)
            self.assertNotEqual(diagnosis.proposal.currency if diagnosis.proposal else "", "JPY")

        def fetch(url):
            if "/myr/" in url:
                return '{"date":"2026-11-21","base":"MYR","quote":"SGD","rate":0.31325}'
            raise AssertionError(url)
        outcome, _calls = _diagnose(
            "Card ending 4634. Amount: MYR 45.00 at GRAB. Footer: JPY ¥ promos",
            _read(amount="45.00", currency="", expense_date="2026-11-21", shop="GRAB", card_last4="4634"),
            methods=methods,
            fx_fetch=fetch,
        )
        diagnosis = outcome.diagnosis
        self.assertTrue(diagnosis.approve)
        self.assertEqual(diagnosis.proposal.currency, "MYR")
        self.assertEqual(diagnosis.proposal.sgd_amount, "14.55")
        self.assertNotEqual(diagnosis.proposal.currency, "JPY")

    def test_a_yen_mark_after_the_amount_is_never_singapore_dollars(self):
        methods = (PaymentMethod("Sample Visa", "Me", "Credit Card", "Calendar", 1, "4634"),)
        mails = (
            ("Card ending 4634. Amount: 1,200 ¥ at SHOP", YEN_SIGN_UNCLEAR),
            ("Card ending 4634. Amount: 1,200¥ at SHOP", YEN_SIGN_UNCLEAR),
            ("Card ending 4634. Amount: 1,200円 at SHOP", KANJI_AMOUNT_MARK),
            ("Card ending 4634. Amount: 1,200元 at SHOP", KANJI_AMOUNT_MARK),
            ("Card ending 4634. Amount: ¥1,200 CNYX at SHOP", YEN_SIGN_UNCLEAR),
        )
        for mail, sentence in mails:
            for stated in ("", "SGD", "JPY"):
                outcome, _calls = _diagnose(
                    mail,
                    _read(amount="1200.00", currency=stated, expense_date="2026-11-21", shop="SHOP", card_last4="4634"),
                    methods=methods,
                )
                diagnosis = outcome.diagnosis
                self.assertFalse(diagnosis.approve, (mail, stated))
                self.assertEqual(diagnosis.failed_check, sentence, (mail, stated))
                self.assertNotIn("S$", diagnosis.what_i_will_do)
                self.assertNotEqual(diagnosis.proposal.sgd_amount if diagnosis.proposal else "", "1200.00")
                self.assertNotEqual(diagnosis.proposal.currency if diagnosis.proposal else "", "SGD")

    def test_a_foreign_mark_near_an_unmarked_amount_is_not_singapore_dollars(self):
        methods = (PaymentMethod("Sample Visa", "Me", "Credit Card", "Calendar", 1, "4634"),)
        mails = (
            "Card ending 4634. Amount (USD): 20.00 at SHOP",
            "Card ending 4634. Currency: USD\nAmount: 20.00",
            "Card ending 4634. Amount: 20.00\nCurrency: MYR",
            "Card ending 4634. Currency: JPY\nAmount: 1,200",
            "Card ending 4634. Amount (¥):\n1,200",
            "Card ending 4634. Amount: 20.00 at SHOP\n\nCurrency: USD",
            "Card ending 4634. Currency: usd\nAmount: 20.00",
            "Card ending 4634. Amount: 20.00\ncurrency: myr",
            "Card ending 4634. Amount (usd): 20.00 at SHOP",
            "Card ending 4634. Currency: CHF\nAmount: 20.00",
            "Card ending 4634. Currency: MOP\nAmount: 100.00",
            "Card ending 4634. Currency: RUB\nAmount: 100.00",
            "Card ending 4634. Amount (MOP): 100.00 at SHOP",
            "Card ending 4634. Currency: PEN\nAmount: 100.00",
            "Card ending 4634. Currency: TRY\nAmount: 100.00",
            "Card ending 4634. Amount (ALL): 100.00 at SHOP",
            "Card ending 4634. Ccy=RUB\nAmount: 100.00",
            "Card ending 4634. Amount: 100.00\n[RUB]",
        )
        for mail in mails:
            if "100.00" in mail:
                amount = "100.00"
            elif "1,200" in mail:
                amount = "1200.00"
            else:
                amount = "20.00"
            for stated in ("", "SGD"):
                outcome, calls = _diagnose(
                    mail,
                    _read(amount=amount, currency=stated, expense_date="2026-11-21", shop="SHOP", card_last4="4634"),
                    methods=methods,
                )
                diagnosis = outcome.diagnosis
                self.assertEqual(len(calls), 1, mail)
                self.assertFalse(diagnosis.approve, (mail, stated))
                self.assertEqual(diagnosis.failed_check, NEARBY_FOREIGN, (mail, stated))
                self.assertNotIn(f"S${amount}", diagnosis.what_i_will_do)
                self.assertNotEqual(diagnosis.proposal.sgd_amount if diagnosis.proposal else "", amount)

    def test_an_sgd_mark_or_a_real_foreign_amount_still_approves(self):
        clear_rate_cache()
        methods = (PaymentMethod("Sample Visa", "Me", "Credit Card", "Calendar", 1, "4634"),)
        kept = (
            ("A transaction of S$26.70 was made at KOPI on 27/11/26 card ending 4634", "26.70", "KOPI"),
            ("Card ending 4634. Amount: S$12.00 at SHOP. Win ¥1,200 vouchers!", "12.00", "SHOP"),
            ("Card ending 4634. Amount: SGD 10.78 (JPY ¥1,200)", "10.78", "SHOP"),
            ("Card ending 4634. Amount: S$12.00 ¥1,200 at SHOP", "12.00", "SHOP"),
            ("Card ending 4634. Amount: 20.00 at SHOP\nThanks for shopping\nCurrency: USD", "20.00", "SHOP"),
            (
                "A transaction of S$26.70 was made at KOPI on 27/11/26 card ending 4634\nOverseas? Fees apply in USD",
                "26.70",
                "KOPI",
            ),
            ("Card ending 4634. Amount: 20.00 at SHOP\nALL TRANSACTIONS are listed below.", "20.00", "SHOP"),
            ("Card ending 4634. Amount: 20.00 at SHOP\nPLEASE TRY AGAIN later.", "20.00", "SHOP"),
            ("Card ending 4634. Amount: 20.00 at SHOP\nTOP UP your card.", "20.00", "SHOP"),
            ("Card ending 4634. Currency: chf\nAmount: 20.00", "20.00", "SHOP"),
            ("Card ending 4634. Currency: mop\nAmount: 100.00", "100.00", "SHOP"),
        )
        for mail, amount, shop in kept:
            for stated in ("", "SGD"):
                outcome, _calls = _diagnose(
                    mail,
                    _read(amount=amount, currency=stated, expense_date="2026-11-21", shop=shop, card_last4="4634"),
                    methods=methods,
                )
                diagnosis = outcome.diagnosis
                self.assertTrue(diagnosis.approve, (mail, stated))
                self.assertEqual(diagnosis.proposal.currency, "SGD", (mail, stated))
                self.assertEqual(diagnosis.proposal.sgd_amount, amount, (mail, stated))
                self.assertIn(f"S${amount}", diagnosis.what_i_will_do)

        def fetch(url):
            if "/myr/" in url:
                return '{"date":"2026-11-21","base":"MYR","quote":"SGD","rate":0.31325}'
            raise AssertionError(url)

        grabbed, _calls = _diagnose(
            "Card ending 4634. Amount: MYR 45.00 at GRAB",
            _read(amount="45.00", currency="", expense_date="2026-11-21", shop="GRAB", card_last4="4634"),
            methods=methods,
            fx_fetch=fetch,
        )
        self.assertTrue(grabbed.diagnosis.approve)
        self.assertEqual(grabbed.diagnosis.proposal.currency, "MYR")
        self.assertEqual(grabbed.diagnosis.proposal.sgd_amount, "14.55")

        citi, _calls = _diagnose(FIXTURE_A, _read(amount="1.00"), methods=fx_cards().payment_methods, fx_fetch=_rates)
        self.assertTrue(citi.diagnosis.approve)
        self.assertEqual(citi.diagnosis.proposal.sgd_amount, "138.41")
        self.assertEqual(citi.diagnosis.proposal.currency, "MYR")

        hsbc, _calls = _diagnose(FIXTURE_B, _read(amount="1.00"), methods=fx_cards().payment_methods, fx_fetch=_rates)
        self.assertTrue(hsbc.diagnosis.approve)
        self.assertEqual(hsbc.diagnosis.proposal.sgd_amount, "126.32")
        self.assertEqual(hsbc.diagnosis.proposal.currency, "THB")

        unclear, _calls = _diagnose(
            "Card ending 4634. XJPY ¥1,200 at SHOP",
            _read(amount="1200.00", currency="JPY", expense_date="2026-11-21", shop="SHOP", card_last4="4634"),
            methods=methods,
        )
        self.assertFalse(unclear.diagnosis.approve)
        self.assertEqual(unclear.diagnosis.failed_check, YEN_SIGN_UNCLEAR)
        self.assertNotIn("S$1200.00", unclear.diagnosis.what_i_will_do)


class PromptTests(unittest.TestCase):
    def test_each_reason_code_names_its_file_and_hides_the_card_and_email(self):
        mail = "Paid 4111111111111111. Write to person@example.com about SGD 26.70."
        expected = {
            REASON_NO_AMOUNT: "getrichbot/email_mail.py",
            REASON_NO_DATE: "_mail_date",
            REASON_NO_CARD: "_last4s",
            REASON_NO_CARD_MATCH: "match_cards_by_last4",
            "fx_unavailable": "getrichbot/fx.py",
        }
        self.assertEqual(set(expected), set(CODE_FIXES))
        for reason, needle in expected.items():
            prompt = cursor_prompt(reason, mail, "Log S$26.70 at STARBUCKS")
            self.assertTrue(prompt.startswith("/poteto-mode"))
            self.assertIn("andykwleong/easy-peasy-spendee-bot", prompt)
            self.assertIn("Never push to main", prompt)
            self.assertIn("Main auto-deploys to Railway", prompt)
            self.assertIn(needle, prompt)
            self.assertIn("**** **** **** 1111", prompt)
            self.assertNotIn("4111111111111111", prompt)
            self.assertNotIn("person@example.com", prompt)
            self.assertIn("[email]", prompt)
            self.assertTrue(prompt.endswith("add a regression test with this mail, run the full test suite, list your choices in the PR"))

    def test_a_missing_payment_method_last_4_has_no_cursor_prompt(self):
        outcome, _calls = _diagnose(
            "26.70 at STARBUCKS on 21 Nov 2026 card ending 9999",
            _read(card_last4="9999"),
        )
        diagnosis = outcome.diagnosis
        self.assertIn("Last 4 column", diagnosis.data_fix)
        self.assertIn("9999", diagnosis.data_fix)
        self.assertEqual(diagnosis.prompt_reason, "")
        self.assertFalse(diagnosis.approve)
        self.assertEqual(cursor_prompt(diagnosis.prompt_reason, PASSING_MAIL, diagnosis.what_i_will_do), "")


class ApprovalTests(unittest.TestCase):
    def _ready(self, write=None):
        service, mailbox, state, writer = service_for(config_with())
        service.diagnosis_enabled = True
        service.ask_model = lambda text, categories: _read()
        mailbox.messages["mail-1"] = ("Card transaction", PASSING_MAIL, ("person-a@example.com",))
        if write is not None:
            service.writer = write
        opened = service.open_unlogged("mail-1")
        self.assertTrue(opened["ok"])
        self.assertTrue(opened["diagnosis"]["approve"])
        self.assertIn("/poteto-mode", opened["cursor_prompt"])
        self.assertNotIn(HERRING, state.values[diagnosis_key("mail-1")])
        return service, mailbox, state, writer

    def test_approve_writes_one_row_and_a_second_tap_does_not(self):
        service, _mailbox, _state, writer = self._ready()
        marks = []
        service.mark_eval = lambda message_id, entry_id: marks.append((message_id, entry_id))

        def logging_writer(row):
            writer.rows.append(row)
            return WriteOutcome(logged=True, text=email_logged_text(row))

        service.writer = logging_writer
        first = service.approve_diagnosis("mail-1")
        second = service.approve_diagnosis("mail-1")
        self.assertTrue(first.logged)
        self.assertEqual(len(writer.rows), 1)
        self.assertEqual(writer.rows[0].amount, Decimal("26.70"))
        self.assertEqual(writer.rows[0].category, "Food")
        self.assertEqual(writer.rows[0].payment_method, "UOB Sample Visa")
        self.assertEqual(writer.rows[0].logged_by, "Me")
        self.assertFalse(second.logged)
        self.assertIn("Already approved", second.message)
        self.assertEqual(len(writer.rows), 1)
        self.assertEqual(len(service._queued_notices), 1)
        self.assertIn("Logged", service._queued_notices[0])
        self.assertEqual(len(marks), 2)

    def test_approve_stops_when_the_writer_finds_a_duplicate(self):
        service, _mailbox, state, _writer = self._ready()

        def duplicate_writer(_row):
            return WriteOutcome(logged=False, text="Possible duplicate found:\n\nSample")

        service.writer = duplicate_writer
        result = service.approve_diagnosis("mail-1")
        self.assertFalse(result.ok)
        self.assertIn("duplicate", result.message.casefold())
        stored = json.loads(state.values[diagnosis_key("mail-1")])
        self.assertEqual(stored["status"], "proposed")
        self.assertEqual(service._queued_notices, [])

    def test_a_statement_never_shows_approve(self):
        service, mailbox, state, writer = service_for(config_with())
        service.diagnosis_enabled = True
        calls = []

        def ask(text, categories):
            calls.append(text)
            raise AssertionError("model")

        service.ask_model = ask
        mailbox.messages["mail-1"] = (STATEMENT_SUBJECT, "Statement total SGD 900.00", ("person-a@example.com",))
        service.eval_rows = lambda: [[
            "2026-11-21",
            "mail-1",
            "Bank",
            "Statement",
            "fail",
            REASON_STATEMENT,
            "",
            "",
            "",
            "",
        ]]
        opened = service.open_unlogged("mail-1")
        self.assertTrue(opened["ok"])
        self.assertFalse(opened["diagnosis"]["approve"])
        self.assertEqual(calls, [])
        self.assertNotIn(diagnosis_key("mail-1"), state.values)
        self.assertEqual(writer.rows, [])

    def test_skipped_mails_do_not_call_the_model(self):
        for reason in (REASON_STATEMENT, REASON_SALARY, REASON_REVERSAL, REASON_DUPLICATE, REASON_NOT_FOUND):
            outcome, calls = _diagnose("SGD 18.50 on 21 Nov 2026 card ending 1234", _read(), reason=reason)
            self.assertEqual(calls, [], reason)
            self.assertIsNone(outcome.diagnosis, reason)

    def test_two_approves_at_once_write_one_row(self):
        service, _mailbox, _state, writer = self._ready()

        def slow_writer(row):
            time.sleep(0.2)
            writer.rows.append(row)
            return WriteOutcome(logged=True, text=email_logged_text(row))

        service.writer = slow_writer
        results = []

        def approve():
            results.append(service.approve_diagnosis("mail-1"))

        first = threading.Thread(target=approve)
        second = threading.Thread(target=approve)
        first.start()
        second.start()
        first.join()
        second.join()
        self.assertEqual(len(writer.rows), 1)
        self.assertEqual(sum(1 for result in results if result.logged), 1)
        self.assertTrue(any(result.message.startswith("Already approved") for result in results))

    def test_the_gmail_push_returns_without_waiting_for_the_model(self):
        service, mailbox, state, _writer = service_for(config_with())
        service.diagnosis_enabled = True
        state.set(HISTORY_KEY, "50")
        mailbox.added = ["mail-1"]
        mailbox.messages["mail-1"] = (
            "Card transaction",
            "Paid STARBUCKS on 21 Nov 2026 card ending 1234",
            ("person-a@example.com",),
        )
        started = threading.Event()

        def ask(text, categories):
            started.set()
            time.sleep(0.5)
            return _read()

        service.ask_model = ask
        encoded = base64.urlsafe_b64encode(
            json.dumps({"emailAddress": "mailbox@example.com", "historyId": "55"}).encode()
        ).decode()
        body = json.dumps({"message": {"data": encoded, "messageId": "1"}}).encode()
        began = time.monotonic()
        status, payload = service.handle_http("POST", {"authorization": "Bearer test-token"}, body)
        elapsed = time.monotonic() - began
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertLess(elapsed, 0.3)
        self.assertTrue(started.wait(1))

    def test_a_row_already_on_the_sheet_is_not_written_again(self):
        service, _mailbox, state, writer = self._ready()
        stored = json.loads(state.values[diagnosis_key("mail-1")])
        stored["proposal"]["entry_id"] = "abc123"
        state.values[diagnosis_key("mail-1")] = json.dumps(stored)
        service.context.expense_records = lambda: [SimpleNamespace(entry_id="abc123")]
        result = service.approve_diagnosis("mail-1")
        self.assertTrue(result.ok)
        self.assertFalse(result.logged)
        self.assertEqual(writer.rows, [])
        self.assertIn("approved", state.values[diagnosis_key("mail-1")])

    def test_dismiss_records_the_choice_and_does_not_log(self):
        service, _mailbox, state, writer = self._ready()
        first = service.dismiss_diagnosis("mail-1")
        second = service.dismiss_diagnosis("mail-1")
        self.assertTrue(first.ok)
        self.assertIn("Dismissed", first.message)
        self.assertEqual(writer.rows, [])
        self.assertIn('"dismissed"', state.values[diagnosis_key("mail-1")])
        self.assertTrue(second.ok)
        self.assertIn("Already dismissed", second.message)
        self.assertEqual(writer.rows, [])

    def test_a_failed_model_call_does_not_log_or_offer_approve(self):
        service, mailbox, state, writer = service_for(config_with())
        service.diagnosis_enabled = True

        def blow(text, categories):
            raise RuntimeError("model down")

        service.ask_model = blow
        mailbox.messages["mail-1"] = (
            "Card transaction",
            "Paid STARBUCKS on 21 Nov 2026 card ending 1234",
            ("person-a@example.com",),
        )
        opened = service.open_unlogged("mail-1")
        self.assertTrue(opened["ok"])
        self.assertEqual(opened["diagnosis"]["what_went_wrong"], OPENAI_UNAVAILABLE)
        self.assertFalse(opened["diagnosis"]["approve"])
        self.assertNotIn(diagnosis_key("mail-1"), state.values)
        self.assertEqual(writer.rows, [])
        self.assertFalse(service.approve_diagnosis("mail-1").ok)

    def test_a_missing_gmail_message_does_not_log_an_amount(self):
        service, mailbox, _state, writer = self._ready()
        mailbox.messages.pop("mail-1")
        result = service.approve_diagnosis("mail-1")
        self.assertFalse(result.ok)
        self.assertEqual(result.message, MAIL_GONE)
        self.assertEqual(writer.rows, [])
        opened = service.open_unlogged("mail-1")
        self.assertFalse(opened["ok"])
        self.assertEqual(opened["message"], MAIL_GONE)

    def test_eval_log_mark_changes_only_the_result_and_entry_id(self):
        raw = [["2026-11-21", "mail-1", "Bank", "A charge", "fail", "no_amount", "", "", "", ""]]
        cells = fixed_eval_cells(raw, "mail-1", "abc123")
        self.assertEqual(cells, [("E2", "pass"), ("G2", "abc123")])
        self.assertEqual(parse_eval_rows(raw)[0].result, "fail")


class DashboardDiagnosisTests(unittest.TestCase):
    def test_the_eval_row_has_a_copy_button(self):
        app, _sheets = app_for()
        status, _, payload = app.handle("GET", "/dashboard.js", {}, b"", secure=False)
        script = payload.decode()
        self.assertEqual(status, 200)
        self.assertIn('el("button", "ghost eval-copy", "Copy")', script)
        self.assertIn("navigator.clipboard.writeText", script)
        self.assertIn("Copied", script)
        self.assertIn("What went wrong", script)
        self.assertIn("What I will do", script)
        self.assertIn("Why it failed", script)
        self.assertIn("Fix it in Cursor", script)
        self.assertIn('el("button", "primary", "Approve")', script)
        self.assertIn('el("button", "ghost", "Dismiss")', script)

    def test_the_page_approves_one_row_and_a_second_tap_does_not(self):
        sheets = app_for()[1]
        sheets.get_eval_log_rows = lambda: [[
            "2026-11-21",
            "mail-1",
            "Bank",
            "A charge",
            "fail",
            "no_amount",
            "",
            "",
            "",
            "",
        ]]
        app, _sheets = app_for(sheets)
        service, mailbox, _state, writer = service_for(config_with())
        service.diagnosis_enabled = True
        service.ask_model = lambda text, categories: _read()
        mailbox.messages["mail-1"] = ("Card transaction", PASSING_MAIL, ("person-a@example.com",))
        app.email_service = service
        headers = {"X-Telegram-Init-Data": sign_webapp(111), "Content-Type": "application/json"}
        status, _, payload = app.handle("GET", "/api/dashboard/eval-mail?id=mail-1", headers, b"", secure=True)
        opened = body_json(payload)
        self.assertEqual(status, 200)
        self.assertTrue(opened["diagnosis"]["approve"])
        self.assertNotIn("4111111111111111", json.dumps(opened))

        def logging_writer(row):
            writer.rows.append(row)
            return WriteOutcome(logged=True, text=email_logged_text(row))

        service.writer = logging_writer
        body = json.dumps({"id": "mail-1", "action": "approve", "scope": "both", "cards": "mine"}).encode()
        first_status, _, first_payload = app.handle("POST", "/api/dashboard/eval-diagnosis", headers, body, secure=True)
        second_status, _, second_payload = app.handle("POST", "/api/dashboard/eval-diagnosis", headers, body, secure=True)
        self.assertEqual(first_status, 200)
        self.assertTrue(body_json(first_payload)["ok"])
        self.assertEqual(second_status, 200)
        self.assertIn("Already approved", body_json(second_payload)["message"])
        self.assertEqual(len(writer.rows), 1)


class LeadingDotDiagnosisTests(unittest.TestCase):
    def test_cents_match_a_leading_dot_and_a_plain_95_does_not(self):
        self.assertTrue(amount_in_text(Decimal("0.95"), "SGD .95"))
        self.assertTrue(amount_in_text(Decimal("0.95"), "S$.95"))
        self.assertTrue(amount_in_text(Decimal("0.95"), "SGD.95"))
        self.assertFalse(amount_in_text(Decimal("95"), "SGD .95"))
        self.assertFalse(amount_in_text(Decimal("95.00"), "S$.95"))
        self.assertTrue(amount_in_text(Decimal("95"), "SGD 95"))
        self.assertFalse(amount_in_text(Decimal("0.95"), "SGD 95"))

    def test_rules_log_the_cents_without_calling_the_model(self):
        mail = (
            "A transaction of SGD .95 was made with your UOB Card ending 1111 "
            "on 20 May 2026 at SAMPLE SHOP."
        )
        outcome, calls = _diagnose(
            mail,
            _read(amount="95", card_last4="1111"),
            methods=config_with(last4="1111").payment_methods,
            categories=("Food", "Income - misc", "Shopping - Person A"),
        )
        self.assertEqual(calls, [])
        self.assertTrue(outcome.diagnosis.approve)
        self.assertEqual(outcome.diagnosis.proposal.sgd_amount, "0.95")
        self.assertNotIn("95.00", outcome.diagnosis.what_i_will_do)

    def test_a_model_answer_of_95_is_refused_for_a_leading_dot(self):
        mail = "A transaction of SGD .95 was made with your UOB Card ending 1111 at SAMPLE SHOP."
        methods = config_with(last4="1111").payment_methods
        for amount in ("0.95", ".95"):
            outcome, calls = _diagnose(
                mail,
                _read(amount=amount, card_last4="1111", expense_date="2026-05-20"),
                methods=methods,
                reason=REASON_NO_DATE,
            )
            self.assertEqual(len(calls), 1, amount)
            self.assertTrue(outcome.diagnosis.approve, amount)
            self.assertEqual(outcome.diagnosis.proposal.sgd_amount, "0.95", amount)
            self.assertNotIn("95.00", outcome.diagnosis.proposal.sgd_amount, amount)
        refused, _calls = _diagnose(
            mail,
            _read(amount="95", card_last4="1111", expense_date="2026-05-20"),
            methods=methods,
            reason=REASON_NO_DATE,
        )
        self.assertFalse(refused.diagnosis.approve)
        self.assertEqual(refused.diagnosis.proposal.sgd_amount, "")
        self.assertNotIn("95.00", refused.diagnosis.what_i_will_do)
        self.assertIn("not in the mail", refused.diagnosis.failed_check)

    def test_a_skipped_giro_does_not_call_the_model(self):
        mail = (
            "A transaction of SGD 27.59 was debited from your a/c XXXXXX1111 "
            "at 05:37PM 6-Nov-2026, SGT. Ref: Inward DR - GIRO, SAMPLE BILL."
        )
        outcome, calls = _diagnose(mail, _read(amount="27.59"), reason=REASON_NO_AMOUNT)
        self.assertEqual(calls, [])
        self.assertIsNone(outcome.diagnosis)


class OwnAccountDiagnosisTests(unittest.TestCase):
    def test_an_own_account_transfer_is_not_approved(self):
        mail = "\n".join(
            (
                "We refer to your FAST Interbank Funds Transfer transaction dated 05 Dec.",
                "Date & Time: 05 Dec 11:14 (SGT)",
                "Amount: SGD20.00",
                "From: Sample Joint Account A/C ending 1111",
                "To: Sample Person A/C ending 2222",
            )
        )
        outcome, calls = _diagnose(
            mail,
            _read(amount="20.00"),
            reason=REASON_NO_AMOUNT,
            own_accounts=household_accounts("1111,2222", "Me", "My wife"),
        )
        self.assertEqual(calls, [])
        self.assertIsNone(outcome.diagnosis)
