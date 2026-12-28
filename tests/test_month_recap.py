from __future__ import annotations

import shutil
import subprocess
import unittest
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from getrichbot import categories
from getrichbot.bot import SINGAPORE_TZ, FinanceBot
from getrichbot.categories import configure_category_config
from getrichbot.dashboard_bot import dashboard_open_markup
from getrichbot.dashboard_view import build_dashboard_payload
from getrichbot.models import CardUsageRecord, ExpenseRecord
from getrichbot.summary import (
    SummaryPeriod,
    build_month_recap,
    build_spending_summary,
    format_month_recap,
    format_spending_summary,
    previous_month_period,
)

DASHBOARD_URL = "https://your-app.example.com"
NOVEMBER = SummaryPeriod(start=date(2026, 11, 1), end=date(2026, 11, 30), label="November 2026")
OCTOBER = SummaryPeriod(start=date(2026, 10, 1), end=date(2026, 10, 31), label="October 2026")
_ORIGINAL_CONFIG: dict = {}


def setUpModule():
    _ORIGINAL_CONFIG.update(
        {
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
    )
    configure_category_config(
        {
            "variable_categories": ["Food", "Groceries", "Transport", "Income - misc"],
            "fixed_categories": ["Sample Bills"],
            "category_keywords": {},
            "priority_keywords": [],
            "shopping_keywords": [],
            "shopping_categories": {},
            "category_aliases": {},
            "source": "test",
        }
    )


def tearDownModule():
    configure_category_config(_ORIGINAL_CONFIG)


def row(
    entry_id: str,
    expense_date: str,
    amount: str,
    category: str,
    description: str = "Sample cafe",
    *,
    transaction_type: str = "Expense",
    status: str = "Confirmed",
    timestamp: str = "12:00:00",
    raw_input: str = "sample",
) -> ExpenseRecord:
    return ExpenseRecord(
        row_number=2,
        entry_id=entry_id,
        timestamp=timestamp,
        expense_date=expense_date,
        month=expense_date[:7],
        logged_by="Alex",
        raw_input=raw_input,
        amount=Decimal(amount),
        category=category,
        description=description,
        input_type="fixed" if transaction_type == "Fixed" else "text",
        status=status,
        transaction_type=transaction_type,
    )


def recap_text(records: list[ExpenseRecord]) -> str:
    return format_month_recap(build_month_recap(records, NOVEMBER, OCTOBER))


def purchases(text: str) -> list[str]:
    return text.split("Biggest purchases\n", 1)[1].split("\n")


class MonthRecapTextTests(unittest.TestCase):
    def test_category_lines_say_up_down_same_and_new_in_lined_up_columns(self):
        records = [
            row("o1", "2026-10-05", "110", "Food"),
            row("o2", "2026-10-06", "150", "Groceries", "Sample market"),
            row("o3", "2026-10-07", "100", "Transport", "Sample stall"),
            row("n1", "2026-11-12", "80", "Food", "Sample cafe"),
            row("n2", "2026-11-13", "120", "Food", "Sample stall"),
            row("n3", "2026-11-03", "150", "Groceries", "Sample market"),
            row("n4", "2026-11-04", "40", "Transport", "Sample stall"),
            row("n5", "2026-11-30", "100", "Sample Bills", "", transaction_type="Fixed", raw_input=""),
        ]

        text = recap_text(records)

        lines = text.split("\n")
        self.assertEqual(lines[0], "November 2026")
        self.assertEqual(lines[1], "Spent $490.00 · +$130.00 (+36.1%)")
        self.assertEqual(lines[2], "Income $0.00 · Net -$490.00")
        self.assertEqual(
            "\n".join(lines[3:7]),
            "<pre>Food          $200.00  +$90.00\n"
            "Groceries     $150.00     same\n"
            "Sample Bills  $100.00      new\n"
            "Transport      $40.00  -$60.00</pre>",
        )
        self.assertEqual(text.count("<pre>"), 1)
        self.assertEqual(purchases(text)[0], "Sample market · $150.00 · Groceries · 3 Nov 2026")

    def test_previous_spent_zero_shows_the_dollar_change_without_a_percent(self):
        text = recap_text([row("n1", "2026-11-12", "450", "Food")])

        self.assertEqual(text.split("\n")[1], "Spent $450.00 · +$450.00")

    def test_spent_down_and_same_use_the_same_words_as_categories(self):
        down = recap_text([row("o1", "2026-10-05", "360", "Food"), row("n1", "2026-11-05", "300", "Food")])
        same = recap_text([row("o1", "2026-10-05", "300.00", "Food"), row("n1", "2026-11-05", "300", "Food")])

        self.assertEqual(down.split("\n")[1], "Spent $300.00 · -$60.00 (-16.7%)")
        self.assertEqual(same.split("\n")[1], "Spent $300.00 · same")

    def test_top_five_keeps_fixed_drops_the_sixth_and_a_later_date_wins_a_tie(self):
        records = [
            row("f1", "2026-11-30", "300", "Sample Bills", "", transaction_type="Fixed", raw_input=""),
            row("a1", "2026-11-12", "80", "Food", "Sample cafe"),
            row("a2", "2026-11-20", "80", "Food", "Sample stall"),
            row("a3", "2026-11-05", "60", "Groceries", "Sample market"),
            row("a4", "2026-11-06", "50", "Food", "Sample cafe"),
            row("a5", "2026-11-07", "10", "Food", "Sample stall"),
        ]

        self.assertEqual(
            purchases(recap_text(records)),
            [
                "No description · $300.00 · Sample Bills · 30 Nov 2026",
                "Sample stall · $80.00 · Food · 20 Nov 2026",
                "Sample cafe · $80.00 · Food · 12 Nov 2026",
                "Sample market · $60.00 · Groceries · 5 Nov 2026",
                "Sample cafe · $50.00 · Food · 6 Nov 2026",
            ],
        )

    def test_fixed_rows_are_summed_not_replaced_by_the_latest(self):
        records = [
            row("f1", "2026-11-30", "100", "Sample Bills", transaction_type="Fixed"),
            row("f2", "2026-11-30", "120", "Sample Bills", transaction_type="Fixed"),
        ]

        self.assertEqual(recap_text(records).split("\n")[1], "Spent $220.00 · +$220.00")

    def test_blank_category_reads_no_category(self):
        records = [
            row("n1", "2026-11-05", "30", "Food"),
            row("n2", "2026-11-06", "12.50", "", "Sample stall"),
            row("n3", "2026-11-07", "7.50", "   ", "Sample market"),
        ]

        text = recap_text(records)

        self.assertIn("Food         $30.00", text)
        self.assertIn("No category  $20.00", text)
        self.assertIn("Sample stall · $12.50 · No category · 6 Nov 2026", purchases(text))

    def test_income_is_not_spending_but_shows_on_the_income_line(self):
        records = [
            row("n1", "2026-11-05", "40", "Food", "Sample cafe"),
            row("i1", "2026-11-06", "100", "Income - misc", "Sample market", transaction_type="Income"),
            row("i2", "2026-11-07", "999", "Food", "Sample stall", transaction_type="Income"),
            row("p1", "2026-11-08", "500", "Food", "Sample stall", status="Pending"),
            row("x1", "2026-11-09", "700", "Not A Real Category", "Sample stall"),
        ]

        text = recap_text(records)

        self.assertEqual(text.split("\n")[1], "Spent $40.00 · +$40.00")
        self.assertEqual(text.split("\n")[2], "Income $100.00 · Net $60.00")
        self.assertEqual(purchases(text), ["Sample cafe · $40.00 · Food · 5 Nov 2026"])
        self.assertNotIn("Income - misc", text.split("<pre>", 1)[1])

    def test_empty_month_is_one_sentence_and_adds_income_only_when_there_is_some(self):
        self.assertEqual(recap_text([]), "No spending logged for November 2026.")
        self.assertEqual(
            recap_text([row("i1", "2026-11-06", "100", "Income - misc", transaction_type="Income")]),
            "No spending logged for November 2026.\nIncome $100.00 · Net $100.00",
        )

    def test_rows_that_net_to_zero_are_not_empty(self):
        text = recap_text([row("n1", "2026-11-05", "12", "Food"), row("n2", "2026-11-06", "-12", "Food")])

        self.assertTrue(text.startswith("November 2026\nSpent $0.00 · same"))
        self.assertNotIn("<pre>", text)
        self.assertIn("Biggest purchases", text)

    def test_negative_spent_and_thousands_use_a_leading_minus(self):
        text = recap_text(
            [
                row("i1", "2026-11-01", "1234.50", "Income - misc", transaction_type="Income"),
                row("n1", "2026-11-05", "-12", "Food"),
            ]
        )

        self.assertEqual(text.split("\n")[1], "Spent -$12.00 · -$12.00")
        self.assertEqual(text.split("\n")[2], "Income $1,234.50 · Net $1,246.50")

    def test_shop_and_category_text_are_escaped(self):
        text = recap_text([row("n1", "2026-11-05", "8", "Food", "Sample cafe <b>&</b>")])

        self.assertIn("Sample cafe &lt;b&gt;&amp;&lt;/b&gt; · $8.00 · Food", text)
        self.assertNotIn("<b>", text)

    def test_plain_summary_keeps_the_old_text(self):
        period = SummaryPeriod(start=date(2026, 11, 1), end=date(2026, 11, 14), label="November 2026")
        message = format_spending_summary(build_spending_summary([row("n1", "2026-11-05", "8", "Food")], period))

        self.assertIn("Total Expenses: $8.00", message)
        self.assertNotIn("Biggest purchases", message)
        self.assertNotIn("<pre>", message)


def expense(entry_id: str, amount: str, category: str, expense_date: str, description: str = "Sample cafe") -> ExpenseRecord:
    return row(entry_id, expense_date, amount, category, description)


def payload(records: list[ExpenseRecord], card_usage: list[CardUsageRecord] | None = None) -> dict:
    return build_dashboard_payload(
        viewer_label="Alex",
        scope="both",
        records=records,
        card_usage=card_usage or [],
        payment_config=None,
        today=date(2026, 9, 26),
        household_labels=("Alex", "Sam"),
    )


class MonthChartPayloadTests(unittest.TestCase):
    def test_last_month_is_first_and_carries_the_chart(self):
        months = payload([expense("a1", "20", "Food", "2026-08-10")])["months"]

        self.assertEqual([month["label"] for month in months], ["August 2026", "September 2026"])
        self.assertEqual(
            months[0]["chart"],
            {
                "spent": "20.00",
                "change_label": "+$20.00",
                "empty": False,
                "left_out": "0.00",
                "slices": [{"category": "Food", "amount": "20.00", "percent": "100.0"}],
            },
        )
        self.assertTrue(months[1]["chart"]["empty"])
        self.assertEqual(months[1]["chart"]["change_label"], "-$20.00 (-100.0%)")

    def test_slices_are_positive_rows_largest_first_and_negatives_are_left_out(self):
        records = [
            expense("a1", "20", "Food", "2026-08-10"),
            expense("s1", "30", "Food", "2026-09-10"),
            expense("s2", "-12", "Food", "2026-09-11", "Sample stall"),
            expense("s3", "2", "Groceries", "2026-09-12", "Sample market"),
            expense("s4", "8", "", "2026-09-13", "Sample stall"),
        ]

        chart = payload(records)["months"][1]["chart"]

        self.assertEqual(chart["spent"], "28.00")
        self.assertEqual(chart["change_label"], "+$8.00 (+40.0%)")
        self.assertEqual(chart["left_out"], "-12.00")
        self.assertFalse(chart["empty"])
        self.assertEqual(
            chart["slices"],
            [
                {"category": "Food", "amount": "30.00", "percent": "75.0"},
                {"category": "No category", "amount": "8.00", "percent": "20.0"},
                {"category": "Groceries", "amount": "2.00", "percent": "5.0"},
            ],
        )

    def test_slice_percent_rounds_half_up(self):
        records = [expense("s1", "15", "Food", "2026-09-10"), expense("s2", "1", "Groceries", "2026-09-11")]

        slices = payload(records)["months"][1]["chart"]["slices"]

        self.assertEqual([item["percent"] for item in slices], ["93.8", "6.3"])

    def test_only_negative_rows_draw_no_ring_but_still_report_the_left_out_amount(self):
        chart = payload([expense("s1", "-12", "Food", "2026-09-10")])["months"][1]["chart"]

        self.assertTrue(chart["empty"])
        self.assertEqual(chart["slices"], [])
        self.assertEqual(chart["left_out"], "-12.00")
        self.assertEqual(chart["spent"], "-12.00")

    def test_chart_and_table_match_the_telegram_recap(self):
        records = [
            expense("a1", "20", "Food", "2026-08-10"),
            expense("s1", "30", "Food", "2026-09-10"),
            expense("s2", "12.40", "Groceries", "2026-09-11", "Sample market"),
            row("f1", "2026-09-26", "100", "Sample Bills", transaction_type="Fixed"),
            row("i1", "2026-09-12", "50", "Income - misc", transaction_type="Income"),
        ]
        september = payload(records)["months"][1]
        period = SummaryPeriod(start=date(2026, 9, 1), end=date(2026, 9, 26), label="September 2026")

        text = format_month_recap(build_month_recap(records, period, previous_month_period(period.start)))

        self.assertEqual((september["total_expenses"], september["total_income"], september["net"]), ("142.40", "50.00", "-92.40"))
        self.assertEqual(september["chart"]["spent"], "142.40")
        self.assertEqual(september["chart"]["change_label"], "+$122.40 (+612.0%)")
        self.assertIn("Spent $142.40 · +$122.40 (+612.0%)\nIncome $50.00 · Net -$92.40", text)

    def test_a_category_that_nets_to_zero_stays_on_the_table(self):
        records = [
            expense("s1", "10", "Food", "2026-09-10", "Sample cafe"),
            expense("s2", "-10", "Food", "2026-09-11", "Sample stall"),
        ]

        september = payload(records)["months"][1]
        food = next(item for item in september["expenses"] if item["category"] == "Food")

        self.assertEqual(food["amount"], "0.00")
        self.assertEqual([tx["id"] for tx in food["transactions"]], ["s2", "s1"])
        self.assertEqual(september["chart"]["slices"], [{"category": "Food", "amount": "10.00", "percent": "100.0"}])
        self.assertEqual(september["chart"]["left_out"], "-10.00")
        self.assertEqual(september["total_expenses"], "0.00")

    def test_blank_category_is_a_month_row_that_counts_in_the_totals(self):
        records = [
            expense("s1", "30", "Food", "2026-09-10"),
            expense("s2", "12.50", "", "2026-09-11", "Sample stall"),
            expense("s3", "7.50", "  ", "2026-09-12", "Sample market"),
        ]

        september = payload(records)["months"][1]

        blank = next(item for item in september["expenses"] if item["category"] == "No category")
        self.assertEqual(blank["amount"], "20.00")
        self.assertEqual(
            [(tx["id"], tx["shop"], tx["amount"]) for tx in blank["transactions"]],
            [("s3", "Sample market", "7.50"), ("s2", "Sample stall", "12.50")],
        )
        self.assertEqual(september["total_expenses"], "50.00")
        self.assertEqual(september["net"], "-50.00")

    def test_card_usage_does_not_change_month_spent(self):
        records = [expense("s1", "30", "Food", "2026-09-10")]
        usage = [
            CardUsageRecord(
                row_number=2,
                entry_id="c1",
                timestamp="09:00:00",
                usage_date="2026-09-12",
                month="2026-09",
                logged_by="Alex",
                raw_input="claim",
                amount=Decimal("500"),
                payment_method="Sample Visa",
                description="Sample stall",
                usage_type="Claimable",
                status="Confirmed",
                payment_owner="Alex",
            )
        ]

        without = payload(records)["months"][1]
        with_usage = payload(records, usage)["months"][1]

        self.assertEqual(with_usage["chart"], without["chart"])
        self.assertEqual(with_usage["total_expenses"], "30.00")


class MonthSummaryPayloadTests(unittest.TestCase):
    def test_this_month_and_last_month_keep_their_own_income_spent_and_left_over(self):
        records = [
            row("a1", "2026-08-10", "100", "Income - misc", transaction_type="Income"),
            expense("a2", "40", "Food", "2026-08-11"),
            row("s1", "2026-09-10", "50", "Income - misc", transaction_type="Income"),
            expense("s2", "80", "Food", "2026-09-11"),
        ]

        months = payload(records)["months"]
        last_month, this_month = months[0], months[1]

        self.assertEqual(last_month["label"], "August 2026")
        self.assertEqual(
            (last_month["total_income"], last_month["total_expenses"], last_month["net"]),
            ("100.00", "40.00", "60.00"),
        )
        self.assertEqual(this_month["label"], "September 2026")
        self.assertEqual(
            (this_month["total_income"], this_month["total_expenses"], this_month["net"]),
            ("50.00", "80.00", "-30.00"),
        )
        self.assertEqual(this_month["chart"]["spent"], this_month["total_expenses"])

    def test_positive_left_over_matches_income_minus_spent(self):
        records = [
            row("s1", "2026-09-10", "90", "Income - misc", transaction_type="Income"),
            expense("s2", "25.50", "Food", "2026-09-11"),
        ]

        september = payload(records)["months"][1]

        self.assertEqual(september["total_income"], "90.00")
        self.assertEqual(september["total_expenses"], "25.50")
        self.assertEqual(september["net"], "64.50")

    def test_zero_left_over_when_income_equals_spent(self):
        records = [
            row("s1", "2026-09-10", "25", "Income - misc", transaction_type="Income"),
            expense("s2", "25", "Food", "2026-09-11"),
        ]

        september = payload(records)["months"][1]

        self.assertEqual(
            (september["total_income"], september["total_expenses"], september["net"]),
            ("25.00", "25.00", "0.00"),
        )

    def test_empty_month_totals_are_zero(self):
        months = payload([])["months"]

        for month in months:
            self.assertEqual(
                (month["total_income"], month["total_expenses"], month["net"]),
                ("0.00", "0.00", "0.00"),
            )


class Settings:
    telegram_chat_id = -100
    bot_state_sheet = "Bot State"
    raw_expenses_sheet = "Raw Expenses"
    fixed_expenses_sheet = "Fixed Expenses"
    monthly_summary_sheet = "Monthly Summary"
    card_usage_sheet = "Card Usage"
    payment_methods_sheet = "Payment Methods"
    card_limits_sheet = "Card Limits"
    me_label = "Me"
    wife_label = "My wife"
    me_telegram_ids = {111}
    wife_telegram_ids = {222}
    dashboard_public_url = DASHBOARD_URL

    def label_for_user(self, telegram_user_id):
        return {111: self.me_label, 222: self.wife_label}.get(telegram_user_id)


class Sheets:
    def __init__(self, records=None, read_error=None):
        self.records = list(records or [])
        self.read_error = read_error
        self.state: dict[str, str] = {}
        self.summary_updates = []

    def get_expense_records(self, sheet_name):
        if self.read_error is not None:
            raise self.read_error
        return list(self.records)

    def update_monthly_summary(self, sheet_name, rows):
        self.summary_updates.append(rows)

    def get_fixed_expenses(self, sheet_name):
        return []

    def get_state_value(self, sheet_name, key):
        return self.state.get(key)

    def set_state_value(self, sheet_name, key, value):
        self.state[key] = value


class LinkBot:
    def __init__(self, fail=False):
        self.sent = []
        self.fail = fail

    async def send_message(self, chat_id, text, parse_mode=None, reply_markup=None):
        if self.fail:
            raise RuntimeError("telegram down")
        self.sent.append({"chat_id": chat_id, "text": text, "parse_mode": parse_mode, "reply_markup": reply_markup})


class BotWithoutReplyMarkup:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, parse_mode=None):
        self.sent.append({"chat_id": chat_id, "text": text, "parse_mode": parse_mode})


