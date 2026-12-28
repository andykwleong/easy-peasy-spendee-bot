from __future__ import annotations

import asyncio
import calendar
import html
import logging
import traceback
import re
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from datetime import time
from datetime import datetime
from datetime import date
from datetime import timedelta
from time import perf_counter
from zoneinfo import ZoneInfo

from getrichbot.categories import ALL_CATEGORIES, CATEGORY_ALIASES, FIXED_CATEGORIES, VARIABLE_CATEGORIES, category_config_status, configure_category_config
from getrichbot.config import Settings
from getrichbot.email_mail import LAST_BOT_MESSAGE_KEY
from getrichbot.email_mail import MIXED_SHOP_ASK
from getrichbot.email_mail import email_logged_text
from getrichbot.email_mail import entry_id_in_text
from getrichbot.email_mail import logged_notice_entry_id
from getrichbot.fx import estimate_sentence
from getrichbot.fx import price_drafts
from getrichbot.fx import rewrite_yen_sign
from getrichbot.gmail_watch import WriteOutcome, attach_email, is_email_command
from getrichbot.group_post import MESSAGE_FAIL, MESSAGE_SENT, deliver_group_post, group_post_key, logged_row_ids, one_attempt
from getrichbot.shop_category import SHOP_CATEGORY_CALLBACK
from getrichbot.shop_category import apply_email_shop_correction
from getrichbot.shop_category import record_shop_category_choice
from getrichbot.shop_category import resolve_shop_category_reply
from getrichbot.shop_category import resolve_shop_category_tap
from getrichbot.shop_category import shop_category_callback
from getrichbot.shop_category import shop_choice_state_key
from getrichbot.shop_category import shop_choices_from_state
from getrichbot.cards import (
    CardWarningKind,
    PaymentConfig,
    build_card_summary,
    card_limit_opened_key,
    card_use_note_key,
    card_use_warning,
    format_card_limit_warning,
    format_card_summary,
)
from getrichbot.image_utils import prepare_image_for_vision
from getrichbot.logging_utils import configure_logging
from getrichbot.models import CardUsageRecord, CardUsageRow, ExpenseDraft, ExpenseRecord, ExpenseRow
from getrichbot.parser import (
    _extract_expense_date,
    categorize_description,
    extract_date_phrase,
    extract_standalone_date,
    parse_expense,
    parse_expenses,
)
from getrichbot.row_edits import category_for_linked_message, expense_kind, format_saved_row, match_category, parse_immediate_edit, plan_edit, record_for_message_id, row_for_immediate_correction
from getrichbot.sheet_changes import SheetChanges
from getrichbot.sheets import SheetsClient
from getrichbot.eval_log import EVAL_LOG_SHEET
from getrichbot.eval_log import remember_category_choice
from getrichbot.startup import load_category_config_from_sheets
from getrichbot.startup import start_page_and_mail
from getrichbot.summary import (
    build_category_breakdown,
    build_month_recap,
    build_personal_expense_history,
    build_spending_summary,
    category_breakdown_clarification,
    expense_history_clarification,
    format_category_breakdown,
    format_month_recap,
    format_personal_expense_history,
    format_spending_summary,
    looks_like_category_breakdown_request,
    looks_like_expense_history_request,
    parse_category_breakdown_request,
    parse_expense_history_period,
    parse_summary_period,
    previous_month_period,
)
from getrichbot.summary import build_monthly_summary_table

LOGGER = logging.getLogger(__name__)
SINGAPORE_TZ = ZoneInfo("Asia/Singapore")
RECENT_DUPLICATE_WINDOW = timedelta(minutes=1)
INCOME_CATEGORY_CALLBACK = "income_category"
PAYMENT_METHOD_CALLBACK = "payment_method"
PAYMENT_CHANNEL_CALLBACK = "payment_channel"
PAYMENT_CONFIG_CACHE_WINDOW = timedelta(minutes=1)
REFRESH_PAYMENT_COMMANDS = ("refreshpayments", "refreshpayment")
DUPLICATE_NOT_LOGGED_TEXT = "The new row was not logged."
HELP_TEXT = """Send expenses naturally:
dinner 60
ntuc 82.30
food 60 yesterday
income 15 June 2026 15020.33

Multiple entries:
19th May
Food 60
groceries 50
personal care 20

Useful commands:
/help - show this guide
/whoami - show your Telegram ID
/pending - show items needing review
/categories or /category - show categories
/refreshcategories - reload categories from Google Sheets
/refreshpayments or /refreshpayment - reload payment methods and card limits from Google Sheets
/summary - show this month's checkpoint
/cards or /cardlimits - show your card spending against current limits
/cards last month - show the previous card cycle
/cards July 2026 - show the card cycle containing that month
/fixed - preview fixed expenses
/confirmfixed - review fixed expenses
/undo - delete your latest logged expense
/dashboard - open the private household dashboard
pause email - stop reading new bank mail
resume email - start reading new bank mail again

Payment methods:
Choose one of your methods, or use the partner-card button to choose one of their credit cards.
The expense category and Logged By still follow the person who submitted the expense.
Cards with channel-specific limits will ask for Online, PayWave, or the configured channel after card selection.

Plain replies also work:
confirm abc123 as Food
confirm abc123
delete last
undo last
delete e1a2b3
change to Travel
change amount to 23.20
change card to Sample Visa
change channel to Online

Screenshots and voice notes work too when OpenAI is configured. I will ask before logging them.
"""


@dataclass
class PendingExpense:
    draft: ExpenseDraft
    logged_by: str
    chat_id: int
    message_id: int
    created_at: datetime
    reason: str
    batch_id: str | None = None
    category_options: tuple[str, ...] = ()
    input_type: str = "Text"
    payment_options: tuple[str, ...] = ()
    payment_option_owners: tuple[str, ...] = ()
    payment_view_owner: str | None = None
    selected_payment_method: str = ""
    selected_payment_owner: str = ""
    payment_channel_options: tuple[str, ...] = ()


@dataclass(frozen=True)
class CardSummaryRequest:
    reference_date: date
    cycle_offset: int
    title: str = "Card summary"


@dataclass
class PendingDelete:
    record: ExpenseRecord
    chat_id: int
    requested_by_user_id: int
    created_at: datetime
    logged_by_restriction: str | None = None


@dataclass
class PendingDuplicate:
    row: ExpenseRow
    existing_record: ExpenseRecord
    chat_id: int
    requested_by_user_id: int
    created_at: datetime
    pending_id: str | None = None


@dataclass
class RecentLoggedExpense:
    row: ExpenseRow
    logged_at: datetime


@dataclass
class PendingEditChange:
    record: ExpenseRecord
    amount: Decimal | None = None
    category: str | None = None
    description: str | None = None
    expense_date: str | None = None


@dataclass
class PendingEdit:
    changes: list[PendingEditChange]
    chat_id: int
    requested_by_user_id: int
    created_at: datetime


@dataclass
class PendingEditDate:
    record: ExpenseRecord
    chat_id: int
    requested_by_user_id: int
    created_at: datetime


@dataclass
class FixedReview:
    month_date: object
    items: list[dict[str, str | Decimal]]
    chat_id: int | str
    created_at: datetime


@dataclass
class FixedAddResult:
    added_count: int = 0
    entry_ids: tuple[str, ...] = ()


@dataclass
class PendingPaymentBatch:
    pending_ids: list[str]
    chat_id: int
    requested_by_user_id: int


@dataclass
class CachedPaymentConfig:
    config: PaymentConfig
    loaded_at: datetime


_dashboard_expense: ContextVar[bool] = ContextVar("dashboard_expense", default=False)


@contextmanager
def dashboard_expense_turn():
    token = _dashboard_expense.set(True)
    try:
        yield
    finally:
        _dashboard_expense.reset(token)


def sheet_message_id(message_id: int | str) -> int | str:
    if not _dashboard_expense.get():
        return message_id
    return f"dashboard:{message_id}"


