from __future__ import annotations

import json
import os
import unittest
from datetime import date
from datetime import datetime
from decimal import Decimal
from decimal import ROUND_HALF_UP
from zoneinfo import ZoneInfo

from getrichbot.fx import RateUnavailable
from getrichbot.fx import UnknownCurrency
from getrichbot.fx import clear_rate_cache
from getrichbot.fx import estimate_sgd
from getrichbot.fx import price_drafts
from getrichbot.fx import read_money
from getrichbot.models import ExpenseDraft
from getrichbot.parser import parse_expense
from test_payment_flow import Settings
from test_payment_flow import Sheets
from test_payment_flow import TestFinanceBot
from test_payment_flow import Update

SINGAPORE = ZoneInfo("Asia/Singapore")


def _sgd(amount: str, rate: str, fee: str = "3.25") -> Decimal:
    factor = (Decimal("100") + Decimal(fee)) / Decimal("100")
    return (Decimal(amount) * Decimal(rate) * factor).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


class RateTests(unittest.TestCase):
    def setUp(self):
        clear_rate_cache()
        self._fee = os.environ.pop("FX_FEE_PERCENT", None)

    def tearDown(self):
        clear_rate_cache()
        if self._fee is None:
            os.environ.pop("FX_FEE_PERCENT", None)
        else:
            os.environ["FX_FEE_PERCENT"] = self._fee

    def test_sgd_does_not_call_frankfurter_or_add_a_fee(self):
        def fetch(_url):
            raise AssertionError("SGD must not be looked up")

        estimate = estimate_sgd(Decimal("20.00"), "SGD", date(2026, 11, 27), fetch=fetch)
        self.assertEqual(estimate.amount, Decimal("20.00"))
        self.assertEqual(estimate.note, "")

    def test_fee_maths_rounding_and_the_rate_date(self):
        calls = []

        def fetch(url):
            calls.append(url)
            return json.dumps({"date": "2026-11-29", "base": "USD", "quote": "SGD", "rate": "1.29"})

        estimate = estimate_sgd(Decimal("20"), "usd", date(2026, 11, 29), fetch=fetch)
        self.assertEqual(estimate.amount, Decimal("26.64"))
        self.assertEqual(estimate.amount, _sgd("20", "1.29"))
        self.assertEqual(estimate.note, "USD 20.00 at 1.2900 + 3.25% fee (estimate)")
        self.assertEqual(calls, ["https://api.frankfurter.dev/v2/rate/usd/sgd?date=2026-11-29"])
        self.assertEqual(_sgd("427.95", "0.31325"), Decimal("138.41"))
        self.assertEqual(_sgd("3220.00", "0.037996"), Decimal("126.32"))

    def test_half_up_rounding(self):
        os.environ["FX_FEE_PERCENT"] = "0"

        def fetch(url):
            rate = "1.005" if "date=2026-01-01" in url else "1.004"
            return json.dumps({"base": "USD", "quote": "SGD", "rate": rate})

        up = estimate_sgd(Decimal("1"), "USD", date(2026, 1, 1), fetch=fetch)
        down = estimate_sgd(Decimal("1"), "USD", date(2026, 1, 2), fetch=fetch)
        self.assertEqual(up.amount, Decimal("1.01"))
        self.assertEqual(down.amount, Decimal("1.00"))

    def test_the_same_currency_and_date_is_fetched_once(self):
        calls = []

        def fetch(url):
            calls.append(url)
            return '{"base":"EUR","quote":"SGD","rate":"1.5"}'

        first = estimate_sgd(Decimal("10"), "EUR", date(2026, 5, 1), fetch=fetch)
        second = estimate_sgd(Decimal("4"), "EUR", date(2026, 5, 1), fetch=fetch)
        other = estimate_sgd(Decimal("4"), "EUR", date(2026, 5, 2), fetch=fetch)
        self.assertEqual(len(calls), 2)
        self.assertEqual(first.amount, _sgd("10", "1.5"))
        self.assertEqual(second.amount, _sgd("4", "1.5"))
        self.assertEqual(other.amount, _sgd("4", "1.5"))

    def test_a_failed_lookup_is_tried_once_more_and_then_nothing_is_priced(self):
        calls = []

        def fetch(_url):
            calls.append(1)
            raise TimeoutError("down")

        with self.assertRaises(RateUnavailable):
            estimate_sgd(Decimal("20"), "USD", date(2026, 11, 27), fetch=fetch)
        self.assertEqual(len(calls), 2)
        with self.assertRaises(RateUnavailable):
            estimate_sgd(Decimal("20"), "USD", date(2026, 11, 27), fetch=fetch)
        self.assertEqual(len(calls), 4)

    def test_unknown_currency_does_not_call_frankfurter(self):
        def fetch(_url):
            raise AssertionError("unknown currency must not be looked up")

        with self.assertRaises(UnknownCurrency):
            estimate_sgd(Decimal("20"), "XYZ", date(2026, 11, 27), fetch=fetch)

    def test_huge_comma_zero_and_negative_amounts(self):
        def fetch(_url):
            return '{"base":"USD","quote":"SGD","rate":"2"}'

        huge = estimate_sgd(Decimal("999999999999.99"), "USD", date(2026, 11, 27), fetch=fetch)
        self.assertEqual(huge.amount, _sgd("999999999999.99", "2"))
        self.assertGreater(huge.amount, Decimal("1000000000000"))
        comma = [hit for hit in read_money("JPY 1,200", bare_numbers=False)]
        self.assertEqual(comma[0].amount, Decimal("1200"))
        self.assertEqual(comma[0].currency, "JPY")
        self.assertEqual(read_money("USD 0", bare_numbers=False)[0].kind, "rejected")
        self.assertEqual(read_money("USD 0.00", bare_numbers=False)[0].kind, "rejected")
        self.assertEqual(read_money("USD -20", bare_numbers=False)[0].kind, "rejected")
        self.assertEqual(read_money("-20 USD", bare_numbers=False)[0].kind, "rejected")

    def test_symbols_and_words_keep_us_dollars_apart_from_sgd(self):
        samples = {
            "US$20.00": ("USD", Decimal("20.00")),
            "HK$100": ("HKD", Decimal("100")),
            "A$30.00": ("AUD", Decimal("30.00")),
            "NT$50": ("TWD", Decimal("50")),
            "USD 20.00": ("USD", Decimal("20.00")),
            "20 USD": ("USD", Decimal("20")),
            "MYR 45.50": ("MYR", Decimal("45.50")),
            "MYR45.50": ("MYR", Decimal("45.50")),
            "EUR 9.99": ("EUR", Decimal("9.99")),
            "JPY 1,200": ("JPY", Decimal("1200")),
            "1,200 yen": ("JPY", Decimal("1200")),
            "50 baht": ("THB", Decimal("50")),
            "45 ringgit": ("MYR", Decimal("45")),
            "RM45": ("MYR", Decimal("45")),
            "€9.99": ("EUR", Decimal("9.99")),
            "£10": ("GBP", Decimal("10")),
            "$20": ("SGD", Decimal("20")),
            "S$20": ("SGD", Decimal("20")),
            "SGD 20": ("SGD", Decimal("20")),
        }
        for text, expected in samples.items():
            hits = [hit for hit in read_money(text, bare_numbers=True) if hit.kind == "money"]
            self.assertEqual(len(hits), 1, text)
            self.assertEqual((hits[0].currency, hits[0].amount), expected, text)
        yen = read_money("¥1200", bare_numbers=True)
        self.assertEqual(yen[0].kind, "yen")
        self.assertEqual(read_money("20 XYZ", bare_numbers=False)[0].kind, "unknown")
        ordinary = read_money("KFC 12", bare_numbers=True)
        self.assertEqual([(hit.kind, hit.currency, hit.amount) for hit in ordinary], [("money", "SGD", Decimal("12"))])

    def test_a_letter_and_digit_code_is_not_an_amount_or_currency(self):
        self.assertEqual(read_money("SPS0FYI304", bare_numbers=False), [])
        self.assertEqual(read_money("Please quote SPS0FYI304 when you write.", bare_numbers=False), [])
        self.assertEqual(read_money("FYI304", bare_numbers=False), [])
        glued = [hit for hit in read_money("SGD231.66", bare_numbers=False) if hit.kind == "money"]
        self.assertEqual([(hit.currency, hit.amount) for hit in glued], [("SGD", Decimal("231.66"))])
        foreign = [hit for hit in read_money("MYR427.95", bare_numbers=False) if hit.kind == "money"]
        self.assertEqual([(hit.currency, hit.amount) for hit in foreign], [("MYR", Decimal("427.95"))])
        unknown = read_money("XYZ10.00", bare_numbers=False)
        self.assertEqual(unknown[0].kind, "unknown")
        self.assertEqual(unknown[0].token, "XYZ")

    def test_a_currency_code_against_the_digits_keeps_its_currency(self):
        samples = {
            "100THB": ("THB", Decimal("100")),
            "12.00GBP": ("GBP", Decimal("12.00")),
            "5USD": ("USD", Decimal("5")),
        }
        for text, expected in samples.items():
            for bare in (False, True):
                hits = [hit for hit in read_money(text, bare_numbers=bare) if hit.kind == "money"]
                self.assertEqual([(hit.currency, hit.amount) for hit in hits], [expected], text)
        typed = parse_expense("lunch 100THB", "Me", "Me", "My wife", today=date(2026, 11, 30))
        self.assertEqual(typed.currency, "THB")
        self.assertEqual(typed.amount, Decimal("100"))
        gbp = parse_expense("lunch 12.00GBP", "Me", "Me", "My wife", today=date(2026, 11, 30))
        self.assertEqual(gbp.currency, "GBP")
        usd = parse_expense("lunch 5USD", "Me", "Me", "My wife", today=date(2026, 11, 30))
        self.assertEqual(usd.currency, "USD")

    def test_typed_messages_use_the_same_words(self):
        usd = parse_expense("lunch 20 USD on 27 Nov", "Me", "Me", "My wife", today=date(2026, 11, 30))
        us_dollar = parse_expense("lunch US$20", "Me", "Me", "My wife", today=date(2026, 11, 30))
        self.assertEqual(usd.currency, "USD")
        self.assertEqual(usd.expense_date, date(2026, 11, 27))
        self.assertNotIn("USD", usd.description)
        self.assertIn("lunch", usd.description)
        self.assertEqual(us_dollar.description, "lunch")
        self.assertNotIn("U", us_dollar.description)

        def fetch(url):
            self.assertIn("date=2026-11-27", url)
            return '{"base":"USD","quote":"SGD","rate":"1.29"}'

        priced = price_drafts([usd], today=date(2026, 11, 30), fetch=fetch)
        self.assertEqual(priced.drafts[0].amount, _sgd("20", "1.29"))
        self.assertIn("lunch on - USD 20.00 at 1.2900 + 3.25% fee (estimate)", priced.drafts[0].description)
        self.assertNotIn("—", priced.drafts[0].description)
        clear_rate_cache()

        def down_fetch(_url):
            raise TimeoutError("down")

        down = price_drafts(
            [ExpenseDraft("lunch 20 USD", Decimal("20"), "Food", "lunch", 0.9, currency="USD")],
            today=date(2026, 11, 30),
            fetch=down_fetch,
        )
        self.assertEqual(down.drafts, ())
        self.assertEqual(
            down.message,
            "I could not get the USD rate just now. Nothing was logged. Send the SGD amount instead.",
        )
        self.assertFalse(any(item.amount == Decimal("20") and item.currency == "SGD" for item in down.drafts))


class TypedForeignTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        clear_rate_cache()

    def tearDown(self):
        clear_rate_cache()

    async def test_typed_usd_is_priced_before_the_payment_button(self):
        bot = TestFinanceBot(Settings(), Sheets())
        today = datetime.now(SINGAPORE).date()

        def fetch(url):
            self.assertIn(today.isoformat(), url)
            self.assertIn("/usd/", url)
            return '{"base":"USD","quote":"SGD","rate":"1.29"}'

        bot.fx_fetch = fetch
        update = Update("lunch 20 USD")
        await bot.handle_text(update, None)
        self.assertEqual(bot.sheets.rows, [])
        self.assertEqual(len(bot.pending), 1)
        pending = next(iter(bot.pending.values()))
        self.assertEqual(pending.draft.amount, _sgd("20", "1.29"))
        self.assertIn("USD 20.00 at 1.2900 + 3.25% fee (estimate)", update.message.replies[0])
        self.assertIn("lunch", pending.draft.description)
        self.assertNotIn("lunch U", pending.draft.description)

    async def test_a_missing_rate_logs_nothing(self):
        bot = TestFinanceBot(Settings(), Sheets())
        def down_fetch(_url):
            raise TimeoutError("down")

        bot.fx_fetch = down_fetch
        update = Update("lunch 20 USD")
        await bot.handle_text(update, None)
        self.assertEqual(bot.sheets.rows, [])
        self.assertEqual(bot.pending, {})
        self.assertEqual(
            update.message.replies,
            ["I could not get the USD rate just now. Nothing was logged. Send the SGD amount instead."],
        )
        self.assertFalse(any(row.amount == Decimal("20") for row in bot.sheets.rows))

    async def test_yen_sign_waits_for_jpy_or_cny(self):
        bot = TestFinanceBot(Settings(), Sheets())
        seen = []

        def fetch(url):
            seen.append(url)
            return '{"base":"JPY","quote":"SGD","rate":"0.01"}'

        bot.fx_fetch = fetch
        first = Update("lunch ¥1200")
        await bot.handle_text(first, None)
        self.assertEqual(first.message.replies, ["Is that JPY or CNY?"])
        self.assertEqual(bot.pending, {})
        answer = Update("JPY")
        await bot.handle_text(answer, None)
        self.assertEqual(len(bot.pending), 1)
        pending = next(iter(bot.pending.values()))
        self.assertEqual(pending.draft.amount, _sgd("1200", "0.01"))
        self.assertTrue(any("/jpy/" in url for url in seen))
