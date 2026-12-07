from __future__ import annotations

import logging
import re
import uuid
from dataclasses import dataclass
from datetime import date
from datetime import datetime
from datetime import time
from decimal import Decimal
from zoneinfo import ZoneInfo

from getrichbot.cards import PaymentMethod
from getrichbot.fx import MoneyHit
from getrichbot.fx import RateUnavailable
from getrichbot.fx import UnknownCurrency
from getrichbot.fx import estimate_sgd
from getrichbot.fx import estimate_sentence
from getrichbot.fx import read_money
from getrichbot.models import PAYNOW_METHOD
from getrichbot.models import is_paynow_method
from getrichbot.models import ExpenseRow
from getrichbot.parser import resolve_transaction_date
from getrichbot.shop_category import category_for_purchase
from getrichbot.shop_category import category_from_keywords
from getrichbot.shop_category import purchase_category
from getrichbot.shop_category import is_email_shop

LOGGER = logging.getLogger(__name__)
LAST_BOT_MESSAGE_KEY = "last_bot_message_id"
_ENTRY_RE = re.compile(r"\[([A-Za-z0-9]{6})\]")

SINGAPORE_TZ = ZoneInfo("Asia/Singapore")
INCOME_MISC = "Income - misc"

REASON_LOGGED = "logged"
REASON_NO_AMOUNT = "no_amount"
REASON_NO_DATE = "no_date"
REASON_NO_CARD = "no_card"
REASON_NO_CARD_MATCH = "no_card_match"
REASON_SALARY = "salary"
REASON_STATEMENT = "statement"
REASON_REVERSAL = "reversal"
REASON_REVERSAL_MISSING = "reversal_missing"
REASON_NOT_FOUND = "not_found"
REASON_NO_INCOME_MISC = "no_income_misc"
REASON_DUPLICATE = "duplicate"
REASON_SHEET_UNREADABLE = "sheet_unreadable"
REASON_NOT_WRITTEN = "not_written"
REASON_FX_UNAVAILABLE = "fx_unavailable"
REASON_FX_UNKNOWN = "fx_unknown"
REASON_FX_YEN = "fx_yen"
DECIDE_MAIL_REASONS = (
    REASON_LOGGED,
    REASON_NO_AMOUNT,
    REASON_NO_DATE,
    REASON_NO_CARD,
    REASON_NO_CARD_MATCH,
    REASON_SALARY,
    REASON_STATEMENT,
    REASON_REVERSAL,
    REASON_NO_INCOME_MISC,
    REASON_FX_UNAVAILABLE,
    REASON_FX_UNKNOWN,
    REASON_FX_YEN,
)
YEN_QUESTION = "Is that JPY or CNY?"

PURCHASE_SUBJECT = "uob - transaction alert"
REFUND_SUBJECT = "your transaction has been refunded"
STATEMENT_SUBJECT = "your estatement/eadvice is ready for viewing"
PAYNOW_SUBJECT = "uob-paynow transfer received"

