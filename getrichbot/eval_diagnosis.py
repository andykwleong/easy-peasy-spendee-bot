from __future__ import annotations

import json
import re
from dataclasses import dataclass
from dataclasses import replace
from datetime import date
from datetime import datetime
from decimal import Decimal
from decimal import InvalidOperation
from typing import NamedTuple

from getrichbot.cards import PaymentMethod
from getrichbot.email_mail import REASON_FX_UNAVAILABLE
from getrichbot.email_mail import REASON_FX_UNKNOWN
from getrichbot.email_mail import REASON_FX_YEN
from getrichbot.email_mail import REASON_NO_AMOUNT
from getrichbot.email_mail import REASON_NO_CARD
from getrichbot.email_mail import REASON_NO_CARD_MATCH
from getrichbot.email_mail import REASON_NO_DATE
from getrichbot.email_mail import REASON_UNKNOWN
from getrichbot.email_mail import EmailDecision
from getrichbot.email_mail import _EMAIL_RE
from getrichbot.email_mail import _is_bank_account_payment
from getrichbot.email_mail import _last4s
from getrichbot.email_mail import _logged_by
from getrichbot.email_mail import as_singapore
from getrichbot.email_mail import build_expense_row
from getrichbot.email_mail import choose_channel
from getrichbot.email_mail import decide_mail
from getrichbot.email_mail import is_amex_mail
from getrichbot.email_mail import match_cards_by_last4
from getrichbot.eval_log import EVAL_HEADERS
from getrichbot.eval_log import limit_mail_text
from getrichbot.eval_log import mask_card_digits
from getrichbot.eval_log import parse_eval_rows
from getrichbot.eval_log import plain_reason
from getrichbot.eval_log import valid_message_id
from getrichbot.fx import RateUnavailable
from getrichbot.fx import UnknownCurrency
from getrichbot.fx import _ISO
from getrichbot.fx import estimate_sgd
from getrichbot.fx import read_money
from getrichbot.models import PAYNOW_METHOD
from getrichbot.models import ExpenseRow
from getrichbot.parser import resolve_transaction_date

DIAGNOSIS_PREFIX = "eval_diagnosis:"
STATUS_PROPOSED = "proposed"
STATUS_APPROVED = "approved"
STATUS_DISMISSED = "dismissed"
SOURCE_RULES = "rules"
SOURCE_MODEL = "model"
CAUSE_CODE = "code"
CAUSE_DATA = "data"
CAUSE_RULES = "rules"
OPENAI_UNAVAILABLE = "I could not check this mail just now."
MAIL_GONE = "That mail is no longer in Gmail. I did not log an amount."
YEN_SIGN_UNCLEAR = "The mail shows a yen sign. I cannot tell JPY from CNY, so I will not log it."
KANJI_AMOUNT_MARK = "The amount is written with 円 or 元. I will not guess JPY or CNY, so I will not log it."
NEARBY_FOREIGN = (
    "The mail mentions another currency near the amount, but the amount is not marked as Singapore dollars. "
    "I will not guess, so I will not log it."
)
REPO = "andykwleong/easy-peasy-spendee-bot"
DIAGNOSE_REASONS = frozenset(
    {
        REASON_NO_AMOUNT,
        REASON_NO_DATE,
        REASON_NO_CARD,
        REASON_NO_CARD_MATCH,
        REASON_FX_UNAVAILABLE,
        REASON_FX_UNKNOWN,
        REASON_FX_YEN,
        REASON_UNKNOWN,
    }
)
_LOCAL_CURRENCY = {"", "SGD", "S$"}
_NUMBER = re.compile(
    r"(?<![\d,.])(?:\d{1,3}(?:,\d{3})+|\d+)\.\d+"
    r"|(?<![\d,.])\.\d+"
    r"|(?<![\d,.])(?:\d{1,3}(?:,\d{3})+|\d+)"
)


class CodeFix(NamedTuple):
    path: str
    function: str
    cause: str


CODE_FIXES = {
    REASON_NO_AMOUNT: CodeFix(
        "getrichbot/email_mail.py",
        "_AMOUNT_RE and _amounts",
        "The amount rules did not find an amount in this mail.",
    ),
    REASON_NO_DATE: CodeFix(
        "getrichbot/email_mail.py",
        "_mail_date",
        "The date rules did not find a purchase date in this mail.",
    ),
    REASON_NO_CARD: CodeFix(
        "getrichbot/email_mail.py",
        "_last4s and match_cards_by_last4, and the Payment Methods Last 4 column",
        "The card rules did not find a last 4 in this mail.",
    ),
    REASON_NO_CARD_MATCH: CodeFix(
        "getrichbot/email_mail.py",
        "_last4s and match_cards_by_last4, and the Payment Methods Last 4 column",
        "A last 4 was found, but it does not match exactly one Payment Methods row.",
    ),
    "fx_unavailable": CodeFix(
        "getrichbot/fx.py",
        "estimate_sgd",
        "The amount is not in Singapore dollars, and the bot cannot convert it yet.",
    ),
}