class FinanceBot:
    def __init__(self, settings: Settings, sheets: SheetsClient):
        self.settings = settings
        self.sheets = sheets
        self.group_notifier = None
        self.pending: dict[str, PendingExpense] = {}
        self.pending_deletes: dict[tuple[int, int], PendingDelete] = {}
        self.pending_duplicates: dict[tuple[int, int], PendingDuplicate] = {}
        self.pending_edits: dict[tuple[int, int], PendingEdit] = {}
        self.pending_edit_dates: dict[tuple[int, int], PendingEditDate] = {}
        self.pending_fixed_reviews: dict[int | str, FixedReview] = {}
        self.latest_pending_batch: dict[tuple[int, int], str] = {}
        self.pending_payment_batches: dict[tuple[int, int], PendingPaymentBatch] = {}
        self.payment_config_cache: CachedPaymentConfig | None = None
        self.recent_logged: list[RecentLoggedExpense] = []
        self.email_service = None
        self.fx_fetch = None
        self._yen_text: dict[tuple[int, int], str] = {}
        self.ai = None
        self.household_bot = None
        self._household_loop = None
        self.dashboard_open_markup = None
        # In-flight group-post retries. There is no timer. Each task ends after one retry.
        self._group_post_tasks: set[asyncio.Task] = set()

    def _ai(self):
        if not self.settings.openai_api_key:
            return None
        if self.ai is None:
            from getrichbot.ai import AIInterpreter

            self.ai = AIInterpreter(self.settings.openai_api_key, self.settings.openai_model)
        return self.ai

    def _load_category_config_from_sheets(self) -> dict:
        return load_category_config_from_sheets(self.settings, self.sheets)

    def _payment_tracking_enabled(self) -> bool:
        return hasattr(self.settings, "payment_methods_sheet") and hasattr(self.sheets, "get_payment_config")

    def _load_payment_config(self, force: bool = False) -> PaymentConfig:
        if not self._payment_tracking_enabled():
            raise RuntimeError("Payment tracking is not configured.")
        now = datetime.now(SINGAPORE_TZ)
        if (
            not force
            and self.payment_config_cache is not None
            and now - self.payment_config_cache.loaded_at < PAYMENT_CONFIG_CACHE_WINDOW
        ):
            return self.payment_config_cache.config
        config = self.sheets.get_payment_config(
            self.settings.payment_methods_sheet,
            self.settings.card_limits_sheet,
        )
        self.payment_config_cache = CachedPaymentConfig(config=config, loaded_at=now)
        return config

    async def start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await update.message.reply_text(HELP_TEXT)

    async def help_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if update.message is None:
            return
        await update.message.reply_text(HELP_TEXT)

    async def whoami(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if update.message is None or update.effective_user is None:
            return
        label = self.settings.label_for_user(update.effective_user.id) or "Not configured"
        await update.message.reply_text(
            f"Telegram user ID: {update.effective_user.id}\n"
            f"Telegram chat ID: {update.effective_chat.id}\n"
            f"Configured as: {label}"
        )

    async def categories(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await update.message.reply_text("Categories:\n" + "\n".join(f"- {category}" for category in ALL_CATEGORIES))

    async def category_debug(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if update.message is None or update.effective_user is None:
            return
        if self.settings.label_for_user(update.effective_user.id) is None:
            await update.message.reply_text("I do not recognize this Telegram user ID yet.")
            return
        status = category_config_status()
        preview = "\n".join(f"- {category}" for category in status["categories"][:15])
        await update.message.reply_text(
            "Category config debug:\n\n"
            f"Source: {status['source']}\n"
            f"Variable categories: {status['variable_count']}\n"
            f"Fixed categories: {status['fixed_count']}\n\n"
            "First categories:\n"
            f"{preview}"
        )

    async def refresh_categories(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if update.message is None or update.effective_user is None:
            return
        if self.settings.label_for_user(update.effective_user.id) is None:
            await update.message.reply_text("I do not recognize this Telegram user ID yet.")
            return

        config = self._load_category_config_from_sheets()
        configure_category_config(config)
        LOGGER.info(
            "Refreshed %d variable and %d fixed categories from Google Sheets tab %s. Keywords tab: %s.",
            len(VARIABLE_CATEGORIES),
            len(FIXED_CATEGORIES),
            config.get("categories_sheet_loaded"),
            config.get("keywords_sheet_loaded"),
        )
        await update.message.reply_text(
            "Categories refreshed from Google Sheets.\n\n"
            f"Variable categories: {len(VARIABLE_CATEGORIES)}\n"
            f"Fixed categories: {len(FIXED_CATEGORIES)}"
        )

    async def refresh_payments(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if update.message is None or update.effective_user is None:
            return
        if self.settings.label_for_user(update.effective_user.id) is None:
            await update.message.reply_text("I do not recognize this Telegram user ID yet.")
            return
        try:
            config = self._load_payment_config(force=True)
        except (RuntimeError, ValueError) as exc:
            await update.message.reply_text(f"Payment setup could not be loaded: {exc}")
            return
        await update.message.reply_text(
            "Payment methods refreshed from Google Sheets.\n\n"
            f"Active payment methods: {len(config.payment_methods)}\n"
            f"Active card limits: {len(config.card_limits)}"
        )

    async def cards_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self._reply_with_card_summary(update)

    async def summary_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if update.message is None:
            return
        text = "summary " + " ".join(context.args)
        await self._reply_with_summary(update, text)

    async def handle_text(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if update.message is None or update.effective_user is None:
            return

        if await self._answer_typed_yen(update):
            return

        if await self.handle_plain_language_command(update):
            return

        if await self.handle_pending_update(update):
            return

        if await self.handle_ai_command(update):
            return

        if await self.handle_multiline_text(update, context):
            return

        if await self._answer_email_fx(update):
            return

        if await self._answer_uob_duplicate(update):
            return

        logged_by = self.settings.label_for_user(update.effective_user.id)
        if logged_by is None:
            await update.message.reply_text("I do not recognize this Telegram user ID yet.")
            return

        drafts = parse_expenses(
            update.message.text or "",
            logged_by=logged_by,
            me_label=self.settings.me_label,
            wife_label=self.settings.wife_label,
            today=datetime.now(SINGAPORE_TZ).date(),
        )
        priced = price_drafts(
            drafts,
            today=datetime.now(SINGAPORE_TZ).date(),
            fetch=self.fx_fetch,
        )
        if priced.message:
            if priced.yen:
                self._yen_text[(update.effective_chat.id, update.effective_user.id)] = update.message.text or ""
            await update.message.reply_text(priced.message)
            return
        drafts = list(priced.drafts)
        if _is_card_usage_only_text(update.message.text or ""):
            if not drafts:
                await update.message.reply_text("I saw this is card-only or claimable, but I could not find an amount.")
                return
            if len(drafts) != 1:
                await update.message.reply_text("I saw this is card-only or claimable, but please send one card usage item at a time.")
                return
            draft = drafts[0]
            if draft.needs_date_confirmation:
                await update.message.reply_text("That date is ambiguous. Try a clear date like 2026-07-24 or 24 July.")
                return
            await self._record_card_usage_or_request_payment(update, draft, logged_by)
            return
        if len(drafts) > 1:
            await self._log_multiline_drafts(update, logged_by, drafts)
            return

        draft = drafts[0] if drafts else None
        if draft is None:
            await self._reply_if_amount_missing(update)
            return

        if draft.needs_date_confirmation:
            pending_id = self._add_pending(draft, logged_by, update, "date")
            await update.message.reply_text(
                f"I found ${draft.amount:.2f}, but the date is ambiguous.\n"
                f"Pending ID: {pending_id}\n"
                f"Use an exact date: /confirm {pending_id} Food 2026-05-19"
            )
            return

        if draft.category is None or draft.confidence < 0.7:
            income_categories = self._income_category_options(draft)
            if income_categories:
                pending_id = self._add_pending(
                    draft,
                    logged_by,
                    update,
                    "income_category",
                    category_options=income_categories,
                )
                expense_date = draft.expense_date or datetime.now(SINGAPORE_TZ).date()
                await update.message.reply_text(
                    f"I found income of {_format_money(draft.amount)} for {self._human_date(expense_date)}.\n\n"
                    "Which income category?",
                    reply_markup=self._income_category_keyboard(pending_id, income_categories),
                )
                return

            pending_id = self._add_pending(draft, logged_by, update, "category")
            await update.message.reply_text(
                f"I found ${draft.amount:.2f}, but need a category.\n"
                f"Pending ID: {pending_id}\n"
                "Reply with the category, for example: Food"
            )
            return

        logged_line = await self._record_or_request_payment(update, draft, logged_by, draft.category, "Text")
        if logged_line:
            await self._post_group_notice(
                lambda: update.message.reply_text(logged_line),
                logged_line,
                update.effective_chat.id,
            )

    async def _reply_if_amount_missing(self, update: Update) -> None:
        if update.message is None:
            return
        text = update.message.text or ""
        found, leftover, _needs_confirmation = _extract_expense_date(text, datetime.now(SINGAPORE_TZ).date())
        subject = _missing_amount_subject(leftover)
        if found is None or not subject:
            return
        await update.message.reply_text(_missing_amount_message(subject, found))

    def _income_category_options(self, draft: ExpenseDraft) -> tuple[str, ...]:
        if re.search(r"\bincome\b", draft.raw_input, flags=re.IGNORECASE) is None:
            return ()
        return tuple(category for category in VARIABLE_CATEGORIES if category.lower().startswith("income -"))

    def _income_category_keyboard(self, pending_id: str, categories: tuple[str, ...]):
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup

        buttons = [
            InlineKeyboardButton(
                category,
                callback_data=f"{INCOME_CATEGORY_CALLBACK}|{pending_id}|{index}",
            )
            for index, category in enumerate(categories)
        ]
        rows = [buttons[index:index + 2] for index in range(0, len(buttons), 2)]
        return InlineKeyboardMarkup(rows)

    async def handle_income_category_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if query is None or update.effective_user is None:
            return

        parts = (query.data or "").split("|")
        if len(parts) != 3 or parts[0] != INCOME_CATEGORY_CALLBACK:
            return

        pending_id = parts[1]
        try:
            option_index = int(parts[2])
        except ValueError:
            await query.answer("That income option is invalid.", show_alert=True)
            return

        pending = self.pending.get(pending_id)
        if pending is None:
            await query.edit_message_reply_markup(reply_markup=None)
            await query.answer("This pending income is no longer available.", show_alert=True)
            return

        logged_by = self.settings.label_for_user(update.effective_user.id)
        message_chat_id = query.message.chat_id if query.message is not None else None
        if logged_by is None or logged_by != pending.logged_by or message_chat_id != pending.chat_id:
            await query.answer("Only the person who submitted this income can choose its category.", show_alert=True)
            return

        if option_index < 0 or option_index >= len(pending.category_options):
            await query.answer("That income option is no longer valid.", show_alert=True)
            return

        category = pending.category_options[option_index]
        if category not in VARIABLE_CATEGORIES or not category.lower().startswith("income -"):
            await query.answer("That income category is no longer active.", show_alert=True)
            return

        await query.answer()
        self.pending.pop(pending_id, None)
        await query.edit_message_reply_markup(reply_markup=None)
        row = self._expense_row_from_pending(pending, category, "Confirmed", "Text", None)
        logged_line = await self._append_or_hold_duplicate(update, row)
        if logged_line:
            await self._post_group_notice(
                lambda: query.edit_message_text(logged_line),
                logged_line,
                query.message.chat_id if query.message is not None else None,
            )

    def shop_category_markup(self, text: str):
        if MIXED_SHOP_ASK not in (text or ""):
            return None
        entry_id = logged_notice_entry_id(text)
        if not entry_id or not hasattr(self.sheets, "get_state_value"):
            return None
        raw = self.sheets.get_state_value(self.settings.bot_state_sheet, shop_choice_state_key(entry_id))
        choices = tuple(category for category in shop_choices_from_state(raw) if category in ALL_CATEGORIES)
        if len(choices) < 2:
            return None
        return self._shop_category_keyboard(entry_id, choices)

    def _shop_category_keyboard(self, entry_id: str, categories: tuple[str, ...]):
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup

        buttons = [
            InlineKeyboardButton(category, callback_data=shop_category_callback(entry_id, index))
            for index, category in enumerate(categories)
        ]
        return InlineKeyboardMarkup([[button] for button in buttons])

    async def handle_shop_category_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if query is None or update.effective_user is None:
            return

        parts = (query.data or "").split("|")
        if len(parts) != 3 or parts[0] != SHOP_CATEGORY_CALLBACK:
            return
        entry_id = parts[1]
        try:
            option_index = int(parts[2])
        except ValueError:
            await query.answer("That category option is invalid.", show_alert=True)
            return

        raw = None
        if hasattr(self.sheets, "get_state_value"):
            raw = self.sheets.get_state_value(self.settings.bot_state_sheet, shop_choice_state_key(entry_id))
        choices = shop_choices_from_state(raw)
        record = None
        if hasattr(self.sheets, "get_record_by_id"):
            record = self.sheets.get_record_by_id(self.settings.raw_expenses_sheet, entry_id)
        actor = self.settings.label_for_user(update.effective_user.id)
        tap = resolve_shop_category_tap(entry_id, option_index, choices, record, actor)
        if tap.status == "wrong_person":
            await query.answer("Only the person who submitted this mail can choose the category.", show_alert=True)
            return
        if tap.status != "ok" or record is None or tap.category not in ALL_CATEGORIES:
            await query.answer("That category option is no longer available.", show_alert=True)
            return

        await query.answer()
        record_shop_category_choice(self.sheets, self.settings.raw_expenses_sheet, record, tap.category)
        remember_category_choice(self.sheets, record.entry_id, tap.category)
        try:
            self.sheets.set_state_value(self.settings.bot_state_sheet, shop_choice_state_key(entry_id), "")
        except Exception:
            LOGGER.exception("Could not clear the shop category buttons. The row is already updated.")
        self._refresh_monthly_summary()
        await query.edit_message_text(
            format_saved_row(
                amount=record.amount,
                category=tap.category,
                expense_date=record.expense_date,
                entry_id=record.entry_id,
                kind="expense",
                payment_method=record.payment_method,
                payment_owner=record.payment_owner or record.logged_by,
                payment_channel=record.payment_channel,
            )
        )

    async def pending_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if update.message is None:
            return
        if not self.pending:
            await update.message.reply_text("No pending expenses.")
            return

        lines = []
        for pending_id, pending in self.pending.items():
            lines.append(
                f"{pending_id}: ${pending.draft.amount:.2f} | {pending.logged_by} | {pending.draft.description}"
            )
        await update.message.reply_text("Pending expenses:\n" + "\n".join(lines))

    async def confirm_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if update.message is None:
            return
        if len(context.args) < 1:
            latest_matching = self._matching_pending(update, latest_batch_only=True)
            if latest_matching or self._matching_pending(update):
                await self._confirm_all_pending(update, latest_batch_only=bool(latest_matching))
                return
            await update.message.reply_text("No pending expenses to confirm.")
            return

        if context.args[0].lower() == "all":
            await self._confirm_all_pending(update)
            return

        pending_id = context.args[0]
        date_override = None
        category_args = context.args[1:]
        if category_args and re.match(r"^\d{4}-\d{1,2}-\d{1,2}$", category_args[-1]):
            date_override = datetime.fromisoformat(category_args[-1]).date()
            category_args = category_args[:-1]
        category = " ".join(category_args).strip()
        pending = self.pending.get(pending_id)
        if pending is None:
            await update.message.reply_text("Pending ID not found.")
            return
        category = _normalize_category(category) if category else pending.draft.category or ""
        if category not in VARIABLE_CATEGORIES:
            await update.message.reply_text("Unknown category. Use /categories to see valid names.")
            return

        logged_line = await self._record_pending_or_request_payment(update, pending_id, pending, category, date_override)
        if logged_line:
            await self._post_group_notice(
                lambda: update.message.reply_text(logged_line),
                logged_line,
                update.effective_chat.id,
            )

    async def handle_ai_command(self, update: Update) -> bool:
        ai = self._ai()
        if ai is None or update.message is None or update.effective_user is None:
            return False

        text = (update.message.text or "").strip()
        if not _looks_like_ai_request(text):
            return False

        logged_by = self.settings.label_for_user(update.effective_user.id)
        if logged_by is None:
            await update.message.reply_text("I do not recognize this Telegram user ID yet.")
            return True

        records = self.sheets.get_expense_records(self.settings.raw_expenses_sheet)
        intent = ai.interpret(text, records, datetime.now(SINGAPORE_TZ).date(), logged_by)
        by_id = {record.entry_id: record for record in records}

        if intent.action == "clarify":
            record = self._clarification_record(intent, by_id)
            if record is not None and (
                intent.clarification_field == "date" or _is_date_change_request(text)
            ):
                await self._ask_for_edit_date(update, record)
                return True
            await update.message.reply_text(intent.clarification_question or "Which expense should I use?")
            return True

        if intent.action == "answer":
            await update.message.reply_text(intent.answer or "I could not find a matching expense.")
            return True

        if intent.action == "delete":
            matches = []
            for entry_id in intent.entry_ids:
                record = by_id.get(entry_id)
                if record is not None:
                    matches.append(record)
            if not matches:
                await update.message.reply_text("I could not find a matching entry to delete.")
            elif len(matches) > 1:
                lines = ["I found multiple possible deletes. Please delete one at a time:"]
                lines.extend(self._delete_candidate_line(record) for record in matches)
                await update.message.reply_text("\n\n".join(lines))
            else:
                await self._ask_delete_confirmation(update, matches[0])
            return True

        if intent.action == "edit":
            changes = []
            for update_item in intent.updates:
                record = by_id.get(update_item.entry_id)
                if record is None:
                    continue
                category = _normalize_category(update_item.category) if update_item.category else None
                if category is not None and category not in ALL_CATEGORIES:
                    await update.message.reply_text(f"I do not recognize this category: {update_item.category}")
                    return True
                amount = None
                if update_item.amount is not None:
                    try:
                        amount = Decimal(str(update_item.amount))
                    except InvalidOperation:
                        await update.message.reply_text(f"I could not read this amount: {update_item.amount}")
                        return True
                changes.append(PendingEditChange(
                    record=record,
                    amount=amount,
                    category=category,
                    description=update_item.description,
                    expense_date=update_item.date,
                ))
            if changes:
                if _is_date_change_request(text) and len(changes) == 1 and changes[0].expense_date is None:
                    await self._ask_for_edit_date(update, changes[0].record)
                    return True
                await self._ask_edit_confirmation(update, changes)
            else:
                await update.message.reply_text("I could not find a matching entry to update.")
            return True

        return False

    async def handle_plain_language_command(self, update: Update) -> bool:
        if update.message is None or update.effective_user is None:
            return False
        text = (update.message.text or "").strip()
        lowered = text.lower()

        if await self._handle_reply_delete(update, lowered):
            return True

        if await self._handle_pending_edit_date_reply(update, text, lowered):
            return True

        if await self._handle_pending_edit_reply(update, lowered):
            return True

        if await self._handle_pending_delete_reply(update, lowered):
            return True

        if await self._handle_pending_duplicate_reply(update, lowered):
            return True

        if is_email_command(text):
            await self._handle_email_command(update, text)
            return True

        if lowered in {"help", "what can you do", "commands"}:
            await update.message.reply_text(HELP_TEXT)
            return True

        today = datetime.now(SINGAPORE_TZ).date()
        # A summary word is decided before any amount, so "card summary july 2026"
        # stays a summary even when 2026 can be read as money.
        if not _loose_card_summary_is_an_expense(text, today):
            card_summary_request = _parse_card_summary_request(text, today)
            if card_summary_request is not None:
                await self._reply_with_card_summary(update, card_summary_request)
                return True

        if await self._reply_with_category_breakdown(update, text):
            return True

        if await self._reply_with_personal_expense_history(update, text):
            return True

        if re.search(r"\bsummary\b", lowered):
            await self._reply_with_summary(update, text)
            return True

        if await self._handle_pending_fixed_review(update, text):
            return True

        if lowered.startswith(("confirm fixed", "confirmfixed", "fixed expenses")) or lowered in {"log fixed", "log fixed expenses"}:
            await self._start_fixed_review(update, text)
            return True

        if await self._apply_offered_shop_category(update, text):
            return True

        if await self._apply_linked_category(update, text):
            return True

        if await self._apply_immediate_edit(update, text):
            return True

        if any(phrase in lowered for phrase in ["change spend date", "change spending date", "change logged date", "change expense date"]):
            await self._change_latest_logged_date(update, text)
            return True

        if lowered in {"undo", "undo last", "delete last", "remove last"}:
            logged_by = self.settings.label_for_user(update.effective_user.id)
            if logged_by is None:
                await update.message.reply_text("I do not recognize this Telegram user ID yet.")
                return True
            record = self.sheets.get_last_matching_record(self.settings.raw_expenses_sheet, logged_by)
            if record is None:
                await update.message.reply_text("I could not find an expense to delete for you.")
                return True
            await self._ask_delete_confirmation(update, record, logged_by_restriction=logged_by)
            return True

        delete_match = re.match(r"^(?:delete|remove)\s+([a-z0-9]{6})$", lowered, re.IGNORECASE)
        if delete_match is not None:
            logged_by = self.settings.label_for_user(update.effective_user.id)
            if logged_by is None:
                await update.message.reply_text("I do not recognize this Telegram user ID yet.")
                return True
            record = self.sheets.get_record_by_id(
                self.settings.raw_expenses_sheet,
                delete_match.group(1),
                logged_by=logged_by,
            )
            if record is None:
                await update.message.reply_text("I could not find that expense under your entries.")
                return True
            await self._ask_delete_confirmation(update, record, logged_by_restriction=logged_by)
            return True

        bare_entry_id_match = re.fullmatch(r"[a-f0-9]{6}", lowered, re.IGNORECASE)
        if bare_entry_id_match is not None:
            logged_by = self.settings.label_for_user(update.effective_user.id)
            if logged_by is None:
                await update.message.reply_text("I do not recognize this Telegram user ID yet.")
                return True
            record = self.sheets.get_record_by_id(
                self.settings.raw_expenses_sheet,
                bare_entry_id_match.group(0),
                logged_by=logged_by,
            )
            if record is None:
                await update.message.reply_text("I could not find that expense under your entries.")
                return True
            await self._ask_delete_confirmation(update, record, logged_by_restriction=logged_by)
            return True

        if lowered in {"confirm all", "log all", "extract all"}:
            if self._payment_choice_is_active(update):
                await update.message.reply_text("Please choose a payment method using the buttons above, or reply cancel to discard these pending expenses.")
                return True
            await self._confirm_all_pending(update, latest_batch_only=bool(self._matching_pending(update, latest_batch_only=True)))
            return True

        match = re.match(r"^confirm\s+([a-f0-9]{6})(?:\s+(?:as\s+)?(.+?))?(?:\s+on\s+(\d{4}-\d{1,2}-\d{1,2}))?$", lowered, re.IGNORECASE)
        if match is None:
            return False

        pending_id = match.group(1)
        pending = self.pending.get(pending_id)
        if pending is None:
            await update.message.reply_text("I could not find that pending item.")
            return True

        category_raw = (match.group(2) or "").strip()
        category = _normalize_category(category_raw) if category_raw else pending.draft.category or ""
        date_override = datetime.fromisoformat(match.group(3)).date() if match.group(3) else None
        if category not in VARIABLE_CATEGORIES:
            await update.message.reply_text("I do not recognize that category. Send 'categories' to see the list.")
            return True

        logged_line = await self._record_pending_or_request_payment(update, pending_id, pending, category, date_override)
        if logged_line:
            await self._post_group_notice(
                lambda: update.message.reply_text(logged_line),
                logged_line,
                update.effective_chat.id,
            )
        return True

    async def handle_pending_update(self, update: Update) -> bool:
        if update.message is None or update.effective_user is None:
            return False

        return await self._handle_pending_text(update, update.message.text or "")

    async def _handle_pending_text(self, update: Update, text: str) -> bool:
        if update.message is None or update.effective_user is None:
            return False

        matching = self._matching_pending(update, latest_batch_only=True)
        if not matching:
            matching = self._matching_pending(update)
            if not matching:
                return False

        text = text.strip()
        lowered = text.lower()
        today = datetime.now(SINGAPORE_TZ).date()

        if lowered in {"cancel", "no", "stop", "never mind", "nevermind"}:
            cancelled = self._cancel_visible_pending(update)
            self._clear_payment_batch(update)
            if cancelled:
                await update.message.reply_text("Pending expenses cancelled.")
            else:
                await update.message.reply_text("No pending expenses to cancel.")
            return True

        if self._payment_choice_is_active(update):
            await update.message.reply_text("Please choose a payment method using the buttons above, or reply cancel to discard these pending expenses.")
            return True

        if lowered in {"confirm all", "confirmed all", "log all", "extract all"}:
            await self._confirm_all_pending(update, latest_batch_only=bool(self._matching_pending(update, latest_batch_only=True)))
            return True

        if lowered in {"confirm", "confirmed", "confirm them", "confirmed them", "log it", "log them"}:
            await self._confirm_all_pending(update, latest_batch_only=bool(self._matching_pending(update, latest_batch_only=True)))
            return True

        if lowered in {"yes", "ok", "okay", "looks good", "correct"}:
            await update.message.reply_text(self._pending_summary(update, "You still have pending expenses. Please reply with confirm all or cancel:"))
            return True

        selected_positions = _parse_confirm_positions(lowered, len(matching))
        if selected_positions:
            logged_lines = await self._confirm_pending_positions(
                update,
                selected_positions,
                latest_batch_only=bool(self._latest_pending_batch_id(update)),
                cancel_unselected=True,
            )
            if logged_lines:
                notice = "\n\n".join(logged_lines)
                await self._post_group_notice(
                    lambda: update.message.reply_text(notice),
                    notice,
                    update.effective_chat.id,
                )
            return True

        category_updates, invalid_categories = self._parse_pending_category_changes(lowered, len(matching))
        if invalid_categories:
            await update.message.reply_text(
                "I do not recognize this category: "
                + ", ".join(invalid_categories)
                + "\n\nSend: categories"
            )
            return True
        if category_updates:
            self._update_pending_position_categories(update, category_updates)
            await update.message.reply_text(self._pending_summary(update, "Updated pending entries:"))
            return True

        position_match = re.fullmatch(r"confirm\s+(\d+|first|second|third|fourth|fifth)(?:\s+(?:as\s+)?(.+))?", lowered)
        if position_match is not None:
            position = _position_from_text(position_match.group(1))
            category = _normalize_category(position_match.group(2)) if position_match.group(2) else None
            logged_lines = await self._confirm_pending_positions(
                update,
                [position],
                category,
                latest_batch_only=bool(self._latest_pending_batch_id(update)),
            )
            if logged_lines:
                notice = "\n\n".join(logged_lines)
                await self._post_group_notice(
                    lambda: update.message.reply_text(notice),
                    notice,
                    update.effective_chat.id,
                )
            else:
                await update.message.reply_text(self._pending_summary(update, "That pending entry still needs a category:"))
            return True

        category_reply = _normalize_category(lowered)
        if category_reply in VARIABLE_CATEGORIES:
            logged_lines, changed = await self._apply_category_reply(update, category_reply)
            if logged_lines:
                notice = "\n\n".join(logged_lines)
                await self._post_group_notice(
                    lambda: update.message.reply_text(notice),
                    notice,
                    update.effective_chat.id,
                )
                return True
            if changed:
                if self._payment_choice_is_active(update):
                    return True
                await update.message.reply_text(self._pending_summary(update, f"Updated pending category to {category_reply}:"))
                return True

        if any(phrase in lowered for phrase in ["change date", "date to", "make it", "make them", "both", "all", "were yesterday", "was yesterday"]):
            parsed_date, ambiguous = extract_date_phrase(text, today)
            if ambiguous:
                await update.message.reply_text("That date is ambiguous. Try: change date to 2026-05-19 or change date to 19 May.")
                return True
            if parsed_date is not None:
                changed = self._update_pending_dates(update, parsed_date)
                if changed:
                    await update.message.reply_text(self._pending_summary(update, f"Updated pending date to {self._human_date(parsed_date)}:"))
                    return True

        if self.settings.openai_api_key and any(word in lowered for word in ["first", "second", "third", "fourth", "entry", "one", "confirm", "change", "update"]):
            handled = await self._handle_ai_pending_instruction(update, text)
            if handled:
                return True

        if _looks_like_pending_position_request(lowered):
            await update.message.reply_text(
                self._pending_summary(update, "I could not apply that change. Current pending entries:")
            )
            return True

        await update.message.reply_text(self._pending_summary(update, "You still have pending expenses. Please confirm or cancel them first:"))
        return True

    async def handle_photo(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if update.message is None or update.effective_user is None:
            return
        if not update.message.photo:
            return
        photo = update.message.photo[-1]
        await self._handle_image_file(update, context, photo.file_id, "image/jpeg")

    async def handle_image_document(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if update.message is None or update.effective_user is None or update.message.document is None:
            return
        mime_type = update.message.document.mime_type or ""
        if not mime_type.startswith("image/"):
            return
        await self._handle_image_file(update, context, update.message.document.file_id, mime_type)

    async def _handle_image_file(self, update: Update, context: ContextTypes.DEFAULT_TYPE, file_id: str, mime_type: str) -> None:
        started_at = perf_counter()
        try:
            logged_by = self.settings.label_for_user(update.effective_user.id)
            if logged_by is None:
                await update.message.reply_text("I do not recognize this Telegram user ID yet.")
                return
            if self._matching_pending(update):
                await update.message.reply_text(self._pending_summary(update, "You still have pending expenses. Please confirm or cancel them first:"))
                return

            await update.message.reply_text("Reading screenshot...")
            download_started_at = perf_counter()
            file = await context.bot.get_file(file_id)
            image_bytes = bytes(await file.download_as_bytearray())
            LOGGER.info(
                "Screenshot downloaded in %.2fs (%d bytes).",
                perf_counter() - download_started_at,
                len(image_bytes),
            )

            prepare_started_at = perf_counter()
            prepared_image = prepare_image_for_vision(image_bytes, mime_type)
            LOGGER.info(
                "Screenshot prepared in %.2fs: %d -> %d bytes, size %s -> %s, mime %s -> %s%s.",
                perf_counter() - prepare_started_at,
                prepared_image.original_bytes,
                prepared_image.prepared_bytes,
                prepared_image.original_size,
                prepared_image.prepared_size,
                mime_type,
                prepared_image.mime_type,
                f" ({prepared_image.note})" if prepared_image.note else "",
            )
            ai = self._ai()
            if ai is None:
                await update.message.reply_text("Screenshot parsing needs OPENAI_API_KEY in .env first.")
                return

            extraction_started_at = perf_counter()
            result = await asyncio.wait_for(
                asyncio.to_thread(
                    ai.extract_from_image,
                    image_bytes=prepared_image.content,
                    mime_type=prepared_image.mime_type,
                    today=datetime.now(SINGAPORE_TZ).date(),
                    logged_by=logged_by,
                ),
                timeout=75,
            )
            LOGGER.info("OpenAI screenshot extraction finished in %.2fs.", perf_counter() - extraction_started_at)

            if not result.found_expenses or not result.expenses:
                await update.message.reply_text(result.clarification_question or "I could not find a clear expense in that screenshot.")
                return

            await update.message.reply_text(self._pending_extractions_message(result.expenses, logged_by, update, "screenshot", "I found these screenshot expenses:"))
        except Exception as exc:
            LOGGER.exception("Screenshot handling failed after %.2fs", perf_counter() - started_at)
            short_error = "".join(traceback.format_exception_only(type(exc), exc)).strip()
            await update.message.reply_text(f"Screenshot parsing failed: {short_error}")

    async def handle_voice(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if update.message is None or update.effective_user is None:
            return
        ai = self._ai()
        if ai is None:
            await update.message.reply_text("Voice parsing needs OPENAI_API_KEY in .env first.")
            return

        logged_by = self.settings.label_for_user(update.effective_user.id)
        if logged_by is None:
            await update.message.reply_text("I do not recognize this Telegram user ID yet.")
            return
        if self._matching_pending(update):
            await update.message.reply_text(self._pending_summary(update, "You still have pending expenses. Please confirm or cancel them first:"))
            return

        media = update.message.voice or update.message.audio
        if media is None:
            return
        file = await context.bot.get_file(media.file_id)
        audio_bytes = bytes(await file.download_as_bytearray())
        filename = "voice.ogg" if update.message.voice else "audio.m4a"
        await update.message.reply_text("Transcribing voice note...")
        transcript = await asyncio.wait_for(
            asyncio.to_thread(ai.transcribe_audio, audio_bytes, filename=filename),
            timeout=75,
        )
        if not transcript:
            await update.message.reply_text("I could not transcribe that voice note.")
            return

        if await self._handle_pending_text(update, transcript):
            return

        result = await asyncio.wait_for(
            asyncio.to_thread(ai.extract_from_text, transcript, datetime.now(SINGAPORE_TZ).date(), logged_by),
            timeout=75,
        )
        if not result.found_expenses or not result.expenses:
            await update.message.reply_text(f"I heard: {transcript}\n{result.clarification_question or 'But I could not find a clear expense.'}")
            return

        message = self._pending_extractions_message(
            result.expenses,
            logged_by,
            update,
            "voice",
            f'I heard: "{transcript}"\nHere are the expenses:',
        )
        await update.message.reply_text(message)

    async def undo_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if update.message is None or update.effective_user is None:
            return

        logged_by = self.settings.label_for_user(update.effective_user.id)
        if logged_by is None:
            await update.message.reply_text("I do not recognize this Telegram user ID yet.")
            return

        record = self.sheets.get_last_matching_record(self.settings.raw_expenses_sheet, logged_by)
        if record is None:
            await update.message.reply_text("I could not find an expense to delete for you.")
            return
        await self._ask_delete_confirmation(update, record, logged_by_restriction=logged_by)

    async def fixed_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if update.message is None:
            return
        try:
            fixed = self.sheets.get_fixed_expenses(self.settings.fixed_expenses_sheet)
        except ValueError as exc:
            await update.message.reply_text(str(exc))
            return
        if not fixed:
            await update.message.reply_text("No active fixed expenses found in Google Sheets.")
            return

        lines = [f"{item['category']}: ${item['amount']:.2f}" for item in fixed]
        await update.message.reply_text("Active fixed expenses:\n" + "\n".join(lines))

    async def confirm_fixed_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if update.message is None or update.effective_user is None:
            return

        text = "confirm fixed " + " ".join(context.args)
        if await self._handle_pending_fixed_review(update, text.strip()):
            return
        await self._start_fixed_review(update, text.strip())

    async def _start_fixed_review(self, update: Update, text: str) -> None:
        if update.message is None or update.effective_user is None:
            return
        if self.settings.label_for_user(update.effective_user.id) is None:
            await update.message.reply_text("I do not recognize this Telegram user ID yet.")
            return

        month_date = _parse_fixed_month(text, datetime.now(SINGAPORE_TZ).date())
        try:
            fixed = self.sheets.get_fixed_expenses(self.settings.fixed_expenses_sheet)
        except ValueError as exc:
            await update.message.reply_text(str(exc))
            return
        if not fixed:
            await update.message.reply_text(f"No active fixed expenses found for {_month_label(month_date)}.")
            return

        review = FixedReview(
            month_date=month_date,
            items=[dict(item) for item in fixed],
            chat_id=update.effective_chat.id,
            created_at=datetime.now(SINGAPORE_TZ),
        )
        self.pending_fixed_reviews[update.effective_chat.id] = review
        await update.message.reply_text(self._fixed_review_message(review))

    async def _handle_pending_fixed_review(self, update: Update, text: str) -> bool:
        if update.message is None or update.effective_user is None:
            return False
        review = self.pending_fixed_reviews.get(update.effective_chat.id)
        if review is None:
            return False
        lowered = text.strip().lower()

        if lowered in {"cancel", "cancel fixed", "no", "stop", "never mind", "nevermind"}:
            self.pending_fixed_reviews.pop(update.effective_chat.id, None)
            await update.message.reply_text("Fixed expenses confirmation cancelled.")
            return True

        if lowered in {
            "confirm",
            "confirmed",
            "confirm fixed",
            "confirmed fixed",
            "confirm fixed expenses",
            "confirmed fixed expenses",
            "yes",
            "y",
            "ok",
            "okay",
            "looks good",
            "correct",
            "yes confirm fixed",
        }:
            await self._confirm_fixed_review(update, review)
            return True

        updates, unknown = self._parse_fixed_review_updates(text, review)
        if updates:
            for index, amount in updates.items():
                review.items[index]["amount"] = amount
            await update.message.reply_text(self._fixed_review_message(review))
            return True
        if unknown:
            await update.message.reply_text(
                "I could not match these fixed expense names:\n"
                + "\n".join(f"- {item}" for item in unknown)
                + "\n\nPlease use the category name shown in the fixed expenses list."
            )
            return True
        return False

    async def _confirm_fixed_review(self, update: Update, review: FixedReview) -> None:
        if update.message is None or update.effective_user is None:
            return
        logged_by = self.settings.label_for_user(update.effective_user.id)
        if logged_by is None:
            await update.message.reply_text("I do not recognize this Telegram user ID yet.")
            return
        result = self._add_fixed_expenses_for_month(
            month_date=review.month_date,
            logged_by=logged_by,
            chat_id=update.effective_chat.id,
            message_id=update.message.message_id,
            fixed_items=review.items,
        )
        self.pending_fixed_reviews.pop(update.effective_chat.id, None)
        target_month = _month_label(review.month_date)
        self._refresh_monthly_summary(
            review.month_date.strftime("%Y-%m"),
            fixed_month_date=review.month_date,
            fixed_items=review.items,
        )
        notice = self._fixed_add_result_message(result, target_month)
        await self._post_group_notice(
            lambda: update.message.reply_text(notice),
            notice,
            update.effective_chat.id,
            entry_ids=list(result.entry_ids),
        )

    def _fixed_review_message(self, review: FixedReview) -> str:
        lines = [f"Confirm fixed expenses for {_month_label(review.month_date)}:"]
        lines.extend(f"{item['category']}: {_format_money(item['amount'])}" for item in review.items)
        lines.append("Reply: confirm fixed")
        lines.append("Or say: change Income Tax Andy to 30")
        return "\n\n".join(lines)

    def _parse_fixed_review_updates(self, text: str, review: FixedReview) -> tuple[dict[int, Decimal], list[str]]:
        updates: dict[int, Decimal] = {}
        unknown: list[str] = []
        parts = re.split(r"\s+(?:and|,)\s+", text, flags=re.IGNORECASE)
        patterns = [
            re.compile(
                r"^\s*(?P<name>.+?)\s+(?:change|changed|update|set|make)\s+(?:(?:to|as)\s+)?"
                r"\$?(?P<amount>\d+(?:,\d{3})*(?:\.\d{1,2})?)\s*$",
                flags=re.IGNORECASE,
            ),
            re.compile(
                r"^\s*(?:change|changed|update|set|make)\s+(?P<name>.+?)\s+(?:to|as)\s+"
                r"\$?(?P<amount>\d+(?:,\d{3})*(?:\.\d{1,2})?)\s*$",
                flags=re.IGNORECASE,
            ),
        ]
        for part in parts:
            match = None
            for pattern in patterns:
                match = pattern.match(part)
                if match is not None:
                    break
            if match is None:
                continue
            amount = Decimal(match.group("amount").replace(",", ""))
            name = match.group("name").strip()
            index = self._match_fixed_review_item(name, review)
            if index is None:
                unknown.append(name)
                continue
            updates[index] = amount
        return updates, unknown

    def _match_fixed_review_item(self, raw_name: str, review: FixedReview) -> int | None:
        wanted = _normalize_lookup_text(raw_name)
        if not wanted:
            return None
        matches = [
            index
            for index, item in enumerate(review.items)
            if wanted == _normalize_lookup_text(str(item["category"]))
        ]
        if len(matches) == 1:
            return matches[0]
        matches = [
            index
            for index, item in enumerate(review.items)
            if wanted in _normalize_lookup_text(str(item["category"]))
        ]
        if len(matches) == 1:
            return matches[0]
        return None

    async def _confirm_fixed_for_month(self, update: Update, month_date) -> None:
        if update.message is None or update.effective_user is None:
            return

        logged_by = self.settings.label_for_user(update.effective_user.id)
        if logged_by is None:
            await update.message.reply_text("I do not recognize this Telegram user ID yet.")
            return

        result = self._add_fixed_expenses_for_month(
            month_date=month_date,
            logged_by=logged_by,
            chat_id=update.effective_chat.id,
            message_id=update.message.message_id,
        )
        target_month = _month_label(month_date)
        fixed_items = self.sheets.get_fixed_expenses(self.settings.fixed_expenses_sheet)
        self._refresh_monthly_summary(
            month_date.strftime("%Y-%m"),
            fixed_month_date=month_date,
            fixed_items=fixed_items,
        )
        notice = self._fixed_add_result_message(result, target_month)
        await self._post_group_notice(
            lambda: update.message.reply_text(notice),
            notice,
            update.effective_chat.id,
            entry_ids=list(result.entry_ids),
        )

    def _fixed_add_result_message(self, result: FixedAddResult, target_month: str) -> str:
        if result.added_count:
            lines = [f"Added {result.added_count} fixed expenses for {target_month}."]
        else:
            lines = [f"No active fixed expenses found for {target_month}."]
        lines.append("Monthly Summary updated.")
        return "\n\n".join(lines)

    async def handle_multiline_text(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
        if update.message is None or update.effective_user is None:
            return False
        text = update.message.text or ""
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        if len(lines) < 2:
            return False

        logged_by = self.settings.label_for_user(update.effective_user.id)
        if logged_by is None:
            await update.message.reply_text("I do not recognize this Telegram user ID yet.")
            return True

        today = datetime.now(SINGAPORE_TZ).date()
        shared_date, ambiguous = extract_standalone_date(lines[0], today)
        if ambiguous:
            await update.message.reply_text("The first line looks like an ambiguous date. Please use a clear date like 2026-05-19 or 19 May.")
            return True
        if shared_date is not None:
            shared_date_drafts = []
            skipped_lines = []
            for line in lines[1:]:
                draft = parse_expense(
                    line,
                    logged_by=logged_by,
                    me_label=self.settings.me_label,
                    wife_label=self.settings.wife_label,
                    today=shared_date,
                )
                if draft is None:
                    skipped_lines.append(line)
                    continue
                shared_date_drafts.append(
                    replace(
                        draft,
                        raw_input=f"{lines[0]} | {draft.raw_input}",
                        expense_date=shared_date,
                    )
                )
            await self._log_multiline_drafts(update, logged_by, shared_date_drafts, skipped_lines)
            return True

        line_drafts = [
            parse_expense(
                line,
                logged_by=logged_by,
                me_label=self.settings.me_label,
                wife_label=self.settings.wife_label,
                today=today,
            )
            for line in lines
        ]
        dated_line_drafts = [draft for draft in line_drafts if draft is not None and draft.expense_date is not None]
        if dated_line_drafts:
            skipped_lines = [
                line
                for line, draft in zip(lines, line_drafts)
                if draft is None or draft.expense_date is None
            ]
            await self._log_multiline_drafts(update, logged_by, dated_line_drafts, skipped_lines)
            return True

        if line_drafts and all(draft is not None for draft in line_drafts):
            today_line_drafts = [
                replace(draft, expense_date=today)
                for draft in line_drafts
                if draft is not None
            ]
            await self._log_multiline_drafts(update, logged_by, today_line_drafts)
            return True

        return False

    async def _log_multiline_drafts(
        self,
        update: Update,
        logged_by: str,
        drafts: list[ExpenseDraft],
        skipped_lines: list[str] | None = None,
    ) -> None:
        priced = price_drafts(drafts, today=datetime.now(SINGAPORE_TZ).date(), fetch=self.fx_fetch)
        if priced.message:
            if priced.yen and update.effective_user is not None and update.effective_chat is not None:
                self._yen_text[(update.effective_chat.id, update.effective_user.id)] = update.message.text or ""
            await update.message.reply_text(priced.message)
            return
        drafts = list(priced.drafts)
        if self._payment_tracking_enabled():
            payment_ids: list[str] = []
            pending_ids: list[str] = []
            for draft in drafts:
                if draft.category is None or draft.confidence < 0.7 or draft.needs_date_confirmation:
                    pending_ids.append(self._add_pending(draft, logged_by, update, "category", input_type="Text"))
                    continue
                payment_ids.append(self._add_pending(draft, logged_by, update, "payment", input_type="Text"))
            if payment_ids:
                await self._begin_payment_batch(update, payment_ids)
            if pending_ids:
                await update.message.reply_text(
                    "These entries still need a category:\n\n"
                    + "\n".join(pending_ids)
                )
            if not payment_ids and not pending_ids:
                await update.message.reply_text("No new expenses found.")
            if skipped_lines:
                await update.message.reply_text("Skipped lines:\n" + "\n".join(f"- {line}" for line in skipped_lines))
            return

        logged_lines = []
        pending_ids = []
        for draft in drafts:
            if draft.category is None or draft.confidence < 0.7 or draft.needs_date_confirmation:
                pending_ids.append(self._add_pending(draft, logged_by, update, "category"))
                continue
            row = self._expense_row(draft, logged_by, update, draft.category, "Confirmed", "Text")
            logged_line = await self._append_or_hold_duplicate(update, row)
            if logged_line:
                logged_lines.append(logged_line)
        message = "\n\n".join(logged_lines) if logged_lines else "No new expenses logged."
        if pending_ids:
            message += "\n\nPending IDs: " + ", ".join(pending_ids)
        if skipped_lines:
            message += "\n\nSkipped lines:\n" + "\n".join(f"- {line}" for line in skipped_lines)
        await self._post_group_notice(
            lambda: update.message.reply_text(message),
            message,
            update.effective_chat.id,
        )

    async def _reply_with_summary(self, update: Update, text: str) -> None:
        if update.message is None or update.effective_user is None:
            return
        if self.settings.label_for_user(update.effective_user.id) is None:
            await update.message.reply_text("I do not recognize this Telegram user ID yet.")
            return
        today = datetime.now(SINGAPORE_TZ).date()
        period = parse_summary_period(text, today)
        if period is None:
            await update.message.reply_text("Try: summary, summary this month, or summary last month.")
            return
        self._refresh_monthly_summary(period.start.strftime("%Y-%m"))
        records = self.sheets.get_expense_records(self.settings.raw_expenses_sheet)
        if period.end < today.replace(day=1):
            recap = build_month_recap(records, period, previous_month_period(period.start))
            await update.message.reply_text(format_month_recap(recap), parse_mode="HTML", **self._dashboard_link())
            return
        summary = build_spending_summary(records, period)
        await update.message.reply_text(format_spending_summary(summary))

    def _dashboard_link(self) -> dict:
        opener = self.dashboard_open_markup
        if opener is None:
            return {}
        markup = opener(self.settings.dashboard_public_url)
        return {} if markup is None else {"reply_markup": markup}

    async def _reply_with_card_summary(self, update: Update, request: CardSummaryRequest | None = None) -> None:
        if update.message is None or update.effective_user is None:
            return
        request = request or CardSummaryRequest(datetime.now(SINGAPORE_TZ).date(), 0)
        logged_by = self.settings.label_for_user(update.effective_user.id)
        if logged_by is None:
            await update.message.reply_text("I do not recognize this Telegram user ID yet.")
            return
        try:
            config = self._load_payment_config()
        except (RuntimeError, ValueError) as exc:
            await update.message.reply_text(f"Payment setup could not be loaded: {exc}")
            return
        records = self.sheets.get_expense_records(self.settings.raw_expenses_sheet)
        card_usage_records = self.sheets.get_card_usage_records(self.settings.card_usage_sheet) if hasattr(self.sheets, "get_card_usage_records") else []
        items = build_card_summary(
            config,
            records,
            logged_by,
            request.reference_date,
            card_usage_records,
            cycle_offset=request.cycle_offset,
        )
        await update.message.reply_text(format_card_summary(items, title=request.title), do_quote=False)

    async def _reply_with_category_breakdown(self, update: Update, text: str) -> bool:
        if update.message is None or update.effective_user is None:
            return False
        logged_by = self.settings.label_for_user(update.effective_user.id)
        if logged_by is None:
            await update.message.reply_text("I do not recognize this Telegram user ID yet.")
            return True
        request = parse_category_breakdown_request(
            text,
            datetime.now(SINGAPORE_TZ).date(),
            logged_by,
            getattr(self.settings, "me_label", "Me"),
            getattr(self.settings, "wife_label", "My wife"),
        )
        if request is None:
            if looks_like_category_breakdown_request(text):
                await update.message.reply_text(category_breakdown_clarification())
                return True
            return False
        records = self.sheets.get_expense_records(self.settings.raw_expenses_sheet)
        breakdown = build_category_breakdown(records, request)
        await update.message.reply_text(format_category_breakdown(breakdown))
        return True

    async def _reply_with_personal_expense_history(self, update: Update, text: str) -> bool:
        if update.message is None or update.effective_user is None:
            return False
        period = parse_expense_history_period(text, datetime.now(SINGAPORE_TZ).date())
        if period is None:
            if looks_like_expense_history_request(text):
                await update.message.reply_text(expense_history_clarification())
                return True
            return False
        logged_by = self.settings.label_for_user(update.effective_user.id)
        if logged_by is None:
            await update.message.reply_text("I do not recognize this Telegram user ID yet.")
            return True
        records = self.sheets.get_expense_records(self.settings.raw_expenses_sheet)
        history = build_personal_expense_history(records, period, logged_by)
        await update.message.reply_text(format_personal_expense_history(history))
        return True

    async def _change_latest_logged_date(self, update: Update, text: str) -> None:
        if update.message is None or update.effective_user is None:
            return
        logged_by = self.settings.label_for_user(update.effective_user.id)
        if logged_by is None:
            await update.message.reply_text("I do not recognize this Telegram user ID yet.")
            return

        parsed_date, ambiguous = extract_date_phrase(text, datetime.now(SINGAPORE_TZ).date())
        if ambiguous:
            await update.message.reply_text("That date is ambiguous. Try: change spend date to 2026-05-21 or 21 May.")
            return
        if parsed_date is None:
            await update.message.reply_text("I could not read that date. Try: change spend date to 21 May.")
            return

        record = self.sheets.get_last_matching_record(self.settings.raw_expenses_sheet, logged_by)
        if record is None:
            await update.message.reply_text("I could not find a recent logged expense to update.")
            return

        await self._ask_edit_confirmation(
            update,
            [PendingEditChange(record=record, expense_date=parsed_date.isoformat())],
        )

    async def _apply_offered_shop_category(self, update: Update, text: str) -> bool:
        """A reply to the mixed-shop question that names one of the offered categories."""
        if update.message is None or update.effective_user is None:
            return False
        reply = getattr(update.message, "reply_to_message", None)
        if reply is None:
            return False
        replied_text = getattr(reply, "text", None) or getattr(reply, "caption", None) or ""
        if MIXED_SHOP_ASK not in replied_text:
            return False
        entry_id = logged_notice_entry_id(replied_text) or entry_id_in_text(replied_text)
        if not entry_id or not hasattr(self.sheets, "get_state_value") or not hasattr(self.sheets, "get_record_by_id"):
            return False
        raw = self.sheets.get_state_value(self.settings.bot_state_sheet, shop_choice_state_key(entry_id))
        choices = tuple(category for category in shop_choices_from_state(raw) if category in ALL_CATEGORIES)
        if len(choices) < 2:
            return False
        record = self.sheets.get_record_by_id(self.settings.raw_expenses_sheet, entry_id)
        actor = self.settings.label_for_user(update.effective_user.id)
        if actor is None:
            await update.message.reply_text("I do not recognize this Telegram user ID yet.")
            return True
        chosen = resolve_shop_category_reply(text, choices, record, actor)
        if chosen.status == "wrong_person":
            await update.message.reply_text("Only the person who submitted this mail can choose the category.")
            return True
        if chosen.status != "ok" or record is None or chosen.category not in ALL_CATEGORIES:
            return False
        record_shop_category_choice(self.sheets, self.settings.raw_expenses_sheet, record, chosen.category)
        remember_category_choice(self.sheets, record.entry_id, chosen.category)
        try:
            self.sheets.set_state_value(self.settings.bot_state_sheet, shop_choice_state_key(entry_id), "")
        except Exception:
            LOGGER.exception("Could not clear the shop category buttons. The row is already updated.")
        self._refresh_monthly_summary()
        await update.message.reply_text(
            format_saved_row(
                amount=record.amount,
                category=chosen.category,
                expense_date=record.expense_date,
                entry_id=record.entry_id,
                kind="expense",
                payment_method=record.payment_method,
                payment_owner=record.payment_owner or record.logged_by,
                payment_channel=record.payment_channel,
            )
        )
        return True

    async def _apply_linked_category(self, update: Update, text: str) -> bool:
        if update.message is None or match_category(text, tuple(ALL_CATEGORIES)) is None:
            return False
        reply = getattr(update.message, "reply_to_message", None)
        reply_id = getattr(reply, "message_id", None) if reply is not None else None
        if _dashboard_expense.get():
            reply_id = None
        if reply_id in (None, "") and self._matching_pending(update):
            return False
        if _dashboard_expense.get():
            await update.message.reply_text(
                "Nothing is waiting for a category. To change a saved expense, use Fix tagging."
            )
            return True
        last_id = None
        if reply_id is None and hasattr(self.sheets, "get_state_value"):
            last_id = self.sheets.get_state_value(self.settings.bot_state_sheet, LAST_BOT_MESSAGE_KEY)
        linked = category_for_linked_message(
            text,
            tuple(ALL_CATEGORIES),
            reply_message_id=reply_id,
            last_bot_message_id=last_id,
        )
        if linked is None:
            return False
        category, message_id = linked
        records = self.sheets.get_expense_records(self.settings.raw_expenses_sheet)
        record = record_for_message_id(records, message_id)
        if record is None:
            return False
        if update.effective_user is None or self.settings.label_for_user(update.effective_user.id) is None:
            await update.message.reply_text("I do not recognize this Telegram user ID yet.")
            return True
        if category.casefold().startswith("income -"):
            transaction_type = "Income"
        elif record.transaction_type.casefold() == "fixed" or record.input_type.casefold() == "fixed":
            transaction_type = "Fixed"
        else:
            transaction_type = "Expense"
        updates = {"category": category, "transaction_type": transaction_type}
        if transaction_type == "Income":
            updates["payment_method"] = ""
            updates["payment_owner"] = ""
            updates["payment_channel"] = ""
        self.sheets.update_expense_record(self.settings.raw_expenses_sheet, record.row_number, **updates)
        remember_category_choice(self.sheets, record.entry_id, category)
        apply_email_shop_correction(
            self.sheets,
            self.settings.category_keywords_sheet,
            record,
            category,
            records,
        )
        self._refresh_monthly_summary()
        kind = "income" if transaction_type == "Income" else expense_kind(transaction_type, record.input_type)
        await update.message.reply_text(
            format_saved_row(
                amount=record.amount,
                category=category,
                expense_date=record.expense_date,
                entry_id=record.entry_id,
                kind=kind,
                payment_method="" if transaction_type == "Income" else record.payment_method,
                payment_owner="" if transaction_type == "Income" else record.payment_owner,
                payment_channel="" if transaction_type == "Income" else record.payment_channel,
            )
        )
        return True

    async def _apply_immediate_edit(self, update: Update, text: str) -> bool:
        parsed = parse_immediate_edit(text)
        if parsed is None or update.message is None or update.effective_user is None:
            return False

        logged_by = self.settings.label_for_user(update.effective_user.id)
        if logged_by is None:
            await update.message.reply_text("I do not recognize this Telegram user ID yet.")
            return True

        records = self.sheets.get_expense_records(self.settings.raw_expenses_sheet)
        usages = []
        if hasattr(self.sheets, "get_card_usage_records"):
            usages = self.sheets.get_card_usage_records(getattr(self.settings, "card_usage_sheet", "Card Usage"))
        reply = getattr(update.message, "reply_to_message", None)
        reply_id = None
        reply_entry_id = None
        if reply is not None and not _dashboard_expense.get():
            reply_id = getattr(reply, "message_id", None)
            replied_text = getattr(reply, "text", None) or getattr(reply, "caption", None) or ""
            reply_entry_id = entry_id_in_text(replied_text)
        explicit_reply = reply_id not in (None, "") or reply_entry_id not in (None, "")
        if not explicit_reply and self._matching_pending(update):
            return False
        last_id = None
        if (
            not explicit_reply
            and not _dashboard_expense.get()
            and hasattr(self.sheets, "get_state_value")
            and hasattr(self.settings, "bot_state_sheet")
        ):
            last_id = self.sheets.get_state_value(self.settings.bot_state_sheet, LAST_BOT_MESSAGE_KEY)
        found = row_for_immediate_correction(
            records,
            usages,
            logged_by,
            reply_message_id=reply_id,
            reply_entry_id=reply_entry_id,
            last_bot_message_id=last_id,
        )
        if found is None:
            await update.message.reply_text("I could not find a recent logged row to update.")
            return True

        source, record = found
        if source == "card_usage":
            kind = "card_only"
            current_method = record.payment_method
            current_owner = record.payment_owner or record.logged_by
            current_channel = record.payment_channel
            current_category = ""
            current_date = record.usage_date
            sheet_name = getattr(self.settings, "card_usage_sheet", "Card Usage")
        else:
            kind = expense_kind(record.transaction_type, record.input_type)
            current_method = "" if kind == "income" else record.payment_method
            current_owner = "" if kind == "income" else (record.payment_owner or record.logged_by)
            current_channel = "" if kind == "income" else record.payment_channel
            current_category = record.category
            current_date = record.expense_date
            sheet_name = self.settings.raw_expenses_sheet

        payment_config = None
        if parsed.field in {"card", "channel"}:
            if not self._payment_tracking_enabled():
                await update.message.reply_text("I could not read the card list just now. Nothing was changed.")
                return True
            try:
                payment_config = self._load_payment_config()
            except Exception:
                LOGGER.exception("Could not read payment setup for an immediate edit. Nothing was changed.")
                await update.message.reply_text("I could not read the card list just now. Nothing was changed.")
                return True

        planned = plan_edit(
            kind=kind,
            field=parsed.field,
            value=parsed.value,
            current_method=current_method,
            current_owner=current_owner,
            current_channel=current_channel,
            payment_config=payment_config,
        )
        if not planned.ok:
            await update.message.reply_text(planned.message)
            return True

        if source == "card_usage":
            usage_updates = {}
            if planned.amount is not None:
                usage_updates["amount"] = planned.amount
            if planned.touch_payment:
                usage_updates["payment_method"] = planned.payment_method
                usage_updates["payment_owner"] = planned.payment_owner
                usage_updates["payment_channel"] = planned.payment_channel
            self.sheets.update_card_usage_record(sheet_name, record.row_number, **usage_updates)
        else:
            updates = {}
            if planned.amount is not None:
                updates["amount"] = planned.amount
            if planned.category is not None:
                updates["category"] = planned.category
                updates["transaction_type"] = planned.transaction_type
            if planned.touch_payment:
                updates["payment_method"] = planned.payment_method
                updates["payment_owner"] = planned.payment_owner
                updates["payment_channel"] = planned.payment_channel
            self.sheets.update_expense_record(sheet_name, record.row_number, **updates)
            if planned.category is not None:
                remember_category_choice(self.sheets, record.entry_id, planned.category)
                apply_email_shop_correction(
                    self.sheets,
                    self.settings.category_keywords_sheet,
                    record,
                    planned.category,
                    records,
                )
            if planned.amount is not None or planned.category is not None:
                self._refresh_monthly_summary()

        message = format_saved_row(
            amount=planned.amount if planned.amount is not None else record.amount,
            category=planned.category if planned.category is not None else current_category,
            expense_date=current_date,
            entry_id=record.entry_id,
            kind=kind,
            payment_method=planned.payment_method if planned.touch_payment else current_method,
            payment_owner=planned.payment_owner if planned.touch_payment else current_owner,
            payment_channel=planned.payment_channel if planned.touch_payment else current_channel,
            showed_payment=planned.touch_payment,
        )
        if (
            planned.touch_payment
            and planned.payment_channel == ""
            and payment_config is not None
            and planned.payment_method
            and planned.payment_owner
            and len(payment_config.channel_options_for(planned.payment_owner, planned.payment_method)) > 1
        ):
            message += " This card has more than one channel, so I left the channel blank."
        await update.message.reply_text(message)
        return True

    async def _ask_edit_confirmation(self, update: Update, changes: list[PendingEditChange]) -> None:
        if update.message is None or update.effective_user is None:
            return
        key = (update.effective_chat.id, update.effective_user.id)
        self.pending_edits[key] = PendingEdit(
            changes=changes,
            chat_id=update.effective_chat.id,
            requested_by_user_id=update.effective_user.id,
            created_at=datetime.now(SINGAPORE_TZ),
        )
        title = "Change this expense?" if len(changes) == 1 else "Change these expenses?"
        lines = [title]
        for index, change in enumerate(changes, start=1):
            prefix = f"{index}. " if len(changes) > 1 else ""
            lines.append(f"{prefix}Before: {self._delete_candidate_line(change.record)}")
            lines.append(f"{prefix}After: {self._edit_after_line(change)}")
        lines.append("Reply: yes to update, or cancel.")
        await update.message.reply_text("\n\n".join(lines))

    def _clarification_record(self, intent: ExpenseIntent, by_id: dict[str, ExpenseRecord]) -> ExpenseRecord | None:
        candidate_ids = [intent.clarification_entry_id, *intent.entry_ids]
        candidate_ids.extend(
            re.findall(r"\b[a-f0-9]{6}\b", intent.clarification_question or "", flags=re.IGNORECASE)
        )
        records = {by_id[entry_id] for entry_id in candidate_ids if entry_id in by_id}
        return next(iter(records)) if len(records) == 1 else None

    async def _ask_for_edit_date(self, update: Update, record: ExpenseRecord) -> None:
        if update.message is None or update.effective_user is None:
            return
        key = (update.effective_chat.id, update.effective_user.id)
        self.pending_edit_dates[key] = PendingEditDate(
            record=record,
            chat_id=update.effective_chat.id,
            requested_by_user_id=update.effective_user.id,
            created_at=datetime.now(SINGAPORE_TZ),
        )
        await update.message.reply_text(
            f"Which date should I change {self._delete_candidate_line(record)} to?\n\n"
            "Reply with a date such as 30 June 2026, or cancel."
        )

    async def _handle_pending_edit_date_reply(self, update: Update, text: str, lowered: str) -> bool:
        if update.message is None or update.effective_user is None:
            return False
        key = (update.effective_chat.id, update.effective_user.id)
        pending = self.pending_edit_dates.get(key)
        if pending is None:
            return False

        if lowered in {"cancel", "no", "stop", "never mind", "nevermind"}:
            self.pending_edit_dates.pop(key, None)
            await update.message.reply_text("Date change cancelled.")
            return True

        parsed_date, ambiguous = extract_date_phrase(text, datetime.now(SINGAPORE_TZ).date())
        if ambiguous:
            await update.message.reply_text("That date is ambiguous. Try 30 June 2026, or cancel.")
            return True
        if parsed_date is None:
            await update.message.reply_text("I am waiting for the new date. Reply with a date such as 30 June 2026, or cancel.")
            return True

        self.pending_edit_dates.pop(key, None)
        await self._ask_edit_confirmation(
            update,
            [PendingEditChange(record=pending.record, expense_date=parsed_date.isoformat())],
        )
        return True

    async def _handle_pending_edit_reply(self, update: Update, lowered: str) -> bool:
        if update.message is None or update.effective_user is None:
            return False
        key = (update.effective_chat.id, update.effective_user.id)
        pending = self.pending_edits.get(key)
        if pending is None:
            return False

        if lowered in {"cancel", "no", "stop", "never mind", "nevermind"}:
            self.pending_edits.pop(key, None)
            await update.message.reply_text("Update cancelled.")
            return True

        if lowered not in {"yes", "y", "confirm", "update", "update it", "confirm update"}:
            return False

        self.pending_edits.pop(key, None)
        records = self.sheets.get_expense_records(self.settings.raw_expenses_sheet)
        updated_lines = []
        for change in pending.changes:
            self.sheets.update_expense_record(
                self.settings.raw_expenses_sheet,
                change.record.row_number,
                amount=change.amount,
                category=change.category,
                description=change.description,
                expense_date=change.expense_date,
                transaction_type=_transaction_type_for_category(change.category, change.record.input_type) if change.category else None,
            )
            if change.category:
                remember_category_choice(self.sheets, change.record.entry_id, change.category)
                apply_email_shop_correction(
                    self.sheets,
                    self.settings.category_keywords_sheet,
                    change.record,
                    change.category,
                    records,
                )
            updated_lines.append(f"Updated {self._edit_after_line(change)}")
        self._refresh_monthly_summary()
        await update.message.reply_text("\n\n".join(updated_lines))
        return True

    def _edit_after_line(self, change: PendingEditChange) -> str:
        amount = change.amount if change.amount is not None else change.record.amount
        category = change.category or change.record.category
        date_value = change.expense_date or change.record.expense_date
        try:
            date_text = datetime.fromisoformat(date_value).strftime("%-d %B %Y")
        except ValueError:
            date_text = date_value
        return f"${amount:.2f} logged as {category} - {date_text} [{change.record.entry_id}]"

    async def _handle_reply_delete(self, update: Update, lowered: str) -> bool:
        if lowered != "delete" or update.message is None or update.effective_user is None:
            return False
        reply = getattr(update.message, "reply_to_message", None)
        if reply is None:
            return False
        if self.settings.label_for_user(update.effective_user.id) is None:
            await update.message.reply_text("I do not recognize this Telegram user ID yet.")
            return True
        replied_text = getattr(reply, "text", None) or getattr(reply, "caption", None) or ""
        entry_id = entry_id_in_text(replied_text)
        if not entry_id:
            await update.message.reply_text("Reply to the logged message to delete that row.")
            return True
        record = self.sheets.get_record_by_id(self.settings.raw_expenses_sheet, entry_id)
        if record is None:
            await update.message.reply_text("I could not find that expense anymore. It may already be deleted.")
            return True
        deleted = self.sheets.delete_entry_by_id(self.settings.raw_expenses_sheet, record.entry_id)
        if not deleted:
            await update.message.reply_text("I could not find that expense anymore. It may already be deleted.")
            return True
        for key, pending in list(self.pending_deletes.items()):
            if pending.record.entry_id.lower() == record.entry_id.lower():
                self.pending_deletes.pop(key, None)
        self._refresh_monthly_summary()
        await update.message.reply_text(f"Deleted {self._delete_candidate_line(record)}.")
        return True

    async def _ask_delete_confirmation(
        self,
        update: Update,
        record: ExpenseRecord,
        logged_by_restriction: str | None = None,
    ) -> None:
        if update.message is None or update.effective_user is None:
            return
        key = (update.effective_chat.id, update.effective_user.id)
        self.pending_deletes[key] = PendingDelete(
            record=record,
            chat_id=update.effective_chat.id,
            requested_by_user_id=update.effective_user.id,
            created_at=datetime.now(SINGAPORE_TZ),
            logged_by_restriction=logged_by_restriction,
        )
        await update.message.reply_text(
            f"Delete {self._delete_candidate_line(record)}?\n\n"
            "Reply: yes to delete, or cancel."
        )

    async def _handle_pending_delete_reply(self, update: Update, lowered: str) -> bool:
        if update.message is None or update.effective_user is None:
            return False
        key = (update.effective_chat.id, update.effective_user.id)
        pending = self.pending_deletes.get(key)
        if pending is None:
            return False

        if lowered in {"cancel", "no", "stop", "never mind", "nevermind"}:
            self.pending_deletes.pop(key, None)
            await update.message.reply_text("Delete cancelled.")
            return True

        if lowered not in {"yes", "y", "confirm", "delete it", "yes delete", "confirm delete"}:
            return False

        deleted = self.sheets.delete_entry_by_id(
            self.settings.raw_expenses_sheet,
            pending.record.entry_id,
            logged_by=pending.logged_by_restriction,
        )
        self.pending_deletes.pop(key, None)
        if deleted:
            self._refresh_monthly_summary()
            await update.message.reply_text(f"Deleted {self._delete_candidate_line(pending.record)}.")
        else:
            await update.message.reply_text("I could not find that expense anymore. It may already be deleted.")
        return True

    def _delete_candidate_line(self, record: ExpenseRecord) -> str:
        try:
            date_text = datetime.fromisoformat(record.expense_date).strftime("%-d %B %Y")
        except ValueError:
            date_text = record.expense_date
        return f"${record.amount:.2f} logged as {record.category} - {date_text} [{record.entry_id}]"

    async def _append_or_hold_duplicate(self, update: Update, row: ExpenseRow, pending_id: str | None = None) -> str | None:
        message = update.message
        if message is None and update.callback_query is not None:
            message = update.callback_query.message
        if message is None or update.effective_user is None:
            return None
        duplicate = self._find_duplicate(row)
        if duplicate is None:
            self._append_expense(row)
            self._remember_logged(row)
            await self._send_card_use_warning(row)
            return self._logged_line(row)

        key = (update.effective_chat.id, update.effective_user.id)
        self.pending_duplicates[key] = PendingDuplicate(
            row=row,
            existing_record=duplicate,
            chat_id=update.effective_chat.id,
            requested_by_user_id=update.effective_user.id,
            created_at=datetime.now(SINGAPORE_TZ),
            pending_id=pending_id,
        )
        await message.reply_text(self._duplicate_prompt(row, duplicate))
        return None

    async def _handle_pending_duplicate_reply(self, update: Update, lowered: str) -> bool:
        if update.message is None or update.effective_user is None:
            return False
        key = (update.effective_chat.id, update.effective_user.id)
        pending = self.pending_duplicates.get(key)
        if pending is None:
            return False

        if lowered in {"cancel", "no", "discard", "delete", "delete duplicate"}:
            self._drop_duplicate_copies(pending)
            if pending.pending_id is not None:
                self.pending.pop(pending.pending_id, None)
            if key in self.pending_payment_batches:
                await update.message.reply_text(DUPLICATE_NOT_LOGGED_TEXT)
                await self._continue_payment_batch(update)
                return True
            remaining = self._matching_pending(update, latest_batch_only=True) or self._matching_pending(update)
            if remaining:
                await update.message.reply_text(
                    DUPLICATE_NOT_LOGGED_TEXT
                    + "\n\n"
                    + self._pending_summary(update, "Pending expenses still need your decision:")
                )
            else:
                await update.message.reply_text(DUPLICATE_NOT_LOGGED_TEXT)
            return True

        if lowered != "confirm":
            await update.message.reply_text(self._duplicate_prompt(pending.row, pending.existing_record))
            return True

        self._drop_duplicate_copies(pending)
        self._append_expense(pending.row)
        self._remember_logged(pending.row)
        await self._send_card_use_warning(pending.row)
        if pending.pending_id is not None:
            self.pending.pop(pending.pending_id, None)
        if key in self.pending_payment_batches:
            notice = self._logged_line(pending.row)
            await self._post_group_notice(
                lambda: update.message.reply_text(notice),
                notice,
                update.effective_chat.id,
            )
            await self._continue_payment_batch(update)
            return True
        remaining = self._matching_pending(update, latest_batch_only=True) or self._matching_pending(update)
        if remaining:
            notice = (
                self._logged_line(pending.row)
                + "\n\n"
                + self._pending_summary(update, "Pending expenses still need your decision:")
            )
        else:
            notice = self._logged_line(pending.row)
        await self._post_group_notice(
            lambda: update.message.reply_text(notice),
            notice,
            update.effective_chat.id,
        )
        return True

    def _find_duplicate(self, row: ExpenseRow) -> ExpenseRecord | None:
        if row.transaction_type.lower() == "fixed" or row.input_type.lower() == "fixed":
            return None
        recent_duplicate = self._find_recent_duplicate(row)
        if recent_duplicate is not None:
            return recent_duplicate
        records = self.sheets.get_expense_records(self.settings.raw_expenses_sheet)
        row_date = row.timestamp.strftime("%Y-%m-%d")
        for record in reversed(records):
            if (
                record.status.lower() != "confirmed"
                or record.transaction_type.lower() == "fixed"
                or record.input_type.lower() == "fixed"
            ):
                continue
            if record.expense_date == row_date and record.amount == row.amount and record.category == row.category:
                return record
        return None

    def _remember_logged(self, row: ExpenseRow) -> None:
        now = datetime.now(SINGAPORE_TZ)
        cutoff = now - RECENT_DUPLICATE_WINDOW
        self.recent_logged = [item for item in self.recent_logged if item.logged_at >= cutoff]
        self.recent_logged.append(RecentLoggedExpense(row=row, logged_at=now))

    def _find_recent_duplicate(self, row: ExpenseRow) -> ExpenseRecord | None:
        now = datetime.now(SINGAPORE_TZ)
        cutoff = now - RECENT_DUPLICATE_WINDOW
        self.recent_logged = [item for item in self.recent_logged if item.logged_at >= cutoff]
        row_date = row.timestamp.strftime("%Y-%m-%d")
        for item in reversed(self.recent_logged):
            existing = item.row
            if (
                existing.status.lower() == "confirmed"
                and existing.transaction_type.lower() != "fixed"
                and existing.input_type.lower() != "fixed"
                and existing.timestamp.strftime("%Y-%m-%d") == row_date
                and existing.amount == row.amount
                and existing.category == row.category
            ):
                return ExpenseRecord(
                    row_number=0,
                    entry_id=existing.entry_id,
                    timestamp=existing.timestamp.strftime("%H:%M:%S"),
                    expense_date=existing.timestamp.strftime("%Y-%m-%d"),
                    month=existing.timestamp.strftime("%Y-%m"),
                    logged_by=existing.logged_by,
                    raw_input=existing.raw_input,
                    amount=existing.amount,
                    category=existing.category,
                    description=existing.description,
                    input_type=existing.input_type,
                    status=existing.status,
                    transaction_type=existing.transaction_type,
                )
        return None

    def _duplicate_prompt(self, row: ExpenseRow, existing: ExpenseRecord) -> str:
        return (
            "Possible duplicate found:\n\n"
            f"Existing: {self._delete_candidate_line(existing)}\n\n"
            f"New: ${row.amount:.2f} to {row.category} - {self._human_date(row.timestamp.date())} - {row.description}\n\n"
            'Reply: "confirm" to log anyway or "cancel" to delete'
        )

    def _add_fixed_expenses_for_month(
        self,
        month_date,
        logged_by: str,
        chat_id: int | str,
        message_id: int | str,
        fixed_items: list[dict[str, str | Decimal]] | None = None,
    ) -> FixedAddResult:
        fixed = fixed_items if fixed_items is not None else self.sheets.get_fixed_expenses(self.settings.fixed_expenses_sheet)
        if not fixed:
            return FixedAddResult(0)

        expense_date = _last_day_of_month(month_date)
        self.sheets.delete_fixed_expenses_for_month(self.settings.raw_expenses_sheet, month_date.strftime("%Y-%m"))
        added_ids: list[str] = []
        for item in fixed:
            category = str(item["category"])
            row = ExpenseRow(
                entry_id=uuid.uuid4().hex[:6],
                timestamp=datetime.combine(expense_date, time(hour=9), SINGAPORE_TZ),
                logged_by=logged_by,
                raw_input=f"Fixed expense confirmation: {category}",
                amount=item["amount"],
                category=category,
                description=str(item.get("notes") or category),
                input_type="Fixed",
                status="Confirmed",
                telegram_chat_id=chat_id,
                telegram_message_id=sheet_message_id(message_id),
                transaction_type="Fixed",
            )
            self.sheets.append_expense(self.settings.raw_expenses_sheet, row)
            added_ids.append(row.entry_id)
        return FixedAddResult(len(added_ids), tuple(added_ids))

    async def _handle_email_command(self, update: Update, text: str) -> None:
        if update.message is None or update.effective_user is None:
            return
        if self.settings.label_for_user(update.effective_user.id) is None:
            await update.message.reply_text("I do not recognize this Telegram user ID yet.")
            return
        service = self.email_service
        if service is None:
            await update.message.reply_text("Email logging is off.")
            return
        for reply in service.handle_command(text):
            await update.message.reply_text(reply, reply_markup=self.shop_category_markup(reply))

    def log_email_row(self, row: ExpenseRow) -> WriteOutcome:
        # Mail is logged immediately. The Gmail message id still blocks the same mail.
        self._append_expense(row)
        self._remember_logged(row)
        self._schedule_card_use_warning(row)
        return WriteOutcome(logged=True, text=self._email_logged_line(row))

    def _drop_duplicate_copies(self, pending: PendingDuplicate) -> None:
        entry_id = pending.row.entry_id
        for key in [key for key, item in self.pending_duplicates.items() if item.row.entry_id == entry_id]:
            self.pending_duplicates.pop(key, None)

    def remember_email_notice(self, text: str, message_id: int | str) -> None:
        try:
            self.sheets.set_state_value(self.settings.bot_state_sheet, LAST_BOT_MESSAGE_KEY, str(message_id))
        except Exception:
            LOGGER.exception("Could not store the latest bot message id.")
        entry_id = logged_notice_entry_id(text)
        if not entry_id or not hasattr(self.sheets, "get_record_by_id"):
            return
        try:
            record = self.sheets.get_record_by_id(self.settings.raw_expenses_sheet, entry_id)
            if record is None:
                return
            self.sheets.update_expense_record(
                self.settings.raw_expenses_sheet,
                record.row_number,
                telegram_message_id=str(message_id),
            )
        except Exception:
            LOGGER.exception("Could not store the Telegram message id. The purchase is still logged.")

    def _email_logged_line(self, row: ExpenseRow) -> str:
        return email_logged_text(row)

    def _append_expense(self, row: ExpenseRow) -> None:
        self.sheets.append_expense(self.settings.raw_expenses_sheet, row)
        self._refresh_monthly_summary(row.timestamp.strftime("%Y-%m"))

    def _refresh_monthly_summary(
        self,
        include_month: str | None = None,
        fixed_month_date=None,
        fixed_items: list[dict[str, str | Decimal]] | None = None,
    ) -> None:
        records = self.sheets.get_expense_records(self.settings.raw_expenses_sheet)
        fixed_overrides = self._fixed_summary_overrides(fixed_month_date, fixed_items)
        table = build_monthly_summary_table(records, include_month=include_month, fixed_overrides=fixed_overrides)
        self.sheets.update_monthly_summary(self.settings.monthly_summary_sheet, table)

    def _fixed_summary_overrides(
        self,
        month_date,
        fixed_items: list[dict[str, str | Decimal]] | None,
    ) -> dict[str, dict[str, Decimal]]:
        """Reviewed fixed amounts only. Expense rows in that category are added on top."""
        if month_date is None or not fixed_items:
            return {}
        month = month_date.strftime("%Y-%m")
        return {
            month: {
                str(item["category"]): Decimal(str(item["amount"]))
                for item in fixed_items
            }
        }

    async def run_monthly_scheduler(self, bot) -> None:
        while True:
            try:
                await self._run_monthly_checks(bot, datetime.now(SINGAPORE_TZ))
            except Exception:
                LOGGER.exception("Monthly scheduler check failed")
            await asyncio.sleep(60)

    async def _run_monthly_checks(self, bot, now: datetime) -> None:
        if self.settings.telegram_chat_id is None:
            return

        today = now.date()
        if now.hour == 9 and today == _last_day_of_month(today):
            await self._send_fixed_expense_reminder(bot, today)
        if today.day == 1 and now.hour >= 9:
            await self._send_previous_month_summary(bot, today)

    async def _send_fixed_expense_reminder(self, bot, today) -> None:
        target_month = today.strftime("%Y-%m")
        state_key = f"fixed_reminder_sent:{target_month}"
        if self.sheets.get_state_value(self.settings.bot_state_sheet, state_key) == "yes":
            return

        try:
            fixed = self.sheets.get_fixed_expenses(self.settings.fixed_expenses_sheet)
        except ValueError as exc:
            await bot.send_message(chat_id=self.settings.telegram_chat_id, text=str(exc))
            self.sheets.set_state_value(self.settings.bot_state_sheet, state_key, "yes")
            return
        if not fixed:
            message = f"No active fixed expenses found for {_month_label(today)}."
        else:
            review = FixedReview(
                month_date=today,
                items=[dict(item) for item in fixed],
                chat_id=self.settings.telegram_chat_id,
                created_at=datetime.now(SINGAPORE_TZ),
            )
            self.pending_fixed_reviews[self.settings.telegram_chat_id] = review
            message = self._fixed_review_message(review)

        await bot.send_message(chat_id=self.settings.telegram_chat_id, text=message)
        self.sheets.set_state_value(self.settings.bot_state_sheet, state_key, "yes")

    async def _send_previous_month_summary(self, bot, today) -> None:
        period = previous_month_period(today)
        target_month = period.start.strftime("%Y-%m")
        state_key = f"final_summary_sent:{target_month}"
        if self.sheets.get_state_value(self.settings.bot_state_sheet, state_key) == "yes":
            return

        self._refresh_monthly_summary(target_month)
        records = self.sheets.get_expense_records(self.settings.raw_expenses_sheet)
        recap = build_month_recap(records, period, previous_month_period(period.start))
        await bot.send_message(
            chat_id=self.settings.telegram_chat_id,
            text=format_month_recap(recap),
            parse_mode="HTML",
            **self._dashboard_link(),
        )
        self.sheets.set_state_value(self.settings.bot_state_sheet, state_key, "yes")

    def attach_household_sender(self, bot, loop) -> None:
        self.household_bot = bot
        self._household_loop = loop

    def _schedule_card_use_warning(self, row: ExpenseRow | CardUsageRow) -> None:
        if self.household_bot is None or self._household_loop is None:
            return
        asyncio.run_coroutine_threadsafe(self._send_card_use_warning(row), self._household_loop)

    async def _send_card_use_warning(self, row: ExpenseRow | CardUsageRow) -> None:
        if self.household_bot is None or getattr(self.settings, "telegram_chat_id", None) is None:
            return
        entry_id = str(getattr(row, "entry_id", "") or "")
        if not entry_id:
            return
        note_key = card_use_note_key(entry_id)
        try:
            if self.sheets.get_state_value(self.settings.bot_state_sheet, note_key) == "yes":
                return
            warning = self._card_warning_for_use(row)
        except Exception:
            LOGGER.exception("Card limit warning was not sent")
            return
        if warning is None:
            return
        opened_key = card_limit_opened_key(
            warning.owner,
            warning.payment_method,
            warning.period_start,
            warning.limit_category,
            warning.limit_channel,
        )
        wrote_opened = False
        self.sheets.set_state_value(self.settings.bot_state_sheet, note_key, "yes")
        if warning.kind is CardWarningKind.FIRST and self.sheets.get_state_value(self.settings.bot_state_sheet, opened_key) != "yes":
            self.sheets.set_state_value(self.settings.bot_state_sheet, opened_key, "yes")
            wrote_opened = True
        text = f"{_owner_mention(self.settings, warning.owner)} {html.escape(format_card_limit_warning(warning))}"
        try:
            await self.household_bot.send_message(
                chat_id=self.settings.telegram_chat_id,
                text=text,
                parse_mode="HTML",
            )
        except Exception:
            self.sheets.set_state_value(self.settings.bot_state_sheet, note_key, "")
            if wrote_opened:
                self.sheets.set_state_value(self.settings.bot_state_sheet, opened_key, "")
            LOGGER.exception("Card limit warning was not sent")

    def _card_warning_for_use(self, row: ExpenseRow | CardUsageRow):
        if str(getattr(row, "transaction_type", "Expense")).casefold() in {"income", "fixed"}:
            return None
        if str(getattr(row, "input_type", "")).casefold() == "fixed":
            return None
        owner = (getattr(row, "payment_owner", "") or getattr(row, "logged_by", "") or "").strip()
        method_name = (getattr(row, "payment_method", "") or "").strip()
        if not owner or not method_name:
            return None
        config = self._load_payment_config()
        method = config.method_for(owner, method_name)
        if method is None or not method.is_credit_card:
            return None
        when = row.timestamp.date()
        records = list(self.sheets.get_expense_records(self.settings.raw_expenses_sheet))
        if hasattr(self.sheets, "get_card_usage_records"):
            usage_records = list(self.sheets.get_card_usage_records(self.settings.card_usage_sheet))
        else:
            usage_records = []
        if isinstance(row, CardUsageRow):
            usage_records = _include_card_use(usage_records, _usage_record(row))
        else:
            records = _include_card_use(records, _expense_record(row))
        items = build_card_summary(config, records, owner, when, usage_records)
        item = next((candidate for candidate in items if candidate.payment_method.name.casefold() == method.name.casefold()), None)
        if item is None:
            return None
        card_only = isinstance(row, CardUsageRow)
        category = "" if card_only else str(getattr(row, "category", "") or "")
        channel = str(getattr(row, "payment_channel", "") or "")

        def opened_for(limit_category: str, limit_channel: str) -> bool:
            opened_key = card_limit_opened_key(
                item.payment_method.owner,
                item.payment_method.name,
                item.period_start,
                limit_category,
                limit_channel,
            )
            return self.sheets.get_state_value(self.settings.bot_state_sheet, opened_key) == "yes"

        return card_use_warning(
            items,
            method.name,
            category=category,
            channel=channel,
            card_only=card_only,
            opened_for=opened_for,
        )

    def _pending_extractions_message(self, expenses, logged_by: str, update: Update, reason: str, title: str) -> str:
        lines = [title]
        pending_ids = []
        batch_id = self._new_pending_batch(update)
        for expense in expenses:
            if expense.amount is None:
                continue
            category = _normalize_category(expense.category or "")
            if category not in VARIABLE_CATEGORIES:
                category = None
            expense_date = None
            if expense.date:
                try:
                    expense_date = datetime.fromisoformat(expense.date).date()
                except ValueError:
                    expense_date = None
            draft = ExpenseDraft(
                raw_input=f"{reason}: {expense.description or 'expense'}",
                amount=Decimal(str(expense.amount)),
                category=category,
                description=expense.description or f"{reason} expense",
                confidence=expense.confidence,
                expense_date=expense_date,
                needs_date_confirmation=False,
            )
            pending_id = self._add_pending(
                draft,
                logged_by,
                update,
                reason,
                batch_id=batch_id,
                input_type=reason.title(),
            )
            pending_ids.append(pending_id)
            date_text = self._human_date(expense_date or datetime.now(SINGAPORE_TZ).date())
            category_text = category or "category unclear"
            lines.append(
                f"{len(pending_ids)}. ${draft.amount:.2f} to {category_text} - "
                f"{date_text} - {draft.description} [{pending_id}]"
            )

        if not pending_ids:
            return "I could not find a clear expense to log."
        lines.append("Reply: confirm all")
        lines.append("Or say: confirm the first entry, change the second one to Groceries")
        return "\n\n".join(lines)

    def _matching_pending(self, update: Update, latest_batch_only: bool = False) -> list[tuple[str, PendingExpense]]:
        if update.effective_user is None:
            return []
        logged_by = self.settings.label_for_user(update.effective_user.id)
        if logged_by is None:
            return []
        latest_batch_id = self._latest_pending_batch_id(update)
        return [
            (pending_id, pending)
            for pending_id, pending in self.pending.items()
            if pending.logged_by == logged_by and pending.chat_id == update.effective_chat.id
            and (not latest_batch_only or (latest_batch_id is not None and pending.batch_id == latest_batch_id))
        ]

    def _latest_pending_batch_id(self, update: Update) -> str | None:
        if update.effective_user is None:
            return None
        return self.latest_pending_batch.get((update.effective_chat.id, update.effective_user.id))

    def _new_pending_batch(self, update: Update) -> str:
        batch_id = uuid.uuid4().hex[:8]
        if update.effective_user is not None:
            self.latest_pending_batch[(update.effective_chat.id, update.effective_user.id)] = batch_id
        return batch_id

    def _update_pending_dates(self, update: Update, parsed_date) -> bool:
        changed = False
        matching = self._matching_pending(update, latest_batch_only=True) or self._matching_pending(update)
        for pending_id, pending in matching:
            draft = pending.draft
            self.pending[pending_id] = PendingExpense(
                draft=ExpenseDraft(
                    raw_input=draft.raw_input,
                    amount=draft.amount,
                    category=draft.category,
                    description=draft.description,
                    confidence=draft.confidence,
                    expense_date=parsed_date,
                    needs_date_confirmation=False,
                ),
                logged_by=pending.logged_by,
                chat_id=pending.chat_id,
                message_id=pending.message_id,
                created_at=pending.created_at,
                reason=pending.reason,
                batch_id=pending.batch_id,
                category_options=pending.category_options,
                input_type=pending.input_type,
                payment_options=pending.payment_options,
            )
            changed = True
        return changed

    def _pending_summary(self, update: Update, title: str) -> str:
        lines = [title]
        matching = self._matching_pending(update, latest_batch_only=True) or self._matching_pending(update)
        for index, (pending_id, pending) in enumerate(matching, start=1):
            date_value = pending.draft.expense_date or datetime.now(SINGAPORE_TZ).date()
            category = pending.draft.category or "category unclear"
            lines.append(
                f"{index}. ${pending.draft.amount:.2f} to {category} - "
                f"{self._human_date(date_value)} - {pending.draft.description} [{pending_id}]"
            )
        lines.append("Reply: confirm all")
        matching_count = len(self._matching_pending(update, latest_batch_only=True) or self._matching_pending(update))
        if matching_count > 1:
            lines.append("Or: confirm 1 and 3")
        lines.append("Or: cancel")
        return "\n\n".join(lines)

    def _cancel_visible_pending(self, update: Update) -> int:
        matching = self._matching_pending(update, latest_batch_only=True) or self._matching_pending(update)
        for pending_id, _pending in matching:
            self.pending.pop(pending_id, None)
        if update.effective_user is not None:
            latest_key = (update.effective_chat.id, update.effective_user.id)
            latest_batch_id = self.latest_pending_batch.get(latest_key)
            logged_by = self.settings.label_for_user(update.effective_user.id)
            if latest_batch_id is not None and not any(
                pending.batch_id == latest_batch_id
                and pending.chat_id == update.effective_chat.id
                and pending.logged_by == logged_by
                for pending in self.pending.values()
            ):
                self.latest_pending_batch.pop(latest_key, None)
        return len(matching)

    async def _handle_ai_pending_instruction(self, update: Update, text: str) -> bool:
        ai = self._ai()
        if ai is None or update.message is None:
            return False

        matching = self._matching_pending(update, latest_batch_only=True) or self._matching_pending(update)
        if not matching:
            return False

        pending_lines = [
            f"{index}. {pending_id}: ${pending.draft.amount:.2f} | {pending.draft.category or 'category unclear'} | "
            f"{self._human_date(pending.draft.expense_date or datetime.now(SINGAPORE_TZ).date())} | {pending.draft.description}"
            for index, (pending_id, pending) in enumerate(matching, start=1)
        ]
        instruction = ai.interpret_pending_instruction(text, pending_lines, datetime.now(SINGAPORE_TZ).date())

        if instruction.action == "clarify":
            await update.message.reply_text(instruction.clarification_question or "Which pending entry should I change?")
            return True

        if instruction.action == "ignore":
            return False

        if instruction.update_positions:
            category = _normalize_category(instruction.category) if instruction.category else None
            if category is not None and category not in VARIABLE_CATEGORIES:
                await update.message.reply_text("I do not recognize that category. Send: categories")
                return True
            parsed_date = None
            if instruction.date:
                try:
                    parsed_date = datetime.fromisoformat(instruction.date).date()
                except ValueError:
                    await update.message.reply_text("I could not read that date. Try: 19 May or 2026-05-19.")
                    return True
            self._update_pending_positions(update, instruction.update_positions, category, parsed_date)

        logged_lines = []
        if instruction.confirm_positions:
            logged_lines = await self._confirm_pending_positions(update, instruction.confirm_positions)

        response_parts = []
        if instruction.update_positions:
            response_parts.append(self._pending_summary(update, "Updated pending entries:"))
        if logged_lines:
            response_parts.append("\n\n".join(logged_lines))
        if not response_parts:
            response_parts.append(self._pending_summary(update, "Current pending entries:"))
        notice = "\n\n".join(response_parts)
        await self._post_group_notice(
            lambda: update.message.reply_text(notice),
            notice,
            update.effective_chat.id,
        )
        return True

    def _update_pending_positions(self, update: Update, positions: list[int], category: str | None, parsed_date) -> None:
        matching = self._matching_pending(update, latest_batch_only=True) or self._matching_pending(update)
        for position in positions:
            if position < 1 or position > len(matching):
                continue
            pending_id, pending = matching[position - 1]
            draft = pending.draft
            self.pending[pending_id] = PendingExpense(
                draft=ExpenseDraft(
                    raw_input=draft.raw_input,
                    amount=draft.amount,
                    category=category or draft.category,
                    description=draft.description,
                    confidence=draft.confidence,
                    expense_date=parsed_date or draft.expense_date,
                    needs_date_confirmation=False,
                ),
                logged_by=pending.logged_by,
                chat_id=pending.chat_id,
                message_id=pending.message_id,
                created_at=pending.created_at,
                reason=pending.reason,
                batch_id=pending.batch_id,
                category_options=pending.category_options,
                input_type=pending.input_type,
                payment_options=pending.payment_options,
            )

    def _parse_pending_category_changes(self, text: str, pending_count: int) -> tuple[dict[int, str], list[str]]:
        if not any(word in text for word in ["change", "update", "make"]):
            return {}, []

        position_words = "first|second|third|fourth|fifth|last|\\d+"
        pattern = re.compile(
            rf"(?:\b(?:change|update|make)\s+)?"
            rf"(?P<position>{position_words})"
            rf"(?:\s*(?:entry|one))?\s+"
            rf"(?:to|as)\s+"
            rf"(?P<category>[a-z][a-z0-9 /&().+-]*?)"
            rf"(?=(?:\s*(?:,|and)\s*(?:(?:change|update|make)\s+)?(?:{position_words})"
            rf"(?:\s*(?:entry|one))?\s+(?:to|as)\s+)|$)"
        )
        updates: dict[int, str] = {}
        invalid_categories: list[str] = []
        for match in pattern.finditer(text):
            position = _position_from_text(match.group("position"), pending_count)
            if position < 1 or position > pending_count:
                continue
            raw_category = match.group("category").strip(" .,")
            category = _normalize_category(raw_category)
            if category not in VARIABLE_CATEGORIES:
                invalid_categories.append(raw_category)
                continue
            updates[position] = category
        return updates, invalid_categories

    def _update_pending_position_categories(self, update: Update, updates: dict[int, str]) -> None:
        matching = self._matching_pending(update, latest_batch_only=True) or self._matching_pending(update)
        for position, category in updates.items():
            if position < 1 or position > len(matching):
                continue
            pending_id, pending = matching[position - 1]
            draft = pending.draft
            self.pending[pending_id] = PendingExpense(
                draft=ExpenseDraft(
                    raw_input=draft.raw_input,
                    amount=draft.amount,
                    category=category,
                    description=draft.description,
                    confidence=max(draft.confidence, 0.95),
                    expense_date=draft.expense_date,
                    needs_date_confirmation=draft.needs_date_confirmation,
                ),
                logged_by=pending.logged_by,
                chat_id=pending.chat_id,
                message_id=pending.message_id,
                created_at=pending.created_at,
                reason=pending.reason,
                batch_id=pending.batch_id,
                category_options=pending.category_options,
                input_type=pending.input_type,
                payment_options=pending.payment_options,
            )

    async def _apply_category_reply(self, update: Update, category: str) -> tuple[list[str], bool]:
        matching = self._matching_pending(update, latest_batch_only=True) or self._matching_pending(update)
        logged_lines: list[str] = []
        payment_ids: list[str] = []
        changed = False

        for pending_id, pending in matching:
            if pending.draft.category in VARIABLE_CATEGORIES:
                continue

            draft = pending.draft
            updated_pending = PendingExpense(
                draft=ExpenseDraft(
                    raw_input=draft.raw_input,
                    amount=draft.amount,
                    category=category,
                    description=draft.description,
                    confidence=max(draft.confidence, 0.95),
                    expense_date=draft.expense_date,
                    needs_date_confirmation=draft.needs_date_confirmation,
                ),
                logged_by=pending.logged_by,
                chat_id=pending.chat_id,
                message_id=pending.message_id,
                created_at=pending.created_at,
                reason=pending.reason,
                batch_id=pending.batch_id,
                category_options=pending.category_options,
                input_type=pending.input_type,
                payment_options=pending.payment_options,
            )

            if pending.reason == "category":
                if self._needs_payment_method(category, pending.input_type):
                    self.pending[pending_id] = updated_pending
                    payment_ids.append(pending_id)
                    changed = True
                    continue
                self.pending.pop(pending_id, None)
                row = self._expense_row_from_pending(updated_pending, category, "Confirmed", updated_pending.input_type, None)
                logged_line = await self._append_or_hold_duplicate(update, row, pending_id=pending_id)
                if logged_line:
                    logged_lines.append(logged_line)
                changed = True
                continue

            self.pending[pending_id] = updated_pending
            changed = True

        if payment_ids:
            if len(payment_ids) == 1:
                await self._request_payment_method(update, payment_ids[0])
            else:
                await self._begin_payment_batch(update, payment_ids)
        return logged_lines, changed

    def _update_unclear_pending_categories(self, update: Update, category: str) -> bool:
        changed = False
        for pending_id, pending in self._matching_pending(update):
            if pending.draft.category in VARIABLE_CATEGORIES:
                continue
            draft = pending.draft
            self.pending[pending_id] = PendingExpense(
                draft=ExpenseDraft(
                    raw_input=draft.raw_input,
                    amount=draft.amount,
                    category=category,
                    description=draft.description,
                    confidence=max(draft.confidence, 0.95),
                    expense_date=draft.expense_date,
                    needs_date_confirmation=draft.needs_date_confirmation,
                ),
                logged_by=pending.logged_by,
                chat_id=pending.chat_id,
                message_id=pending.message_id,
                created_at=pending.created_at,
                reason=pending.reason,
                batch_id=pending.batch_id,
                category_options=pending.category_options,
                input_type=pending.input_type,
                payment_options=pending.payment_options,
            )
            changed = True
        return changed

    async def _confirm_pending_positions(
        self,
        update: Update,
        positions: list[int],
        category_override: str | None = None,
        latest_batch_only: bool = False,
        cancel_unselected: bool = False,
    ) -> list[str]:
        matching = self._matching_pending(update, latest_batch_only=latest_batch_only)
        selected_positions = {position for position in positions if 1 <= position <= len(matching)}
        selected_rows = []
        for position in sorted(selected_positions):
            pending_id, pending = matching[position - 1]
            category = category_override or pending.draft.category or self._infer_pending_category(pending)
            if category not in VARIABLE_CATEGORIES:
                continue
            selected_rows.append((position, pending_id, pending, category))
        if not selected_rows:
            return []

        if self._payment_tracking_enabled() and all(
            _transaction_type_for_category(category, pending.input_type).casefold() == "expense"
            for _position, _pending_id, pending, category in selected_rows
        ):
            selected_ids = []
            for _position, pending_id, pending, category in selected_rows:
                self.pending[pending_id] = replace(
                    pending,
                    draft=replace(pending.draft, category=category, confidence=max(pending.draft.confidence, 0.95)),
                    payment_options=(),
                )
                selected_ids.append(pending_id)
            if cancel_unselected:
                for position, (pending_id, _pending) in enumerate(matching, start=1):
                    if position not in selected_positions:
                        self.pending.pop(pending_id, None)
            await self._begin_payment_batch(update, selected_ids)
            return []

        await update.message.reply_text("Logging expenses...")
        logged_lines = []
        duplicate_seen = False
        for _position, pending_id, pending, category in selected_rows:
            row = self._expense_row_from_pending(pending, category, "Confirmed", pending.reason.title(), None)
            logged_line = await self._append_or_hold_duplicate(update, row, pending_id=pending_id)
            if logged_line:
                self.pending.pop(pending_id, None)
                logged_lines.append(logged_line)
            else:
                duplicate_seen = True
                break
        if cancel_unselected and not duplicate_seen:
            for position, (pending_id, _pending) in enumerate(matching, start=1):
                if position not in selected_positions:
                    self.pending.pop(pending_id, None)
        return logged_lines

    def _infer_pending_category(self, pending: PendingExpense) -> str | None:
        category, confidence = categorize_description(
            pending.draft.description,
            pending.logged_by,
            self.settings.me_label,
            self.settings.wife_label,
        )
        if confidence >= 0.7:
            return category
        return None

    async def _confirm_all_pending(self, update: Update, latest_batch_only: bool = False) -> None:
        if update.message is None or update.effective_user is None:
            return
        logged_by = self.settings.label_for_user(update.effective_user.id)
        if logged_by is None:
            await update.message.reply_text("I do not recognize this Telegram user ID yet.")
            return

        matching = self._matching_pending(update, latest_batch_only=latest_batch_only)
        if not matching:
            await update.message.reply_text("No pending expenses to confirm.")
            return

        prepared_rows = []
        for pending_id, pending in matching:
            category = pending.draft.category or self._infer_pending_category(pending)
            if category not in VARIABLE_CATEGORIES:
                await update.message.reply_text("Pending expenses still need categories. Use: confirm abc123 Food")
                return
            row = self._expense_row_from_pending(pending, category, "Confirmed", pending.reason.title(), None)
            prepared_rows.append((pending_id, row))

        if self._payment_tracking_enabled() and all(row.transaction_type.casefold() == "expense" for _pending_id, row in prepared_rows):
            for pending_id, row in prepared_rows:
                pending = self.pending[pending_id]
                self.pending[pending_id] = replace(
                    pending,
                    draft=replace(pending.draft, category=row.category, confidence=max(pending.draft.confidence, 0.95)),
                    payment_options=(),
                )
            await self._begin_payment_batch(update, [pending_id for pending_id, _row in prepared_rows])
            return

        await update.message.reply_text("Logging expenses...")
        logged_lines = []
        duplicate_seen = False
        for pending_id, row in prepared_rows:
            logged_line = await self._append_or_hold_duplicate(update, row, pending_id=pending_id)
            if logged_line:
                self.pending.pop(pending_id, None)
                logged_lines.append(logged_line)
            else:
                duplicate_seen = True
                break

        if logged_lines:
            notice = "\n\n".join(logged_lines)
            await self._post_group_notice(
                lambda: update.message.reply_text(notice),
                notice,
                update.effective_chat.id,
            )
        elif not duplicate_seen:
            await update.message.reply_text("Pending expenses still need categories. Use: confirm abc123 Food")

    def _add_pending(
        self,
        draft: ExpenseDraft,
        logged_by: str,
        update: Update,
        reason: str,
        batch_id: str | None = None,
        category_options: tuple[str, ...] = (),
        input_type: str = "Text",
    ) -> str:
        pending_id = uuid.uuid4().hex[:6]
        self.pending[pending_id] = PendingExpense(
            draft=draft,
            logged_by=logged_by,
            chat_id=update.effective_chat.id,
            message_id=update.message.message_id,
            created_at=datetime.now(SINGAPORE_TZ),
            reason=reason,
            batch_id=batch_id,
            category_options=category_options,
            input_type=input_type,
        )
        return pending_id

    def _needs_payment_method(self, category: str, input_type: str) -> bool:
        return self._payment_tracking_enabled() and _transaction_type_for_category(category, input_type).casefold() == "expense"

    async def _record_or_request_payment(
        self,
        update: Update,
        draft: ExpenseDraft,
        logged_by: str,
        category: str,
        input_type: str,
    ) -> str | None:
        if not self._needs_payment_method(category, input_type):
            row = self._expense_row(draft, logged_by, update, category, "Confirmed", input_type)
            return await self._append_or_hold_duplicate(update, row)

        pending_id = self._add_pending(draft, logged_by, update, "payment", input_type=input_type)
        await self._request_payment_method(update, pending_id)
        return None

    async def _record_card_usage_or_request_payment(
        self,
        update: Update,
        draft: ExpenseDraft,
        logged_by: str,
    ) -> None:
        if not self._payment_tracking_enabled():
            await update.message.reply_text("Payment tracking is not configured.")
            return
        pending_id = self._add_pending(draft, logged_by, update, "card_usage", input_type="Card Usage")
        await self._request_payment_method(update, pending_id)

    async def _record_pending_or_request_payment(
        self,
        update: Update,
        pending_id: str,
        pending: PendingExpense,
        category: str,
        date_override=None,
    ) -> str | None:
        draft = pending.draft
        if date_override is not None:
            draft = replace(draft, expense_date=date_override, needs_date_confirmation=False)
            pending = replace(pending, draft=draft)
            self.pending[pending_id] = pending
        if self._needs_payment_method(category, pending.input_type):
            self.pending[pending_id] = replace(pending, draft=replace(draft, category=category, confidence=max(draft.confidence, 0.95)))
            await self._request_payment_method(update, pending_id)
            return None
        row = self._expense_row_from_pending(pending, category, "Confirmed", pending.input_type, date_override)
        logged_line = await self._append_or_hold_duplicate(update, row, pending_id=pending_id)
        if logged_line:
            self.pending.pop(pending_id, None)
        return logged_line

    async def _request_payment_method(
        self,
        update: Update,
        pending_id: str,
        position: tuple[int, int] | None = None,
        view_owner: str | None = None,
        edit_existing: bool = False,
    ) -> bool:
        pending = self.pending.get(pending_id)
        if pending is None:
            return False
        try:
            config = self._load_payment_config()
        except (RuntimeError, ValueError) as exc:
            await self._reply_to_update(update, f"Payment setup could not be loaded: {exc}")
            return False
        selected_owner = view_owner or pending.logged_by
        methods = config.methods_for_owner(selected_owner)
        if selected_owner != pending.logged_by:
            methods = tuple(method for method in methods if method.is_credit_card)
        other_owner = self._other_payment_owner(selected_owner)
        sheet_name = self.settings.card_usage_sheet if pending.reason == "card_usage" else self.settings.raw_expenses_sheet
        supports_payment_owner = not hasattr(self.sheets, "has_payment_owner_column") or self.sheets.has_payment_owner_column(sheet_name)
        can_switch = bool(
            supports_payment_owner
            and other_owner
            and any(method.is_credit_card for method in config.methods_for_owner(other_owner))
        )
        if not methods and not can_switch:
            await self._reply_to_update(
                update,
                f"No active payment methods are configured for {selected_owner}. "
                "Check the Payment Methods tab, then use /refreshpayments.",
            )
            return False
        method_options = tuple(method.name for method in methods)
        method_owners = tuple(selected_owner for _method in methods)
        switch_label = self._card_button_label(other_owner) if can_switch else None
        options = method_options + ((switch_label,) if switch_label else ())
        self.pending[pending_id] = replace(
            pending,
            payment_options=options,
            payment_option_owners=method_owners,
            payment_view_owner=selected_owner,
        )
        date_value = pending.draft.expense_date or datetime.now(SINGAPORE_TZ).date()
        position_text = f"Payment method for {position[0]} of {position[1]}:\n\n" if position else "Which payment method?\n\n"
        if pending.reason == "card_usage":
            message_text = (
                position_text
                + f"${pending.draft.amount:,.2f} card usage only - "
                + f"{self._human_date(date_value)} - {pending.draft.description}\n\n"
                + "This will count toward card limits only, not monthly expenses."
            )
            await self._show_payment_method_message(
                update,
                message_text,
                self._payment_method_keyboard(pending_id, options),
                edit_existing,
            )
            return True
        message_text = (
            position_text
            + f"${pending.draft.amount:,.2f} to {pending.draft.category} - "
            + f"{self._human_date(date_value)} - {pending.draft.description}"
        )
        await self._show_payment_method_message(
            update,
            message_text,
            self._payment_method_keyboard(pending_id, options),
            edit_existing,
        )
        return True

    async def _show_payment_method_message(self, update: Update, text: str, reply_markup, edit_existing: bool) -> None:
        if edit_existing and update.callback_query is not None:
            await update.callback_query.edit_message_text(text, reply_markup=reply_markup)
            return
        await self._reply_to_update(update, text, reply_markup=reply_markup)

    def _payment_method_keyboard(self, pending_id: str, options: tuple[str, ...]):
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup

        pending = self.pending.get(pending_id)
        method_count = len(pending.payment_option_owners) if pending is not None else len(options)
        buttons = [
            InlineKeyboardButton(name, callback_data=f"{PAYMENT_METHOD_CALLBACK}|{pending_id}|{index}")
            for index, name in enumerate(options)
        ]
        method_buttons = buttons[:method_count]
        rows = [method_buttons[index:index + 2] for index in range(0, len(method_buttons), 2)]
        if len(buttons) > method_count:
            rows.append(buttons[method_count:])
        return InlineKeyboardMarkup(rows)

    async def handle_payment_method_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if query is None or update.effective_user is None:
            return
        parts = (query.data or "").split("|")
        if len(parts) != 3 or parts[0] != PAYMENT_METHOD_CALLBACK:
            return
        pending_id = parts[1]
        try:
            option_index = int(parts[2])
        except ValueError:
            await query.answer("That payment method is invalid.", show_alert=True)
            return
        pending = self.pending.get(pending_id)
        if pending is None:
            await query.edit_message_reply_markup(reply_markup=None)
            await query.answer("This payment choice is no longer available.", show_alert=True)
            return
        logged_by = self.settings.label_for_user(update.effective_user.id)
        message_chat_id = query.message.chat_id if query.message is not None else None
        if logged_by is None or logged_by != pending.logged_by or message_chat_id != pending.chat_id:
            await query.answer("Only the person who submitted this expense can choose its payment method.", show_alert=True)
            return
        if option_index < 0 or option_index >= len(pending.payment_options):
            await query.answer("That payment method is no longer available.", show_alert=True)
            return
        if option_index >= len(pending.payment_option_owners):
            switch_owner = self._other_payment_owner(pending.payment_view_owner or pending.logged_by)
            if switch_owner is None:
                await query.answer("That card list is no longer available.", show_alert=True)
                return
            await query.answer()
            await self._request_payment_method(update, pending_id, view_owner=switch_owner, edit_existing=True)
            return
        payment_method = pending.payment_options[option_index]
        payment_owner = pending.payment_option_owners[option_index]
        try:
            config = self._load_payment_config()
        except (RuntimeError, ValueError) as exc:
            await query.answer("Payment setup needs attention.", show_alert=True)
            await query.message.reply_text(f"Payment setup could not be loaded: {exc}")
            return
        if config.method_for(payment_owner, payment_method) is None:
            await query.answer("That payment method is no longer active.", show_alert=True)
            return

        channel_options = config.channel_options_for(payment_owner, payment_method)
        if len(channel_options) > 1:
            self.pending[pending_id] = replace(
                pending,
                selected_payment_method=payment_method,
                selected_payment_owner=payment_owner,
                payment_channel_options=channel_options,
            )
            await query.answer()
            await self._request_payment_channel(update, pending_id, edit_existing=True)
            return

        await query.answer()
        payment_channel = channel_options[0] if channel_options else "All"
        await self._finish_payment_choice(update, pending_id, pending, payment_method, payment_owner, payment_channel)

    async def _request_payment_channel(
        self,
        update: Update,
        pending_id: str,
        edit_existing: bool = False,
    ) -> bool:
        pending = self.pending.get(pending_id)
        if pending is None:
            return False
        date_value = pending.draft.expense_date or datetime.now(SINGAPORE_TZ).date()
        method_text = f"{pending.selected_payment_method}"
        if pending.reason == "card_usage":
            message_text = (
                "Which payment channel?\n\n"
                + f"${pending.draft.amount:,.2f} card usage only - "
                + f"{self._human_date(date_value)} - {pending.draft.description}\n\n"
                + f"Payment method: {method_text}"
            )
        else:
            message_text = (
                "Which payment channel?\n\n"
                + f"${pending.draft.amount:,.2f} to {pending.draft.category} - "
                + f"{self._human_date(date_value)} - {pending.draft.description}\n\n"
                + f"Payment method: {method_text}"
            )
        await self._show_payment_method_message(
            update,
            message_text,
            self._payment_channel_keyboard(pending_id, pending.payment_channel_options),
            edit_existing,
        )
        return True

    def _payment_channel_keyboard(self, pending_id: str, options: tuple[str, ...]):
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup

        buttons = [
            InlineKeyboardButton(name, callback_data=f"{PAYMENT_CHANNEL_CALLBACK}|{pending_id}|{index}")
            for index, name in enumerate(options)
        ]
        return InlineKeyboardMarkup([buttons[index:index + 2] for index in range(0, len(buttons), 2)])

    async def handle_payment_channel_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if query is None or update.effective_user is None:
            return
        parts = (query.data or "").split("|")
        if len(parts) != 3 or parts[0] != PAYMENT_CHANNEL_CALLBACK:
            return
        pending_id = parts[1]
        try:
            option_index = int(parts[2])
        except ValueError:
            await query.answer("That payment channel is invalid.", show_alert=True)
            return
        pending = self.pending.get(pending_id)
        if pending is None:
            await query.edit_message_reply_markup(reply_markup=None)
            await query.answer("This payment choice is no longer available.", show_alert=True)
            return
        logged_by = self.settings.label_for_user(update.effective_user.id)
        message_chat_id = query.message.chat_id if query.message is not None else None
        if logged_by is None or logged_by != pending.logged_by or message_chat_id != pending.chat_id:
            await query.answer("Only the person who submitted this expense can choose its payment channel.", show_alert=True)
            return
        if option_index < 0 or option_index >= len(pending.payment_channel_options):
            await query.answer("That payment channel is no longer available.", show_alert=True)
            return
        payment_channel = pending.payment_channel_options[option_index]
        if not pending.selected_payment_method or not pending.selected_payment_owner:
            await query.answer("Please choose the payment method again.", show_alert=True)
            return
        await query.answer()
        await self._finish_payment_choice(
            update,
            pending_id,
            pending,
            pending.selected_payment_method,
            pending.selected_payment_owner,
            payment_channel,
        )

    async def _finish_payment_choice(
        self,
        update: Update,
        pending_id: str,
        pending: PendingExpense,
        payment_method: str,
        payment_owner: str,
        payment_channel: str,
    ) -> None:
        query = update.callback_query
        if query is None:
            return
        if pending.reason == "card_usage":
            row = self._card_usage_row_from_pending(pending, payment_method, payment_owner, payment_channel)
            self.sheets.append_card_usage(self.settings.card_usage_sheet, row)
            await self._send_card_use_warning(row)
            self.pending.pop(pending_id, None)
            await query.edit_message_reply_markup(reply_markup=None)
            notice = self._card_usage_logged_line(row)
            await self._post_group_notice(
                lambda: query.edit_message_text(notice),
                notice,
                query.message.chat_id if query.message is not None else None,
            )
            await self._continue_payment_batch(update)
            return

        category = pending.draft.category or self._infer_pending_category(pending)
        if category not in VARIABLE_CATEGORIES:
            await query.answer("This expense still needs a category.", show_alert=True)
            return
        row = self._expense_row_from_pending(
            pending,
            category,
            "Confirmed",
            pending.input_type,
            None,
            payment_method=payment_method,
            payment_owner=payment_owner,
            payment_channel=payment_channel,
        )
        logged_line = await self._append_or_hold_duplicate(update, row, pending_id=pending_id)
        await query.edit_message_reply_markup(reply_markup=None)
        if logged_line:
            self.pending.pop(pending_id, None)
            await self._post_group_notice(
                lambda: query.edit_message_text(logged_line),
                logged_line,
                query.message.chat_id if query.message is not None else None,
            )
            await self._continue_payment_batch(update)

    async def _begin_payment_batch(self, update: Update, pending_ids: list[str]) -> None:
        if update.effective_user is None:
            return
        key = (update.effective_chat.id, update.effective_user.id)
        self.pending_payment_batches[key] = PendingPaymentBatch(
            pending_ids=pending_ids,
            chat_id=update.effective_chat.id,
            requested_by_user_id=update.effective_user.id,
        )
        await self._continue_payment_batch(update)

    async def _continue_payment_batch(self, update: Update) -> None:
        if update.effective_user is None:
            return
        key = (update.effective_chat.id, update.effective_user.id)
        batch = self.pending_payment_batches.get(key)
        if batch is None:
            return
        active_ids = [pending_id for pending_id in batch.pending_ids if pending_id in self.pending]
        if not active_ids:
            self.pending_payment_batches.pop(key, None)
            return
        batch.pending_ids = active_ids
        pending_id = active_ids[0]
        await self._request_payment_method(update, pending_id, position=(1, len(active_ids)))

    async def _reply_to_update(self, update: Update, text: str, reply_markup=None) -> None:
        if update.message is not None:
            await update.message.reply_text(text, reply_markup=reply_markup)
            return
        if update.callback_query is not None and update.callback_query.message is not None:
            await update.callback_query.message.reply_text(text, reply_markup=reply_markup)

    def _payment_choice_is_active(self, update: Update) -> bool:
        matching = self._matching_pending(update, latest_batch_only=True) or self._matching_pending(update)
        return any(pending.payment_options or pending.payment_channel_options for _pending_id, pending in matching)

    def _clear_payment_batch(self, update: Update) -> None:
        if update.effective_user is not None:
            self.pending_payment_batches.pop((update.effective_chat.id, update.effective_user.id), None)

    def _other_payment_owner(self, owner: str) -> str | None:
        if owner == self.settings.me_label:
            return self.settings.wife_label
        if owner == self.settings.wife_label:
            return self.settings.me_label
        return None

    def _card_button_label(self, owner: str | None) -> str:
        if owner == self.settings.me_label:
            return getattr(self.settings, "me_card_button_label", "Partner's Cards")
        if owner == self.settings.wife_label:
            return getattr(self.settings, "wife_card_button_label", "Partner's Cards")
        return "Partner's Cards"

    def _expense_row(
        self,
        draft: ExpenseDraft,
        logged_by: str,
        update: Update,
        category: str,
        status: str,
        input_type: str,
        payment_method: str = "",
        payment_owner: str = "",
        payment_channel: str = "",
    ) -> ExpenseRow:
        return ExpenseRow(
            entry_id=uuid.uuid4().hex[:6],
            timestamp=self._row_timestamp(draft),
            logged_by=logged_by,
            raw_input=draft.raw_input,
            amount=draft.amount,
            category=category,
            description=draft.description,
            input_type=input_type,
            status=status,
            telegram_chat_id=update.effective_chat.id,
            telegram_message_id=sheet_message_id(update.message.message_id),
            transaction_type=_transaction_type_for_category(category, input_type),
            payment_method=payment_method,
            payment_owner=payment_owner,
            payment_channel=payment_channel,
        )

    def _row_timestamp(self, draft: ExpenseDraft) -> datetime:
        now = datetime.now(SINGAPORE_TZ)
        if draft.expense_date is None:
            return now
        return datetime.combine(draft.expense_date, time(hour=now.hour, minute=now.minute, second=now.second), SINGAPORE_TZ)

    def _expense_row_from_pending(
        self,
        pending: PendingExpense,
        category: str,
        status: str,
        input_type: str,
        date_override,
        payment_method: str = "",
        payment_owner: str = "",
        payment_channel: str = "",
    ) -> ExpenseRow:
        draft = pending.draft
        if date_override is not None:
            draft = replace(draft, expense_date=date_override, needs_date_confirmation=False)
        return ExpenseRow(
            entry_id=uuid.uuid4().hex[:6],
            timestamp=self._row_timestamp(draft),
            logged_by=pending.logged_by,
            raw_input=pending.draft.raw_input,
            amount=pending.draft.amount,
            category=category,
            description=pending.draft.description,
            input_type=input_type,
            status=status,
            telegram_chat_id=pending.chat_id,
            telegram_message_id=sheet_message_id(pending.message_id),
            transaction_type=_transaction_type_for_category(category, input_type),
            payment_method=payment_method,
            payment_owner=payment_owner,
            payment_channel=payment_channel,
        )

    def _card_usage_row_from_pending(
        self,
        pending: PendingExpense,
        payment_method: str,
        payment_owner: str,
        payment_channel: str,
    ) -> CardUsageRow:
        draft = pending.draft
        return CardUsageRow(
            entry_id=uuid.uuid4().hex[:6],
            timestamp=self._row_timestamp(draft),
            logged_by=pending.logged_by,
            raw_input=draft.raw_input,
            amount=draft.amount,
            payment_method=payment_method,
            payment_owner=payment_owner,
            payment_channel=payment_channel,
            description=draft.description,
            usage_type=_card_usage_type(draft.raw_input),
            status="Confirmed",
            telegram_chat_id=pending.chat_id,
            telegram_message_id=sheet_message_id(pending.message_id),
        )

    def _targets_group(self, chat_id: int | str | None) -> bool:
        group = getattr(self.settings, "telegram_chat_id", None)
        if group in (None, ""):
            return False
        return str(chat_id) == str(group)

    def store_group_marks(self, entry_ids: list[str], mark: str) -> None:
        """Save Message sent or message fail. The row text and card digits are not written."""
        if mark not in {MESSAGE_SENT, MESSAGE_FAIL}:
            return
        setter = getattr(self.sheets, "set_state_value", None)
        if setter is None:
            return
        sheet = getattr(self.settings, "bot_state_sheet", "Bot State")
        for entry_id in entry_ids:
            if not entry_id or not re.fullmatch(r"[A-Za-z0-9]{6}", entry_id):
                continue
            try:
                setter(sheet, group_post_key(entry_id), mark)
            except Exception:
                LOGGER.exception("Could not store the group-post mark. The purchase is still logged.")

    def _schedule_group_retry(self, entry_ids: list[str], send) -> None:
        """One more try after the first group post failed. This does not block the chat."""

        async def retry() -> None:
            kind, message_id = await one_attempt(send)
            if not entry_ids:
                return
            self.store_group_marks(entry_ids, MESSAGE_SENT if kind == "sent" and message_id else MESSAGE_FAIL)

        task = asyncio.get_running_loop().create_task(retry())
        self._group_post_tasks.add(task)
        task.add_done_callback(self._group_post_tasks.discard)

    async def _post_group_notice(
        self,
        sender,
        text: str,
        chat_id: int | str | None,
        entry_ids: list[str] | None = None,
    ) -> None:
        if not self._targets_group(chat_id):
            await sender()
            if _dashboard_expense.get():
                await self._send_household_confirmation(text, entry_ids)
            return
        ids = list(entry_ids) if entry_ids is not None else logged_row_ids(text)
        kind, message_id = await one_attempt(sender)
        if kind == "sent" and message_id:
            self.store_group_marks(ids, MESSAGE_SENT)
            return
        if kind == "silent":
            return
        LOGGER.warning("The group post failed. One retry will run in the background. The sheet row is already saved.")
        self._schedule_group_retry(ids, sender)

    async def _send_household_confirmation(self, text: str, entry_ids: list[str] | None) -> None:
        notifier = self.group_notifier
        group = getattr(self.settings, "telegram_chat_id", None)
        if notifier is None or group in (None, ""):
            return

        async def send():
            return await notifier(text)

        mark, _message_id = await deliver_group_post(send)
        if not mark:
            return
        ids = list(entry_ids) if entry_ids is not None else logged_row_ids(text)
        self.store_group_marks(ids, mark)

    async def _answer_typed_yen(self, update: Update) -> bool:
        if update.effective_chat is None or update.effective_user is None or update.message is None:
            return False
        key = (update.effective_chat.id, update.effective_user.id)
        pending = self._yen_text.get(key)
        if not pending:
            return False
        choice = " ".join((update.message.text or "").strip().split()).casefold()
        if choice == "cancel":
            self._yen_text.pop(key, None)
            await update.message.reply_text("Nothing was logged.")
            return True
        if choice not in {"jpy", "cny"}:
            return False
        self._yen_text.pop(key, None)
        update.message.text = rewrite_yen_sign(pending, choice.upper())
        return False

    async def _answer_email_fx(self, update: Update) -> bool:
        service = self.email_service
        if service is None or update.message is None or update.effective_chat is None:
            return False
        reply = service.complete_fx_reply(update.message.text or "")
        if reply is None:
            return False
        await self._post_group_notice(
            lambda: update.message.reply_text(reply),
            reply,
            update.effective_chat.id,
        )
        return True

    async def _answer_uob_duplicate(self, update: Update) -> bool:
        service = self.email_service
        if service is None or update.message is None or update.effective_chat is None:
            return False
        if update.effective_user is None:
            return False
        if not service.open_uob_duplicate_reply(update.message.text or ""):
            return False
        if self.settings.label_for_user(update.effective_user.id) is None:
            await update.message.reply_text("I do not recognize this Telegram user ID yet.")
            return True
        reply_to = getattr(update.message, "reply_to_message", None)
        reply_to_id = getattr(reply_to, "message_id", None) if reply_to is not None else None
        reply = service.complete_uob_duplicate_reply(update.message.text or "", reply_to_id)
        if reply is None:
            return False
        await self._post_group_notice(
            lambda: update.message.reply_text(reply),
            reply,
            update.effective_chat.id,
        )
        return True

    def _logged_line(self, row: ExpenseRow) -> str:
        if row.transaction_type.lower() == "income":
            line = f"Logged income ${row.amount:.2f} to {row.category} - {self._human_date(row.timestamp.date())} [{row.entry_id}]"
            note = estimate_sentence(row.description)
            return f"{line}\n{note}" if note else line
        payment = f" via {row.payment_method}" if row.payment_method else ""
        if row.payment_method and row.payment_channel and row.payment_channel.casefold() != "all":
            payment = f" via {row.payment_method} ({row.payment_channel})"
        line = f"Logged ${row.amount:.2f} to {row.category} - {self._human_date(row.timestamp.date())}{payment} [{row.entry_id}]"
        note = estimate_sentence(row.description)
        return f"{line}\n{note}" if note else line

    def _card_usage_logged_line(self, row: CardUsageRow) -> str:
        payment = row.payment_method
        if row.payment_channel and row.payment_channel.casefold() != "all":
            payment = f"{payment} ({row.payment_channel})"
        line = (
            f"Tracked ${row.amount:.2f} on {payment} - "
            f"{self._human_date(row.timestamp.date())} - card limit only, not added to expenses [{row.entry_id}]"
        )
        note = estimate_sentence(row.description)
        return f"{line}\n{note}" if note else line

    def _human_date(self, value) -> str:
        return value.strftime("%-d %B %Y")


def _normalize_category(raw: str) -> str:
    lowered = raw.strip().lower()
    if lowered in CATEGORY_ALIASES:
        return CATEGORY_ALIASES[lowered]
    for category in ALL_CATEGORIES:
        if category.lower() == lowered:
            return category
    for category in ALL_CATEGORIES:
        if category.lower().startswith(lowered):
            return category
    return raw


def _is_card_usage_only_text(text: str) -> bool:
    lowered = " ".join(text.lower().strip().split())
    return bool(
        re.search(r"\bclaim(?:able|ed|s)?\b", lowered)
        or re.search(r"\breimburs(?:e|ed|able|ement)\b", lowered)
        or re.search(r"\bcard\s+only\b", lowered)
        or re.search(r"\bnot\s+(?:an\s+)?expense\b", lowered)
    )


def _card_usage_type(text: str) -> str:
    lowered = text.lower()
    if re.search(r"\bclaim(?:able|ed|s)?\b", lowered) or re.search(r"\breimburs", lowered):
        return "Claimable"
    return "Card Only"


def _transaction_type_for_category(category: str, input_type: str) -> str:
    if input_type.lower() == "fixed":
        return "Fixed"
    if category.lower().startswith("income -"):
        return "Income"
    return "Expense"


def _position_from_text(raw: str, pending_count: int = 0) -> int:
    positions = {
        "first": 1,
        "second": 2,
        "third": 3,
        "fourth": 4,
        "fifth": 5,
    }
    lowered = raw.strip().lower()
    if lowered == "last":
        return pending_count
    if lowered in positions:
        return positions[lowered]
    return int(lowered)


def _parse_confirm_positions(text: str, pending_count: int) -> list[int]:
    match = re.fullmatch(r"confirm(?:ed)?\s+(.+)", text.strip().lower())
    if match is None:
        return []
    raw_positions = match.group(1).strip()
    if raw_positions in {"all", "them", "everything"} or " as " in raw_positions:
        return []
    tokens = re.findall(r"\b(\d+|first|second|third|fourth|fifth|last)\b", raw_positions)
    if not tokens:
        return []
    remaining = re.sub(r"\b(\d+|first|second|third|fourth|fifth|last|and|the|entry|entries)\b|[,/&+]", " ", raw_positions)
    if remaining.strip():
        return []
    positions = []
    for token in tokens:
        try:
            position = _position_from_text(token, pending_count)
        except ValueError:
            return []
        if 1 <= position <= pending_count:
            positions.append(position)
    return positions


def _looks_like_pending_position_request(text: str) -> bool:
    return bool(re.search(r"\b(change|update|make|confirm)\b.*\b(\d+|first|second|third|fourth|fifth|last|entry|one)\b", text))


def _looks_like_ai_request(text: str) -> bool:
    lowered = text.lower()
    triggers = [
        "delete",
        "remove",
        "change",
        "edit",
        "update",
        "correct",
        "how much",
        "how many",
        "what was",
        "what did",
        "last friday",
        "last week",
    ]
    return any(trigger in lowered for trigger in triggers)


def _is_date_change_request(text: str) -> bool:
    return bool(
        re.search(
            r"\b(?:change|edit|update|correct)\b.*\bdate\b|\bdate\b.*\b(?:change|edit|update|correct)\b",
            text,
            re.IGNORECASE,
        )
    )


def _include_card_use(records, row):
    if any(record.entry_id == row.entry_id for record in records):
        return records
    return [*records, row]


def _expense_record(row: ExpenseRow) -> ExpenseRecord:
    return ExpenseRecord(
        row_number=0,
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
        payment_channel=row.payment_channel,
    )


def _usage_record(row: CardUsageRow) -> CardUsageRecord:
    return CardUsageRecord(
        row_number=0,
        entry_id=row.entry_id,
        timestamp=row.timestamp.strftime("%H:%M:%S"),
        usage_date=row.timestamp.strftime("%Y-%m-%d"),
        month=row.timestamp.strftime("%Y-%m"),
        logged_by=row.logged_by,
        raw_input=row.raw_input,
        amount=row.amount,
        payment_method=row.payment_method,
        description=row.description,
        usage_type=row.usage_type,
        status=row.status,
        payment_owner=row.payment_owner,
        payment_channel=row.payment_channel,
    )


def _owner_mention(settings, owner: str) -> str:
    if owner == settings.me_label:
        raw_ids = settings.me_telegram_ids
    elif owner == settings.wife_label:
        raw_ids = settings.wife_telegram_ids
    else:
        raw_ids = ()
    ids = tuple(sorted(raw_ids))
    label = html.escape(owner)
    if not ids:
        return label
    return " ".join(f'<a href="tg://user?id={user_id}">{label}</a>' for user_id in ids)


def _last_day_of_month(value) -> object:
    return value.replace(day=calendar.monthrange(value.year, value.month)[1])


def _month_label(value) -> str:
    return value.strftime("%B %Y")


def _parse_fixed_month(text: str, today) -> object:
    lowered = text.lower()
    if "last month" in lowered or "previous month" in lowered:
        return today.replace(day=1) - timedelta(days=1)

    iso_match = re.search(r"\b(\d{4})-(\d{1,2})\b", lowered)
    if iso_match is not None:
        year = int(iso_match.group(1))
        month = int(iso_match.group(2))
        if 1 <= month <= 12:
            return today.replace(year=year, month=month, day=1)

    months = {
        "jan": 1,
        "january": 1,
        "feb": 2,
        "february": 2,
        "mar": 3,
        "march": 3,
        "apr": 4,
        "april": 4,
        "may": 5,
        "jun": 6,
        "june": 6,
        "jul": 7,
        "july": 7,
        "aug": 8,
        "august": 8,
        "sep": 9,
        "sept": 9,
        "september": 9,
        "oct": 10,
        "october": 10,
        "nov": 11,
        "november": 11,
        "dec": 12,
        "december": 12,
    }
    month_match = re.search(
        r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|"
        r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\s+(\d{4})\b",
        lowered,
    )
    if month_match is not None:
        month = months[month_match.group(1)]
        year = int(month_match.group(2))
        return today.replace(year=year, month=month, day=1)

    return today


def _format_money(value) -> str:
    amount = Decimal(str(value))
    return f"${amount:,.2f}"


def _normalize_lookup_text(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()


def _is_card_summary_request(text: str) -> bool:
    return _parse_card_summary_request(text, datetime.now(SINGAPORE_TZ).date()) is not None


_EXACT_CARD_SUMMARY_PHRASES = {
    "cards",
    "my cards",
    "credit cards",
    "my credit cards",
    "card summary",
    "cards summary",
    "my card summary",
    "my cards summary",
    "credit card summary",
    "credit cards summary",
    "my credit card summary",
    "my credit cards summary",
    "card limits",
    "card limit",
    "cards limits",
    "cards limit",
    "my card limits",
    "my card limit",
    "my cards limits",
    "my cards limit",
    "credit card limits",
    "credit card limit",
    "credit cards limits",
    "credit cards limit",
    "my credit card limits",
    "my credit card limit",
    "my credit cards limits",
    "my credit cards limit",
}
_EXACT_CARD_SUMMARY_RE = re.compile(r"(?:my\s+)?(?:credit\s+)?cards?\s+(?:summary|limits?)")
_CARD_SUMMARY_WORD_RE = re.compile(r"\b(?:summary|summaries|limit|limits|spend|spending)\b")
_MISSING_AMOUNT_FILLER_RE = re.compile(r"^(?:on|at|for|spent)\b|(?:on|at|for|spent)$", re.IGNORECASE)
_SHORT_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _parse_card_summary_request(text: str, today: date) -> CardSummaryRequest | None:
    normalized = _normalized_card_summary_text(text)
    if _is_exact_card_summary_phrase(normalized):
        return CardSummaryRequest(reference_date=today, cycle_offset=0)

    if not _looks_like_card_summary_request(normalized):
        return None

    if re.search(r"\b(?:last|previous)\s+(?:month|cycle)\b", normalized):
        return CardSummaryRequest(reference_date=today, cycle_offset=-1, title="Card summary - Last cycle")

    reference_date = _parse_card_summary_reference_date(normalized, today)
    if reference_date is None:
        return CardSummaryRequest(reference_date=today, cycle_offset=0)
    return CardSummaryRequest(
        reference_date=reference_date,
        cycle_offset=0,
        title=f"Card summary - {reference_date.strftime('%B %Y')}",
    )


def _normalized_card_summary_text(text: str) -> str:
    normalized = " ".join(text.lower().strip().split())
    if normalized.startswith("/"):
        return normalized[1:]
    return normalized


def _is_exact_card_summary_phrase(normalized: str) -> bool:
    if normalized in _EXACT_CARD_SUMMARY_PHRASES:
        return True
    return _EXACT_CARD_SUMMARY_RE.fullmatch(normalized) is not None


def _loose_card_summary_is_an_expense(text: str, today: date) -> bool:
    """The loose card rule matched, there is no summary word, and an amount is present.

    The summary word is checked before the amount so a year in
    'card summary july 2026' cannot turn that request into an expense.
    """
    normalized = _normalized_card_summary_text(text)
    if _is_exact_card_summary_phrase(normalized):
        return False
    if not _looks_like_card_summary_request(normalized):
        return False
    if _CARD_SUMMARY_WORD_RE.search(normalized):
        return False
    return _expense_text_has_amount(text, today)


def _expense_text_has_amount(text: str, today: date) -> bool:
    drafts = parse_expenses(text, logged_by="", me_label="", wife_label="", today=today)
    return any(draft.amount > 0 and not draft.money_problem for draft in drafts)


def _missing_amount_subject(leftover: str) -> str:
    words = [word.strip(" ,:-") for word in (leftover or "").split()]
    words = [word for word in words if word]
    while words and _MISSING_AMOUNT_FILLER_RE.fullmatch(words[0]):
        words.pop(0)
    while words and _MISSING_AMOUNT_FILLER_RE.fullmatch(words[-1]):
        words.pop()
    return " ".join(words)


def _short_month_date(value: date, *, with_year: bool) -> str:
    text = f"{value.day} {_SHORT_MONTHS[value.month - 1]}"
    if with_year:
        return f"{text} {value.year}"
    return text


def _missing_amount_message(subject: str, when: date) -> str:
    found = _short_month_date(when, with_year=True)
    sample = _short_month_date(when, with_year=False)
    return (
        f"I found {subject} on {found}, but the amount is missing. "
        f"Send it again with the amount, for example: {subject} 6 {sample}."
    )


def _looks_like_card_summary_request(normalized: str) -> bool:
    has_card_word = re.search(r"\b(?:card|cards|cardlimits|credit card|credit cards)\b", normalized) is not None
    has_summary_word = _CARD_SUMMARY_WORD_RE.search(normalized) is not None
    has_period_word = (
        re.search(r"\b(?:last|previous|this)\s+(?:month|cycle)\b", normalized) is not None
        or re.search(r"\b\d{4}-\d{1,2}\b", normalized) is not None
        or re.search(
            r"\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|"
            r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b",
            normalized,
        )
        is not None
    )
    return has_card_word and (has_summary_word or has_period_word)


def _parse_card_summary_reference_date(normalized: str, today: date) -> date | None:
    iso_match = re.search(r"\b(\d{4})-(\d{1,2})\b", normalized)
    if iso_match is not None:
        year = int(iso_match.group(1))
        month = int(iso_match.group(2))
        if 1 <= month <= 12:
            return date(year, month, 1)

    day_month_match = re.search(
        r"\b(\d{1,2})(?:st|nd|rd|th)?\s+"
        r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|"
        r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)(?:\s+(\d{4}))?\b",
        normalized,
    )
    if day_month_match is not None:
        month = _card_summary_month_number(day_month_match.group(2))
        year = int(day_month_match.group(3) or today.year)
        day = int(day_month_match.group(1))
        if month is not None:
            try:
                return date(year, month, day)
            except ValueError:
                return None

    month_match = re.search(
        r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|"
        r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)(?:\s+(\d{4}))?\b",
        normalized,
    )
    if month_match is not None:
        month = _card_summary_month_number(month_match.group(1))
        year = int(month_match.group(2) or today.year)
        if month is not None:
            return date(year, month, 1)

    return None


def _card_summary_month_number(value: str) -> int | None:
    months = {
        "jan": 1,
        "january": 1,
        "feb": 2,
        "february": 2,
        "mar": 3,
        "march": 3,
        "apr": 4,
        "april": 4,
        "may": 5,
        "jun": 6,
        "june": 6,
        "jul": 7,
        "july": 7,
        "aug": 8,
        "august": 8,
        "sep": 9,
        "sept": 9,
        "september": 9,
        "oct": 10,
        "october": 10,
        "nov": 11,
        "november": 11,
        "dec": 12,
        "december": 12,
    }
    return months.get(value.lower())


def main() -> None:
    configure_logging()
    print("GetRichBot startup reached.", flush=True)
    settings = Settings.load()
    LOGGER.info("Starting GetRichBot. Raw sheet: %s. Fixed sheet: %s.", settings.raw_expenses_sheet, settings.fixed_expenses_sheet)
    changes = SheetChanges(
        watched_sheets=frozenset({
            settings.raw_expenses_sheet,
            settings.card_usage_sheet,
            EVAL_LOG_SHEET,
        })
    )
    sheets = SheetsClient(
        settings.google_sheet_id,
        service_account_file=settings.service_account_file,
        service_account_json=settings.service_account_json,
        changes=changes,
    )
    finance_bot = FinanceBot(settings, sheets)
    email_service = attach_email(finance_bot, settings, sheets)
    dashboard_server = start_page_and_mail(settings, sheets, email_service)
    if dashboard_server is not None:
        dashboard_server.dashboard_app.attach_expense_bot(finance_bot)

    print("Loading Telegram library...", flush=True)
    from telegram import Update
    from telegram.error import TelegramError
    from telegram.ext import Application, CallbackQueryHandler, CommandHandler, MessageHandler, filters
    # Kept with the delayed Telegram import so loading the bot module does not
    # pull in Telegram before this startup message. The page is already listening.
    from getrichbot.dashboard_bot import configure_dashboard_menu, dashboard_command, dashboard_open_markup

    finance_bot.dashboard_open_markup = dashboard_open_markup
    print("Telegram library loaded.", flush=True)

    async def post_init(application: Application) -> None:
        try:
            bot_user = await application.bot.get_me()
        except TelegramError:
            LOGGER.exception("Telegram startup check failed. Check TELEGRAM_BOT_TOKEN and internet access.")
            raise
        LOGGER.info("Connected to Telegram as @%s. Send /whoami in the group chat.", bot_user.username)
        finance_bot.attach_household_sender(application.bot, asyncio.get_running_loop())

        async def send_household_confirmation(text: str):
            if settings.telegram_chat_id is None:
                return None
            return await application.bot.send_message(chat_id=settings.telegram_chat_id, text=text)

        finance_bot.group_notifier = send_household_confirmation
        await configure_dashboard_menu(application, settings, dashboard_server, bot_user.username)
        if settings.telegram_chat_id is None:
            LOGGER.warning("TELEGRAM_CHAT_ID is not set. Monthly reminder messages will not be sent.")
        else:
            application.create_task(finance_bot.run_monthly_scheduler(application.bot))

        async def send_email_notice(text: str) -> None:
            # The sheet row is already written. This runs in the background, then retries once.
            if settings.telegram_chat_id is None:
                LOGGER.warning("An email notice was not sent because TELEGRAM_CHAT_ID is not set.")
                return

            async def send():
                return await application.bot.send_message(
                    chat_id=settings.telegram_chat_id,
                    text=text,
                    reply_markup=finance_bot.shop_category_markup(text),
                )

            mark, message_id = await deliver_group_post(send)
            if message_id is not None:
                finance_bot.remember_email_notice(text, message_id)
                if email_service is not None:
                    email_service.remember_uob_question_message(text, message_id)
            if mark:
                finance_bot.store_group_marks(logged_row_ids(text), mark)

        email_service.bind_notifier(asyncio.get_running_loop(), send_email_notice)
        try:
            for text in email_service.start():
                await send_email_notice(text)
        except Exception:
            LOGGER.exception("Email logging did not start. Telegram chat is unchanged.")
        if email_service.config.active:
            application.create_task(email_service.run_daily_renewal())

    application = Application.builder().token(settings.telegram_bot_token).post_init(post_init).build()
    application.add_handler(CommandHandler("start", finance_bot.start))
    application.add_handler(CommandHandler("help", finance_bot.help_command))
    application.add_handler(CommandHandler("whoami", finance_bot.whoami))
    application.add_handler(CommandHandler(["categories", "category"], finance_bot.categories))
    application.add_handler(CommandHandler("categorydebug", finance_bot.category_debug))
    application.add_handler(CommandHandler("refreshcategories", finance_bot.refresh_categories))
    application.add_handler(CommandHandler(list(REFRESH_PAYMENT_COMMANDS), finance_bot.refresh_payments))
    application.add_handler(CommandHandler("pending", finance_bot.pending_command))
    application.add_handler(CommandHandler("summary", finance_bot.summary_command))
    application.add_handler(CommandHandler(["cards", "cardsummary", "cardlimits", "cardlimit"], finance_bot.cards_command))
    application.add_handler(CommandHandler("confirm", finance_bot.confirm_command))
    application.add_handler(CommandHandler("undo", finance_bot.undo_command))
    application.add_handler(CommandHandler("fixed", finance_bot.fixed_command))
    application.add_handler(CommandHandler("confirmfixed", finance_bot.confirm_fixed_command))
    application.bot_data["dashboard_settings"] = settings
    application.add_handler(CommandHandler("dashboard", dashboard_command))
    application.add_handler(
        CallbackQueryHandler(
            finance_bot.handle_income_category_callback,
            pattern=rf"^{INCOME_CATEGORY_CALLBACK}\|",
        )
    )
    application.add_handler(
        CallbackQueryHandler(
            finance_bot.handle_shop_category_callback,
            pattern=rf"^{SHOP_CATEGORY_CALLBACK}\|",
        )
    )
    application.add_handler(
        CallbackQueryHandler(
            finance_bot.handle_payment_method_callback,
            pattern=rf"^{PAYMENT_METHOD_CALLBACK}\|",
        )
    )
    application.add_handler(
        CallbackQueryHandler(
            finance_bot.handle_payment_channel_callback,
            pattern=rf"^{PAYMENT_CHANNEL_CALLBACK}\|",
        )
    )
    application.add_handler(MessageHandler(filters.PHOTO, finance_bot.handle_photo))
    application.add_handler(MessageHandler(filters.Document.IMAGE, finance_bot.handle_image_document))
    application.add_handler(MessageHandler(filters.VOICE | filters.AUDIO, finance_bot.handle_voice))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, finance_bot.handle_text))

    LOGGER.info("Bot is starting polling. Keep this Terminal window open.")
    application.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
