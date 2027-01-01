from __future__ import annotations

import hashlib
import logging
import re
import uuid
from dataclasses import dataclass
from dataclasses import replace
from datetime import date
from datetime import datetime
from datetime import time
from datetime import timezone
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
from getrichbot.own_accounts import HouseholdAccounts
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
REASON_UNSUCCESSFUL = "unsuccessful"
REASON_GIRO = "giro"
REASON_OWN_ACCOUNT = "own_account"
REASON_BILL_PAYMENT = "bill_payment"
REASON_BILL_DUE = "bill_due"
REASON_MARKETING = "marketing"
REASON_NOT_PURCHASE = "not_purchase"
REASON_NOTICE = "notice"
REASON_PARKING_HOLD = "parking_hold"
REASON_UNKNOWN = "unknown_format"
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
PAYNOW_SUBJECT = "uob-paynow transfer received"

_LAST4_RE = re.compile(
    r"(?:card\s+ending|last\s*4(?:\s*digits)?|(?<![A-Za-z])(?<!mobile\s)ending)\s*[:\-]?\s*(\d{4})\b",
    re.IGNORECASE,
)
_ACCOUNT_ENDING_RE = re.compile(
    r"(?<![A-Za-z])(?:a/c|account)\s+ending\s*[:\-]?\s*(\d{4})\b",
    re.IGNORECASE,
)
# `a/c XXXXXX3333` is the account, not a card whose last 4 is 3333.
_ACCOUNT_MASKED_RE = re.compile(
    r"(?<![A-Za-z])(?:a/c|account)\s+(?:ending\s*[:\-]?\s*)?[*xX•]{2,}\s*(\d{4})\b",
    re.IGNORECASE,
)
_MASKED_GROUP_LAST4_RE = re.compile(r"(?:[*xX]{2,4}(?:[-\s]+[*xX]{2,4}){2,}[-\s]+)(\d{4})\b")
_MASKED_LAST4_RE = re.compile(r"(?:[*xX]{2,}|•{2,})\s*(\d{4})(?!\d)")
_PAREN_LAST4_RE = re.compile(r"\bcard\s*\(\s*-\s*(\d{4})\s*\)", re.IGNORECASE)
_CARD_ENDING_IN_RE = re.compile(r"\bcard\s+ending\s+in\s+#*(\d{4,})\b", re.IGNORECASE)
_CARD_ENDING_COLON_RE = re.compile(r"\bcard\s+ending\s*:\s*#*(\d{4,})\b", re.IGNORECASE)
_NETS_QR_SHOP_RE = re.compile(r"\bto\s+(.+?)\s+on your a/c ending\b", re.IGNORECASE)
_UOB_FUNDS_RE = re.compile(
    r"you made/scheduled a funds transfer\(s\) of\b.+?\ba/c ending\s+(\d{4})\b.+?\ba/c ending\s+(\d{4})\b",
    re.IGNORECASE | re.DOTALL,
)
_MOBILE_ENDING_RE = re.compile(r"(?i)\(\s*mobile\s+ending\s+(\d{4})\s*\)")
_BANK_HOSTS = (
    "dbs.com",
    "uobgroup.com",
    "americanexpress.com",
    "citibank.com",
    "citibank.com.sg",
    "ocbc.com",
    "hsbc.com",
    "hsbc.com.sg",
    "hsbc.com.hk",
)
_MARKETING_HOSTS = ("marketing.citibank.com.sg", "services.citibank.com.sg")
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
_SHOP_BEFORE_ON_RE = re.compile(
    rf"\bat\s+(.+?)\s+on\s+({_MONTH_DATE}|{_SLASH_DATE})\b",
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
_BOLD_RE = re.compile(r"\*([^*\n]+?)\*")
_LEADING_DOT_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9.])((?:S\$|SGD))\s*\.(\d{1,2})(?!\d)"
)
_WAS_UNSUCCESSFUL_RE = re.compile(r"\bwas\s+unsuccessful\b", re.IGNORECASE)
_SUBJECT_UNSUCCESSFUL_RE = re.compile(r"\bunsuccessful\b", re.IGNORECASE)
_GIRO_DEDUCTION_RE = re.compile(
    r"your giro deduction is successful|successful giro deduction",
    re.IGNORECASE,
)
_BILL_PAYMENT_RE = re.compile(
    r"thank you for your payment of"
    r"|we have received the following credit payment"
    r"|payment for your other bank'?s credit card"
    r"|other bank'?s card ending"
    r"|successful payment to another bank",
    re.IGNORECASE,
)
_BILL_DUE_RE = re.compile(r"payment due alert|due to be deducted by giro", re.IGNORECASE)
_CITI_DUE_RE = re.compile(r"credit card\s*/\s*ready credit payment due\b", re.IGNORECASE)
_CITI_PAYMENT_RE = re.compile(r"credit card\s*/\s*ready credit payment received", re.IGNORECASE)
_NOT_PURCHASE_RE = re.compile(r"payment controls alerts|monthly spend limit", re.IGNORECASE)
_PARKING_PENDING_RE = re.compile(
    r"^parking\.sg\s*[-\u2013\u2014]\s*pending$",
    re.IGNORECASE,
)
_AMEX_STATEMENT_RE = re.compile(r"your latest online statement is now ready to view", re.IGNORECASE)
_OCBC_STATEMENT_SENDERS = ("documents@ocbc.com", "estatement@ocbc.com")
_STATEMENT_SUBJECT_RE = re.compile(
    r"(?<![a-z])e-statement\b|(?<![a-z])estatement\b|electronic wealth report\b",
    re.IGNORECASE,
)
_AMEX_MARKETING_RE = re.compile(r"servicing mail from american express", re.IGNORECASE)
_NOTICE_SUBJECTS = (
    "Removed from Apple Pay",
    "Card Wallet Removal",
    "provide your feedback",
    "Rewards Redemption",
    "Frequent Flyer Miles",
)
_NOTICE_SENDERS = ("serviceinfo@dbs.com",)
_TRANSACTION_REF_RE = re.compile(
    r"\btransaction\s+ref(?:erence)?\s*[:\-]?\s*([A-Za-z0-9][A-Za-z0-9\-]{3,})",
    re.IGNORECASE,
)
_DBS_SP_REF_RE = re.compile(r"\b(SP\d{4,})\b")
_NETS_REF_RE = re.compile(
    r"\b(?:nets|duitnow)\b.{0,80}?\b(?:ref(?:erence)?|txn(?:\s*id)?|transaction\s+id)\s*[:\-]?\s*([A-Za-z0-9][A-Za-z0-9\-]{3,})",
    re.IGNORECASE | re.DOTALL,
)
_LABELED_REF_RE = re.compile(
    r"\b(?:ref(?:erence)?|txn(?:\s*id)?)\s*[:\-]\s*([A-Za-z0-9][A-Za-z0-9\-]{3,})",
    re.IGNORECASE,
)
_BANK_CLOCK_RES = (
    re.compile(
        r"date\s*&\s*time\s*:\s*.*?\b(\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AP]M)?)",
        re.IGNORECASE,
    ),
    re.compile(r"transaction\s+time\s*:?\s*(\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AP]M)?)", re.IGNORECASE),
    re.compile(r"\bat\s+(\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AP]M)?)", re.IGNORECASE),
    re.compile(r"\b(\d{1,2}:\d{2}(?::\d{2})?)\s*(?:SGT|\(SGT\))", re.IGNORECASE),
    re.compile(r"(?<![:\d])(\d{1,2}:\d{2}(?::\d{2})?\s*[AP]M)\b", re.IGNORECASE),
    re.compile(
        r"\b\d{1,2}\s+[A-Za-z]{3,9}(?:\s+\d{2,4})?\s+(\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AP]M)?)\b",
        re.IGNORECASE,
    ),
)
UOB_DUPLICATE_ASK = (
    "This UOB card alert looks the same as one already logged. I have not logged it again. "
    "Reply to this message with log it to log this payment, or skip to leave it."
)


