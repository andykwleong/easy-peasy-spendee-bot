from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from getrichbot.cards import CardLimit, PaymentConfig, build_card_summary
from getrichbot.categories import ALL_CATEGORIES
from getrichbot.eval_log import eval_view
from getrichbot.group_post import message_status_for
from getrichbot.group_post import messages_sent_count
from getrichbot.models import CardUsageRecord, ExpenseRecord, is_paynow_method
from getrichbot.row_edits import edit_choices
from getrichbot.summary import SummaryPeriod, _is_income_category, category_month_parts, is_fixed_contribution

ANDY_FILTER = "Andy"
FX_FILTER = "FX"
EVAL_DESCRIPTION = "Telegram accepted the group post."


def named_household_labels(household_labels: tuple[str, ...]) -> tuple[str, ...]:
    """Configured names, in the order they were given, with blanks dropped."""
    labels: list[str] = []
    for label in household_labels:
        if label and label not in labels:
            labels.append(label)
    return tuple(labels)


def recent_scope_allowed(scope: str, household_labels: tuple[str, ...]) -> bool:
    """Recent scope is everyone, or one configured household name."""
    if scope == "both":
        return True
    return scope in named_household_labels(household_labels)


def cards_scope_allowed(cards_scope: str, household_labels: tuple[str, ...]) -> bool:
    """Cards can still say mine or other, or name one configured person."""
    if cards_scope in {"mine", "other"}:
        return True
    return cards_scope in named_household_labels(household_labels)


def _clear_person_role(name: str) -> str | None:
    folded = " ".join(name.strip().casefold().split())
    if folded == "andy" or folded.startswith("andy ") or folded.startswith("andy'"):
        return ANDY_FILTER
    if folded == "fx":
        return FX_FILTER
    return None


def person_filter_labels(household_labels: tuple[str, ...]) -> list[dict[str, str]]:
    """Fixed Andy and FX labels for the two configured people.

    The scope value stays the configured name, so the sheet filter does not change.
    The button text is Andy or FX for every viewer.

    If one configured name is clearly Andy, that person is Andy and the other is FX.
    If one configured name is exactly FX, that person is FX and the other is Andy.
    Otherwise the given order is used: the first person is Andy and the second is FX.
    The dashboard passes the me label first and the wife label second, so this does
    not depend on who is logged in and does not need a Telegram id.
    """
    labels = named_household_labels(household_labels)
    if not labels:
        return []
    if len(labels) == 1:
        return [{"scope": labels[0], "label": _clear_person_role(labels[0]) or ANDY_FILTER}]

    andy_index = None
    fx_index = None
    for index, name in enumerate(labels):
        role = _clear_person_role(name)
        if role == ANDY_FILTER and andy_index is None:
            andy_index = index
        elif role == FX_FILTER and fx_index is None:
            fx_index = index
    if andy_index is None and fx_index is None:
        andy_index, fx_index = 0, 1
    elif andy_index is None:
        andy_index = next(index for index in range(len(labels)) if index != fx_index)
    elif fx_index is None:
        fx_index = next(index for index in range(len(labels)) if index != andy_index)
    return [
        {"scope": labels[andy_index], "label": ANDY_FILTER},
        {"scope": labels[fx_index], "label": FX_FILTER},
    ]


def limit_band(percent: Decimal) -> str:
    if not percent.is_finite():
        return "green"
    if percent < Decimal("60"):
        return "green"
    if percent < Decimal("80"):
        return "yellow"
    if percent < Decimal("95"):
        return "orange"
    return "red"