def singapore(day: int, hour: int, minute: int) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=SINGAPORE_TZ)


NOVEMBER_ROWS = [row("n1", "2026-11-12", "80", "Food", "Sample cafe")]


def ready(sheets: Sheets) -> FinanceBot:
    finance = FinanceBot(Settings(), sheets)
    finance.dashboard_open_markup = dashboard_open_markup
    return finance


class MonthlyRecapScheduleTests(unittest.IsolatedAsyncioTestCase):
    def _bot(self, sheets: Sheets) -> FinanceBot:
        return ready(sheets)

    async def test_before_nine_on_the_first_does_not_send(self):
        sheets = Sheets(NOVEMBER_ROWS)
        telegram = LinkBot()

        await self._bot(sheets)._run_monthly_checks(telegram, singapore(1, 8, 59))

        self.assertEqual(telegram.sent, [])
        self.assertEqual(sheets.state, {})

    async def test_nine_oh_five_sends_one_html_recap_with_the_dashboard_link_and_marks_it(self):
        sheets = Sheets(NOVEMBER_ROWS)
        telegram = LinkBot()
        finance = self._bot(sheets)

        await finance._run_monthly_checks(telegram, singapore(1, 9, 5))
        await finance._run_monthly_checks(telegram, singapore(1, 9, 6))

        self.assertEqual(len(telegram.sent), 1)
        message = telegram.sent[0]
        self.assertEqual(message["chat_id"], -100)
        self.assertEqual(message["parse_mode"], "HTML")
        self.assertTrue(message["text"].startswith("November 2026\nSpent $80.00"))
        self.assertIn("Biggest purchases", message["text"])
        button = message["reply_markup"].inline_keyboard[0][0]
        self.assertEqual(button.text, "Open dashboard")
        self.assertEqual(button.url, DASHBOARD_URL)
        self.assertIsNone(button.web_app)
        self.assertEqual(sheets.state, {"final_summary_sent:2026-11": "yes"})

    async def test_a_restart_after_the_nine_am_hour_still_sends_that_day(self):
        sheets = Sheets(NOVEMBER_ROWS)
        telegram = LinkBot()

        await self._bot(sheets)._run_monthly_checks(telegram, singapore(1, 10, 5))

        self.assertEqual(len(telegram.sent), 1)
        self.assertEqual(sheets.state["final_summary_sent:2026-11"], "yes")

    async def test_a_restarted_process_does_not_send_again(self):
        sheets = Sheets(NOVEMBER_ROWS)
        telegram = LinkBot()

        await self._bot(sheets)._run_monthly_checks(telegram, singapore(1, 9, 5))
        await self._bot(sheets)._run_monthly_checks(telegram, singapore(1, 23, 59))

        self.assertEqual(len(telegram.sent), 1)

    async def test_the_second_of_the_month_does_not_send_even_without_the_marker(self):
        sheets = Sheets(NOVEMBER_ROWS)
        telegram = LinkBot()

        await self._bot(sheets)._run_monthly_checks(telegram, singapore(2, 10, 5))

        self.assertEqual(telegram.sent, [])
        self.assertEqual(sheets.state, {})

    async def test_a_telegram_failure_leaves_the_marker_unset_and_the_next_check_retries(self):
        sheets = Sheets(NOVEMBER_ROWS)
        finance = self._bot(sheets)

        with self.assertRaises(RuntimeError):
            await finance._run_monthly_checks(LinkBot(fail=True), singapore(1, 9, 5))
        self.assertEqual(sheets.state, {})

        telegram = LinkBot()
        await finance._run_monthly_checks(telegram, singapore(1, 9, 6))
        self.assertEqual(len(telegram.sent), 1)
        self.assertEqual(sheets.state, {"final_summary_sent:2026-11": "yes"})

    async def test_a_sheet_read_failure_sends_nothing_and_leaves_the_marker_unset(self):
        sheets = Sheets(NOVEMBER_ROWS, read_error=RuntimeError("sheet down"))
        telegram = LinkBot()

        with self.assertRaises(RuntimeError):
            await self._bot(sheets)._run_monthly_checks(telegram, singapore(1, 9, 5))

        self.assertEqual(telegram.sent, [])
        self.assertEqual(sheets.state, {})

    async def test_without_an_https_dashboard_address_the_recap_has_no_button(self):
        sheets = Sheets(NOVEMBER_ROWS)
        finance = self._bot(sheets)
        finance.settings.dashboard_public_url = "http://your-app.example.com"
        telegram = BotWithoutReplyMarkup()

        await finance._run_monthly_checks(telegram, singapore(1, 9, 5))

        self.assertEqual(len(telegram.sent), 1)
        self.assertEqual(telegram.sent[0]["parse_mode"], "HTML")

    async def test_no_household_chat_sends_nothing(self):
        sheets = Sheets(NOVEMBER_ROWS)
        finance = self._bot(sheets)
        finance.settings.telegram_chat_id = None
        telegram = LinkBot()

        await finance._run_monthly_checks(telegram, singapore(1, 9, 5))

        self.assertEqual(telegram.sent, [])