@dataclass(frozen=True)
class Proposal:
    amount: str
    currency: str
    sgd_amount: str
    expense_date: str
    shop: str
    last4: str
    category: str
    confidence: str
    logged_by: str
    kind: str
    source: str
    entry_id: str
    payment_method: str
    payment_owner: str
    payment_channel: str
    fx_note: str = ""

    def to_dict(self) -> dict[str, str]:
        return {
            "amount": self.amount,
            "currency": self.currency,
            "sgd_amount": self.sgd_amount,
            "date": self.expense_date,
            "shop": self.shop,
            "last4": self.last4,
            "category": self.category,
            "confidence": self.confidence,
            "logged_by": self.logged_by,
            "kind": self.kind,
            "source": self.source,
            "entry_id": self.entry_id,
            "payment_method": self.payment_method,
            "payment_owner": self.payment_owner,
            "payment_channel": self.payment_channel,
            "fx_note": self.fx_note,
        }


@dataclass(frozen=True)
class Diagnosis:
    status: str
    reason_code: str
    what_went_wrong: str
    why_it_failed: str
    what_i_will_do: str
    approve: bool
    failed_check: str
    data_fix: str
    prompt_reason: str
    notice: str
    told: bool
    proposal: Proposal | None

    def eval_page_fields(self) -> dict:
        return {
            "status": self.status,
            "what_went_wrong": self.what_went_wrong,
            "why_it_failed": self.why_it_failed,
            "what_i_will_do": self.what_i_will_do,
            "approve": self.approve and self.status == STATUS_PROPOSED,
            "failed_check": self.failed_check,
            "data_fix": self.data_fix,
            "prompt_reason": self.prompt_reason,
        }

    def to_json(self) -> str:
        payload = {
            "status": self.status,
            "reason_code": self.reason_code,
            "what_went_wrong": self.what_went_wrong,
            "why_it_failed": self.why_it_failed,
            "what_i_will_do": self.what_i_will_do,
            "approve": self.approve,
            "failed_check": self.failed_check,
            "data_fix": self.data_fix,
            "prompt_reason": self.prompt_reason,
            "notice": self.notice,
            "told": self.told,
            "proposal": None if self.proposal is None else self.proposal.to_dict(),
        }
        return json.dumps(payload, ensure_ascii=True, sort_keys=True)


@dataclass(frozen=True)
class DiagnosisOutcome:
    diagnosis: Diagnosis | None
    notice: str


def diagnosis_key(message_id: str) -> str:
    return f"{DIAGNOSIS_PREFIX}{message_id}"


def scrub_text(value: str) -> str:
    masked = mask_card_digits(value or "")
    return _EMAIL_RE.sub("[email]", masked)


def why_for(reason_code: str) -> str:
    found = CODE_FIXES.get(reason_code)
    if found is not None:
        return found.cause
    text = plain_reason(reason_code)
    if text == "Not logged":
        return "This mail was not logged, and the saved reason is not one of the mail rules."
    return text


def cursor_prompt(reason_code: str, mail_text: str, expected: str) -> str:
    found = CODE_FIXES.get(reason_code)
    if found is None:
        return ""
    where = f"{found.path}, {found.function}" if found.function else found.path
    fixture = scrub_text(limit_mail_text(mail_text or ""))
    expected_line = scrub_text(expected or "Do not log a guessed amount.")
    return "\n".join(
        (
            "/poteto-mode",
            "",
            f"Repo: {REPO}",
            "",
            "Open a pull request from a new branch. Never push to main. Main auto-deploys to Railway.",
            "",
            f"Reason code: {reason_code}",
            f"Cause: {found.cause}",
            f"Where to look: {where}",
            "",
            "Regression fixture (card numbers masked, email addresses removed):",
            fixture,
            "",
            "Expected logged result:",
            expected_line,
            "",
            "add a regression test with this mail, run the full test suite, list your choices in the PR",
        )
    )


def parse_diagnosis(raw: str) -> Diagnosis | None:
    try:
        payload = json.loads(raw or "")
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict) or "body" in payload or "mail" in payload:
        return None
    status = str(payload.get("status") or "")
    if status not in {STATUS_PROPOSED, STATUS_APPROVED, STATUS_DISMISSED}:
        return None
    proposal = _parse_proposal(payload.get("proposal"))
    return Diagnosis(
        status=status,
        reason_code=scrub_text(str(payload.get("reason_code") or ""))[:80],
        what_went_wrong=scrub_text(str(payload.get("what_went_wrong") or ""))[:500],
        why_it_failed=scrub_text(str(payload.get("why_it_failed") or ""))[:500],
        what_i_will_do=scrub_text(str(payload.get("what_i_will_do") or ""))[:500],
        approve=bool(payload.get("approve")),
        failed_check=scrub_text(str(payload.get("failed_check") or ""))[:500],
        data_fix=scrub_text(str(payload.get("data_fix") or ""))[:500],
        prompt_reason=str(payload.get("prompt_reason") or ""),
        notice=scrub_text(str(payload.get("notice") or ""))[:500],
        told=bool(payload.get("told")),
        proposal=proposal,
    )


