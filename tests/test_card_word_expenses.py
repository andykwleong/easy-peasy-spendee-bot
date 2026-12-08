from __future__ import annotations

import unittest
from datetime import date, datetime
from decimal import Decimal

from getrichbot.bot import SINGAPORE_TZ, FinanceBot
from getrichbot.cards import parse_payment_config
from getrichbot.categories import DEFAULT_CATEGORY_CONFIG, configure_category_config
from getrichbot import categories


class Settings:
    raw_expenses_sheet = "Raw Expenses"
    monthly_summary_sheet = "Monthly Summary"
    payment_methods_sheet = "Payment Methods"
    card_limits_sheet = "Card Limits"
    card_usage_sheet = "Card Usage"
    me_label = "Alex"
    wife_label = "Sam"
    openai_api_key = None
    openai_model = "test-model"

    def label_for_user(self, user_id):
        if user_id == 111:
            return "Alex"
        return None


class Sheets:
    def __init__(self):
        self.rows = []
        self.config = parse_payment_config(
            [
                ["Payment Method", "Owner", "Type", "Cycle Type", "Cycle Start Day", "Active"],
                ["Sample Visa", "Alex", "Credit Card", "Calendar", "1", "TRUE"],
            ],
            [["Payment Method", "Owner", "Category", "Limit Amount", "Active"]],
        )

    def get_payment_config(self, payment_methods_sheet, card_limits_sheet):
        return self.config

    def has_payment_owner_column(self, sheet_name):
        return True

    def get_expense_records(self, sheet_name):
        return []

    def get_card_usage_records(self, sheet_name):
        return []

    def append_expense(self, sheet_name, row):
        self.rows.append(row)

    def update_monthly_summary(self, sheet_name, rows):
        return None


class Message:
    def __init__(self, text):
        self.text = text
        self.message_id = 55
        self.replies = []
        self.markups = []

    async def reply_text(self, text, **kwargs):
        self.replies.append(text)
        self.markups.append(kwargs.get("reply_markup"))


class Update:
    def __init__(self, text, user_id=111):
        self.message = Message(text)
        self.effective_user = type("User", (), {"id": user_id})()
        self.effective_chat = type("Chat", (), {"id": -100})()
        self.callback_query = None


def _category_snapshot() -> dict:
    return {
        "source": categories.CONFIG_SOURCE,
        "variable_categories": list(categories.VARIABLE_CATEGORIES),
        "fixed_categories": list(categories.FIXED_CATEGORIES),
        "category_keywords": {name: list(words) for name, words in categories.CATEGORY_KEYWORDS.items()},
        "priority_keywords": [
            {"category": name, "keywords": list(words)} for name, words in categories.BILL_PRIORITY_KEYWORDS
        ],
        "shopping_keywords": list(categories.SHOPPING_KEYWORDS),
        "shopping_categories": dict(categories.SHOPPING_CATEGORIES),
        "category_aliases": dict(categories.CATEGORY_ALIASES),
    }


class CardWordExpenseTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._categories = _category_snapshot()
        configure_category_config({**DEFAULT_CATEGORY_CONFIG, "source": "test"})

    def tearDown(self):
        configure_category_config(self._categories)

    async def test_card_purchases_with_an_amount_are_expenses(self):
        year = datetime.now(SINGAPORE_TZ).year
        expected = {
            "cash card top up 100 25th nov transport": (Decimal("100"), "Transport", date(year, 11, 25)),
            "gift card 50 1 dec": (Decimal("50"), "Gifts", date(year, 12, 1)),
            "ocbc card 30 4 nov groceries": (Decimal("30"), "Groceries", date(year, 11, 4)),
            "birthday card 8 2 dec shopping": (Decimal("8"), "Shopping - Person A", date(year, 12, 2)),
            "credit card annual fee 192.6 10 nov": (Decimal("192.6"), None, date(year, 11, 10)),
            "ez link card top up 20 3 nov": (Decimal("20"), None, date(year, 11, 3)),
            "card top up 30 last month": (Decimal("30"), None, None),
        }
        self.assertEqual(year, 2026)
        for text, (amount, category, expense_date) in expected.items():
            with self.subTest(text=text):
                sheets = Sheets()
                bot = FinanceBot(Settings(), sheets)
                update = Update(text)

                await bot.handle_text(update, None)

                self.assertEqual(sheets.rows, [])
                self.assertEqual(len(update.message.replies), 1)
                self.assertNotIn("Card summary", update.message.replies[0])
                self.assertEqual(len(bot.pending), 1)
                draft = next(iter(bot.pending.values())).draft
                self.assertEqual(draft.amount, amount)
                self.assertEqual(draft.category, category)
                self.assertEqual(draft.expense_date, expense_date)
                if category:
                    self.assertIn("Which payment method?", update.message.replies[0])
                else:
                    self.assertIn("need a category", update.message.replies[0])

    async def test_card_summary_phrases_still_show_the_summary(self):
        year = datetime.now(SINGAPORE_TZ).year
        expected = {
            "card summary": "Card summary",
            "cards": "Card summary",
            "card summary nov": f"Card summary - November {year}",
            "card summary 25 nov": f"Card summary - November {year}",
            "card summary july 2026": "Card summary - July 2026",
            "my cards last month": "Card summary - Last cycle",
            "card spending": "Card summary",
        }
        for text, title in expected.items():
            with self.subTest(text=text):
                sheets = Sheets()
                bot = FinanceBot(Settings(), sheets)
                update = Update(text)

                handled = await bot.handle_plain_language_command(update)

                self.assertTrue(handled)
                self.assertEqual(bot.pending, {})
                self.assertEqual(sheets.rows, [])
                self.assertEqual(update.message.replies[0].splitlines()[0], title)
                self.assertIn("Sample Visa", update.message.replies[0])

    async def test_a_date_without_an_amount_asks_and_greetings_stay_quiet(self):
        asks = {
            "coffee 5 Nov": (
                "I found coffee on 5 Nov 2026, but the amount is missing. "
                "Send it again with the amount, for example: coffee 6 5 Nov."
            ),
            "coffee on 5 Nov": (
                "I found coffee on 5 Nov 2026, but the amount is missing. "
                "Send it again with the amount, for example: coffee 6 5 Nov."
            ),
        }
        for text, reply in asks.items():
            with self.subTest(text=text):
                bot = FinanceBot(Settings(), Sheets())
                update = Update(text)

                await bot.handle_text(update, None)

                self.assertEqual(update.message.replies, [reply])
                self.assertEqual(bot.pending, {})

        for text in ("thanks!", "hello", "5 nov"):
            with self.subTest(text=text):
                bot = FinanceBot(Settings(), Sheets())
                update = Update(text)

                await bot.handle_text(update, None)

                self.assertEqual(update.message.replies, [])
                self.assertEqual(bot.pending, {})


if __name__ == "__main__":
    unittest.main()
