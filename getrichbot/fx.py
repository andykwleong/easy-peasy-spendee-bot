"""Turn a foreign amount into an estimated SGD amount.

Frankfurter is called only for a currency that is not SGD. The request is the
currency and the transaction date. The amount, the shop, and the card are not
sent. A rate is remembered in this process for that currency and date. A
restart forgets it. There is no sheet cache. A failed lookup is not remembered.
The call waits 5 seconds, tries once more immediately, then gives up.
"""

from __future__ import annotations

import json
import logging
import os
import re
import urllib.request
from dataclasses import dataclass
from dataclasses import replace
from datetime import date
from decimal import Decimal
from decimal import InvalidOperation
from decimal import ROUND_HALF_UP

from getrichbot.models import ExpenseDraft

LOGGER = logging.getLogger(__name__)

FRANKFURTER_RATE_URL = "https://api.frankfurter.dev/v2/rate/{currency}/sgd?date={day}"
_TIMEOUT_SECONDS = 5
_DEFAULT_FEE_PERCENT = Decimal("3.25")
_YEN_QUESTION = "Is that JPY or CNY?"

_ISO = frozenset(
    {
        "AED", "AFN", "ALL", "AMD", "ANG", "AOA", "ARS", "AUD", "AWG", "AZN",
        "BAM", "BBD", "BDT", "BGN", "BHD", "BIF", "BMD", "BND", "BOB", "BRL",
        "BSD", "BTN", "BWP", "BYN", "BZD", "CAD", "CDF", "CHF", "CLP", "CNY",
        "COP", "CRC", "CUP", "CVE", "CZK", "DJF", "DKK", "DOP", "DZD", "EGP",
        "ERN", "ETB", "EUR", "FJD", "FKP", "GBP", "GEL", "GHS", "GIP", "GMD",
        "GNF", "GTQ", "GYD", "HKD", "HNL", "HTG", "HUF", "IDR", "ILS", "INR",
        "IQD", "IRR", "ISK", "JMD", "JOD", "JPY", "KES", "KGS", "KHR", "KMF",
        "KPW", "KRW", "KWD", "KYD", "KZT", "LAK", "LBP", "LKR", "LRD", "LSL",
        "LYD", "MAD", "MDL", "MGA", "MKD", "MMK", "MNT", "MOP", "MRU", "MUR",
        "MVR", "MWK", "MXN", "MYR", "MZN", "NAD", "NGN", "NIO", "NOK", "NPR",
        "NZD", "OMR", "PAB", "PEN", "PGK", "PHP", "PKR", "PLN", "PYG", "QAR",
        "RON", "RSD", "RUB", "RWF", "SAR", "SBD", "SCR", "SDG", "SEK", "SGD",
        "SHP", "SLE", "SOS", "SRD", "STN", "SYP", "SZL", "THB", "TJS", "TMT",
        "TND", "TOP", "TRY", "TTD", "TWD", "TZS", "UAH", "UGX", "USD", "UYU",
        "UZS", "VES", "VND", "VUV", "WST", "XAF", "XCD", "XOF", "XPF", "YER",
        "ZAR", "ZMW",
    }
)
_ALIASES = {"RMB": "CNY"}
# Typed text only. A 3-letter word outside this list stays in the description.
_TYPED_CODES = frozenset(
    {
        "SGD",
        "USD",
        "MYR",
        "EUR",
        "JPY",
        "THB",
        "GBP",
        "AUD",
        "HKD",
        "IDR",
        "KRW",
        "TWD",
        "CNY",
    }
)
_SYMBOLS = {
    "us$": "USD",
    "hk$": "HKD",
    "a$": "AUD",
    "nt$": "TWD",
    "s$": "SGD",
    "sgd": "SGD",
    "$": "SGD",
    "rm": "MYR",
    "€": "EUR",
    "£": "GBP",
}
_YEN_SIGNS = {"¥", "￥"}
_WORDS = {
    "yen": "JPY",
    "baht": "THB",
    "ringgit": "MYR",
    "euro": "EUR",
    "pound": "GBP",
}
_NUM = r"(?P<sign>-)?(?P<whole>(?:\d{1,3}(?:,\d{3})+|\d+))(?:\.(?P<frac>\d{1,2}))?"
_SYMBOL = r"US\$|HK\$|NT\$|A\$|S\$|SGD|RM|€|£|¥|￥|\$"
_WORD = r"yens?|bahts?|ringgits?|euros?|pounds?"
_PREFIX_SYMBOL_RE = re.compile(rf"(?P<sym>{_SYMBOL})\s*{_NUM}", re.IGNORECASE)
_PREFIX_CODE_RE = re.compile(rf"(?<![A-Za-z])(?P<code>[A-Za-z]{{3}})(?![A-Za-z])\s*{_NUM}")
_PREFIX_WORD_RE = re.compile(rf"(?<![A-Za-z])(?P<word>{_WORD})(?![A-Za-z])\s*{_NUM}", re.IGNORECASE)
_SUFFIX_SYMBOL_RE = re.compile(rf"{_NUM}\s*(?P<sym>{_SYMBOL})", re.IGNORECASE)
_SUFFIX_CODE_RE = re.compile(rf"{_NUM}\s*(?P<code>[A-Za-z]{{3}})(?![A-Za-z])")
_SUFFIX_WORD_RE = re.compile(rf"{_NUM}\s*(?P<word>{_WORD})(?![A-Za-z])", re.IGNORECASE)
_BARE_RE = re.compile(_NUM)
_NOTE_RE = re.compile(
    r"[A-Z]{3} \d+\.\d{2} at \d+\.\d+(?: \+ [\d.]+% fee)? \(estimate\)"
    r"|[A-Z]{3} \d+\.\d{2} entered as SGD \d+\.\d{2} \(estimate\)"
)
_RATES: dict[tuple[str, str], Decimal] = {}


