"""Immediate corrections for a saved row.

Category, amount, card, channel, and title update the Google Sheet as soon as
the change is finished. Delete is not handled here. Nothing in this module
guesses a payment channel, and it does not offer a field the row cannot use.
A title change does not touch the amount, the date, the category, or the
payment cells.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from zoneinfo import ZoneInfo

from getrichbot.cards import PaymentConfig, PaymentMethod
from getrichbot.categories import CATEGORY_ALIASES, FIXED_CATEGORIES, VARIABLE_CATEGORIES
from getrichbot.models import CardUsageRecord, CardUsageRow, ExpenseRecord, ExpenseRow, is_paynow_method

_SINGAPORE_TZ = ZoneInfo("Asia/Singapore")

_EXPLICIT_EDIT = re.compile(
    r"(?:change|changed|update|set|make)"
    r"(?:\s+(?:the|its|this|that))?"
    r"\s+(?P<field>payment channel|payment method|amount|channel|card|category)"
    r"\s+(?:to|as)\s+(?P<value>.+)",
    re.IGNORECASE,
)
_LOOSE_EDIT = re.compile(
    r"(?:change|changed|update|set|make)"
    r"(?:\s+(?:it|this|that|category|the category|expense category|spend category))?"
    r"\s+(?:to|as)\s+(?P<value>.+)",
    re.IGNORECASE,
)
_FINISHED_AMOUNT = re.compile(r"\d+(?:\.\d{1,2})?")
_MONEY_TEXT = re.compile(r"\$?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?")
TITLE_MAX_LENGTH = 80


@dataclass(frozen=True)
class ParsedEdit:
    field: str
    value: str


@dataclass(frozen=True)
class PlannedEdit:
    message: str
    error: str = ""
    amount: Decimal | None = None
    category: str | None = None
    transaction_type: str | None = None
    payment_method: str | None = None
    payment_owner: str | None = None
    payment_channel: str | None = None
    description: str | None = None
    touch_payment: bool = False

    @property
    def ok(self) -> bool:
        return self.error == ""


def parse_immediate_edit(text: str) -> ParsedEdit | None:
    """Read a finished category, amount, card, or channel correction.

    Date changes, deletes, and pending-list edits such as ``change 2 to Food``
    are left alone.
    """
    cleaned = " ".join(text.strip().split()).strip(" .")
    if not cleaned or re.search(r"\bdate\b", cleaned, re.IGNORECASE):
        return None

    explicit = _EXPLICIT_EDIT.fullmatch(cleaned)
    if explicit is not None:
        field_name = explicit.group("field").casefold()
        value = explicit.group("value").strip(" .")
        if not value:
            return None
        if field_name == "amount":
            return ParsedEdit("amount", value)
        if field_name in {"card", "payment method"}:
            return ParsedEdit("card", value)
        if field_name in {"channel", "payment channel"}:
            return ParsedEdit("channel", value)
        return ParsedEdit("category", value)

    loose = _LOOSE_EDIT.fullmatch(cleaned)
    if loose is None:
        return None
    value = loose.group("value").strip(" .")
    if not value:
        return None
    if _MONEY_TEXT.fullmatch(value):
        return ParsedEdit("amount", value)
    if re.search(r"\b(?:amount|price|cost)\b", cleaned, re.IGNORECASE):
        return None
    return ParsedEdit("category", value)


def clean_title(raw: str) -> tuple[str, str]:
    """Trim a title. Empty and over-long titles are refused, not shortened.

    Only the ends are trimmed. Spaces inside the name stay, so a double space
    that was typed is kept. The cap is 80 characters after that trim.
    """
    cleaned = (raw or "").strip()
    if not cleaned:
        return "", "Type a title. An empty title was not saved."
    if len(cleaned) > TITLE_MAX_LENGTH:
        return "", "A title can be 80 characters at most. Nothing was saved."
    return cleaned, ""


def parse_finished_amount(raw: str) -> Decimal | None:
    cleaned = raw.strip().replace("S$", "").replace("$", "").replace(",", "").strip()
    if not _FINISHED_AMOUNT.fullmatch(cleaned):
        return None
    value = Decimal(cleaned)
    if value <= 0:
        return None
    return value.quantize(Decimal("0.01"))


def expense_kind(transaction_type: str, input_type: str = "") -> str:
    if transaction_type.casefold() == "income" or input_type.casefold() == "income":
        return "income"
    if transaction_type.casefold() == "fixed" or input_type.casefold() == "fixed":
        return "fixed"
    return "expense"


def allowed_fields(kind: str) -> frozenset[str]:
    if kind == "card_only":
        return frozenset({"title", "amount", "card", "channel"})
    if kind in {"income", "fixed"}:
        return frozenset({"title", "category", "amount"})
    return frozenset({"title", "category", "amount", "card", "channel"})


def categories_for(kind: str) -> tuple[str, ...]:
    if kind == "income":
        return tuple(category for category in VARIABLE_CATEGORIES if category.casefold().startswith("income -"))
    if kind == "fixed":
        return tuple(FIXED_CATEGORIES)
    if kind == "expense":
        return tuple(category for category in VARIABLE_CATEGORIES if not category.casefold().startswith("income -"))
    return ()


def category_picker_choices(kind: str) -> tuple[str, ...]:
    """Expense categories first, then income categories. Fixed rows stay fixed."""
    if kind == "fixed":
        return categories_for("fixed")
    if kind in {"income", "expense"}:
        return categories_for("expense") + categories_for("income")
    return ()


def category_for_linked_message(
    text: str,
    categories: tuple[str, ...],
    *,
    reply_message_id: str | int | None,
    last_bot_message_id: str | int | None,
) -> tuple[str, str] | None:
    """A bare category attaches to the replied message, or the previous bot message."""
    category = match_category(text, categories)
    if category is None:
        return None
    if reply_message_id not in (None, ""):
        return category, str(reply_message_id)
    if last_bot_message_id not in (None, ""):
        return category, str(last_bot_message_id)
    return None


def record_for_message_id(records: list[ExpenseRecord], message_id: str | int | None) -> ExpenseRecord | None:
    if message_id in (None, ""):
        return None
    wanted = str(message_id)
    found = [
        record
        for record in records
        if str(getattr(record, "telegram_message_id", "") or "") == wanted
    ]
    if not found:
        return None
    return found[-1]


def match_category(raw: str, choices: tuple[str, ...]) -> str | None:
    lowered = " ".join(raw.strip().split()).casefold()
    if not lowered:
        return None
    alias = CATEGORY_ALIASES.get(lowered)
    if alias is not None and alias in choices:
        return alias
    exact = [category for category in choices if category.casefold() == lowered]
    if len(exact) == 1:
        return exact[0]
    prefix = [category for category in choices if category.casefold().startswith(lowered)]
    if len(prefix) == 1:
        return prefix[0]
    return None


def edit_choices(payment_config: PaymentConfig | None) -> dict:
    cards: list[dict] = []
    if payment_config is not None:
        for method in payment_config.payment_methods:
            cards.append(
                {
                    "name": method.name,
                    "owner": method.owner,
                    "channels": list(payment_config.channel_options_for(method.owner, method.name)),
                    "credit_card": method.is_credit_card,
                }
            )
    return {
        "expense_categories": list(categories_for("expense")),
        "income_categories": list(categories_for("income")),
        "fixed_categories": list(categories_for("fixed")),
        "category_picker": list(category_picker_choices("expense")),
        "cards": cards,
        "cards_loaded": payment_config is not None,
    }


def latest_logged_row(
    expenses: list[ExpenseRecord],
    card_usage: list[CardUsageRecord],
    logged_by: str,
) -> tuple[str, ExpenseRecord | CardUsageRecord] | None:
    expense = next((record for record in reversed(expenses) if record.logged_by == logged_by), None)
    usage = next((record for record in reversed(card_usage) if record.logged_by == logged_by), None)
    if expense is None and usage is None:
        return None
    if usage is None and expense is not None:
        return "expense", expense
    if expense is None and usage is not None:
        return "card_usage", usage
    assert expense is not None and usage is not None
    if (usage.usage_date, usage.timestamp) > (expense.expense_date, expense.timestamp):
        return "card_usage", usage
    return "expense", expense


def row_for_immediate_correction(
    expenses: list[ExpenseRecord],
    card_usage: list[CardUsageRecord],
    logged_by: str,
    *,
    reply_message_id: str | int | None = None,
    reply_entry_id: str | None = None,
    last_bot_message_id: str | int | None = None,
) -> tuple[str, ExpenseRecord | CardUsageRecord] | None:
    """Choose the saved row for a finished category, amount, card, or channel correction.

    A Telegram reply points at that message. The entry id in the replied text
    wins. With no entry id, the message id stored on the row is used. A reply
    that does not match a row is left unmatched.

    With no reply, the previous bot message is used when that link matches a
    row. Otherwise the latest row logged by this person is used.
    """
    if reply_message_id not in (None, "") or reply_entry_id not in (None, ""):
        if reply_entry_id not in (None, ""):
            return _row_by_entry_id(expenses, card_usage, str(reply_entry_id))
        return _row_by_message_id(expenses, card_usage, reply_message_id or "")
    if last_bot_message_id not in (None, ""):
        linked = _row_by_message_id(expenses, card_usage, last_bot_message_id)
        if linked is not None:
            return linked
    return latest_logged_row(expenses, card_usage, logged_by)


def _row_by_entry_id(
    expenses: list[ExpenseRecord],
    card_usage: list[CardUsageRecord],
    entry_id: str,
) -> tuple[str, ExpenseRecord | CardUsageRecord] | None:
    wanted = entry_id.strip().casefold()
    if not wanted:
        return None
    for record in reversed(expenses):
        if record.entry_id.casefold() == wanted:
            return "expense", record
    for record in reversed(card_usage):
        if record.entry_id.casefold() == wanted:
            return "card_usage", record
    return None


def _row_by_message_id(
    expenses: list[ExpenseRecord],
    card_usage: list[CardUsageRecord],
    message_id: str | int,
) -> tuple[str, ExpenseRecord | CardUsageRecord] | None:
    expense = record_for_message_id(expenses, message_id)
    if expense is not None:
        return "expense", expense
    wanted = str(message_id)
    for record in reversed(card_usage):
        stored = str(getattr(record, "telegram_message_id", "") or "")
        if stored == wanted:
            return "card_usage", record
    return None


def find_payment_method(
    config: PaymentConfig,
    raw_name: str,
    owner: str | None = None,
) -> tuple[str, PaymentMethod | None]:
    name = " ".join(raw_name.strip().split())
    if not name:
        return "missing", None
    if owner:
        matches = [
            method
            for method in config.payment_methods
            if method.owner.casefold() == owner.strip().casefold() and method.name.casefold() == name.casefold()
        ]
        if len(matches) == 1:
            return "found", matches[0]
        return "missing", None

    matches = [method for method in config.payment_methods if method.name.casefold() == name.casefold()]
    if len(matches) == 1:
        return "found", matches[0]
    if len(matches) > 1:
        return "ambiguous", None

    prefixed: list[PaymentMethod] = []
    for method in config.payment_methods:
        for prefix in (f"{method.owner} ", f"{method.owner}'s ", f"{method.owner}’s "):
            remainder = name[len(prefix) :] if name.casefold().startswith(prefix.casefold()) else ""
            if remainder and remainder.casefold() == method.name.casefold():
                prefixed.append(method)
                break
    if len(prefixed) == 1:
        return "found", prefixed[0]
    if len(prefixed) > 1:
        return "ambiguous", None
    return "missing", None


def channel_after_card_change(config: PaymentConfig, method: PaymentMethod, current_channel: str) -> str:
    """Use the only real channel. Never invent Online or PayWave."""
    options = config.channel_options_for(method.owner, method.name)
    if len(options) == 1:
        return options[0]
    if len(options) == 0:
        return ""
    for option in options:
        if option.casefold() == current_channel.strip().casefold():
            return option
    return ""


def is_fixed_category(category: str) -> bool:
    """True when this name is one of the sheet's fixed categories."""
    wanted = " ".join((category or "").split()).casefold()
    if not wanted:
        return False
    return any(item.casefold() == wanted for item in categories_for("fixed"))