def diagnoses_by_message(rows: list[list[str]] | None) -> dict[str, dict]:
    found: dict[str, dict] = {}
    for row in rows or []:
        if not row:
            continue
        key = str(row[0] or "")
        if not key.startswith(DIAGNOSIS_PREFIX):
            continue
        message_id = key[len(DIAGNOSIS_PREFIX) :]
        if not valid_message_id(message_id):
            continue
        diagnosis = parse_diagnosis(str(row[1] if len(row) > 1 else ""))
        if diagnosis is None:
            continue
        found[message_id] = diagnosis.eval_page_fields()
    return found


def fixed_eval_cells(raw_rows: list[list[str]] | None, message_id: str, entry_id: str) -> list[tuple[str, str]]:
    cells: list[tuple[str, str]] = []
    for row in parse_eval_rows(raw_rows):
        if row.message_id != message_id or row.result == "pass":
            continue
        cells.append((_eval_cell("Result", row.row_number), "pass"))
        cells.append((_eval_cell("Entry Id", row.row_number), entry_id))
    return cells


def _eval_cell(header: str, row_number: int) -> str:
    index = EVAL_HEADERS.index(header) + 1
    letters = ""
    while index:
        index, remainder = divmod(index - 1, 26)
        letters = chr(65 + remainder) + letters
    return f"{letters}{row_number}"


def diagnose_unlogged(
    *,
    reason_code: str,
    subject: str,
    body: str,
    addresses: tuple[str, ...],
    forwarders: dict[str, str],
    methods: tuple[PaymentMethod, ...],
    categories: tuple[str, ...],
    channels_for,
    category_for,
    today: date,
    ask_model,
    remember_category=None,
    expense_records=None,
    stop_keyword=None,
    fx_fetch=None,
    own_accounts=None,
    logged_at: datetime | None = None,
) -> DiagnosisOutcome:
    if not (body or "").strip():
        return DiagnosisOutcome(None, MAIL_GONE)
    if reason_code and reason_code not in DIAGNOSE_REASONS:
        return DiagnosisOutcome(None, plain_reason(reason_code))
    masked = mask_card_digits(body)
    try:
        decision = decide_mail(
            subject,
            masked,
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
            own_accounts=own_accounts,
            logged_at=logged_at,
        )
    except Exception:
        return DiagnosisOutcome(None, OPENAI_UNAVAILABLE)
    if decision.action == "skip":
        return DiagnosisOutcome(None, "This mail is not a purchase, so I will not log it.")
    if decision.action == "review":
        return DiagnosisOutcome(
            _from_rules(decision, reason_code or REASON_UNKNOWN, masked, methods, categories, fx_fetch),
            "",
        )
    reason_code = reason_code or decision.reason
    if decision.action == "log":
        return DiagnosisOutcome(
            _from_rules(decision, reason_code, masked, methods, categories, fx_fetch),
            "",
        )
    if reason_code not in DIAGNOSE_REASONS:
        return DiagnosisOutcome(None, plain_reason(reason_code))
    try:
        read = ask_model(scrub_text(masked), tuple(categories))
    except Exception:
        return DiagnosisOutcome(None, OPENAI_UNAVAILABLE)
    if not isinstance(read, dict):
        read = {}
    if logged_at is not None and is_amex_mail(addresses):
        read = dict(read)
        day = as_singapore(logged_at).date().isoformat()
        read["expense_date"] = day
        read["date"] = day
    diagnosis = _from_model(
        read,
        reason_code=reason_code,
        mail_text=masked,
        addresses=addresses,
        forwarders=forwarders,
        methods=methods,
        categories=categories,
        channels_for=channels_for,
        today=today,
        fx_fetch=fx_fetch,
    )
    return DiagnosisOutcome(diagnosis, "")


def recheck_stored_proposal(
    diagnosis: Diagnosis,
    mail_text: str,
    methods: tuple[PaymentMethod, ...],
    categories: tuple[str, ...],
    channels_for,
    today: date,
    fx_fetch=None,
) -> Diagnosis:
    if diagnosis.proposal is None:
        return replace(diagnosis, approve=False, failed_check=diagnosis.failed_check or "I will not log this mail.")
    proposal = diagnosis.proposal
    if proposal.source == SOURCE_RULES:
        built = _check_rules_proposal(proposal, mail_text, methods, categories, fx_fetch)
        sentence = "Today's rules can read this mail." if built.approve else built.failed_check
        will_do = _will_do(built.proposal) if built.approve else "I will not log this mail."
        built = replace(
            built,
            reason_code=diagnosis.reason_code,
            what_went_wrong=sentence,
            why_it_failed=sentence,
            what_i_will_do=will_do,
            prompt_reason="",
        )
    else:
        built = _check_model_proposal(
            proposal,
            mail_text,
            methods,
            categories,
            channels_for,
            today,
            what_went_wrong=diagnosis.what_went_wrong,
            reason_code=diagnosis.reason_code,
            fx_fetch=fx_fetch,
        )
    reviewed = built.proposal
    if reviewed is not None:
        reviewed = replace(reviewed, entry_id=proposal.entry_id)
    return replace(
        built,
        status=diagnosis.status,
        notice=diagnosis.notice,
        told=diagnosis.told,
        proposal=reviewed,
    )