class RateUnavailable(Exception):
    def __init__(self, currency: str) -> None:
        self.currency = currency
        super().__init__(currency)


class UnknownCurrency(Exception):
    def __init__(self, token: str) -> None:
        self.token = token
        super().__init__(token)


@dataclass(frozen=True)
class MoneyHit:
    amount: Decimal
    currency: str
    kind: str
    token: str
    start: int
    end: int


@dataclass(frozen=True)
class Estimate:
    amount: Decimal
    note: str


@dataclass(frozen=True)
class PricedDrafts:
    drafts: tuple[ExpenseDraft, ...]
    message: str
    yen: bool


def clear_rate_cache() -> None:
    _RATES.clear()


def rate_url(currency: str, on: date) -> str:
    return FRANKFURTER_RATE_URL.format(currency=currency.lower(), day=on.isoformat())


def fee_percent() -> Decimal:
    raw = os.environ.get("FX_FEE_PERCENT", "").strip()
    if not raw:
        return _DEFAULT_FEE_PERCENT
    try:
        value = Decimal(raw)
    except InvalidOperation as exc:
        raise RateUnavailable("fee") from exc
    if not value.is_finite() or value < 0:
        raise RateUnavailable("fee")
    return value


def estimate_sgd(
    amount: Decimal,
    currency: str,
    on: date,
    *,
    fetch=None,
    with_fee: bool = True,
) -> Estimate:
    """SGD amount for one purchase. SGD itself does not call Frankfurter."""
    code = (currency or "").strip().upper()
    if amount <= 0:
        raise RateUnavailable(code or "SGD")
    if code == "SGD":
        return Estimate(amount=amount, note="")
    mapped = _ALIASES.get(code, code)
    if mapped not in _ISO:
        raise UnknownCurrency((currency or "").strip() or code)
    fee = fee_percent() if with_fee else Decimal("0")
    rate = _rate(mapped, on, fetch)
    factor = (Decimal("100") + fee) / Decimal("100")
    sgd = (amount * rate * factor).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return Estimate(amount=sgd, note=_note(mapped, amount, rate, fee, with_fee))


def estimate_sentence(text: str) -> str:
    match = _NOTE_RE.search(text or "")
    if match is None:
        return ""
    return match.group(0)


def read_money(text: str, *, bare_numbers: bool) -> list[MoneyHit]:
    """Currency amounts in text, left to right.

    A bare number is SGD only when bare_numbers is set. Email leaves that off
    so a card number or a clock is not an amount. US$ is USD, not SGD.
    """
    raw = text or ""
    hits: list[MoneyHit] = []
    cursor = 0
    while cursor < len(raw):
        found = _next_hit(raw, cursor, bare_numbers=bare_numbers)
        if found is None:
            break
        hits.append(found)
        cursor = found.end
    return hits


def rewrite_yen_sign(text: str, code: str) -> str:
    chosen = (code or "").upper()
    if chosen not in {"JPY", "CNY"}:
        return text
    return (text or "").replace("¥", f"{chosen} ").replace("￥", f"{chosen} ")


def bare_sgd_amount(text: str) -> Decimal | None:
    cleaned = " ".join((text or "").strip().split())
    if not cleaned:
        return None
    hits = read_money(cleaned, bare_numbers=True)
    if len(hits) != 1:
        return None
    hit = hits[0]
    if hit.kind != "money" or hit.currency != "SGD" or hit.amount <= 0:
        return None
    if hit.start != 0 or hit.end != len(cleaned):
        return None
    return hit.amount