_LAST4_RE = re.compile(
    r"(?:card\s+ending|last\s*4(?:\s*digits)?|(?<![A-Za-z])(?<!mobile\s)ending)\s*[:\-]?\s*(\d{4})\b",
    re.IGNORECASE,
)
_ACCOUNT_ENDING_RE = re.compile(
    r"(?<![A-Za-z])(?:a/c|account)\s+ending\s*[:\-]?\s*(\d{4})\b",
    re.IGNORECASE,
)
_MASKED_GROUP_LAST4_RE = re.compile(r"(?:[*xX]{2,4}(?:[-\s]+[*xX]{2,4}){2,}[-\s]+)(\d{4})\b")
_MASKED_LAST4_RE = re.compile(r"(?:[*xX]{2,}|•{2,})\s*(\d{4})(?!\d)")
_PAREN_LAST4_RE = re.compile(r"\bcard\s*\(\s*-\s*(\d{4})\s*\)", re.IGNORECASE)
_SLASH_DATE = r"\d{1,2}/\d{1,2}/(?:\d{4}|\d{2})"
_MONTH_DATE = r"\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}"
_CLOCK = r"\d{1,2}:\d{2}(?:\s*[AP]M)?"
_OPTIONAL_CLOCK = rf"(?:\s+(?:at\s+)?{_CLOCK})?"
_SHOP_AFTER_DATE_RE = re.compile(
    rf"\bon\s+({_SLASH_DATE}){_OPTIONAL_CLOCK}\s+at\s+(.+?)(?=\.|\n|$)",
    re.IGNORECASE,
)
_SHOP_AFTER_MONTH_RE = re.compile(
    rf"\bon\s+({_MONTH_DATE}){_OPTIONAL_CLOCK}\s+at\s+(.+?)(?=\.|\n|$)",
    re.IGNORECASE,
)
_SHOP_AFTER_CARD_RE = re.compile(
    r"\bcard\s*\(\s*-\s*\d{4}\s*\)\s+at\s+(.+?)(?=\.|\n|$)",
    re.IGNORECASE,
)
_CUT_OFF_PAREN_RE = re.compile(r"\s*\([^)]*$")
_FORWARD_DATE_LINE_RE = re.compile(
    r"^[ \t>]*(?:fwd:\s*)?(?:date|sent)\s*:\s*\S.+$",
    re.IGNORECASE,
)
_FORWARD_WEEKDAY_RE = re.compile(
    r"\b(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)\b",
    re.IGNORECASE,
)
_FORWARD_CLOCK_RE = re.compile(r"\bat\s+\d{1,2}:\d{2}\b|[+-]\d{4}\b", re.IGNORECASE)
_SHOP_LABEL_RE = re.compile(
    r"^(?:transaction\s+details|description|merchant|shop|to)\b\s*:?\s*(.*)$",
    re.IGNORECASE,
)
_UEN_RE = re.compile(r"\s*\(\s*(?:UEN|MOBILE)\s+ending\s+[^)]*\)", re.IGNORECASE)
_ACCOUNT_TAIL_RE = re.compile(
    r"(?:\s+(?:a/c|account)\s+ending\s+\d{4})+\s*$",
    re.IGNORECASE,
)
_PAREN_ENDING_RE = re.compile(
    r"\(\s*(MOBILE|UEN)\s+ending\s+([^)]+?)\s*\)",
    re.IGNORECASE,
)
_TRANSFER_TO_ACCOUNT_RE = re.compile(
    r"\bto\s+(.+?)\s+a/c\s+ending\s+(\d{4})\s+from your\s+a/c\b",
    re.IGNORECASE,
)
_PAYMENT_ON_ACCOUNT_RE = re.compile(
    r"\bto\s+(.+?)\s+on your\s+a/c\b",
    re.IGNORECASE,
)
_EMAIL_RE = re.compile(r"[A-Z0-9._%+\-]+@[A-Z0-9.\-]+\.[A-Z]{2,}", re.IGNORECASE)
_ONLINE_RE = re.compile(
    r"food\s*panda|foodpanda|deliveroo|\bgrab\b|grabfood|booking\.com|\bagoda\b|\bexpedia\b|\bklook\b|"
    r"\bairbnb\b|hotels\.com|\btraveloka\b|trip\.com|travel\s+booking",
    re.IGNORECASE,
)
_RESTAURANT_RE = re.compile(
    r"\brestaurant\b|\bcafe\b|\bcafé\b|\bcoffee\b|\bbistro\b|\bkitchen\b|\bdiner\b|\bbakery\b|"
    r"\beatery\b|\bhawker\b|\bkopitiam\b",
    re.IGNORECASE,
)
_DIVIDEND_PHRASE_RE = re.compile(r"\bdividends?\b", re.IGNORECASE)
_INTEREST_PHRASE_RE = re.compile(
    r"\binterest\s+of\b|\binterest\s+credited\b|\bcredit\s+interest\b|\binterest\s+credit\b",
    re.IGNORECASE,
)
_SALARY_RE = re.compile(r"\bsalary\b", re.IGNORECASE)
_REVERSAL_RE = re.compile(r"\breversal\b", re.IGNORECASE)
REVERSAL_MISSING_TEXT = (
    "I could not find the original charge to reverse. I have not logged a new row."
)
MIXED_SHOP_ASK = "This shop has been more than one category. Which one is this?"
_CATEGORY_MISSING_TEXT = "Category is missing. Reply to this message with the category."


@dataclass(frozen=True)
class EmailDecision:
    action: str
    kind: str
    text: str = ""
    amount: Decimal | None = None
    shop: str = ""
    last4: str = ""
    expense_date: date | None = None
    category: str = ""
    logged_by: str = ""
    payment_method: str = ""
    payment_owner: str = ""
    payment_channel: str = ""
    channels: tuple[str, ...] = ()
    description: str = ""
    shop_choices: tuple[str, ...] = ()
    reason: str = ""
    category_source: str = ""
    fx_note: str = ""
    fx_hold: str = ""
    original_amount: Decimal | None = None
    original_currency: str = ""