def expense_row_for(
    diagnosis: Diagnosis,
    *,
    chat_id: int | str,
    now,
    logged_at: datetime | None = None,
    addresses: tuple[str, ...] = (),
) -> ExpenseRow | None:
    proposal = diagnosis.proposal
    if proposal is None or not proposal.entry_id or not proposal.sgd_amount:
        return None
    clock = None
    if logged_at is not None and is_amex_mail(tuple(addresses)):
        clock = as_singapore(logged_at)
    try:
        amount = Decimal(proposal.sgd_amount)
        expense_date = clock.date() if clock is not None else date.fromisoformat(proposal.expense_date)
    except (InvalidOperation, ValueError):
        return None
    decision = EmailDecision(
        action="log",
        kind=proposal.kind or "purchase",
        amount=amount,
        shop=proposal.shop,
        last4=proposal.last4,
        expense_date=expense_date,
        category=proposal.category,
        logged_by=proposal.logged_by,
        payment_method=proposal.payment_method,
        payment_owner=proposal.payment_owner,
        payment_channel=proposal.payment_channel,
        description=proposal.shop,
        fx_note=proposal.fx_note,
        logged_at=clock,
    )
    return build_expense_row(decision, chat_id=chat_id, now=now, entry_id=proposal.entry_id)


def amount_in_text(amount: Decimal, text: str) -> bool:
    target = amount.quantize(Decimal("0.01"))
    for match in _NUMBER.finditer(text or ""):
        try:
            found = Decimal(match.group(0).replace(",", ""))
        except InvalidOperation:
            continue
        if found == target:
            return True
    return False


def _from_rules(decision, reason_code: str, mail_text: str, methods, categories, fx_fetch=None) -> Diagnosis:
    card = _one_card(decision.last4, methods) if decision.last4 else None
    foreign = (decision.original_currency or "").upper() not in {"", "SGD"}
    if foreign and decision.original_amount is not None:
        amount_text = f"{decision.original_amount:.2f}"
        currency = decision.original_currency.upper()
    else:
        amount_text = f"{decision.amount:.2f}" if decision.amount is not None else ""
        currency = "SGD"
    proposal = Proposal(
        amount=amount_text,
        currency=currency,
        sgd_amount=f"{decision.amount:.2f}" if decision.amount is not None else "",
        fx_note=decision.fx_note or "",
        expense_date=decision.expense_date.isoformat() if decision.expense_date else "",
        shop=scrub_text(decision.shop or decision.description or ""),
        last4=decision.last4 or "",
        category=decision.category or "",
        confidence="",
        logged_by=decision.logged_by or "",
        kind=decision.kind or "purchase",
        source=SOURCE_RULES,
        entry_id="",
        payment_method=decision.payment_method or (card.name if card else ""),
        payment_owner=decision.payment_owner or (card.owner if card else ""),
        payment_channel=decision.payment_channel or "",
    )
    checked = _check_rules_proposal(proposal, mail_text, methods, categories, fx_fetch)
    if checked.approve:
        sentence = "Today's rules can read this mail."
        will_do = _will_do(checked.proposal)
    else:
        sentence = checked.failed_check or "Today's rules still cannot log this mail."
        will_do = "I will not log this mail."
    return replace(
        checked,
        reason_code=reason_code,
        what_went_wrong=sentence,
        why_it_failed=sentence,
        what_i_will_do=will_do,
        prompt_reason="",
        data_fix="",
    )


def _from_model(
    read: dict,
    *,
    reason_code: str,
    mail_text: str,
    addresses: tuple[str, ...],
    forwarders: dict[str, str],
    methods,
    categories,
    channels_for,
    today: date,
    fx_fetch=None,
) -> Diagnosis:
    what = scrub_text(str(read.get("what_went_wrong") or ""))[:500] or "I could not explain this mail."
    proposal = Proposal(
        amount=str(read.get("amount") or ""),
        currency=str(read.get("currency") or "").strip().upper(),
        sgd_amount="",
        expense_date=str(read.get("expense_date") or read.get("date") or ""),
        shop=scrub_text(str(read.get("shop") or ""))[:120],
        last4=re.sub(r"\D", "", str(read.get("card_last4") or read.get("last4") or ""))[-4:],
        category=str(read.get("category") or "").strip(),
        confidence=_confidence(read.get("confidence")),
        logged_by=_logged_by(addresses, forwarders) or "",
        kind="purchase",
        source=SOURCE_MODEL,
        entry_id="",
        payment_method="",
        payment_owner="",
        payment_channel="",
    )
    return _check_model_proposal(
        proposal,
        mail_text,
        methods,
        categories,
        channels_for,
        today,
        what_went_wrong=what,
        reason_code=reason_code,
        fx_fetch=fx_fetch,
    )


