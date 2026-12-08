from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
import unittest
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlencode

from getrichbot import categories
from getrichbot.bot import FinanceBot
from getrichbot.cards import parse_payment_config
from getrichbot.categories import DEFAULT_CATEGORY_CONFIG, configure_category_config
from getrichbot.dashboard_http import DashboardApp, DashboardContext
from getrichbot.models import ExpenseRecord
from getrichbot.row_edits import record_for_message_id

TOKEN = "test-bot-token"
NOW = int(time.time())


def sign_webapp(user_id: int) -> str:
    user = json.dumps({"id": user_id, "first_name": "Alex"}, separators=(",", ":"))
    fields = {"auth_date": str(NOW), "user": user}
    data_check = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
    digest = hmac.new(secret, data_check.encode(), hashlib.sha256).hexdigest()
    return urlencode({**fields, "hash": digest})


class Settings:
    raw_expenses_sheet = "Raw Expenses"
    monthly_summary_sheet = "Monthly Summary"
    payment_methods_sheet = "Payment Methods"
    card_limits_sheet = "Card Limits"
    card_usage_sheet = "Card Usage"
    bot_state_sheet = "Bot State"
    category_keywords_sheet = "Category Keywords"
    me_label = "Alex"
    wife_label = "Sam"
    openai_api_key = None
    openai_model = "test-model"
    telegram_chat_id = -100

    def label_for_user(self, user_id):
        if user_id == 111:
            return "Alex"
        if user_id == 222:
            return "Sam"
        return None


class Sheets:
    def __init__(self, records=None):
        self.rows = []
        self.records = list(records or [])
        self.updates = []
        self.keywords = []
        self.summary = None
        self.state = {}
        self.config = parse_payment_config(
            [
                ["Payment Method", "Owner", "Type", "Cycle Type", "Cycle Start Day", "Active"],
                ["Sample Visa", "Alex", "Credit Card", "Calendar", "1", "TRUE"],
            ],
            [
                ["Payment Method", "Owner", "Category", "Payment Channel", "Limit Amount", "Active"],
                ["Sample Visa", "Alex", "All", "All", "100", "TRUE"],
            ],
        )

    def get_payment_config(self, payment_methods_sheet, card_limits_sheet):
        return self.config

    def get_expense_records(self, sheet_name, timeout_seconds=None):
        return list(self.records)

    def get_card_usage_records(self, sheet_name):
        return []

    def append_expense(self, sheet_name, row):
        self.rows.append(row)

    def update_expense_record(self, sheet_name, row_number, **updates):
        self.updates.append({"row_number": row_number, **updates})
        for index, record in enumerate(self.records):
            if record.row_number == row_number:
                self.records[index] = replace(record, **updates)

    def update_monthly_summary(self, sheet_name, rows, timeout_seconds=None):
        self.summary = rows

    def get_state_value(self, sheet_name, key):
        return self.state.get(key, "")

    def set_state_value(self, sheet_name, key, value):
        self.state[key] = value

    def upsert_category_keyword(self, sheet_name, keyword, category):
        self.keywords.append((keyword, category))

    def deactivate_category_keyword(self, sheet_name, keyword):
        self.keywords.append((keyword, "off"))


def labels(user_id: int):
    return Settings().label_for_user(user_id)


def app_for(sheets: Sheets | None = None) -> tuple[DashboardApp, Sheets, FinanceBot]:
    sheets = sheets or Sheets()
    bot = FinanceBot(Settings(), sheets)
    context = DashboardContext(
        bot_token=TOKEN,
        allowed_user_ids={111, 222},
        label_for_user=labels,
        raw_sheet="Raw Expenses",
        card_usage_sheet="Card Usage",
        payment_methods_sheet="Payment Methods",
        card_limits_sheet="Card Limits",
        sheets=sheets,
        today=lambda: date(2026, 9, 26),
    )
    app = DashboardApp(context)
    app.attach_expense_bot(bot)
    return app, sheets, bot


def post(app: DashboardApp, user_id: int | None, payload: dict):
    headers = {}
    if user_id is not None:
        headers["X-Telegram-Init-Data"] = sign_webapp(user_id)
    status, _, body = app.handle(
        "POST",
        "/api/dashboard/expense",
        headers,
        json.dumps(payload).encode(),
        secure=False,
    )
    return status, json.loads(body.decode())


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


