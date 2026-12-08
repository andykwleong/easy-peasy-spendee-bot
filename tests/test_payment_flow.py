from __future__ import annotations

import unittest
from datetime import datetime
from decimal import Decimal

from getrichbot import categories
from getrichbot.bot import FinanceBot, PendingExpense
from getrichbot.cards import parse_payment_config
from getrichbot.categories import configure_category_config
from getrichbot.models import ExpenseDraft, ExpenseRecord


def _category_snapshot() -> dict:
    return {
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


def _with_sample_categories(base: dict) -> dict:
    variable_categories = list(base["variable_categories"])
    for category in ("Bills (Electricity)", "Shopping - Me", "Shopping - My wife"):
        if category not in variable_categories:
            variable_categories.append(category)

    category_keywords = {key: list(value) for key, value in base["category_keywords"].items()}
    food_keywords = list(category_keywords.get("Food", []))
    if "snacks" not in food_keywords:
        food_keywords.append("snacks")
    category_keywords["Food"] = food_keywords
    grocery_keywords = list(category_keywords.get("Groceries", []))
    if "ntuc" not in grocery_keywords:
        grocery_keywords.append("ntuc")
    category_keywords["Groceries"] = grocery_keywords

    shopping_keywords = list(base["shopping_keywords"])
    if "uniqlo" not in shopping_keywords:
        shopping_keywords.append("uniqlo")

    electricity_words = {"electricity", "electricity bill", "electricity bills"}
    priority_keywords = []
    for item in base["priority_keywords"]:
        kept = [word for word in item["keywords"] if word.casefold() not in electricity_words]
        if kept:
            priority_keywords.append({"category": item["category"], "keywords": kept})
    priority_keywords.insert(
        0,
        {"category": "Bills (Electricity)", "keywords": ["electricity bills", "electricity bill", "electricity"]},
    )

    category_aliases = dict(base["category_aliases"])
    category_aliases["electricity"] = "Bills (Electricity)"
    category_aliases["electricity bill"] = "Bills (Electricity)"
    category_aliases["electricity bills"] = "Bills (Electricity)"

    return {
        **base,
        "variable_categories": variable_categories,
        "category_keywords": category_keywords,
        "priority_keywords": priority_keywords,
        "shopping_keywords": shopping_keywords,
        "shopping_categories": {"me": "Shopping - Me", "wife": "Shopping - My wife"},
        "category_aliases": category_aliases,
        "source": "test",
    }


class Settings:
    raw_expenses_sheet = "Raw Expenses"
    monthly_summary_sheet = "Monthly Summary"
    payment_methods_sheet = "Payment Methods"
    card_limits_sheet = "Card Limits"
    card_usage_sheet = "Card Usage"
    me_label = "Me"
    wife_label = "My wife"
    me_card_button_label = "Andy's Cards"
    wife_card_button_label = "Wife's Cards"
    openai_api_key = None
    openai_model = "test-model"

    def label_for_user(self, telegram_user_id):
        return "Me" if telegram_user_id == 123 else "My wife" if telegram_user_id == 456 else None


class Sheets:
    def __init__(self):
        self.rows = []
        self.card_usage_rows = []
        self.config = parse_payment_config(
            [
                ["Payment Method", "Owner", "Type", "Cycle Type", "Cycle Start Day", "Active"],
                ["Citi Rewards", "Me", "Credit Card", "Calendar", "1", "TRUE"],
                ["Cash", "Me", "Cash", "Calendar", "1", "TRUE"],
                ["Wife Card", "My wife", "Credit Card", "Calendar", "1", "TRUE"],
            ],
            [["Payment Method", "Owner", "Category", "Limit Amount", "Active"]],
        )

    def get_payment_config(self, payment_methods_sheet, card_limits_sheet):
        return self.config

    def has_payment_owner_column(self, sheet_name):
        return True

    def append_expense(self, sheet_name, row):
        self.rows.append(row)

    def append_card_usage(self, sheet_name, row):
        self.card_usage_rows.append(row)

    def get_expense_records(self, sheet_name):
        return [
            ExpenseRecord(
                row_number=index + 2,
                entry_id=row.entry_id,
                timestamp=row.timestamp.strftime("%H:%M:%S"),
                expense_date=row.timestamp.strftime("%Y-%m-%d"),
                month=row.timestamp.strftime("%Y-%m"),
                logged_by=row.logged_by,
                raw_input=row.raw_input,
                amount=row.amount,
                category=row.category,
                description=row.description,
                input_type=row.input_type,
                status=row.status,
                transaction_type=row.transaction_type,
                payment_method=row.payment_method,
                payment_owner=row.payment_owner,
            )
            for index, row in enumerate(self.rows)
        ]

    def get_card_usage_records(self, sheet_name):
        return []

    def update_monthly_summary(self, sheet_name, rows):
        pass


class Message:
    def __init__(self, text):
        self.text = text
        self.message_id = 55
        self.replies = []
        self.markups = []
        self.reply_kwargs = []

    async def reply_text(self, text, **kwargs):
        self.replies.append(text)
        self.markups.append(kwargs.get("reply_markup"))
        self.reply_kwargs.append(kwargs)


class Update:
    def __init__(self, text="food 20", user_id=123):
        self.message = Message(text)
        self.effective_user = type("User", (), {"id": user_id})()
        self.effective_chat = type("Chat", (), {"id": -100})()
        self.callback_query = None


class CallbackQuery:
    def __init__(self, data):
        self.data = data
        self.message = Message("")
        self.message.chat_id = -100
        self.edited_text = None

    async def answer(self, *args, **kwargs):
        pass

    async def edit_message_reply_markup(self, **kwargs):
        pass

    async def edit_message_text(self, text, **kwargs):
        self.edited_text = text
        self.message.markups.append(kwargs.get("reply_markup"))


class CallbackUpdate(Update):
    def __init__(self, data):
        super().__init__(user_id=123)
        self.message = None
        self.callback_query = CallbackQuery(data)


class FakeButton:
    def __init__(self, text, callback_data):
        self.text = text
        self.callback_data = callback_data


class FakeMarkup:
    def __init__(self, rows):
        self.inline_keyboard = rows


class TestFinanceBot(FinanceBot):
    def _payment_method_keyboard(self, pending_id, options):
        pending = self.pending.get(pending_id)
        method_count = len(pending.payment_option_owners) if pending is not None else len(options)
        buttons = [
            FakeButton(name, callback_data=f"payment_method|{pending_id}|{index}")
            for index, name in enumerate(options)
        ]
        method_buttons = buttons[:method_count]
        rows = [method_buttons[index:index + 2] for index in range(0, len(method_buttons), 2)]
        if len(buttons) > method_count:
            rows.append(buttons[method_count:])
        return FakeMarkup(rows)


class LegacyLayoutSheets(Sheets):
    def has_payment_owner_column(self, sheet_name):
        return False


class TestPaymentFlow(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.original_config = _category_snapshot()
        configure_category_config(_with_sample_categories(self.original_config))

    def tearDown(self):
        configure_category_config(self.original_config)

    async def test_spouse_button_stays_hidden_until_payment_owner_column_exists(self):
        sheets = LegacyLayoutSheets()
        bot = TestFinanceBot(Settings(), sheets)
        update = Update()

        await bot.handle_text(update, None)

        button_names = [button.text for row in update.message.markups[0].inline_keyboard for button in row]
        self.assertEqual(button_names, ["Citi Rewards", "Cash"])

    async def test_expense_waits_for_the_sender_payment_button(self):
        sheets = Sheets()
        bot = TestFinanceBot(Settings(), sheets)
        update = Update()

        await bot.handle_text(update, None)

        self.assertEqual(sheets.rows, [])
        self.assertEqual(len(bot.pending), 1)
        self.assertIn("Which payment method?", update.message.replies[0])
        button_names = [button.text for row in update.message.markups[0].inline_keyboard for button in row]
        self.assertEqual(button_names, ["Citi Rewards", "Cash", "Wife's Cards"])

        callback_data = update.message.markups[0].inline_keyboard[0][0].callback_data
        callback_update = CallbackUpdate(callback_data)
        await bot.handle_payment_method_callback(callback_update, None)

        self.assertEqual(len(sheets.rows), 1)
        self.assertEqual(sheets.rows[0].payment_method, "Citi Rewards")
        self.assertEqual(sheets.rows[0].payment_owner, "Me")
        self.assertEqual(callback_update.callback_query.message.replies, [])
        self.assertIn("via Citi Rewards", callback_update.callback_query.edited_text)

    async def test_channel_card_asks_for_channel_before_logging(self):
        sheets = Sheets()
        sheets.config = parse_payment_config(
            [
                ["Payment Method", "Owner", "Type", "Cycle Type", "Cycle Start Day", "Active"],
                ["UOB PP (Blue)", "Me", "Credit Card", "Calendar", "1", "TRUE"],
                ["Cash", "Me", "Cash", "Calendar", "1", "TRUE"],
            ],
            [
                ["Payment Method", "Owner", "Category", "Payment Channel", "Limit Amount", "Active"],
                ["UOB PP (Blue)", "Me", "All", "PayWave", "600", "TRUE"],
                ["UOB PP (Blue)", "Me", "All", "Online", "600", "TRUE"],
            ],
        )
        bot = TestFinanceBot(Settings(), sheets)
        update = Update("food 20")

        await bot.handle_text(update, None)
        card_data = update.message.markups[0].inline_keyboard[0][0].callback_data
        callback_update = CallbackUpdate(card_data)
        await bot.handle_payment_method_callback(callback_update, None)

        self.assertEqual(sheets.rows, [])
        self.assertIn("Which payment channel?", callback_update.callback_query.edited_text)
        channel_markup = callback_update.callback_query.message.markups[-1]
        channel_names = [button.text for row in channel_markup.inline_keyboard for button in row]
        self.assertEqual(channel_names, ["PayWave", "Online"])

        callback_update.callback_query.data = channel_markup.inline_keyboard[0][1].callback_data
        await bot.handle_payment_channel_callback(callback_update, None)

        self.assertEqual(len(sheets.rows), 1)
        self.assertEqual(sheets.rows[0].payment_method, "UOB PP (Blue)")
        self.assertEqual(sheets.rows[0].payment_owner, "Me")
        self.assertEqual(sheets.rows[0].payment_channel, "Online")
        self.assertIn("via UOB PP (Blue) (Online)", callback_update.callback_query.edited_text)

    async def test_category_reply_only_shows_payment_selection_for_text_pending(self):
        sheets = Sheets()
        bot = TestFinanceBot(Settings(), sheets)
        update = Update("Food")
        bot.pending = {
            "abc123": PendingExpense(
                ExpenseDraft("50 cleaning deposit 28 july", Decimal("50"), None, "cleaning deposit", 0.4),
                "Me", -100, 55, datetime.now(), "category", input_type="Text",
            )
        }

        handled = await bot.handle_pending_update(update)

        self.assertTrue(handled)
        self.assertEqual(sheets.rows, [])
        self.assertEqual(len(update.message.replies), 1)
        self.assertIn("Which payment method?", update.message.replies[0])
        self.assertNotIn("Updated pending category", update.message.replies[0])
        self.assertEqual(bot.pending["abc123"].draft.category, "Food")

    async def test_card_summary_is_sent_without_a_quote(self):
        sheets = Sheets()
        bot = TestFinanceBot(Settings(), sheets)
        update = Update("card summary")

        await bot._reply_with_card_summary(update)

        self.assertEqual(update.message.replies[0], "Card summary\n\nUncapped:\n\nCiti Rewards - $0.00")
        self.assertFalse(update.message.reply_kwargs[0]["do_quote"])

    async def test_card_limits_phrases_show_card_summary(self):
        phrases = [
            "card limits",
            "cards limits",
            "my card limits",
            "credit card limits",
            "credit cards summary",
        ]
        for phrase in phrases:
            with self.subTest(phrase=phrase):
                sheets = Sheets()
                bot = TestFinanceBot(Settings(), sheets)
                update = Update(phrase)

                handled = await bot.handle_plain_language_command(update)

                self.assertTrue(handled)
                self.assertEqual(update.message.replies[0], "Card summary\n\nUncapped:\n\nCiti Rewards - $0.00")
                self.assertFalse(update.message.reply_kwargs[0]["do_quote"])

    async def test_card_summary_last_month_uses_previous_cycle_title(self):
        sheets = Sheets()
        bot = TestFinanceBot(Settings(), sheets)
        update = Update("cards last month")

        handled = await bot.handle_plain_language_command(update)

        self.assertTrue(handled)
        self.assertEqual(update.message.replies[0], "Card summary - Last cycle\n\nUncapped:\n\nCiti Rewards - $0.00")
        self.assertFalse(update.message.reply_kwargs[0]["do_quote"])

    async def test_card_summary_named_month_is_handled(self):
        sheets = Sheets()
        bot = TestFinanceBot(Settings(), sheets)
        update = Update("card summary july 2026")

        handled = await bot.handle_plain_language_command(update)

        self.assertTrue(handled)
        self.assertEqual(update.message.replies[0], "Card summary - July 2026\n\nUncapped:\n\nCiti Rewards - $0.00")

    async def test_claimable_card_usage_waits_for_payment_and_skips_expenses(self):
        sheets = Sheets()
        bot = TestFinanceBot(Settings(), sheets)
        update = Update("doctor claim 120")

        await bot.handle_text(update, None)

        self.assertEqual(sheets.rows, [])
        self.assertEqual(sheets.card_usage_rows, [])
        self.assertIn("card usage only", update.message.replies[0])
        button_names = [button.text for row in update.message.markups[0].inline_keyboard for button in row]
        self.assertEqual(button_names, ["Citi Rewards", "Cash", "Wife's Cards"])

        callback_data = update.message.markups[0].inline_keyboard[0][0].callback_data
        callback_update = CallbackUpdate(callback_data)
        await bot.handle_payment_method_callback(callback_update, None)

        self.assertEqual(sheets.rows, [])
        self.assertEqual(len(sheets.card_usage_rows), 1)
        self.assertEqual(sheets.card_usage_rows[0].amount, Decimal("120"))
        self.assertEqual(sheets.card_usage_rows[0].payment_method, "Citi Rewards")
        self.assertEqual(sheets.card_usage_rows[0].payment_owner, "Me")
        self.assertEqual(sheets.card_usage_rows[0].usage_type, "Claimable")
        self.assertIn("card limit only, not added to expenses", callback_update.callback_query.edited_text)

    async def test_confirmed_screenshot_batch_asks_for_cards_before_logging(self):
        sheets = Sheets()
        bot = TestFinanceBot(Settings(), sheets)
        update = Update("confirm all")
        bot.latest_pending_batch[(-100, 123)] = "photo01"
        bot.pending = {
            "first01": PendingExpense(
                ExpenseDraft("photo", Decimal("20"), "Food", "dinner", 0.95),
                "Me", -100, 55, datetime.now(), "screenshot", "photo01", input_type="Screenshot",
            ),
            "second1": PendingExpense(
                ExpenseDraft("photo", Decimal("30"), "Groceries", "ntuc", 0.95),
                "Me", -100, 55, datetime.now(), "screenshot", "photo01", input_type="Screenshot",
            ),
        }

        await bot.handle_pending_update(update)

        self.assertEqual(sheets.rows, [])
        self.assertEqual(len(bot.pending_payment_batches[(-100, 123)].pending_ids), 2)
        self.assertIn("Payment method for 1 of 2", update.message.replies[0])

    async def test_sender_can_switch_to_spouse_card_without_changing_category_owner(self):
        sheets = Sheets()
        bot = TestFinanceBot(Settings(), sheets)
        update = Update("shopping 80", user_id=456)

        await bot.handle_text(update, None)

        button_names = [button.text for row in update.message.markups[0].inline_keyboard for button in row]
        self.assertEqual(button_names, ["Wife Card", "Andy's Cards"])
        self.assertEqual(
            [[button.text for button in row] for row in update.message.markups[0].inline_keyboard],
            [["Wife Card"], ["Andy's Cards"]],
        )

        switch_data = update.message.markups[0].inline_keyboard[-1][0].callback_data
        callback_update = CallbackUpdate(switch_data)
        callback_update.effective_user = type("User", (), {"id": 456})()
        await bot.handle_payment_method_callback(callback_update, None)

        switched_markup = callback_update.callback_query.message.markups[-1]
        switched_names = [button.text for row in switched_markup.inline_keyboard for button in row]
        self.assertEqual(switched_names, ["Citi Rewards", "Wife's Cards"])
        self.assertEqual(callback_update.callback_query.message.replies, [])

        card_data = switched_markup.inline_keyboard[0][0].callback_data
        callback_update.callback_query.data = card_data
        await bot.handle_payment_method_callback(callback_update, None)

        self.assertEqual(len(sheets.rows), 1)
        self.assertEqual(sheets.rows[0].logged_by, "My wife")
        self.assertEqual(sheets.rows[0].category, "Shopping - My wife")
        self.assertEqual(sheets.rows[0].payment_owner, "Me")
        self.assertEqual(sheets.rows[0].payment_method, "Citi Rewards")

    async def test_typed_entry_matching_an_earlier_row_is_still_held(self):
        sheets = Sheets()
        bot = TestFinanceBot(Settings(), sheets)
        update = Update("food 20")

        await bot.handle_text(update, None)
        callback_data = update.message.markups[0].inline_keyboard[0][0].callback_data
        await bot.handle_payment_method_callback(CallbackUpdate(callback_data), None)
        self.assertEqual(len(sheets.rows), 1)
        bot.recent_logged.clear()

        again = Update("food 20")
        await bot.handle_text(again, None)
        again_data = again.message.markups[0].inline_keyboard[0][0].callback_data
        held = CallbackUpdate(again_data)
        await bot.handle_payment_method_callback(held, None)

        self.assertEqual(len(sheets.rows), 1)
        self.assertIn("Possible duplicate found:", held.callback_query.message.replies[-1])