def _year_month(value: str) -> str:
    text = (value or "").strip()
    if len(text) >= 7 and text[4] == "-" and text[:4].isdigit() and text[5:7].isdigit():
        return text[:7]
    return ""


def fixed_double_count_message(category: str) -> str:
    return f"This month already has a fixed {category} row. Saving will count it twice."


def fixed_confirmation_in_month(
    records: list[ExpenseRecord],
    category: str,
    expense_date: str,
    entry_id: str = "",
) -> bool:
    """True when this month already has a fixed row for the same category.

    A fixed confirmation is a row whose type or input is Fixed, whether it is
    confirmed or still pending. An ordinary expense that happens to use the
    same category name does not count. The row being edited is skipped so it
    is not treated as its own confirmation.
    """
    month = _year_month(expense_date)
    wanted = " ".join((category or "").split()).casefold()
    if not month or not wanted:
        return False
    skip = (entry_id or "").strip().casefold()
    for record in records:
        if skip and record.entry_id.casefold() == skip:
            continue
        if record.status.casefold() not in {"confirmed", "pending"}:
            continue
        if " ".join((record.category or "").split()).casefold() != wanted:
            continue
        if _year_month(record.expense_date) != month:
            continue
        if expense_kind(record.transaction_type, record.input_type) == "fixed":
            return True
    return False