def uob_duplicate_ask(decision: EmailDecision) -> str:
    amount = decision.amount if decision.amount is not None else Decimal("0")
    shop = " ".join((decision.shop or "this shop").split())
    if decision.expense_date is not None:
        when = f"{decision.expense_date.day} {decision.expense_date.strftime('%b %Y')}"
    else:
        when = "that day"
    return (
        f"This UOB card alert looks the same as one already logged: "
        f"${amount:.2f} at {shop} on {when}. I have not logged it again. "
        "Reply to this message with log it to log this payment, or skip to leave it."
    )
_PURCHASE_CUE_RE = re.compile(
    r"\ba transaction of\b|\bwas charged\b|\bwas debited\b|\bcard transaction\b|"
    r"\bnets scan\b|\bnets qr\b|\bhas been approved\b|\bhas been made\b",
    re.IGNORECASE,
)
_TRANSFER_RE = re.compile(
    r"fast\s+interbank\s+funds\s+transfer"
    r"|we\s+refer\s+to\s+your\s+paynow\b"
    r"|you(?:'|’)?ve\s+received\s+a\s+transfer"
    r"|you\s+have\s+received\b.{0,160}?\bvia\s+paynow\b",
    re.IGNORECASE | re.DOTALL,
)
_RECEIVED_RE = re.compile(
    r"you(?:'|’)?ve\s+received\s+a\s+transfer"
    r"|you\s+have\s+received\b.{0,160}?\bvia\s+paynow\b",
    re.IGNORECASE | re.DOTALL,
)
_PARTY_LINE_RE = re.compile(r"(?im)^[ \t>*]*(from|to)\s*:\s*(.+?)\s*$")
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
    logged_at: datetime | None = None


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
    own_accounts: HouseholdAccounts | None = None,
    logged_at: datetime | None = None,
) -> EmailDecision:
    body = _prepare_mail_body(body)
    kind = classify_kind(subject, body)
    skipped = _skip_decision(subject, body, own_accounts, addresses)
    if skipped is not None:
        return skipped
    if kind in {"refund", "paynow", "dividend", "interest"}:
        return _stamp(
            _income_decision(kind, body, addresses, forwarders, categories, today),
            addresses,
            logged_at,
        )
    if _is_received_transfer(subject, body):
        return _stamp(
            _income_decision("paynow", body, addresses, forwarders, categories, today),
            addresses,
            logged_at,
        )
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
        logged_at=logged_at,
    )
    if purchase.action == "log":
        return _stamp(purchase, addresses, logged_at)
    if kind == "salary":
        return EmailDecision(
            action="ask",
            kind=kind,
            text="This looks like salary. I have not logged it. Type income in the chat if you want it recorded.",
            reason=REASON_SALARY,
        )
    return _stamp(purchase, addresses, logged_at)