class DashboardExpenseTests(unittest.TestCase):
    def setUp(self):
        self._categories = _category_snapshot()
        configure_category_config({**DEFAULT_CATEGORY_CONFIG, "source": "test"})

    def tearDown(self):
        configure_category_config(self._categories)

    def test_text_asks_for_payment_and_the_button_writes_the_row(self):
        app, sheets, _bot = app_for()

        status, body = post(app, 111, {"text": "lunch 23.40"})

        self.assertEqual(status, 200)
        self.assertEqual(sheets.rows, [])
        self.assertIn("Which payment method?", body["replies"][0]["text"])
        buttons = body["replies"][0]["buttons"]
        self.assertEqual([button["label"] for button in buttons], ["Sample Visa"])

        chosen = post(app, 111, {"callback": buttons[0]["callback"]})

        self.assertEqual(chosen[0], 200)
        self.assertEqual(len(sheets.rows), 1)
        row = sheets.rows[0]
        self.assertEqual(row.amount, Decimal("23.40"))
        self.assertEqual(row.category, "Food")
        self.assertEqual(row.description, "lunch")
        self.assertEqual(row.logged_by, "Alex")
        self.assertEqual(row.payment_method, "Sample Visa")
        self.assertEqual(row.payment_owner, "Alex")
        self.assertEqual(row.telegram_chat_id, 111)
        self.assertNotEqual(row.telegram_chat_id, Settings.telegram_chat_id)
        self.assertIn("Logged $23.40", chosen[1]["replies"][0]["text"])

    def test_payment_question_stays_on_the_page_and_the_saved_line_goes_to_the_group(self):
        app, sheets, bot = app_for()
        sent = []

        async def notify(text):
            sent.append(text)
            return 77

        bot.group_notifier = notify

        status, body = post(app, 111, {"text": "lunch 23.40"})

        self.assertEqual(status, 200)
        self.assertIn("Which payment method?", body["replies"][0]["text"])
        self.assertEqual(sent, [])
        self.assertEqual(sheets.rows, [])
        self.assertEqual(sheets.state, {})

        chosen = post(app, 111, {"callback": body["replies"][0]["buttons"][0]["callback"]})

        self.assertEqual(chosen[0], 200)
        self.assertEqual(len(sheets.rows), 1)
        self.assertIn("Logged $23.40", chosen[1]["replies"][0]["text"])
        self.assertEqual(sent, [chosen[1]["replies"][0]["text"]])
        self.assertNotIn("Which payment method?", "\n".join(sent))
        entry_id = sheets.rows[0].entry_id
        self.assertEqual(sheets.state, {f"group_post:{entry_id}": "Message sent"})
        self.assertNotIn("23.40", " ".join(sheets.state.values()))
        self.assertNotIn("Sample Visa", " ".join(sheets.state.values()))

    def test_a_group_post_that_fails_twice_is_marked_message_fail_and_the_row_stays(self):
        app, sheets, bot = app_for()
        sent = []

        async def notify(text):
            sent.append(text)
            raise RuntimeError("telegram down")

        bot.group_notifier = notify
        _status, body = post(app, 111, {"text": "lunch 23.40"})
        chosen = post(app, 111, {"callback": body["replies"][0]["buttons"][0]["callback"]})

        self.assertEqual(len(sheets.rows), 1)
        self.assertIn("Logged $23.40", chosen[1]["replies"][0]["text"])
        self.assertEqual(len(sent), 2)
        self.assertEqual(sent[0], sent[1])
        self.assertTrue(sent[0].startswith("Logged $23.40"))
        entry_id = sheets.rows[0].entry_id
        self.assertEqual(sheets.state, {f"group_post:{entry_id}": "message fail"})

    def test_someone_else_cannot_choose_the_payment_method(self):
        app, sheets, _bot = app_for()
        _status, body = post(app, 111, {"text": "lunch 23.40"})
        callback = body["replies"][0]["buttons"][0]["callback"]

        status, reply = post(app, 222, {"callback": callback})

        self.assertEqual(status, 200)
        self.assertEqual(sheets.rows, [])
        self.assertIn("Only the person who submitted", reply["replies"][0]["text"])

    def test_a_locked_visit_does_not_write(self):
        app, sheets, _bot = app_for()

        status, body = post(app, None, {"text": "lunch 23.40"})

        self.assertEqual(status, 401)
        self.assertEqual(body["error"], "locked")
        self.assertEqual(sheets.rows, [])

    def test_a_command_stays_out_of_the_expense_handler(self):
        app, sheets, _bot = app_for()

        status, body = post(app, 111, {"text": "/undo"})

        self.assertEqual(status, 200)
        self.assertIn("Send commands in Telegram", body["replies"][0]["text"])
        self.assertEqual(sheets.rows, [])

    def test_income_category_button_uses_the_same_handler(self):
        app, sheets, _bot = app_for()

        status, body = post(app, 111, {"text": "income 100"})

        self.assertEqual(status, 200)
        self.assertEqual(sheets.rows, [])
        labels = [button["label"] for button in body["replies"][0]["buttons"]]
        self.assertIn("Income - Misc", labels)
        chosen = next(button for button in body["replies"][0]["buttons"] if button["label"] == "Income - Misc")

        status, reply = post(app, 111, {"callback": chosen["callback"]})

        self.assertEqual(status, 200)
        self.assertEqual(len(sheets.rows), 1)
        self.assertEqual(sheets.rows[0].category, "Income - Misc")
        self.assertEqual(sheets.rows[0].transaction_type, "Income")
        self.assertEqual(sheets.rows[0].payment_method, "")
        self.assertIn("Logged income", reply["replies"][0]["text"])

    def test_the_page_offers_the_expense_box(self):
        app, _sheets, _bot = app_for()

        status, _, payload = app.handle("GET", "/dashboard.js", {}, b"", secure=False)

        self.assertEqual(status, 200)
        script = payload.decode()
        self.assertIn('aria-label", "Expense text"', script)
        self.assertIn('aria-label", "Send expense"', script)
        self.assertIn("Add an expense", script)

    def test_bare_category_saves_the_waiting_dashboard_expense(self):
        email = _email_row()
        app, sheets, _bot = _linked_app(email)

        asked = post(app, 111, {"text": "zxqv 12"})
        filled = post(app, 111, {"text": "Food"})

        self.assertEqual(asked[0], 200)
        self.assertIn("need a category", asked[1]["replies"][0]["text"])
        self.assertEqual(filled[0], 200)
        self.assertIn("Which payment method?", filled[1]["replies"][0]["text"])
        self.assertEqual(sheets.rows, [])
        self.assertEqual(sheets.updates, [])
        self.assertEqual(sheets.keywords, [])
        self.assertEqual(sheets.records[0].category, "")

        chosen = post(app, 111, {"callback": filled[1]["replies"][0]["buttons"][0]["callback"]})

        self.assertEqual(chosen[0], 200)
        self.assertEqual(len(sheets.rows), 1)
        row = sheets.rows[0]
        self.assertEqual(row.category, "Food")
        self.assertEqual(row.amount, Decimal("12.00"))
        self.assertEqual(sheets.records[0].category, "")
        self.assertEqual(sheets.updates, [])
        self.assertEqual(sheets.keywords, [])
        self.assertEqual(row.telegram_message_id, "dashboard:1")
        shadow = replace(email, row_number=9, entry_id="dash01", telegram_message_id=row.telegram_message_id)
        self.assertIsNone(record_for_message_id([email, shadow], "1"))
        self.assertEqual(record_for_message_id([email, shadow], "9001").entry_id, email.entry_id)

    def test_bare_category_with_nothing_pending_changes_nothing(self):
        email = _email_row()
        app, sheets, _bot = _linked_app(email)

        status, body = post(app, 111, {"text": "Food"})

        self.assertEqual(status, 200)
        self.assertEqual(
            [reply["text"] for reply in body["replies"]],
            ["Nothing is waiting for a category. To change a saved expense, use Fix tagging."],
        )
        self.assertEqual(sheets.rows, [])
        self.assertEqual(sheets.updates, [])
        self.assertEqual(sheets.keywords, [])
        self.assertEqual(sheets.records[0].category, "")
        self.assertEqual(sheets.state["last_bot_message_id"], "9001")

    def test_a_dated_message_without_an_amount_asks_instead_of_staying_quiet(self):
        app, sheets, _bot = app_for()

        status, body = post(app, 111, {"text": "coffee 5 Nov"})

        self.assertEqual(status, 200)
        self.assertEqual(sheets.rows, [])
        self.assertEqual(
            body["replies"][0]["text"],
            "I found coffee on 5 Nov 2026, but the amount is missing. "
            "Send it again with the amount, for example: coffee 6 5 Nov.",
        )

        for quiet in ("thanks!", "hello", "5 nov"):
            status, body = post(app, 111, {"text": quiet})
            self.assertEqual(status, 200)
            self.assertEqual(body["replies"], [], quiet)

    def test_enter_send_refreshes_the_list_while_the_box_is_focused(self):
        script = Path(__file__).resolve().parents[1].joinpath("getrichbot", "dashboard.js").read_text(encoding="utf-8")
        send = script.split("async function sendExpense", 1)[1].split("function expenseErrorText", 1)[0]
        watch = script.split("async function runWatch", 1)[1].split("function pageIsReady", 1)[0]
        guard = script.split("async function applyDashboardLoad", 1)[1].split("async function loginWithWidget", 1)[0]

        self.assertIn("loadDashboard({ quiet: true, force: true })", send)
        self.assertIn("restoreExpenseFocus(true, 0)", send)
        self.assertNotIn("loadDashboard({ quiet: true })", send)
        self.assertIn("loadDashboard({ quiet: true })", watch)
        self.assertNotIn("force: true", watch)
        self.assertIn("if (quiet && !force && !pageIsReady()) return false;", guard)
        self.assertIn('active.tagName !== "INPUT"', script)

    def test_bare_category_saves_the_waiting_telegram_expense(self):
        email = _email_row()
        _app, sheets, bot = _linked_app(email)

        asked = asyncio.run(_send(bot, "zxqv 12", 42))
        filled = asyncio.run(_send(bot, "Food", 43))

        self.assertIn("need a category", asked.message.replies[0][0])
        self.assertIn("Which payment method?", filled.message.replies[0][0])
        self.assertEqual(sheets.rows, [])
        self.assertEqual(sheets.records[0].category, "")

        saved = asyncio.run(_choose_payment(bot, filled.message.replies[0][1]))

        self.assertEqual(len(sheets.rows), 1)
        self.assertEqual(sheets.rows[0].category, "Food")
        self.assertEqual(sheets.rows[0].amount, Decimal("12.00"))
        self.assertEqual(sheets.rows[0].telegram_message_id, 42)
        self.assertEqual(sheets.records[0].category, "")
        self.assertEqual(sheets.updates, [])
        self.assertEqual(sheets.keywords, [])
        self.assertIn("Logged $12.00", saved.replies[0][0])

    def test_quoting_food_still_updates_the_email_row(self):
        email = _email_row()
        _app, sheets, bot = _linked_app(email)
        notice = _Reply(9001, "Logged $40.00 at Sample Shop - 8 October 2026 [eml111]\nCategory is missing. Reply to this message with the category.")

        update = asyncio.run(_send(bot, "Food", 44, reply=notice))

        self.assertEqual(sheets.rows, [])
        self.assertEqual(len(sheets.updates), 1)
        self.assertEqual(sheets.records[0].category, "Food")
        self.assertEqual(sheets.records[0].entry_id, "eml111")
        self.assertEqual(sheets.keywords, [("sample shop", "Food")])
        self.assertIn("[eml111]", update.message.replies[0][0])
        self.assertIn("Food", update.message.replies[0][0])

    def test_dashboard_change_category_names_the_latest_row(self):
        email = _email_row()
        later = _later_row()
        app, sheets, _bot = _linked_app(email, later)

        status, body = post(app, 111, {"text": "change category to Food"})

        self.assertEqual(status, 200)
        self.assertEqual(
            body["replies"][0]["text"],
            "Updated $8.50 to Food - 21 October 2026 [new222]",
        )
        self.assertEqual(sheets.records[0].category, "")
        self.assertEqual(sheets.records[1].category, "Food")
        self.assertEqual(sheets.rows, [])
        self.assertEqual(sheets.keywords, [])

    def test_dashboard_box_entry_matching_an_earlier_row_is_still_held(self):
        app, sheets, bot = app_for()
        status, body = post(app, 111, {"text": "lunch 23.40"})
        self.assertEqual(status, 200)
        chosen = post(app, 111, {"callback": body["replies"][0]["buttons"][0]["callback"]})
        self.assertEqual(chosen[0], 200)
        self.assertEqual(len(sheets.rows), 1)
        row = sheets.rows[0]
        sheets.records.append(
            ExpenseRecord(
                row_number=2,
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
        )
        bot.recent_logged.clear()

        again_status, again = post(app, 111, {"text": "lunch 23.40"})
        self.assertEqual(again_status, 200)
        held = post(app, 111, {"callback": again["replies"][0]["buttons"][0]["callback"]})

        self.assertEqual(held[0], 200)
        self.assertEqual(len(sheets.rows), 1)
        self.assertIn("Possible duplicate found:", held[1]["replies"][0]["text"])


def _email_row() -> ExpenseRecord:
    return ExpenseRecord(
        row_number=4,
        entry_id="eml111",
        timestamp="09:00:00",
        expense_date="2026-10-08",
        month="2026-10",
        logged_by="Alex",
        raw_input="email: Sample Shop",
        amount=Decimal("40.00"),
        category="",
        description="Sample Shop",
        input_type="Email",
        status="Confirmed",
        payment_method="Sample Visa",
        telegram_message_id="9001",
    )


def _later_row() -> ExpenseRecord:
    return ExpenseRecord(
        row_number=8,
        entry_id="new222",
        timestamp="18:30:00",
        expense_date="2026-10-21",
        month="2026-10",
        logged_by="Alex",
        raw_input="market 8.50",
        amount=Decimal("8.50"),
        category="Groceries",
        description="Sample Market",
        input_type="Text",
        status="Confirmed",
        payment_method="Sample Visa",
        telegram_message_id="8002",
    )


def _linked_app(*records: ExpenseRecord):
    sheets = Sheets(records)
    sheets.state["last_bot_message_id"] = "9001"
    return app_for(sheets)


class _Actor:
    def __init__(self, actor_id: int):
        self.id = actor_id


class _Reply:
    def __init__(self, message_id: int, text: str):
        self.message_id = message_id
        self.text = text
        self.caption = None


class _TelegramMessage:
    def __init__(self, text: str, message_id: int, chat_id: int, reply=None):
        self.text = text
        self.message_id = message_id
        self.chat_id = chat_id
        self.reply_to_message = reply
        self.replies = []

    async def reply_text(self, text: str, **kwargs):
        self.replies.append((text, kwargs.get("reply_markup")))

    async def edit_message_text(self, text: str, **kwargs):
        await self.reply_text(text, **kwargs)

    async def edit_message_reply_markup(self, **kwargs):
        return None


class _Query:
    def __init__(self, data: str, message: _TelegramMessage):
        self.data = data
        self.message = message

    async def answer(self, text: str | None = None, **kwargs):
        return None

    async def edit_message_text(self, text: str, **kwargs):
        await self.message.edit_message_text(text, **kwargs)

    async def edit_message_reply_markup(self, **kwargs):
        await self.message.edit_message_reply_markup(**kwargs)


class _TelegramUpdate:
    def __init__(self, text: str, message_id: int, reply=None):
        self.effective_user = _Actor(111)
        self.effective_chat = _Actor(-100)
        self.message = _TelegramMessage(text, message_id, -100, reply)
        self.callback_query = None


async def _send(bot: FinanceBot, text: str, message_id: int, reply=None) -> _TelegramUpdate:
    update = _TelegramUpdate(text, message_id, reply)
    await bot.handle_text(update, None)
    return update


async def _choose_payment(bot: FinanceBot, markup) -> _TelegramMessage:
    button = markup.inline_keyboard[0][0]
    message = _TelegramMessage("", 45, -100)
    update = _TelegramUpdate("", 45)
    update.message = None
    update.callback_query = _Query(button.callback_data, message)
    await bot.handle_payment_method_callback(update, None)
    return message