def plan_edit(
    *,
    kind: str,
    field: str,
    value: str,
    owner: str | None = None,
    current_method: str = "",
    current_owner: str = "",
    current_channel: str = "",
    payment_config: PaymentConfig | None = None,
    allow_fixed_category: bool = False,
) -> PlannedEdit:
    if field not in {"title", "category", "amount", "card", "channel"}:
        return PlannedEdit("That change is not available.", error="invalid")
    if field not in allowed_fields(kind):
        return PlannedEdit(_rejected_field_message(kind, field), error="not_applicable")

    if field == "title":
        title, error = clean_title(value)
        if error:
            return PlannedEdit(error, error="invalid")
        return PlannedEdit("Saved.", description=title)

    if field == "amount":
        amount = parse_finished_amount(value)
        if amount is None:
            return PlannedEdit("I could not read that amount. Use a number such as 23.20.", error="invalid")
        return PlannedEdit("Saved.", amount=amount)

    if field == "category":
        if kind in {"income", "expense"}:
            expense_category = match_category(value, categories_for("expense"))
            if expense_category is not None:
                return PlannedEdit("Saved.", category=expense_category, transaction_type="Expense")
            income_category = match_category(value, categories_for("income"))
            if income_category is not None:
                return PlannedEdit(
                    "Saved.",
                    category=income_category,
                    transaction_type="Income",
                    payment_method="",
                    payment_owner="",
                    payment_channel="",
                    touch_payment=True,
                )
            if kind == "expense" and allow_fixed_category:
                fixed_category = match_category(value, categories_for("fixed"))
                if fixed_category is not None:
                    # Stay an expense. Confirm fixed only deletes rows marked Fixed.
                    return PlannedEdit("Saved.", category=fixed_category, transaction_type="Expense")
            return PlannedEdit("I do not recognize this category. Send: categories", error="invalid")
        choices = categories_for(kind)
        category = match_category(value, choices)
        if category is None:
            return PlannedEdit("I do not recognize this category. Send: categories", error="invalid")
        return PlannedEdit("Saved.", category=category, transaction_type="Fixed")

    if payment_config is None:
        return PlannedEdit("I could not read the card list just now. Nothing was changed.", error="sheet")

    if field == "card":
        status, method = find_payment_method(payment_config, value, owner)
        if status == "ambiguous":
            return PlannedEdit(
                "That card name matches more than one person, so I did not guess.",
                error="ambiguous",
            )
        if status != "found" or method is None:
            return PlannedEdit(
                "I do not know that card. Check Payment Methods, or send /refreshpayments.",
                error="invalid",
            )
        channel = channel_after_card_change(payment_config, method, current_channel)
        return PlannedEdit(
            "Saved.",
            payment_method=method.name,
            payment_owner=method.owner,
            payment_channel=channel,
            touch_payment=True,
        )

    method_status, method = find_payment_method(payment_config, current_method, current_owner or None)
    if method_status != "found" or method is None:
        named = find_payment_method(payment_config, current_method, None)
        if current_owner and named[0] == "found":
            method = named[1]
        else:
            method = None
    if method is None:
        return PlannedEdit("This row has no card, so there is no channel to change.", error="not_applicable")
    options = payment_config.channel_options_for(method.owner, method.name)
    if not options:
        return PlannedEdit("This card has no channel to choose.", error="not_applicable")
    requested = value.strip()
    match = next((option for option in options if option.casefold() == requested.casefold()), None)
    if match is None:
        return PlannedEdit("I do not know that channel for this card.", error="invalid")
    return PlannedEdit(
        "Saved.",
        payment_method=method.name,
        payment_owner=method.owner,
        payment_channel=match,
        touch_payment=True,
    )