def price_drafts(drafts: list[ExpenseDraft], *, today: date, fetch=None) -> PricedDrafts:
    """SGD drafts, or a message and no drafts when nothing should be logged."""
    for draft in drafts:
        if draft.money_problem == "yen":
            return PricedDrafts((), _YEN_QUESTION, True)
        if draft.money_problem == "rejected":
            return PricedDrafts((), "Nothing was logged.", False)
    priced: list[ExpenseDraft] = []
    for draft in drafts:
        code = (draft.currency or "SGD").upper()
        if code == "SGD":
            priced.append(draft)
            continue
        on = draft.expense_date or today
        try:
            estimate = estimate_sgd(
                draft.amount,
                code,
                on,
                fetch=fetch,
                with_fee=_fee_for_text(draft.raw_input),
            )
        except (UnknownCurrency, RateUnavailable) as exc:
            if isinstance(exc, RateUnavailable) and exc.currency == "fee":
                return PricedDrafts((), "The exchange fee setting is not a number. Nothing was logged.", False)
            return PricedDrafts(
                (),
                f"I could not get the {code} rate just now. Nothing was logged. Send the SGD amount instead.",
                False,
            )
        description = f"{draft.description} - {estimate.note}" if draft.description else estimate.note
        raw_input = f"{draft.raw_input} ({estimate.note})"
        priced.append(
            replace(
                draft,
                amount=estimate.amount,
                currency="SGD",
                description=description,
                raw_input=raw_input,
                money_problem="",
                money_token="",
            )
        )
    return PricedDrafts(tuple(priced), "", False)


def _fee_for_text(text: str) -> bool:
    return re.search(r"\bincome\b", text or "", flags=re.IGNORECASE) is None


def _note(currency: str, amount: Decimal, rate: Decimal, fee: Decimal, with_fee: bool) -> str:
    if with_fee:
        return (
            f"{currency} {amount:.2f} at {format_rate(rate)} + {format_percent(fee)}% fee (estimate)"
        )
    return f"{currency} {amount:.2f} at {format_rate(rate)} (estimate)"


def format_rate(rate: Decimal) -> str:
    text = format(rate, "f")
    if "." not in text:
        return text + ".0000"
    whole, frac = text.split(".", 1)
    frac = frac.rstrip("0")
    if len(frac) < 4:
        frac = frac.ljust(4, "0")
    return f"{whole}.{frac}"