def _check_rules_proposal(proposal: Proposal, mail_text: str, methods, categories, fx_fetch=None) -> Diagnosis:
    failures: list[str] = []
    foreign = proposal.currency not in {"", "SGD"}
    shown = _decimal(proposal.amount if foreign else (proposal.sgd_amount or proposal.amount))
    if shown is None or not amount_in_text(shown, mail_text):
        failures.append("The amount is not in the mail, so I will not log it.")
    if foreign:
        when = _iso_date(proposal.expense_date)
        estimate = _sgd_estimate(shown, proposal.currency, when, fx_fetch)
        if estimate is None:
            failures.append(
                f"This amount is in {proposal.currency}, and the bot cannot convert it to Singapore dollars, so I will not log it."
            )
        else:
            proposal = replace(proposal, sgd_amount=f"{estimate.amount:.2f}", fx_note=estimate.note)
    parsed_date = _iso_date(proposal.expense_date)
    if parsed_date is None:
        failures.append("The date could not be read, so I will not log it.")
    if proposal.category and not _canonical_category(proposal.category, categories):
        failures.append("That category is not on the list, so I will not log it.")
    card = _card_failure(proposal.last4, mail_text, methods, required=bool(proposal.last4 or proposal.payment_method))
    if card and proposal.payment_method.casefold() != "paynow":
        failures.append(card)
    return _checked(proposal, failures, reason_code="", what_went_wrong="")


def _check_model_proposal(
    proposal: Proposal,
    mail_text: str,
    methods,
    categories,
    channels_for,
    today: date,
    *,
    what_went_wrong: str,
    reason_code: str,
    fx_fetch=None,
) -> Diagnosis:
    failures: list[str] = []
    data_fix = _sheet_data_fix(mail_text, methods)
    amount = _decimal(proposal.amount)
    if _yen_sign_is_unclear(mail_text, amount):
        return _yen_sign_refusal(proposal, reason_code, YEN_SIGN_UNCLEAR)
    if _amount_before_kanji(mail_text, amount):
        return _yen_sign_refusal(proposal, reason_code, KANJI_AMOUNT_MARK)
    currency, foreign = _currency(proposal.currency, mail_text, amount)
    if currency in {"", "SGD"} and _amount_next_to_yen_mark(mail_text, amount):
        sentence = YEN_SIGN_UNCLEAR if _written_yen_codes(mail_text, amount) is not None else KANJI_AMOUNT_MARK
        return _yen_sign_refusal(proposal, reason_code, sentence)
    if currency in {"", "SGD"} and _foreign_mark_near_unmarked_amount(mail_text, amount):
        return _yen_sign_refusal(proposal, reason_code, NEARBY_FOREIGN)
    parsed_date = _parse_date(proposal.expense_date, today)
    sgd_amount = ""
    fx_note = ""
    if amount is None or not amount_in_text(amount, mail_text):
        failures.append("The amount is not in the mail, so I will not log it.")
    elif foreign:
        estimate = _sgd_estimate(amount, currency, parsed_date, fx_fetch)
        if estimate is None:
            failures.append(
                f"This amount is in {currency}, and the bot cannot convert it to Singapore dollars, so I will not log it."
            )
        else:
            sgd_amount = f"{estimate.amount:.2f}"
            fx_note = estimate.note
    else:
        sgd_amount = f"{amount:.2f}" if amount is not None else ""
    if parsed_date is None:
        failures.append("The date could not be read, so I will not log it.")
    category = _canonical_category(proposal.category, categories)
    if not category:
        failures.append("That category is not on the list, so I will not log it.")
    income = category.casefold().startswith("income -")
    bank = _is_bank_account_payment(mail_text)
    last4 = proposal.last4 if len(proposal.last4) == 4 and proposal.last4.isdigit() else ""
    if income or bank:
        card_problem = ""
        card = None
    else:
        card_problem = _card_failure(last4, mail_text, methods, required=True)
        if card_problem:
            failures.append(card_problem)
        card = _one_card(last4, methods) if not card_problem else None
    channel = ""
    if card is not None and channels_for is not None:
        try:
            channels = tuple(channels_for(card.owner, card.name))
        except Exception:
            channels = ()
            failures.append("I could not read the card list, so I will not log it.")
        else:
            chosen = choose_channel(proposal.shop, channels)
            channel = "" if chosen is None else chosen
    filled = replace(
        proposal,
        currency=currency or "SGD",
        sgd_amount=sgd_amount,
        expense_date=parsed_date.isoformat() if parsed_date else "",
        category=category,
        last4="" if income or bank else last4,
        payment_method="" if income else (PAYNOW_METHOD if bank else (card.name if card else "")),
        payment_owner="" if income or bank else (card.owner if card else ""),
        payment_channel="" if income or bank else channel,
        shop=proposal.shop,
        fx_note=fx_note,
    )
    prompt_reason = ""
    if data_fix:
        prompt_reason = ""
    elif foreign and not sgd_amount and amount is not None:
        prompt_reason = "fx_unavailable"
    elif reason_code in CODE_FIXES:
        prompt_reason = reason_code
    fix = CODE_FIXES.get(prompt_reason)
    why = data_fix or (fix.cause if fix is not None else why_for(reason_code))
    diagnosis = _checked(filled, failures, reason_code=reason_code, what_went_wrong=what_went_wrong)
    will_do = _will_do(diagnosis.proposal) if diagnosis.approve and diagnosis.proposal else "I will not log this mail."
    if diagnosis.approve and diagnosis.proposal and diagnosis.proposal.source == SOURCE_MODEL:
        will_do = f"{will_do} (estimate)"
    return replace(
        diagnosis,
        what_went_wrong=what_went_wrong,
        why_it_failed=why,
        what_i_will_do=will_do,
        failed_check=" ".join(failures),
        data_fix=data_fix,
        prompt_reason="" if data_fix else prompt_reason,
        approve=diagnosis.approve and not data_fix,
    )