def format_saved_row(
    *,
    amount: Decimal,
    category: str,
    expense_date: str,
    entry_id: str,
    kind: str,
    payment_method: str = "",
    payment_owner: str = "",
    payment_channel: str = "",
    showed_payment: bool = False,
    title: str | None = None,
) -> str:
    date_text = _human_date(expense_date)
    if title is not None:
        return f"Updated the title to {title} - {date_text} [{entry_id}]"
    if kind == "card_only":
        detail = payment_method or "card"
        extras = [part for part in (payment_owner, payment_channel) if part and part.casefold() != "all"]
        if extras:
            detail = f"{detail} ({', '.join(extras)})"
        return f"Updated ${amount:.2f} on {detail} - {date_text} [{entry_id}]"
    if showed_payment and payment_method:
        extras = [part for part in (payment_owner, payment_channel) if part and part.casefold() != "all"]
        via = f"{payment_method} ({', '.join(extras)})" if extras else payment_method
        return f"Updated ${amount:.2f} to {category} via {via} - {date_text} [{entry_id}]"
    return f"Updated ${amount:.2f} to {category} - {date_text} [{entry_id}]"


def _rejected_field_message(kind: str, field: str) -> str:
    if kind == "income" and field in {"card", "channel"}:
        return "Income has no card."
    if kind == "fixed" and field in {"card", "channel"}:
        return "Fixed expenses have no card."
    if kind == "card_only" and field == "category":
        return "Card-only spend has no expense category."
    return "That change does not apply to this row."