def decide_mail(
    subject: str,
    body: str,
    addresses: tuple[str, ...],
    *,
    forwarders: dict[str, str],
    methods: tuple[PaymentMethod, ...],
    categories: tuple[str, ...],
    channels_for,
    category_for,
    today: date,
    remember_category=None,
    expense_records=None,
    stop_keyword=None,
    fx_fetch=None,
) -> EmailDecision:
    kind = classify_kind(subject, body)
    if kind == "statement":
        return EmailDecision(action="ignore", kind=kind, reason=REASON_STATEMENT)
    if kind in {"refund", "paynow", "dividend", "interest"}:
        return _income_decision(kind, body, addresses, forwarders, categories, today)
    if _REVERSAL_RE.search(body or ""):
        return _reversal_decision(body, today, fx_fetch=fx_fetch)
    purchase = _purchase_decision(
        body,
        addresses,
        forwarders=forwarders,
        methods=methods,
        categories=categories,
        channels_for=channels_for,
        category_for=category_for,
        today=today,
        remember_category=remember_category,
        expense_records=expense_records,
        stop_keyword=stop_keyword,
        fx_fetch=fx_fetch,
    )
    if purchase.action == "log":
        return purchase
    if kind == "salary":
        return EmailDecision(
            action="ask",
            kind=kind,
            text="This looks like salary. I have not logged it. Type income in the chat if you want it recorded.",
            reason=REASON_SALARY,
        )
    return purchase


def classify_kind(subject: str, body: str) -> str:
    normalized = _normalize_subject(subject)
    if normalized == STATEMENT_SUBJECT:
        return "statement"
    if normalized == PURCHASE_SUBJECT:
        return "purchase"
    if normalized == REFUND_SUBJECT:
        return "refund"
    if normalized == PAYNOW_SUBJECT:
        return "paynow"
    if _DIVIDEND_PHRASE_RE.search(normalized):
        return "dividend"
    if re.search(r"\binterest\b", normalized):
        return "interest"
    if _DIVIDEND_PHRASE_RE.search(body) or _INTEREST_PHRASE_RE.search(body):
        return "dividend" if _DIVIDEND_PHRASE_RE.search(body) else "interest"
    if _SALARY_RE.search(normalized) or _SALARY_RE.search(body):
        return "salary"
    return "other"


def match_cards_by_last4(last4: str, methods: tuple[PaymentMethod, ...]) -> tuple[PaymentMethod, ...]:
    if len(last4) != 4 or not last4.isdigit():
        return ()
    return tuple(method for method in methods if method.last4 == last4)


def shop_channel_hint(shop: str) -> str | None:
    if _ONLINE_RE.search(shop):
        return "Online"
    if _RESTAURANT_RE.search(shop):
        return "PayWave"
    return None


def choose_channel(shop: str, channels: tuple[str, ...]) -> str | None:
    if len(channels) == 0:
        return "All"
    if len(channels) == 1:
        return channels[0]
    hint = shop_channel_hint(shop)
    if hint is None:
        return None
    for channel in channels:
        if channel.casefold() == hint.casefold():
            return channel
    return None


def build_expense_row(
    decision: EmailDecision,
    *,
    chat_id: int | str,
    now: datetime,
    entry_id: str = "",
) -> ExpenseRow:
    expense_date = decision.expense_date or now.date()
    timestamp = datetime.combine(
        expense_date,
        time(hour=now.hour, minute=now.minute, second=now.second),
        SINGAPORE_TZ,
    )
    income = decision.category.casefold().startswith("income -")
    if decision.kind == "purchase":
        description = decision.shop or decision.description or ""
        if not description.strip():
            description = _blank_payment_title(decision.payment_method)
    else:
        description = decision.description or decision.shop or decision.kind
    shop_label = decision.shop or description
    raw_input = f"email: {shop_label}"[:180]
    if decision.fx_note:
        description = f"{description} - {decision.fx_note}" if description else decision.fx_note
        raw_input = f"email: {shop_label} | {decision.fx_note}"[:180]
    return ExpenseRow(
        entry_id=entry_id or _entry_id(),
        timestamp=timestamp,
        logged_by=decision.logged_by,
        raw_input=raw_input,
        amount=decision.amount or Decimal("0"),
        category=decision.category,
        description=description,
        input_type="Email",
        status="Confirmed",
        telegram_chat_id=chat_id,
        telegram_message_id="email",
        transaction_type="Income" if income else "Expense",
        payment_method="" if income else decision.payment_method,
        payment_owner="" if income else decision.payment_owner,
        payment_channel="" if income else decision.payment_channel,
    )


def email_logged_text(row: ExpenseRow) -> str:
    when = row.timestamp.strftime("%-d %B %Y")
    note = estimate_sentence(row.description)
    if row.transaction_type.lower() == "income":
        detail = f" - {row.description}" if row.description else ""
        line = f"Logged income ${row.amount:.2f} to {row.category} - {when}{detail} [{row.entry_id}]"
        return f"{line}\n{note}" if note else line
    place = _place_without_estimate(row.description)
    channel = row.payment_channel or "All"
    if not (row.category or "").strip():
        line = (
            f"Logged ${row.amount:.2f}{place} - {when} via {row.payment_method} ({channel}) [{row.entry_id}]\n"
            f"{_CATEGORY_MISSING_TEXT}"
        )
    else:
        line = (
            f"Logged ${row.amount:.2f}{place} to {row.category} - "
            f"{when} via {row.payment_method} ({channel}) [{row.entry_id}]"
        )
    return f"{line}\n{note}" if note else line