class FakeUser:
    id = 111


class FakeMessage:
    def __init__(self):
        self.replies = []

    async def reply_text(self, text, parse_mode=None, reply_markup=None):
        self.replies.append({"text": text, "parse_mode": parse_mode, "reply_markup": reply_markup})


class FakeUpdate:
    def __init__(self):
        self.message = FakeMessage()
        self.effective_user = FakeUser()


class SummaryReplyTests(unittest.IsolatedAsyncioTestCase):
    async def test_summary_last_month_replies_with_the_recap_and_does_not_mark_it_sent(self):
        today = datetime.now(SINGAPORE_TZ).date()
        last_month = previous_month_period(today)
        sheets = Sheets([row("n1", last_month.start.isoformat(), "80", "Food", "Sample cafe")])
        update = FakeUpdate()

        await ready(sheets)._reply_with_summary(update, "summary last month")

        reply = update.message.replies[0]
        self.assertEqual(reply["parse_mode"], "HTML")
        self.assertTrue(reply["text"].startswith(f"{last_month.label}\nSpent $80.00"))
        self.assertEqual(reply["reply_markup"].inline_keyboard[0][0].url, DASHBOARD_URL)
        self.assertEqual(sheets.state, {})

    async def test_plain_summary_stays_plain_text_without_a_button(self):
        today = datetime.now(SINGAPORE_TZ).date()
        sheets = Sheets([row("n1", today.isoformat(), "8", "Food", "Sample cafe")])
        update = FakeUpdate()

        await ready(sheets)._reply_with_summary(update, "summary")

        reply = update.message.replies[0]
        self.assertIsNone(reply["parse_mode"])
        self.assertIsNone(reply["reply_markup"])
        self.assertIn("Total Expenses: $8.00", reply["text"])
        self.assertNotIn("Biggest purchases", reply["text"])