@dataclass(frozen=True)
class ClaimPlan:
    message: str
    error: str = ""
    card_name: str = ""
    card_owner: str = ""

    @property
    def ok(self) -> bool:
        return self.error == ""


def credit_card_for_claim(
    config: PaymentConfig | None,
    method_name: str,
    owner: str,
    logged_by: str,
) -> PaymentMethod | None:
    """The credit card already stored on the row. PayNow and a blank method are not cards."""
    if config is None or not method_name.strip() or is_paynow_method(method_name):
        return None
    hint = owner.strip() or logged_by.strip()
    status, method = find_payment_method(config, method_name, hint or None)
    if status != "found" or method is None or not method.is_credit_card:
        return None
    return method


def plan_claim(
    *,
    kind: str,
    direction: str,
    payment_method: str,
    payment_owner: str,
    logged_by: str,
    payment_config: PaymentConfig | None,
) -> ClaimPlan:
    """Decide whether this saved row can move between a household expense and card-only spend."""
    if direction == "claim":
        if kind == "income":
            return ClaimPlan("Income cannot be a claim.", error="not_applicable")
        if kind == "fixed":
            return ClaimPlan("A fixed expense cannot be a claim.", error="not_applicable")
        if kind != "expense":
            return ClaimPlan("That change does not apply to this row.", error="not_applicable")
        if payment_config is None:
            return ClaimPlan("I could not read the card list just now. Nothing was changed.", error="sheet")
        method = credit_card_for_claim(payment_config, payment_method, payment_owner, logged_by)
        if method is None:
            return ClaimPlan("This purchase has no card, so it cannot be a claim.", error="not_applicable")
        return ClaimPlan("Saved.", card_name=method.name, card_owner=method.owner)
    if direction == "expense":
        if kind != "card_only":
            return ClaimPlan("This purchase is already a household expense.", error="not_applicable")
        method = credit_card_for_claim(payment_config, payment_method, payment_owner, logged_by)
        if method is None:
            return ClaimPlan("Saved.", card_name=payment_method, card_owner=payment_owner)
        return ClaimPlan("Saved.", card_name=method.name, card_owner=method.owner)
    return ClaimPlan("That change is not available.", error="invalid")