def _place_without_estimate(description: str) -> str:
    shop = description or ""
    note = estimate_sentence(shop)
    if note:
        shop = shop.replace(f" - {note}", "").replace(note, "")
        shop = " ".join(shop.split())
    return f" at {shop}" if shop else ""


def mixed_shop_notice(text: str) -> str:
    """Ask which past category this charge is, instead of saying the category is missing."""
    if _CATEGORY_MISSING_TEXT in text:
        return text.replace(_CATEGORY_MISSING_TEXT, MIXED_SHOP_ASK)
    if MIXED_SHOP_ASK in text:
        return text
    return f"{text}\n{MIXED_SHOP_ASK}"


def logged_notice_entry_id(text: str) -> str | None:
    first = (text or "").splitlines()[0]
    if not first.startswith("Logged "):
        return None
    return entry_id_in_text(first)


def entry_id_in_text(text: str) -> str | None:
    match = _ENTRY_RE.search(text or "")
    if match is None:
        return None
    return match.group(1)


def addresses_in_text(value: str) -> tuple[str, ...]:
    found: list[str] = []
    for match in _EMAIL_RE.findall(value or ""):
        lowered = match.casefold()
        if lowered not in found:
            found.append(lowered)
    return tuple(found)


def _purchase_decision(
    body: str,
    addresses: tuple[str, ...],
    *,
    forwarders: dict[str, str],
    methods: tuple[PaymentMethod, ...],
    categories: tuple[str, ...],
    channels_for,
    category_for,
    today: date,
    remember_category=None,
    expense_records=None,
    stop_keyword=None,
    fx_fetch=None,
) -> EmailDecision:
    clause = _first_purchase_clause(body)
    if clause is None:
        shop = _labeled_shop(body) or _shop_after_card(body) or _sentence_transfer_shop(body) or ""
        expense_date = _mail_date(body, today)
        sentence = None
    else:
        shop = clause.shop
        expense_date = clause.expense_date
        sentence = clause.sentence
    hit = _one_purchase_hit(body, sentence)
    if _is_bank_account_payment(body):
        return _bank_account_decision(
            body,
            addresses,
            forwarders=forwarders,
            categories=categories,
            category_for=category_for,
            shop=shop,
            hit=hit,
            expense_date=expense_date,
            remember_category=remember_category,
            expense_records=expense_records,
            stop_keyword=stop_keyword,
            fx_fetch=fx_fetch,
        )
    last4 = _chosen_last4(body, sentence)
    amount = hit.amount if hit is not None else None
    missing = _missing_purchase_pieces(amount, expense_date, last4)
    if missing:
        if amount is None and not last4:
            return EmailDecision(action="ignore", kind="purchase", reason=REASON_NO_AMOUNT)
        return EmailDecision(
            action="ask",
            kind="purchase",
            text=_missing_purchase_text(missing),
            reason=_missing_reason(missing),
        )
    matches = match_cards_by_last4(last4, methods)
    if len(matches) != 1:
        return EmailDecision(
            action="ask",
            kind="purchase",
            shop=shop,
            amount=amount,
            text="I got a purchase but could not match one card from the Last 4 column. I have not logged it.",
            reason=REASON_NO_CARD_MATCH,
        )
    card = matches[0]
    logged_by = _logged_by(addresses, forwarders) or ""
    try:
        channels = tuple(channels_for(card.owner, card.name))
    except Exception:
        channels = ()
    chosen = choose_channel(shop, channels)
    channel = "" if chosen is None else chosen
    blocked = _fx_block(
        hit,
        shop=shop,
        last4=last4,
        expense_date=expense_date,
        logged_by=logged_by,
        payment_method=card.name,
        payment_owner=card.owner,
        payment_channel=channel,
        fetch=fx_fetch,
        with_fee=True,
    )
    if blocked is not None:
        return blocked
    amount, note = _priced_amount(hit, expense_date, fx_fetch, with_fee=True)
    chosen_category = purchase_category(
        body,
        shop,
        logged_by,
        categories,
        category_for,
        remember_category,
        expense_records,
        stop_keyword,
    )
    category = chosen_category.category
    return EmailDecision(
        action="log",
        kind="purchase",
        amount=amount,
        shop=shop,
        last4=last4,
        expense_date=expense_date,
        category=category,
        logged_by=logged_by,
        payment_method=card.name,
        payment_owner=card.owner,
        payment_channel=channel,
        description=_purchase_description(body, shop, card.name),
        shop_choices=chosen_category.choices,
        reason=REASON_LOGGED,
        category_source=chosen_category.source or "none",
        fx_note=note,
        original_amount=hit.amount if hit is not None else None,
        original_currency=hit.currency if hit is not None and hit.kind == "money" else "",
    )