def build_dashboard_payload(
    *,
    viewer_label: str,
    scope: str,
    records: list[ExpenseRecord],
    card_usage: list[CardUsageRecord],
    payment_config: PaymentConfig | None,
    today: date,
    cards_error: str | None = None,
    cards_scope: str = "mine",
    household_labels: tuple[str, ...] = (),
    missing_category: bool = False,
    message_marks: dict[str, str] | None = None,
    eval_rows: list[list[str]] | None = None,
    cycle_offset: int = 0,
) -> dict:
    # Only this cycle or the previous one. A bad value stays on this cycle.
    if cycle_offset != -1:
        cycle_offset = 0
    labels = named_household_labels(household_labels)
    if not recent_scope_allowed(scope, labels):
        raise ValueError("scope must be both or a household label")
    if not cards_scope_allowed(cards_scope, labels):
        raise ValueError("cards scope must be mine, other, or a household label")

    other_label = next((label for label in labels if label != viewer_label), "")
    if cards_scope == "other" and not other_label:
        raise ValueError("cards scope")
    if cards_scope == "mine":
        card_owner = viewer_label
    elif cards_scope == "other":
        card_owner = other_label
    else:
        card_owner = cards_scope
    marks = message_marks or {}

    months = [
        _month_snapshot(records, _previous_month_period(today)),
        _month_snapshot(records, _current_month_period(today)),
    ]
    shown_months, current_month = _transaction_catalog(records, card_usage, today)
    recent = [item for item in _recent_items(records, card_usage, scope, marks) if _month_key(item["date"])]
    if missing_category:
        recent = [item for item in recent if expense_category_is_blank(item)]
    cards = _cards_snapshot(
        card_owner,
        records,
        card_usage,
        payment_config,
        today,
        cards_error,
        cycle_offset,
    )
    cards["showing"] = cards_scope
    cards["viewer_label"] = viewer_label
    cards["other_label"] = other_label
    return {
        "viewer_label": viewer_label,
        "household_labels": list(labels),
        "scope": scope,
        "cards_scope": cards_scope,
        "person_totals": _person_totals(labels, records, card_usage, payment_config, today, cycle_offset),
        "recent": recent,
        "transaction_months": shown_months,
        "transaction_current": current_month,
        "cards": cards,
        "months": months,
        "edit_choices": edit_choices(payment_config),
        "person_filters": person_filter_labels(labels),
        "agent_eval": {
            "status": "ready",
            "scoring": False,
            "messages_sent": messages_sent_count(marks),
            "description": EVAL_DESCRIPTION,
            **eval_view(eval_rows, records, card_usage, marks, today),
        },
    }


def expense_category_is_blank(item: dict) -> bool:
    """A confirmed expense whose category cell is blank.

    Card-only spend is left blank on purpose. Income and fixed rows are not
    this case. There is no second status field: the blank category is the signal.
    """
    if str(item.get("category") or "").strip():
        return False
    kind = str(item.get("kind") or "").casefold()
    if kind:
        return kind == "expense"
    row_type = str(item.get("type") or "Expense").casefold()
    status = str(item.get("status") or "Confirmed").casefold()
    return row_type == "expense" and status == "confirmed"


_MONTH_NAMES = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)


def _transaction_catalog(records: list[ExpenseRecord], card_usage: list[CardUsageRecord], today: date) -> tuple[list[dict], str]:
    keys: set[str] = set()
    for record in records:
        if record.status.casefold() != "confirmed":
            continue
        key = _month_key(record.expense_date)
        if key:
            keys.add(key)
    for record in card_usage:
        if record.status.casefold() != "confirmed":
            continue
        key = _month_key(record.usage_date)
        if key:
            keys.add(key)
    current = today.strftime("%Y-%m")
    keys.add(current)
    months = []
    for key in sorted(keys):
        number = int(key[5:7])
        label = _MONTH_NAMES[number - 1] if 1 <= number <= 12 else key
        months.append({"id": key, "month": key[5:7], "year": key[:4], "label": label})
    return months, current


def _month_key(value: object) -> str:
    text = str(value or "")
    if len(text) >= 7 and text[4] == "-" and text[:4].isdigit() and text[5:7].isdigit():
        return text[:7]
    return ""


def _current_month_period(today: date) -> SummaryPeriod:
    start = today.replace(day=1)
    return SummaryPeriod(start=start, end=today, label=start.strftime("%B %Y"))


def _previous_month_period(today: date) -> SummaryPeriod:
    end = today.replace(day=1) - timedelta(days=1)
    start = end.replace(day=1)
    return SummaryPeriod(start=start, end=end, label=start.strftime("%B %Y"))