def _checked(proposal: Proposal, failures: list[str], *, reason_code: str, what_went_wrong: str) -> Diagnosis:
    approve = not failures and bool(proposal.sgd_amount)
    return Diagnosis(
        status=STATUS_PROPOSED,
        reason_code=reason_code,
        what_went_wrong=what_went_wrong,
        why_it_failed="",
        what_i_will_do="",
        approve=approve,
        failed_check=" ".join(failures),
        data_fix="",
        prompt_reason="",
        notice="",
        told=False,
        proposal=proposal if proposal.amount or proposal.shop or proposal.category else None,
    )


def _sheet_data_fix(mail_text: str, methods) -> str:
    found = _last4s(mask_card_digits(mail_text or ""))
    if len(found) != 1:
        return ""
    last4 = found[0]
    matches = match_cards_by_last4(last4, methods)
    if len(matches) == 1:
        return ""
    if not matches:
        return (
            f"Last 4 {last4} is not on the Payment Methods tab. "
            "Fill the Last 4 column for that card. This is the sheet, so there is no code change to paste into Cursor."
        )
    return (
        f"Last 4 {last4} is on more than one Payment Methods row. "
        "Leave it on one row only. This is the sheet, so there is no code change to paste into Cursor."
    )


def _last4_written(last4: str, mail_text: str) -> bool:
    """True when those 4 digits are the card, including the end of a longer Amex number."""
    text = mail_text or ""
    if re.search(rf"(?<!\d){re.escape(last4)}(?!\d)", text):
        return True
    return re.search(rf"(?i)\bcard\s+ending\s+in\s+\d*{re.escape(last4)}\b", text) is not None


def _card_failure(last4: str, mail_text: str, methods, *, required: bool) -> str:
    if not last4:
        if required:
            return "The card last 4 is not in the mail, so I will not log it."
        return ""
    if not _last4_written(last4, mail_text):
        return "The card last 4 is not in the mail, so I will not log it."
    matches = match_cards_by_last4(last4, methods)
    if len(matches) != 1:
        return "The card last 4 does not match exactly one Payment Method, so I will not log it."
    return ""


def _one_card(last4: str, methods) -> PaymentMethod | None:
    matches = match_cards_by_last4(last4, methods)
    if len(matches) != 1:
        return None
    return matches[0]


_AMOUNT_BODY = r"(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{1,2}))?"
_YEN_BEFORE_RE = re.compile(rf"[¥￥]\s*{_AMOUNT_BODY}(?!\d)")
_YEN_AFTER_RE = re.compile(rf"(?<![\d,.]){_AMOUNT_BODY}\s*[¥￥]")
_KANJI_AFTER_RE = re.compile(rf"(?<![\d,.]){_AMOUNT_BODY}\s*[円元]")
_YEN_CODE = r"(?<![A-Za-z0-9_])(JPY|CNY)(?![A-Za-z0-9_])"
_SGD_BEFORE_RE = re.compile(r"(?i)(?:(?<![A-Za-z])S\$|(?<![A-Za-z])SGD|(?<![A-Za-z])\$)\s*$")
_SGD_AFTER_RE = re.compile(r"(?i)^\s*(?:S\$|SGD)(?![A-Za-z])")
_ANY_CASE_CODES = frozenset({"USD", "MYR", "EUR", "JPY", "THB", "GBP", "AUD", "HKD", "IDR", "KRW", "TWD", "CNY"})
_ENGLISH_WORD_CODES = frozenset(
    {"ALL", "BAM", "BOB", "COP", "CUP", "GEL", "MAD", "MOP", "PEN", "RUB", "SOS", "TOP", "TRY"}
)
_CAPITAL_ISO_CODES = tuple(
    sorted(code for code in _ISO if code not in _ANY_CASE_CODES and code not in _ENGLISH_WORD_CODES and code != "SGD")
)
_ANY_CASE_ISO_RE = re.compile(
    r"(?<![A-Za-z])(?:" + "|".join(sorted(_ANY_CASE_CODES)) + r")(?![A-Za-z])",
    re.IGNORECASE,
)
_CAPITAL_ISO_RE = re.compile(r"(?<![A-Za-z])(?:" + "|".join(_CAPITAL_ISO_CODES) + r")(?![A-Za-z])")
_ENGLISH_WORD_CODE_RE = "|".join(sorted(_ENGLISH_WORD_CODES))
_ENGLISH_LABEL_RE = re.compile(
    rf"(?i:(?<![A-Za-z])(?:currency|curr|ccy|cur)(?![A-Za-z]))\s*[:=]\s*"
    rf"(?<![A-Za-z])(?:{_ENGLISH_WORD_CODE_RE})(?![A-Za-z])"
)
_ENGLISH_BRACKET_RE = re.compile(
    rf"[([]\s*(?:{_ENGLISH_WORD_CODE_RE})\s*[\])]"
)
_FOREIGN_SIGN_RE = re.compile(
    r"US\$|HK\$|NT\$|A\$|(?<![A-Za-z])RM(?![A-Za-z])|[¥￥円元€£]"
    r"|(?<![A-Za-z])(?:yens?|bahts?|ringgits?|euros?|pounds?|rmb)(?![A-Za-z])",
    re.IGNORECASE,
)