def _is_bank_account_payment(body: str) -> bool:
    return bool(_ACCOUNT_ENDING_RE.search(body or "")) and not _last4s(body)


def _bank_account_decision(
    body: str,
    addresses: tuple[str, ...],
    *,
    forwarders: dict[str, str],
    categories: tuple[str, ...],
    category_for,
    shop: str,
    hit: MoneyHit | None,
    expense_date: date | None,
    remember_category=None,
    expense_records=None,
    stop_keyword=None,
    fx_fetch=None,
) -> EmailDecision:
    amount = hit.amount if hit is not None else None
    missing = []
    if amount is None:
        missing.append("amount")
    if expense_date is None:
        missing.append("date")
    if missing:
        if amount is None:
            return EmailDecision(action="ignore", kind="purchase", reason=REASON_NO_AMOUNT)
        return EmailDecision(
            action="ask",
            kind="purchase",
            text=_missing_purchase_text(missing),
            reason=_missing_reason(missing),
        )
    logged_by = _logged_by(addresses, forwarders) or ""
    blocked = _fx_block(
        hit,
        shop=shop,
        last4="",
        expense_date=expense_date,
        logged_by=logged_by,
        payment_method=PAYNOW_METHOD,
        payment_owner="",
        payment_channel="",
        fetch=fx_fetch,
        with_fee=False,
    )
    if blocked is not None:
        return blocked
    amount, note = _priced_amount(hit, expense_date, fx_fetch, with_fee=False)
    chosen_category = purchase_category(
        body,
        shop,
        logged_by,
        categories,
        category_for,
        remember_category,
        expense_records,
        stop_keyword,
    )
    return EmailDecision(
        action="log",
        kind="purchase",
        amount=amount,
        shop=shop,
        expense_date=expense_date,
        category=chosen_category.category,
        logged_by=logged_by,
        payment_method=PAYNOW_METHOD,
        description=_purchase_description(body, shop, PAYNOW_METHOD),
        shop_choices=chosen_category.choices,
        reason=REASON_LOGGED,
        category_source=chosen_category.source or "none",
        fx_note=note,
        original_amount=hit.amount if hit is not None else None,
        original_currency=hit.currency if hit is not None and hit.kind == "money" else "",
    )


def _reversal_decision(body: str, today: date, *, fx_fetch=None) -> EmailDecision:
    clause = _first_purchase_clause(body)
    if clause is None:
        shop = _labeled_shop(body) or _shop_after_card(body) or ""
        sentence = None
    else:
        shop = clause.shop
        sentence = clause.sentence
    hit = _one_purchase_hit(body, sentence)
    last4 = _chosen_last4(body, sentence) or ""
    expense_date = _mail_date(body, today)
    if hit is not None and hit.kind == "money" and hit.currency != "SGD":
        if expense_date is None:
            return EmailDecision(
                action="ask",
                kind="reversal",
                text=_missing_purchase_text(["date"]),
                reason=REASON_NO_DATE,
            )
        try:
            estimate = estimate_sgd(hit.amount, hit.currency, expense_date, fetch=fx_fetch, with_fee=True)
        except (RateUnavailable, UnknownCurrency):
            return EmailDecision(
                action="ask",
                kind="reversal",
                shop=shop,
                amount=hit.amount,
                last4=last4,
                expense_date=expense_date,
                text=f"I could not get the {hit.currency} rate, so I have not removed the original charge.",
                reason=REASON_FX_UNAVAILABLE,
                original_amount=hit.amount,
                original_currency=hit.currency,
            )
        amount = estimate.sgd
    else:
        amount = hit.amount if hit is not None and hit.kind == "money" else None
    return EmailDecision(
        action="reverse",
        kind="reversal",
        amount=amount,
        shop=shop,
        last4=last4,
        expense_date=expense_date,
        reason=REASON_REVERSAL,
    )


def _income_decision(
    kind: str,
    body: str,
    addresses: tuple[str, ...],
    forwarders: dict[str, str],
    categories: tuple[str, ...],
    today: date,
) -> EmailDecision:
    if INCOME_MISC not in categories:
        return EmailDecision(
            action="ask",
            kind=kind,
            text=(
                "I have not logged this. The sheet has no category named exactly "
                "Income - misc, and I will not invent one."
            ),
            reason=REASON_NO_INCOME_MISC,
        )
    amount = _one_amount(body)
    if amount is None:
        return EmailDecision(
            action="ask",
            kind=kind,
            text="I could not see one amount, so I have not logged this as income.",
            reason=REASON_NO_AMOUNT,
        )
    labels = {
        "refund": "Refund",
        "paynow": "PayNow",
        "dividend": "Dividend",
        "interest": "Interest",
    }
    description = labels.get(kind, kind)
    logged_by = _logged_by(addresses, forwarders) or ""
    # A masked account on this path is the account number, not a card.
    return EmailDecision(
        action="log",
        kind=kind,
        amount=amount,
        expense_date=_mail_date(body, today) or today,
        category=INCOME_MISC,
        logged_by=logged_by,
        description=description,
        reason=REASON_LOGGED,
    )