def card_usage_from_expense(record: ExpenseRecord, *, card_name: str, card_owner: str) -> CardUsageRow:
    """Card-only row that keeps the expense's category so it can be put back."""
    return CardUsageRow(
        entry_id=record.entry_id,
        timestamp=_timestamp_on(record.expense_date, record.timestamp),
        logged_by=record.logged_by,
        raw_input=record.raw_input,
        amount=record.amount,
        payment_method=card_name,
        description=record.description,
        usage_type="Claimable",
        status=record.status or "Confirmed",
        telegram_chat_id=record.telegram_chat_id,
        telegram_message_id=record.telegram_message_id,
        payment_owner=card_owner,
        payment_channel=record.payment_channel,
        kept_category=record.category,
        kept_input_type=record.input_type,
    )


def expense_from_card_usage(record: CardUsageRecord, *, card_name: str, card_owner: str) -> ExpenseRow:
    """Household expense restored from the card-only row. The stored category is not replaced."""
    return ExpenseRow(
        entry_id=record.entry_id,
        timestamp=_timestamp_on(record.usage_date, record.timestamp),
        logged_by=record.logged_by,
        raw_input=record.raw_input,
        amount=record.amount,
        category=record.kept_category,
        description=record.description,
        input_type=record.kept_input_type or "Text",
        status=record.status or "Confirmed",
        telegram_chat_id=record.telegram_chat_id,
        telegram_message_id=record.telegram_message_id,
        transaction_type="Expense",
        payment_method=card_name,
        payment_owner=card_owner,
        payment_channel=record.payment_channel,
    )


def claim_success_message(
    *,
    direction: str,
    amount: Decimal,
    card_name: str,
    category: str,
    entry_id: str,
) -> str:
    money = f"${amount:.2f}"
    if direction == "claim":
        detail = f" It still counts on {card_name}." if card_name else ""
        return f"Moved {money} off household expenses.{detail} [{entry_id}]"
    if category:
        return f"Moved {money} back to {category}. It counts as a household expense again. [{entry_id}]"
    return f"Moved {money} back to a household expense. [{entry_id}]"


def _timestamp_on(day_text: str, clock_text: str) -> datetime:
    try:
        day = date.fromisoformat(day_text.strip()[:10])
    except ValueError as exc:
        raise ValueError("date") from exc
    parsed: time | None = None
    for pattern in ("%H:%M:%S", "%H:%M"):
        try:
            parsed = datetime.strptime((clock_text or "").strip(), pattern).time()
        except ValueError:
            continue
        break
    if parsed is None:
        parsed = time(0, 0)
    return datetime.combine(day, parsed, tzinfo=_SINGAPORE_TZ)


def _human_date(value: str) -> str:
    try:
        return datetime.fromisoformat(value).strftime("%-d %B %Y")
    except ValueError:
        return value