def classify_kind(subject: str, body: str) -> str:
    normalized = _normalize_subject(subject)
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
    if decision.logged_at is not None:
        timestamp = as_singapore(decision.logged_at)
    else:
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
    logged_at: datetime | None = None,
) -> EmailDecision:
    clause = _first_purchase_clause(body) or _shop_before_date(body)
    if clause is None:
        shop = (
            _labeled_shop(body)
            or _shop_after_card(body)
            or _sentence_transfer_shop(body)
            or _nets_qr_shop(body)
            or ""
        )
        expense_date = _mail_date(body, today)
        sentence = None
    else:
        shop = clause.shop
        expense_date = clause.expense_date
        sentence = clause.sentence
    clock = _amex_clock(addresses, logged_at)
    if clock is not None:
        expense_date = clock.date()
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
    action = "log"
    reason = REASON_LOGGED
    if _from_bank(addresses) and not _known_purchase_template(body):
        action = "review"
        reason = REASON_UNKNOWN
    return EmailDecision(
        action=action,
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
        reason=reason,
        category_source=chosen_category.source or "none",
        fx_note=note,
        original_amount=hit.amount if hit is not None else None,
        original_currency=hit.currency if hit is not None and hit.kind == "money" else "",
    )


def _is_bank_account_payment(body: str) -> bool:
    return _has_account_marker(body) and not _last4s(body)


def _has_account_marker(body: str) -> bool:
    text = body or ""
    return _ACCOUNT_ENDING_RE.search(text) is not None or _ACCOUNT_MASKED_RE.search(text) is not None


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
    action = "log"
    reason = REASON_LOGGED
    if _from_bank(addresses) and not _known_account_payment(body):
        action = "review"
        reason = REASON_UNKNOWN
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
        action=action,
        kind="purchase",
        amount=amount,
        shop=shop,
        expense_date=expense_date,
        category=chosen_category.category,
        logged_by=logged_by,
        payment_method=PAYNOW_METHOD,
        description=_purchase_description(body, shop, PAYNOW_METHOD),
        shop_choices=chosen_category.choices,
        reason=reason,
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