def _month_snapshot(records: list[ExpenseRecord], period: SummaryPeriod) -> dict:
    # Same rule as the sheet: the last fixed row, plus every expense, in either order.
    totals: dict[str, Decimal] = {}
    for (category, _month), (fixed_amount, expense_amount) in category_month_parts(records, period=period).items():
        if category not in ALL_CATEGORIES:
            continue
        totals[category] = totals.get(category, Decimal("0")) + fixed_amount + expense_amount
    income = [
        _category_amount(records, period, category, totals[category])
        for category in ALL_CATEGORIES
        if _is_income_category(category) and totals.get(category, Decimal("0")) != 0
    ]
    expenses = [
        _category_amount(records, period, category, totals[category])
        for category in ALL_CATEGORIES
        if not _is_income_category(category) and totals.get(category, Decimal("0")) != 0
    ]
    total_income = sum((totals[item["category"]] for item in income), Decimal("0"))
    total_expenses = sum((totals[item["category"]] for item in expenses), Decimal("0"))
    return {
        "label": period.label,
        "start": period.start.isoformat(),
        "end": period.end.isoformat(),
        "income": income,
        "expenses": expenses,
        "total_income": _money(total_income),
        "total_expenses": _money(total_expenses),
        "net": _money(total_income - total_expenses),
    }


def _category_amount(
    records: list[ExpenseRecord],
    period: SummaryPeriod,
    category: str,
    total: Decimal,
) -> dict:
    """The confirmed rows that make this cell, newest first.

    Every expense is listed. Only the last fixed confirmation in each month is
    listed, so the lines add up to the same number as the sheet.
    """
    matched: list[ExpenseRecord] = []
    last_fixed: dict[str, ExpenseRecord] = {}
    for record in records:
        if record.status.lower() != "confirmed" or record.category != category:
            continue
        try:
            expense_date = date.fromisoformat(record.expense_date)
        except ValueError:
            continue
        if expense_date < period.start or expense_date > period.end:
            continue
        if is_fixed_contribution(record):
            last_fixed[expense_date.strftime("%Y-%m")] = record
        else:
            matched.append(record)
    matched.extend(last_fixed.values())
    matched.sort(key=lambda record: (record.expense_date, record.timestamp, record.entry_id), reverse=True)
    return {
        "category": category,
        "amount": _money(total),
        "transactions": [
            {
                "id": record.entry_id,
                "shop": record.description or record.raw_input,
                "date": record.expense_date,
                "amount": _money(record.amount),
                "payment_method": _month_payment_method(record),
            }
            for record in matched
        ],
    }


def _month_payment_method(record: ExpenseRecord) -> str:
    """Card name already stored on this Raw Expenses row. Income has none."""
    if _expense_kind(record) == "income" or _is_income_category(record.category):
        return ""
    return (record.payment_method or "").strip()


def _cards_title(cycle_offset: int) -> str:
    if cycle_offset == -1:
        return "Card summary - Last cycle"
    return "Card summary"


def _person_totals(
    labels: tuple[str, ...],
    records: list[ExpenseRecord],
    card_usage: list[CardUsageRecord],
    payment_config: PaymentConfig | None,
    today: date,
    cycle_offset: int,
) -> list[dict]:
    """Spent total for each household person, from that person's credit cards only."""
    if payment_config is None:
        return []
    totals: list[dict] = []
    for person in person_filter_labels(labels):
        items = build_card_summary(
            payment_config,
            records,
            person["scope"],
            today,
            card_usage,
            cycle_offset=cycle_offset,
        )
        spent = sum((item.total_spend for item in items), Decimal("0"))
        totals.append({"label": person["label"], "scope": person["scope"], "spent": _money(spent)})
    return totals