def format_percent(fee: Decimal) -> str:
    text = format(fee, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _rate(currency: str, on: date, fetch) -> Decimal:
    key = (currency, on.isoformat())
    cached = _RATES.get(key)
    if cached is not None:
        return cached
    loaded = _load_rate(currency, on, fetch)
    _RATES[key] = loaded
    return loaded


def _load_rate(currency: str, on: date, fetch) -> Decimal:
    url = rate_url(currency, on)
    getter = fetch or _http_get
    last_error: Exception | None = None
    for _attempt in (1, 2):
        try:
            payload = getter(url)
            parsed = _parse_rate(payload, currency)
            if parsed is None or parsed <= 0:
                raise RateUnavailable(currency)
            return parsed
        except Exception as exc:
            last_error = exc
    LOGGER.warning("Exchange rate for %s on %s was not available.", currency, on.isoformat())
    raise RateUnavailable(currency) from last_error


def _parse_rate(payload: object, currency: str) -> Decimal | None:
    if not isinstance(payload, str) or not payload.strip():
        return None
    try:
        data = json.loads(payload, parse_float=Decimal, parse_int=Decimal)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    base = data.get("base")
    quote = data.get("quote")
    if isinstance(base, str) and base.upper() != currency.upper():
        return None
    if isinstance(quote, str) and quote.upper() != "SGD":
        return None
    rate = data.get("rate")
    if isinstance(rate, str):
        try:
            rate = Decimal(rate)
        except InvalidOperation:
            return None
    if not isinstance(rate, Decimal):
        return None
    return rate


def _http_get(url: str) -> str:
    request = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
    with urllib.request.urlopen(request, timeout=_TIMEOUT_SECONDS) as response:
        return response.read().decode("utf-8", errors="replace")


def _next_hit(text: str, cursor: int, *, bare_numbers: bool) -> MoneyHit | None:
    def from_code(match: re.Match[str]) -> MoneyHit | None:
        return _from_code(match, typed=bare_numbers)

    patterns = (
        (_PREFIX_SYMBOL_RE, _from_symbol),
        (_PREFIX_WORD_RE, _from_word),
        (_PREFIX_CODE_RE, from_code),
        (_SUFFIX_SYMBOL_RE, _from_symbol),
        (_SUFFIX_WORD_RE, _from_word),
        (_SUFFIX_CODE_RE, from_code),
    )
    best: tuple[int, int, MoneyHit] | None = None
    for regex, interpret in patterns:
        found = _first_valid(regex, text, cursor, interpret)
        best = _prefer(best, found)
    if bare_numbers:
        found = _first_valid(_BARE_RE, text, cursor, _from_bare)
        best = _prefer(best, found)
    if best is None:
        return None
    return best[2]


def _first_valid(regex, text: str, cursor: int, interpret):
    for match in regex.finditer(text, cursor):
        hit = interpret(match)
        if hit is None:
            continue
        return match.start(), match.end(), hit
    return None


def _prefer(best, found):
    if found is None:
        return best
    if best is None:
        return found
    if found[0] < best[0]:
        return found
    if found[0] == best[0] and (found[1] - found[0]) > (best[1] - best[0]):
        return found
    return best


def _from_symbol(match: re.Match[str]) -> MoneyHit | None:
    kind, currency = _symbol_kind(match.group("sym"))
    return _hit(kind, currency, match.group("sym"), _decimal(match), match.start(), match.end())


def _from_word(match: re.Match[str]) -> MoneyHit | None:
    kind, currency = _word_kind(match.group("word"))
    if kind != "money":
        return None
    return _hit(kind, currency, match.group("word"), _decimal(match), match.start(), match.end())


def _from_code(match: re.Match[str], *, typed: bool) -> MoneyHit | None:
    parsed = _code_kind(match.group("code"), typed=typed)
    if parsed is None:
        return None
    kind, currency = parsed
    if not _currency_code_is_an_amount(match, unknown=(kind == "unknown")):
        return None
    token = match.group("code") if kind == "unknown" else currency
    return _hit(kind, currency, token, _decimal(match), match.start(), match.end())


def _currency_code_is_an_amount(match: re.Match[str], *, unknown: bool) -> bool:
    """A letter-and-digit code such as SPS0FYI304 is not a currency amount.

    A currency may sit against the digits, as in SGD231.66, 100THB, 12.00GBP,
    or 5USD. A code that starts in the middle of a longer token is not a
    currency. An unknown code glued to digits with no cents, such as FYI304,
    is not an amount.
    """
    text = match.string
    code_start = match.start("code")
    code_end = match.end("code")
    before = text[code_start - 1] if code_start else ""
    after = text[code_end] if code_end < len(text) else ""
    prefix = code_start == match.start()
    if before.isalpha():
        return False
    if prefix and before.isdigit():
        return False
    if prefix and unknown and after.isdigit() and match.group("frac") is None:
        return False
    if not prefix and after.isalnum():
        return False
    if unknown and match.start() > 0 and text[match.start() - 1].isalpha():
        return False
    end = match.end()
    if unknown and end < len(text) and text[end].isalpha():
        return False
    return True


def _from_bare(match: re.Match[str]) -> MoneyHit | None:
    return _hit("money", "SGD", "", _decimal(match), match.start(), match.end())


def _hit(kind: str, currency: str, token: str, amount: Decimal, start: int, end: int) -> MoneyHit:
    if amount <= 0:
        return MoneyHit(amount, "", "rejected", token, start, end)
    if kind == "yen":
        return MoneyHit(amount, "", "yen", "¥", start, end)
    if kind == "unknown":
        return MoneyHit(amount, "", "unknown", token, start, end)
    return MoneyHit(amount, currency, "money", token or currency, start, end)


def _decimal(match: re.Match[str]) -> Decimal:
    sign = match.group("sign") or ""
    whole = match.group("whole").replace(",", "")
    frac = match.group("frac") or ""
    text = f"{sign}{whole}.{frac}" if frac else f"{sign}{whole}"
    return Decimal(text)


def _symbol_kind(symbol: str) -> tuple[str, str]:
    if symbol in _YEN_SIGNS:
        return "yen", ""
    currency = _SYMBOLS.get(symbol.casefold())
    if currency:
        return "money", currency
    return "unknown", symbol


def _word_kind(word: str) -> tuple[str, str]:
    base = word.casefold()
    if base.endswith("s") and base[:-1] in _WORDS:
        base = base[:-1]
    currency = _WORDS.get(base)
    if currency:
        return "money", currency
    return "unknown", word


def _code_kind(code: str, *, typed: bool) -> tuple[str, str] | None:
    upper = code.upper()
    if upper in _ALIASES:
        mapped = _ALIASES[upper]
    elif upper in _ISO:
        mapped = upper
    elif not typed and code.isupper() and code.isalpha():
        return "unknown", code
    else:
        return None
    if typed and mapped not in _TYPED_CODES:
        return None
    return "money", mapped