def income_misc_category(categories: tuple[str, ...]) -> str:
    """The sheet's Income - misc name, ignoring capital letters."""
    wanted = INCOME_MISC.casefold()
    for name in categories or ():
        if str(name).casefold() == wanted:
            return str(name)
    return ""


def is_income_misc_category(category: str) -> bool:
    return str(category or "").casefold() == INCOME_MISC.casefold()


def _income_decision(
    kind: str,
    body: str,
    addresses: tuple[str, ...],
    forwarders: dict[str, str],
    categories: tuple[str, ...],
    today: date,
) -> EmailDecision:
    category = income_misc_category(categories)
    if not category:
        return EmailDecision(
            action="ask",
            kind=kind,
            text=(
                "I have not logged this. The sheet has no category named "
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
        category=category,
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


def skip_marker(reason: str) -> str:
    """Bot State value for a mail that is not a purchase. No body and no digits."""
    token = re.sub(r"[^a-z0-9_]+", "_", (reason or "").casefold()).strip("_")
    return f"skipped:{token or 'other'}"


def _prepare_mail_body(body: str) -> str:
    """Make bank HTML easier to read without changing a real amount.

    DBS sometimes wraps a label in stars, as in `*Amount: *S$1.80`. A leading
    dot such as `SGD .95` is 95 cents. `95` on its own is left alone.
    """
    text = (body or "").replace("\u00a0", " ").replace("\u202f", " ")
    text = _BOLD_RE.sub(r"\1", text)
    return _LEADING_DOT_RE.sub(lambda match: f"{match.group(1)} 0.{match.group(2)}", text)


def _flat_subject(subject: str) -> str:
    return _normalize_subject(subject).replace("–", "-").replace("—", "-")


def _skip(reason: str) -> EmailDecision:
    return EmailDecision(action="skip", kind="skip", reason=reason)


def _skip_decision(
    subject: str,
    body: str,
    own_accounts: HouseholdAccounts | None,
    addresses: tuple[str, ...],
) -> EmailDecision | None:
    flat = _flat_subject(subject)
    text = f"{flat}\n{body or ''}"
    if _WAS_UNSUCCESSFUL_RE.search(body or "") or _SUBJECT_UNSUCCESSFUL_RE.search(flat):
        return _skip(REASON_UNSUCCESSFUL)
    if flat.startswith("<adv>") or _host_is(addresses, _MARKETING_HOSTS) or _AMEX_MARKETING_RE.search(flat):
        return _skip(REASON_MARKETING)
    if (
        _AMEX_STATEMENT_RE.search(flat)
        or _STATEMENT_SUBJECT_RE.search(flat)
        or _address_is(addresses, _OCBC_STATEMENT_SENDERS)
    ):
        return _skip(REASON_STATEMENT)
    if _CITI_PAYMENT_RE.search(flat) or _BILL_PAYMENT_RE.search(text):
        return _skip(REASON_BILL_PAYMENT)
    if _BILL_DUE_RE.search(text) or _CITI_DUE_RE.search(flat):
        return _skip(REASON_BILL_DUE)
    if _NOT_PURCHASE_RE.search(text):
        return _skip(REASON_NOT_PURCHASE)
    if _notice_mail(subject, addresses):
        return _skip(REASON_NOTICE)
    if _GIRO_DEDUCTION_RE.search(text):
        return _skip(REASON_GIRO)
    if _own_transfer(subject, body, own_accounts):
        return _skip(REASON_OWN_ACCOUNT)
    if _parking_pending_hold(body):
        return _skip(REASON_PARKING_HOLD)
    return None


def _parking_pending_hold(body: str) -> bool:
    shop = _parsed_transaction_shop(body)
    if not shop:
        return False
    return _PARKING_PENDING_RE.fullmatch(" ".join(shop.split())) is not None


def _parsed_transaction_shop(body: str) -> str:
    clause = _first_purchase_clause(body) or _shop_before_date(body)
    if clause is not None:
        return clause.shop or ""
    return (
        _labeled_shop(body)
        or _shop_after_card(body)
        or _sentence_transfer_shop(body)
        or _nets_qr_shop(body)
        or ""
    )


def _notice_mail(subject: str, addresses: tuple[str, ...]) -> bool:
    text = subject or ""
    if any(phrase in text for phrase in _NOTICE_SUBJECTS):
        return True
    folded = text.casefold()
    if any(phrase.casefold() in folded for phrase in _NOTICE_SUBJECTS):
        return True
    return _address_is(addresses, _NOTICE_SENDERS)


def _is_received_transfer(subject: str, body: str) -> bool:
    return _RECEIVED_RE.search(f"{subject}\n{body}") is not None


def _own_transfer(subject: str, body: str, own_accounts: HouseholdAccounts | None) -> bool:
    if own_accounts is None:
        return False
    funds = _UOB_FUNDS_RE.search(body or "")
    if funds is not None and all(item in own_accounts.last4s for item in funds.groups()):
        return True
    if _TRANSFER_RE.search(f"{subject}\n{body}") is None:
        return False
    from_parties, to_parties = _parties(body)
    if not from_parties or not to_parties:
        return False
    return any(own_accounts.owns(*party) for party in from_parties) and any(
        own_accounts.owns(*party) for party in to_parties
    )


def _parties(body: str):
    found = {"from": [], "to": []}
    for match in _PARTY_LINE_RE.finditer(body or ""):
        raw = " ".join(match.group(2).split())
        if "@" in raw:
            continue
        accounts = tuple(dict.fromkeys(_ACCOUNT_ENDING_RE.findall(raw) + _ACCOUNT_MASKED_RE.findall(raw)))
        mobiles = tuple(dict.fromkeys(_MOBILE_ENDING_RE.findall(raw)))
        name = _ACCOUNT_ENDING_RE.sub("", raw)
        name = _UEN_RE.sub("", name)
        name = " ".join(name.replace("*", " ").split()).strip(" -:")
        found[match.group(1).casefold()].append((name, accounts, mobiles))
    return found["from"], found["to"]


def _nets_qr_shop(body: str) -> str:
    match = _NETS_QR_SHOP_RE.search(body or "")
    if match is None:
        return ""
    return _clean_shop(match.group(1)) or ""


def _known_purchase_template(body: str) -> bool:
    """A purchase shape this bot already understands. A loose amount, date, and card is not enough."""
    if _first_purchase_clause(body) or _shop_before_date(body) or _shop_after_card(body):
        return True
    if _labeled_shop(body) or _nets_qr_shop(body):
        return True
    return _PURCHASE_CUE_RE.search(body or "") is not None


def _known_account_payment(body: str) -> bool:
    """Account payments this bot already understands. A loose A/C ending is not enough."""
    text = body or ""
    if re.search(r"nets\s+scan\s*&\s*pay", text, re.IGNORECASE) and re.search(
        r"\bwas\s+successful\b", text, re.IGNORECASE
    ):
        return True
    if _nets_qr_shop(text) or re.search(r"\bnets\s+qr\b", text, re.IGNORECASE):
        return True
    if re.search(r"we\s+refer\s+to\s+your\s+paynow\b", text, re.IGNORECASE):
        return True
    if re.search(r"\bwas\s+debited\b", text, re.IGNORECASE):
        return True
    if re.search(r"\bpaynow\b", text, re.IGNORECASE):
        from_parties, to_parties = _parties(text)
        if from_parties and to_parties:
            return True
    return False


_AMEX_HOST = "americanexpress.com"


def is_amex_mail(addresses: tuple[str, ...]) -> bool:
    for address in addresses or ():
        host = str(address or "").split("@")[-1].casefold().strip().strip(">")
        if host == _AMEX_HOST or host.endswith("." + _AMEX_HOST):
            return True
    return False


def as_singapore(when: datetime) -> datetime:
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when.astimezone(SINGAPORE_TZ)


def _amex_clock(addresses: tuple[str, ...], logged_at: datetime | None) -> datetime | None:
    if logged_at is None or not is_amex_mail(addresses):
        return None
    return as_singapore(logged_at)


def _stamp(decision: EmailDecision, addresses: tuple[str, ...], logged_at: datetime | None) -> EmailDecision:
    clock = _amex_clock(addresses, logged_at)
    if clock is None or decision.action in {"skip", "reverse"}:
        return decision
    return replace(decision, expense_date=clock.date(), logged_at=clock)


def _from_bank(addresses: tuple[str, ...]) -> bool:
    for address in addresses or ():
        host = address.split("@")[-1].casefold().strip().strip(">")
        if any(host == name or host.endswith("." + name) for name in _BANK_HOSTS):
            return True
    return False


def _address_is(addresses: tuple[str, ...], senders: tuple[str, ...]) -> bool:
    wanted = {sender.casefold() for sender in senders}
    for address in addresses or ():
        if str(address or "").casefold().strip() in wanted:
            return True
    return False


def _host_is(addresses: tuple[str, ...], hosts: tuple[str, ...]) -> bool:
    wanted = {host.casefold() for host in hosts}
    for address in addresses or ():
        host = address.split("@")[-1].casefold().strip().strip(">")
        if host in wanted:
            return True
    return False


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
    text = body or ""
    spans = [(match.start(), match.end()) for match in _ACCOUNT_ENDING_RE.finditer(text)]
    spans.extend((match.start(), match.end()) for match in _ACCOUNT_MASKED_RE.finditer(text))
    return tuple(spans)


def _overlaps_account_ending(start: int, end: int, spans: tuple[tuple[int, int], ...]) -> bool:
    return any(start < span_end and end > span_start for span_start, span_end in spans)


def _last4s(body: str) -> tuple[str, ...]:
    spans = _account_ending_spans(body)
    found: list[str] = []
    for regex in (
        _MASKED_GROUP_LAST4_RE,
        _MASKED_LAST4_RE,
        _LAST4_RE,
        _PAREN_LAST4_RE,
        _CARD_ENDING_IN_RE,
        _CARD_ENDING_COLON_RE,
    ):
        for match in regex.finditer(body or ""):
            if _overlaps_account_ending(match.start(), match.end(), spans):
                continue
            value = match.group(1)[-4:]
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


def _shop_before_date(body: str) -> _PurchaseClause | None:
    """Shop written before the date, as in `at SAMPLE SHOP on 6 Dec 2026`."""
    match = _SHOP_BEFORE_ON_RE.search(body or "")
    if match is None:
        return None
    shop = _clean_shop(match.group(1))
    if not shop or re.fullmatch(r"\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AP]M)?", shop, re.IGNORECASE):
        return None
    return _PurchaseClause(
        shop=shop,
        expense_date=_parse_date_text(match.group(2)),
        sentence=_sentence_around(body, match.start(), match.end()),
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


_GIRO_PAYEE_RE = re.compile(r"\binward\s+dr\s*-\s*giro\s*,\s*([^,\n]+)", re.IGNORECASE)


def _giro_payee(body: str) -> str | None:
    """The name after `Inward DR - GIRO,`, such as IRAS. Not the generic PayNow title."""
    match = _GIRO_PAYEE_RE.search(body or "")
    if match is None:
        return None
    return _clean_shop(match.group(1))


def _purchase_description(body: str, shop: str, payment_method: str) -> str:
    """Title for the row. A real shop wins. An empty shop never stays blank."""
    if shop:
        return shop
    return _giro_payee(body) or _recipient_fallback(body) or _blank_payment_title(payment_method)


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


@dataclass(frozen=True)
class AlertMatch:
    kind: str
    key: str


def alert_match(
    subject: str,
    body: str,
    addresses: tuple[str, ...],
    decision: EmailDecision,
) -> AlertMatch:
    """Same-alert key for a second forwarded copy. Who forwarded it is not used."""
    reference = _bank_reference(subject, body, addresses)
    if reference:
        return AlertMatch("ref", _alert_key("ref", reference.casefold()))
    sender = _bank_sender(addresses)
    amount = _alert_amount(decision)
    ending = _alert_ending(body, decision)
    payee = _alert_payee(decision, body)
    when = decision.expense_date.isoformat() if decision.expense_date else ""
    clock = _bank_clock(body)
    subject_key = _normalize_subject(subject)
    if clock and sender and amount and when and ending and payee:
        return AlertMatch(
            "timed",
            _alert_key("timed", sender, subject_key, amount, when, clock, ending, payee),
        )
    if _uob_card_alert(subject, addresses, decision) and sender and amount and when and ending and payee:
        return AlertMatch(
            "uob",
            _alert_key("uob", sender, subject_key, amount, when, ending, payee),
        )
    return AlertMatch("", "")


def alert_state_key(match: AlertMatch) -> str:
    return f"email_alert:{match.key}" if match.key else ""


def _alert_key(*parts: str) -> str:
    raw = "|".join(parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _bank_reference(subject: str, body: str, addresses: tuple[str, ...]) -> str:
    text = f"{subject or ''}\n{body or ''}"
    host = _bank_host(addresses)
    if _host_is_bank(host, "dbs.com"):
        found = _TRANSACTION_REF_RE.search(text)
        if found:
            return found.group(1)
        found = _DBS_SP_REF_RE.search(text)
        if found:
            return found.group(1)
        if "nets" in text.casefold():
            found = _NETS_REF_RE.search(text) or _LABELED_REF_RE.search(text)
            if found:
                return found.group(1)
        return ""
    if _host_is_bank(host, "ocbc.com") and "duitnow" in text.casefold():
        found = _NETS_REF_RE.search(text) or _LABELED_REF_RE.search(text) or _TRANSACTION_REF_RE.search(text)
        if found:
            return found.group(1)
    return ""


def _bank_host(addresses: tuple[str, ...]) -> str:
    sender = _bank_sender(addresses)
    if not sender or "@" not in sender:
        return ""
    return sender.split("@")[-1]


def _host_is_bank(host: str, name: str) -> bool:
    return host == name or host.endswith("." + name)


def _bank_clock(body: str) -> str:
    text = _without_forward_dates(body)
    for regex in _BANK_CLOCK_RES:
        found = regex.search(text)
        if found:
            return _normalize_clock(found.group(1))
    return ""


def _normalize_clock(raw: str) -> str:
    text = " ".join((raw or "").upper().split())
    match = re.match(r"(\d{1,2}):(\d{2})(?::(\d{2}))?\s*([AP]M)?", text)
    if match is None:
        return ""
    hour = int(match.group(1))
    minute = match.group(2)
    second = match.group(3)
    suffix = match.group(4) or ""
    if suffix == "PM" and hour < 12:
        hour += 12
    if suffix == "AM" and hour == 12:
        hour = 0
    clock = f"{hour:02d}:{minute}"
    if second is not None:
        return f"{clock}:{second}"
    return clock


def _bank_sender(addresses: tuple[str, ...]) -> str:
    for address in addresses or ():
        host = str(address or "").split("@")[-1].casefold().strip().strip(">")
        if any(host == name or host.endswith("." + name) for name in _BANK_HOSTS):
            return str(address).casefold().strip()
    return ""


def _alert_amount(decision: EmailDecision) -> str:
    amount = decision.original_amount or decision.amount
    if amount is None:
        return ""
    return f"{amount:.2f}"


def _alert_ending(body: str, decision: EmailDecision) -> str:
    if decision.last4:
        return decision.last4
    accounts = _ACCOUNT_ENDING_RE.findall(body or "") + _ACCOUNT_MASKED_RE.findall(body or "")
    if len(set(accounts)) == 1:
        return accounts[0]
    return ""


def _alert_payee(decision: EmailDecision, body: str = "") -> str:
    if decision.kind in {"paynow", "refund", "dividend", "interest"} or is_income_misc_category(decision.category):
        from_parties, _to_parties = _parties(body)
        names = [" ".join(party[0].split()) for party in from_parties if party[0]]
        if names:
            return names[0].casefold()
    return " ".join((decision.shop or decision.description or "").split()).casefold()


def _uob_card_alert(subject: str, addresses: tuple[str, ...], decision: EmailDecision) -> bool:
    if not decision.last4:
        return False
    sender = _bank_sender(addresses)
    host = sender.split("@")[-1] if sender else ""
    if host == "uobgroup.com" or host.endswith(".uobgroup.com"):
        return True
    return "uob" in _normalize_subject(subject)