def _cards_snapshot(
    viewer_label: str,
    records: list[ExpenseRecord],
    card_usage: list[CardUsageRecord],
    payment_config: PaymentConfig | None,
    today: date,
    cards_error: str | None,
    cycle_offset: int = 0,
) -> dict:
    # Read only. This does not send a limit note and does not write to the sheet.
    title = _cards_title(cycle_offset)
    if payment_config is None:
        return {
            "owner": viewer_label,
            "capped": [],
            "uncapped": [],
            "error": cards_error,
            "cycle": cycle_offset,
            "title": title,
        }
    items = build_card_summary(
        payment_config,
        records,
        viewer_label,
        today,
        card_usage,
        cycle_offset=cycle_offset,
    )
    capped = []
    uncapped = []
    for item in items:
        card = {
            "name": item.payment_method.name,
            "period_start": item.period_start.isoformat(),
            "period_end": item.period_end.isoformat(),
            "spent": _money(item.total_spend),
            "limits": [_limit_usage(usage.limit, usage.spent, usage.percent) for usage in item.limits],
            "transactions": [
                {"shop": tx.shop, "date": tx.expense_date, "amount": _money(tx.amount)}
                for tx in item.transactions
            ],
        }
        if item.limits:
            capped.append(card)
        else:
            uncapped.append(card)
    return {
        "owner": viewer_label,
        "capped": capped,
        "uncapped": uncapped,
        "error": None,
        "cycle": cycle_offset,
        "title": title,
    }


def _limit_usage(limit: CardLimit, spent: Decimal, percent: Decimal) -> dict:
    return {
        "label": _limit_label(limit),
        "spent": _money(spent),
        "limit": _money(limit.amount),
        "percent": f"{percent:.4f}",
        "percent_label": f"{percent:.0f}",
        "band": limit_band(percent),
    }


def _limit_label(limit: CardLimit) -> str:
    parts: list[str] = []
    if limit.category.casefold() != "all":
        parts.append(limit.category)
    if limit.payment_channel.casefold() != "all":
        parts.append(limit.payment_channel)
    return " / ".join(parts) if parts else "All spending"


def _recent_items(
    records: list[ExpenseRecord],
    card_usage: list[CardUsageRecord],
    scope: str,
    marks: dict[str, str],
) -> list[dict]:
    items = [_recent_expense(record, marks) for record in records if record.status.casefold() == "confirmed"]
    items.extend(_recent_card_usage(record, marks) for record in card_usage if record.status.casefold() == "confirmed")
    if scope != "both":
        items = [item for item in items if item["logged_by"] == scope]
    items.sort(key=lambda item: (item["date"], item["time"], item["id"]), reverse=True)
    return items


def _recent_expense(record: ExpenseRecord, marks: dict[str, str]) -> dict:
    kind = _expense_kind(record)
    payment_owner = ""
    if kind != "income" and record.payment_method:
        if is_paynow_method(record.payment_method):
            payment_owner = record.payment_owner
        else:
            payment_owner = record.payment_owner or record.logged_by
    return {
        "id": record.entry_id,
        "date": record.expense_date,
        "time": record.timestamp,
        "description": record.description or record.raw_input,
        "amount": _money(record.amount),
        "category": "" if kind == "card_only" else record.category,
        "logged_by": record.logged_by,
        "payment_owner": payment_owner,
        "payment_method": "" if kind == "income" else record.payment_method,
        "payment_channel": "" if kind == "income" else record.payment_channel,
        "kind": kind,
        "source": "expense",
        "message_status": message_status_for(record.entry_id, marks),
    }


def _recent_card_usage(record: CardUsageRecord, marks: dict[str, str]) -> dict:
    return {
        "id": record.entry_id,
        "date": record.usage_date,
        "time": record.timestamp,
        "description": record.description or record.raw_input,
        "amount": _money(record.amount),
        "category": "",
        "logged_by": record.logged_by,
        "payment_owner": record.payment_owner or record.logged_by,
        "payment_method": record.payment_method,
        "payment_channel": record.payment_channel,
        "kind": "card_only",
        "source": "card_usage",
        "message_status": message_status_for(record.entry_id, marks),
    }


def _expense_kind(record: ExpenseRecord) -> str:
    kind = record.transaction_type.casefold()
    if kind == "income":
        return "income"
    if kind == "fixed":
        return "fixed"
    return "expense"


def _money(value: Decimal) -> str:
    if isinstance(value, Decimal) and not value.is_finite():
        return "0.00"
    return f"{value:.2f}"