def _logged_by(addresses: tuple[str, ...], forwarders: dict[str, str]) -> str | None:
    labels: list[str] = []
    for address in addresses:
        label = forwarders.get(address.casefold())
        if label and label not in labels:
            labels.append(label)
    if len(labels) == 1:
        return labels[0]
    return None


@dataclass(frozen=True)
class _PurchaseClause:
    shop: str
    expense_date: date | None
    sentence: str


def _one_amount(body: str) -> Decimal | None:
    found: list[Decimal] = []
    for hit in read_money(body or "", bare_numbers=False):
        if hit.kind == "money" and hit.currency == "SGD" and hit.amount > 0 and hit.amount not in found:
            found.append(hit.amount)
    if len(found) == 1:
        return found[0]
    return None


def _purchase_hits(text: str) -> list[MoneyHit]:
    found: list[MoneyHit] = []
    seen: set[tuple[str, str, Decimal, str]] = set()
    for hit in read_money(text or "", bare_numbers=False):
        if hit.kind == "rejected" or hit.amount <= 0:
            continue
        key = (hit.kind, hit.currency, hit.amount, hit.token)
        if key in seen:
            continue
        seen.add(key)
        found.append(hit)
    return found


def _one_purchase_hit(body: str, sentence: str | None) -> MoneyHit | None:
    whole = _purchase_hits(body)
    inside = _purchase_hits(sentence or "")
    if len(whole) == 1:
        return whole[0]
    if len(whole) > 1 and len(inside) == 1:
        return inside[0]
    sgd = [hit for hit in whole if hit.kind == "money" and hit.currency == "SGD"]
    foreign = [hit for hit in whole if not (hit.kind == "money" and hit.currency == "SGD")]
    if len(sgd) == 1 and foreign:
        return sgd[0]
    return None


def _priced_amount(hit: MoneyHit | None, when: date | None, fetch, *, with_fee: bool) -> tuple[Decimal, str]:
    if hit is None or hit.kind != "money":
        return Decimal("0"), ""
    if hit.currency == "SGD" or when is None:
        return hit.amount, ""
    estimate = estimate_sgd(hit.amount, hit.currency, when, fetch=fetch, with_fee=with_fee)
    return estimate.amount, estimate.note


def _fx_block(
    hit: MoneyHit | None,
    *,
    shop: str,
    last4: str,
    expense_date: date | None,
    logged_by: str,
    payment_method: str,
    payment_owner: str,
    payment_channel: str,
    fetch,
    with_fee: bool,
) -> EmailDecision | None:
    if hit is None or expense_date is None:
        return None
    if hit.kind == "yen":
        return _fx_ask(
            hit,
            shop=shop,
            last4=last4,
            expense_date=expense_date,
            logged_by=logged_by,
            payment_method=payment_method,
            payment_owner=payment_owner,
            payment_channel=payment_channel,
            text=YEN_QUESTION,
            reason=REASON_FX_YEN,
            hold="yen",
        )
    if hit.kind == "unknown":
        return _fx_ask(
            hit,
            shop=shop,
            last4=last4,
            expense_date=expense_date,
            logged_by=logged_by,
            payment_method=payment_method,
            payment_owner=payment_owner,
            payment_channel=payment_channel,
            text=f"I do not know the currency {hit.token}. Nothing was logged.",
            reason=REASON_FX_UNKNOWN,
            hold="",
        )
    if hit.kind != "money" or hit.currency == "SGD":
        return None
    try:
        estimate_sgd(hit.amount, hit.currency, expense_date, fetch=fetch, with_fee=with_fee)
    except UnknownCurrency:
        return _fx_ask(
            hit,
            shop=shop,
            last4=last4,
            expense_date=expense_date,
            logged_by=logged_by,
            payment_method=payment_method,
            payment_owner=payment_owner,
            payment_channel=payment_channel,
            text=f"I do not know the currency {hit.currency}. Nothing was logged.",
            reason=REASON_FX_UNKNOWN,
            hold="",
        )
    except RateUnavailable as exc:
        if exc.currency == "fee":
            return _fx_ask(
                hit,
                shop=shop,
                last4=last4,
                expense_date=expense_date,
                logged_by=logged_by,
                payment_method=payment_method,
                payment_owner=payment_owner,
                payment_channel=payment_channel,
                text="The exchange fee setting is not a number. Nothing was logged.",
                reason=REASON_FX_UNAVAILABLE,
                hold="",
            )
        place = shop or "that shop"
        return _fx_ask(
            hit,
            shop=shop,
            last4=last4,
            expense_date=expense_date,
            logged_by=logged_by,
            payment_method=payment_method,
            payment_owner=payment_owner,
            payment_channel=payment_channel,
            text=(
                f"I saw a {hit.currency} {hit.amount:.2f} purchase at {place} but could not get the exchange rate. "
                "Reply with the SGD amount, for example: 26.70"
            ),
            reason=REASON_FX_UNAVAILABLE,
            hold="rate",
        )
    return None