class SpendGradientScriptTests(unittest.TestCase):
    def test_gradient_uses_raw_ratios_ends_at_one_hundred_and_cycles_eight_colours(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("node is not installed")
        script = Path(__file__).resolve().parents[1].joinpath("getrichbot", "dashboard.js").read_text(encoding="utf-8")
        start = script.index("const SPEND_COLOURS")
        drawing = "\n".join(
            [
                script[start:script.index("\n", start)],
                script[script.index("function spendColour("):script.index("\nfunction ", script.index("function spendColour("))],
                script[script.index("function spendGradient("):script.index("\nfunction ", script.index("function spendGradient("))],
            ]
        )
        program = drawing + """
        const three = spendGradient([{amount: "20.00"}, {amount: "10.00"}, {amount: "10.00"}]);
        if (three !== "conic-gradient(#1b6b45 0% 50%, #e07a2f 50% 75%, #1c2430 75% 100%)") throw new Error(three);
        const thirds = spendGradient([{amount: "1.00"}, {amount: "1.00"}, {amount: "1.00"}]);
        if (!thirds.endsWith(" 100%)")) throw new Error(thirds);
        const nine = Array.from({length: 9}, () => ({amount: "1.00"}));
        const ring = spendGradient(nine).slice("conic-gradient(".length, -1).split(", ");
        if (ring.length !== 9 || !ring[8].startsWith("#1b6b45 ")) throw new Error(ring.join("|"));
        """

        subprocess.run([node, "-e", program], check=True, capture_output=True, text=True)


class DashboardOpenMarkupTests(unittest.TestCase):
    def test_only_an_https_address_gets_a_plain_link_button(self):
        markup = dashboard_open_markup(f"  {DASHBOARD_URL}  ")

        button = markup.inline_keyboard[0][0]
        self.assertEqual((button.text, button.url, button.web_app), ("Open dashboard", DASHBOARD_URL, None))
        self.assertIsNone(dashboard_open_markup("http://your-app.example.com"))
        self.assertIsNone(dashboard_open_markup(""))
        self.assertIsNone(dashboard_open_markup(None))


if __name__ == "__main__":
    unittest.main()