def _amount_from_match(match: re.Match[str]) -> Decimal:
    whole = match.group(1).replace(",", "")
    frac = match.group(2) or ""
    return Decimal(f"{whole}.{frac}" if frac else whole).quantize(Decimal("0.01"))


def _matches_for_amount(text: str, amount: Decimal | None, patterns) -> list[re.Match[str]]:
    if amount is None:
        return []
    target = amount.quantize(Decimal("0.01"))
    found = []
    for pattern in patterns:
        for match in pattern.finditer(text or ""):
            if _amount_from_match(match) == target:
                found.append(match)
    return found


def _amount_spans(text: str, amount: Decimal | None) -> list[tuple[int, int]]:
    if amount is None:
        return []
    target = amount.quantize(Decimal("0.01"))
    spans = []
    for match in _NUMBER.finditer(text or ""):
        try:
            found = Decimal(match.group(0).replace(",", ""))
        except InvalidOperation:
            continue
        if found == target:
            spans.append((match.start(), match.end()))
    return spans


def _sgd_mark_before(text: str, start: int) -> bool:
    return _SGD_BEFORE_RE.search(text[max(0, start - 12) : start]) is not None


def _sgd_mark_beside(text: str, amount: Decimal | None) -> bool:
    for start, end in _amount_spans(text, amount):
        if _sgd_mark_before(text, start) or _SGD_AFTER_RE.match(text[end : end + 12]):
            return True
    return False


def _line_window(text: str, index: int) -> str:
    lines = (text or "").splitlines()
    if not lines:
        return ""
    line_index = (text or "").count("\n", 0, index)
    if line_index >= len(lines):
        line_index = len(lines) - 1

    def nearest(step: int) -> str:
        cursor = line_index + step
        while 0 <= cursor < len(lines):
            if lines[cursor].strip():
                return lines[cursor]
            cursor += step
        return ""

    return "\n".join(part for part in (nearest(-1), lines[line_index], nearest(1)) if part)


def _window_has_foreign_mark(window: str) -> bool:
    return (
        _ANY_CASE_ISO_RE.search(window) is not None
        or _CAPITAL_ISO_RE.search(window) is not None
        or _ENGLISH_LABEL_RE.search(window) is not None
        or _ENGLISH_BRACKET_RE.search(window) is not None
        or _FOREIGN_SIGN_RE.search(window) is not None
    )


def _foreign_mark_near_unmarked_amount(text: str, amount: Decimal | None) -> bool:
    if _sgd_mark_beside(text, amount):
        return False
    return any(_window_has_foreign_mark(_line_window(text, start)) for start, _end in _amount_spans(text, amount))


def _yen_sign_matches(text: str, amount: Decimal | None) -> list[re.Match[str]]:
    matches = _matches_for_amount(text, amount, (_YEN_BEFORE_RE,))
    for match in _matches_for_amount(text, amount, (_YEN_AFTER_RE,)):
        if _sgd_mark_before(text, match.start()):
            continue
        matches.append(match)
    return matches


def _written_yen_codes(text: str, amount: Decimal | None = None) -> tuple[str, ...] | None:
    """JPY or CNY written next to the yen-sign amount, or None when that amount has no yen sign."""
    matches = _yen_sign_matches(text, amount)
    if not matches:
        return None
    found: list[str] = []
    for match in matches:
        for code in _codes_beside_yen_amount(text, match.start(), match.end()):
            if code not in found:
                found.append(code)
    return tuple(found)


def _amount_before_kanji(text: str, amount: Decimal | None) -> bool:
    return bool(_matches_for_amount(text, amount, (_KANJI_AFTER_RE,)))


def _amount_next_to_yen_mark(text: str, amount: Decimal | None) -> bool:
    return bool(_yen_sign_matches(text, amount) or _matches_for_amount(text, amount, (_KANJI_AFTER_RE,)))


def _codes_beside_yen_amount(text: str, start: int, end: int) -> list[str]:
    before = text[max(0, start - 12) : start]
    after = text[end : end + 16]
    codes: list[str] = []
    pre = re.search(rf"(?:{_YEN_CODE}\s+)?{_YEN_CODE}\s*$", before, re.IGNORECASE)
    if pre:
        for group in pre.groups():
            if group and group.upper() not in codes:
                codes.append(group.upper())
    post = re.match(
        rf"\s*(?:\(\s*{_YEN_CODE}\s*\)|{_YEN_CODE}(?:\s+{_YEN_CODE})?)",
        after,
        re.IGNORECASE,
    )
    if post:
        for group in post.groups():
            if group and group.upper() not in codes:
                codes.append(group.upper())
    return codes