def _fx_ask(
    hit: MoneyHit,
    *,
    shop: str,
    last4: str,
    expense_date: date,
    logged_by: str,
    payment_method: str,
    payment_owner: str,
    payment_channel: str,
    text: str,
    reason: str,
    hold: str,
) -> EmailDecision:
    return EmailDecision(
        action="ask",
        kind="purchase",
        text=text,
        amount=hit.amount,
        shop=shop,
        last4=last4,
        expense_date=expense_date,
        logged_by=logged_by,
        payment_method=payment_method,
        payment_owner=payment_owner,
        payment_channel=payment_channel,
        reason=reason,
        fx_hold=hold,
        original_amount=hit.amount,
        original_currency=hit.currency,
    )


def _account_ending_spans(body: str) -> tuple[tuple[int, int], ...]:
    return tuple((match.start(), match.end()) for match in _ACCOUNT_ENDING_RE.finditer(body or ""))


def _overlaps_account_ending(start: int, end: int, spans: tuple[tuple[int, int], ...]) -> bool:
    return any(start < span_end and end > span_start for span_start, span_end in spans)


def _last4s(body: str) -> tuple[str, ...]:
    spans = _account_ending_spans(body)
    found: list[str] = []
    for regex in (_MASKED_GROUP_LAST4_RE, _MASKED_LAST4_RE, _LAST4_RE, _PAREN_LAST4_RE):
        for match in regex.finditer(body or ""):
            if _overlaps_account_ending(match.start(), match.end(), spans):
                continue
            value = match.group(1)
            if value not in found:
                found.append(value)
    return tuple(found)


def _chosen_last4(body: str, sentence: str | None) -> str | None:
    return _chosen_value(list(_last4s(body)), list(_last4s(sentence or "")))


def _chosen_value(whole, inside):
    if len(whole) == 1:
        return whole[0]
    if len(whole) > 1 and len(inside) == 1:
        return inside[0]
    return None


def _missing_purchase_pieces(amount, expense_date, last4) -> list[str]:
    missing = []
    if amount is None:
        missing.append("amount")
    if expense_date is None:
        missing.append("date")
    if not last4:
        missing.append("card")
    return missing


def _missing_reason(missing: list[str]) -> str:
    if "amount" in missing:
        return REASON_NO_AMOUNT
    if "date" in missing:
        return REASON_NO_DATE
    return REASON_NO_CARD


def _missing_purchase_text(missing: list[str]) -> str:
    pieces = [f"the {name}" for name in missing]
    if len(pieces) == 1:
        detail = f"{pieces[0]} was"
    elif len(pieces) == 2:
        detail = f"{pieces[0]} and {pieces[1]} were"
    else:
        detail = f"{', '.join(pieces[:-1])}, and {pieces[-1]} were"
    return f"I got a transaction, but {detail} missing. I have not logged it."


def _first_purchase_clause(body: str) -> _PurchaseClause | None:
    text = body or ""
    found = None
    for regex in (_SHOP_AFTER_DATE_RE, _SHOP_AFTER_MONTH_RE):
        match = regex.search(text)
        if match is not None and (found is None or match.start() < found.start()):
            found = match
    if found is None:
        return None
    shop = _clean_shop(found.group(2))
    if not shop:
        return None
    return _PurchaseClause(
        shop=shop,
        expense_date=_parse_date_text(found.group(1)),
        sentence=_sentence_around(text, found.start(), found.end()),
    )


def _shop_after_card(body: str) -> str | None:
    """Shop written after the card, as in `card (-1111) at SAMPLE SHOP`.

    A parenthesis cut off at the end, with no closing mark, is not part of the name.
    """
    match = _SHOP_AFTER_CARD_RE.search(body or "")
    if match is None:
        return None
    return _clean_shop(_CUT_OFF_PAREN_RE.sub("", match.group(1)))


def _labeled_shop(body: str) -> str | None:
    for raw in _shop_label_values(body):
        shop = _clean_shop(raw)
        if not shop or is_email_shop(shop):
            continue
        return shop
    return None