def _yen_sign_is_unclear(mail_text: str, amount: Decimal | None = None) -> bool:
    codes = _written_yen_codes(mail_text, amount)
    if codes is None:
        return False
    return len(codes) != 1


def _yen_sign_refusal(proposal: Proposal, reason_code: str, sentence: str) -> Diagnosis:
    proposal = replace(proposal, currency="", sgd_amount="", fx_note="")
    return replace(
        _checked(proposal, [sentence], reason_code=reason_code, what_went_wrong=sentence),
        why_it_failed=sentence,
        what_i_will_do="I will not log this mail.",
        failed_check=sentence,
        approve=False,
        prompt_reason="",
    )


def _currency(stated: str, mail_text: str, amount: Decimal | None = None) -> tuple[str, bool]:
    codes = _written_yen_codes(mail_text, amount)
    if codes is not None:
        if len(codes) == 1:
            return codes[0], True
        return "", True
    code = (stated or "").strip().upper()
    if code in {"S$", "SG$"}:
        code = "SGD"
    written = _foreign_currency(mail_text, amount)
    if written and (code in _LOCAL_CURRENCY or code == "SGD"):
        return written, True
    if written and code != written:
        return written, True
    if code in _LOCAL_CURRENCY:
        return "SGD", False
    return code, True


def _foreign_currency(mail_text: str, amount: Decimal | None = None) -> str:
    codes = _written_yen_codes(mail_text, amount)
    if codes is not None:
        if len(codes) == 1:
            return codes[0]
        return ""
    for hit in read_money(mail_text or "", bare_numbers=False):
        if hit.kind == "money" and hit.currency and hit.currency != "SGD":
            return hit.currency
    return ""


def _sgd_estimate(amount: Decimal | None, currency: str, on: date | None, fetch):
    if amount is None or on is None or not currency or currency == "SGD":
        return None
    try:
        return estimate_sgd(amount, currency, on, fetch=fetch, with_fee=True)
    except (RateUnavailable, UnknownCurrency):
        return None


def _will_do(proposal: Proposal | None) -> str:
    if proposal is None or not proposal.sgd_amount:
        return "I will not log this mail."
    try:
        when = date.fromisoformat(proposal.expense_date)
    except ValueError:
        return "I will not log this mail."
    shown = when.strftime("%-d %b")
    place = f" at {proposal.shop}" if proposal.shop else ""
    card = ""
    if proposal.payment_method:
        tail = f" ...{proposal.last4}" if proposal.last4 else ""
        card = f" to {proposal.payment_method}{tail}"
    category = f", {proposal.category}" if proposal.category else ""
    return f"Log S${proposal.sgd_amount}{place} on {shown}{card}{category}"


def _canonical_category(category: str, categories) -> str:
    cleaned = " ".join((category or "").split())
    if not cleaned:
        return ""
    for name in categories:
        if name.casefold() == cleaned.casefold():
            return name
    return ""


def _parse_date(value: str, today: date) -> date | None:
    text = " ".join((value or "").split())
    if not text:
        return None
    iso = _iso_date(text[:10])
    if iso is not None and text[:10] == iso.isoformat():
        return iso
    when, _span = resolve_transaction_date(text, today, include_numeric=True)
    return when


def _iso_date(value: str) -> date | None:
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _decimal(value: str) -> Decimal | None:
    match = _NUMBER.search(value or "")
    if match is None:
        return None
    try:
        amount = Decimal(match.group(0).replace(",", ""))
    except InvalidOperation:
        return None
    if amount <= 0:
        return None
    return amount.quantize(Decimal("0.01"))


def _confidence(value) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return ""
    if number < 0 or number > 1:
        return ""
    return f"{number:.2f}"


def _parse_proposal(raw) -> Proposal | None:
    if not isinstance(raw, dict):
        return None
    return Proposal(
        amount=scrub_text(str(raw.get("amount") or ""))[:40],
        currency=scrub_text(str(raw.get("currency") or ""))[:12],
        sgd_amount=scrub_text(str(raw.get("sgd_amount") or ""))[:40],
        expense_date=str(raw.get("date") or "")[:10],
        shop=scrub_text(str(raw.get("shop") or ""))[:120],
        last4=re.sub(r"\D", "", str(raw.get("last4") or ""))[:4],
        category=scrub_text(str(raw.get("category") or ""))[:80],
        confidence=str(raw.get("confidence") or "")[:8],
        logged_by=scrub_text(str(raw.get("logged_by") or ""))[:80],
        kind=str(raw.get("kind") or "purchase")[:40],
        source=str(raw.get("source") or "")[:20],
        entry_id=re.sub(r"[^A-Za-z0-9]", "", str(raw.get("entry_id") or ""))[:12],
        payment_method=scrub_text(str(raw.get("payment_method") or ""))[:80],
        payment_owner=scrub_text(str(raw.get("payment_owner") or ""))[:80],
        payment_channel=scrub_text(str(raw.get("payment_channel") or ""))[:40],
        fx_note=scrub_text(str(raw.get("fx_note") or ""))[:180],
    )