def _shop_label_values(body: str) -> list[str]:
    values: list[str] = []
    lines = (body or "").splitlines()
    for index, line in enumerate(lines):
        match = _SHOP_LABEL_RE.match(line.strip())
        if match is None:
            continue
        raw = match.group(1).strip()
        if not raw:
            for later in lines[index + 1 :]:
                if later.strip():
                    raw = later.strip()
                    break
        if raw:
            values.append(raw)
    return values


def _sentence_transfer_shop(body: str) -> str | None:
    """Shop named in a transfer sentence, not on a To: line.

    A funds transfer keeps the destination account in the title. A NETS or
    PayNow sentence uses the words between "to" and "on your a/c".
    """
    text = body or ""
    transfer = _TRANSFER_TO_ACCOUNT_RE.search(text)
    if transfer is not None:
        name = _clean_shop(transfer.group(1))
        if name:
            return f"{name} (a/c ending {transfer.group(2)})"
    payment = _PAYMENT_ON_ACCOUNT_RE.search(text)
    if payment is not None:
        return _clean_shop(payment.group(1))
    return None


def _purchase_description(body: str, shop: str, payment_method: str) -> str:
    """Title for the row. A real shop wins. An empty shop never stays blank."""
    if shop:
        return shop
    return _recipient_fallback(body) or _blank_payment_title(payment_method)


def _recipient_fallback(body: str) -> str | None:
    """A To: line that is only a mobile or UEN ending, with no person name."""
    if _labeled_shop(body) or _sentence_transfer_shop(body):
        return None
    found = None
    for raw in _shop_label_values(body):
        if _clean_shop(raw):
            continue
        ending = _PAREN_ENDING_RE.search(raw)
        if ending is None:
            continue
        phrase = _ending_phrase(ending)
        if found is not None and found != phrase:
            return None
        found = phrase
    if found:
        return found
    endings = list(_PAREN_ENDING_RE.finditer(body or ""))
    if len(endings) != 1:
        return None
    return _ending_phrase(endings[0])


def _ending_phrase(match: re.Match[str]) -> str:
    kind = match.group(1).casefold()
    code = " ".join(match.group(2).split())
    if kind == "mobile":
        return f"PayNow to mobile ending {code}"
    return f"PayNow to UEN ending {code}"


def _blank_payment_title(payment_method: str) -> str:
    name = " ".join((payment_method or "").split())
    if is_paynow_method(name):
        return "PayNow transfer"
    if not name:
        return "Bank payment"
    return f"{name} payment"


def _clean_shop(raw: str) -> str | None:
    shop = _UEN_RE.sub("", raw or "")
    shop = _ACCOUNT_TAIL_RE.sub("", shop)
    shop = " ".join(shop.strip(" -:").split())
    if not shop.endswith("LTD."):
        shop = shop.rstrip(".")
    return shop or None


def _sentence_around(body: str, start: int, end: int) -> str:
    left = start
    while left > 0:
        if body[left - 1] == "\n":
            break
        if body[left - 1] == "." and not _decimal_dot(body, left - 1):
            break
        left -= 1
    right = end
    while right < len(body):
        if body[right] == "\n":
            break
        if body[right] == "." and not _decimal_dot(body, right):
            break
        right += 1
    return body[left:right]


def _decimal_dot(body: str, index: int) -> bool:
    return index > 0 and index + 1 < len(body) and body[index - 1].isdigit() and body[index + 1].isdigit()


def _mail_date(body: str, today: date) -> date | None:
    when, _span = resolve_transaction_date(_without_forward_dates(body), today, include_numeric=True)
    return when


def _without_forward_dates(body: str) -> str:
    """Drop the forward wrapper's date line. The original message date stays.

    Gmail writes its own date on a forwarded mail, such as
    `Date: Mon, Nov 9, 2026 at 8:15 AM` or `Fwd: Date: ...`. That is not the
    purchase date. `Date & Time` and a date written in the original body stay.
    """
    kept: list[str] = []
    for line in (body or "").splitlines():
        if _is_forward_date_line(line):
            continue
        kept.append(line)
    return "\n".join(kept)


def _is_forward_date_line(line: str) -> bool:
    if _FORWARD_DATE_LINE_RE.match(line) is None:
        return False
    return _FORWARD_WEEKDAY_RE.search(line) is not None or _FORWARD_CLOCK_RE.search(line) is not None


def _parse_date_text(raw: str) -> date | None:
    when, _span = resolve_transaction_date(raw, date.today(), include_numeric=True)
    return when


def _normalize_subject(subject: str) -> str:
    text = " ".join((subject or "").split())
    changed = True
    while changed:
        changed = False
        for prefix in ("fwd:", "fw:", "re:"):
            if text.casefold().startswith(prefix):
                text = text[len(prefix) :].strip()
                changed = True
    return text.casefold()


def _entry_id() -> str:
    return uuid.uuid4().hex[:6]
