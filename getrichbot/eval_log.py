"""Hidden Eval Log rows and the numbers the Eval tab shows.

One row is written when a Gmail message is handled. The mail body and the card
number are not columns. A later category change updates the final category on
that row. Opening a not-logged row reads that one message from Gmail then.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from getrichbot.email_mail import REASON_DUPLICATE
from getrichbot.email_mail import REASON_LOGGED
from getrichbot.email_mail import REASON_NO_AMOUNT
from getrichbot.email_mail import REASON_NO_CARD
from getrichbot.email_mail import REASON_NO_CARD_MATCH
from getrichbot.email_mail import REASON_NO_DATE
from getrichbot.email_mail import REASON_NO_INCOME_MISC
from getrichbot.email_mail import REASON_NOT_FOUND
from getrichbot.email_mail import REASON_NOT_WRITTEN
from getrichbot.email_mail import REASON_REVERSAL
from getrichbot.email_mail import REASON_REVERSAL_MISSING
from getrichbot.email_mail import REASON_SALARY
from getrichbot.email_mail import REASON_SHEET_UNREADABLE
from getrichbot.email_mail import REASON_FX_UNAVAILABLE
from getrichbot.email_mail import REASON_FX_UNKNOWN
from getrichbot.email_mail import REASON_FX_YEN
from getrichbot.email_mail import REASON_STATEMENT
from getrichbot.email_mail import REASON_UNKNOWN
from getrichbot.group_post import MESSAGE_FAIL
from getrichbot.group_post import MESSAGE_SENT
from getrichbot.group_post import message_status_for

LOGGER = logging.getLogger(__name__)
EVAL_LOG_SHEET = "Eval Log"
EVAL_HEADERS = (
    "Date",
    "Gmail Message Id",
    "Sender",
    "Subject",
    "Result",
    "Reason",
    "Entry Id",
    "First Category",
    "Category Source",
    "Final Category",
)
CATEGORY_SOURCES = ("keyword", "grab", "exa_ai", "none")
SUBJECT_LIMIT = 150
SENDER_LIMIT = 200
MAIL_TEXT_LIMIT = 12_000
_MESSAGE_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_LONG_NUMBER = re.compile(r"(?<!\d)(?:\d[ \-]?){12,}\d(?!\d)")

PLAIN_REASONS = {
    REASON_LOGGED: "Logged",
    REASON_NO_AMOUNT: "No amount",
    REASON_NO_DATE: "No date",
    REASON_NO_CARD: "No card",
    REASON_NO_CARD_MATCH: "Card did not match",
    REASON_SALARY: "Salary, left for you to type",
    REASON_STATEMENT: "Statement",
    REASON_REVERSAL: "Original charge was removed",
    REASON_REVERSAL_MISSING: "Reversal, original charge not found",
    REASON_NOT_FOUND: "Mail is no longer in the mailbox",
    REASON_NO_INCOME_MISC: "Income - misc is not on the category list",
    REASON_DUPLICATE: "Possible duplicate, not logged yet",
    REASON_SHEET_UNREADABLE: "Could not read the card list",
    REASON_NOT_WRITTEN: "The sheet did not save the row",
    REASON_FX_UNAVAILABLE: "Exchange rate unavailable",
    REASON_FX_UNKNOWN: "Unknown currency",
    REASON_FX_YEN: "Need JPY or CNY",
    REASON_UNKNOWN: "Not a known purchase shape. Approve it on Eval if you want it logged.",
}


@dataclass(frozen=True)
class EvalRow:
    row_number: int
    logged_on: str
    message_id: str
    sender: str
    subject: str
    result: str
    reason: str
    entry_id: str
    first_category: str
    category_source: str
    final_category: str

    @property
    def purchase(self) -> bool:
        return self.result == "pass" and self.category_source in CATEGORY_SOURCES


def valid_message_id(message_id: str) -> bool:
    return _MESSAGE_ID.fullmatch(message_id or "") is not None


def mask_card_digits(text: str) -> str:
    """Hide a full card number. The last 4 digits stay. Shorter numbers stay."""

    def replace(match: re.Match) -> str:
        digits = re.sub(r"\D", "", match.group(0))
        if len(digits) < 13 or len(digits) > 19:
            return match.group(0)
        return "**** **** **** " + digits[-4:]

    return _LONG_NUMBER.sub(replace, text or "")


def clip_text(value: str, limit: int) -> str:
    text = mask_card_digits(" ".join((value or "").split()))
    if len(text) <= limit:
        return text
    return text[:limit].rstrip()


def plain_reason(reason: str) -> str:
    return PLAIN_REASONS.get(reason, "Not logged")


def whole_percent(part: int, whole: int) -> int | None:
    """Nearest whole percent. Empty when there is nothing to divide."""
    if whole <= 0:
        return None
    return (part * 100 + whole // 2) // whole


def is_category_miss(first: str, final: str, source: str = "") -> bool:
    """A miss is a category changed after the row already had one.

    A blank first category is the first choice, including a mixed shop and a
    source of none. Source does not decide the miss.
    """
    del source
    first_text = " ".join((first or "").split())
    final_text = " ".join((final or "").split())
    if not first_text:
        return False
    return first_text != final_text


def category_after_choice(first: str, final: str, chosen: str) -> tuple[str, str]:
    """First choice fills both columns. A later choice updates only the final one."""
    chosen_text = " ".join((chosen or "").split())
    first_text = " ".join((first or "").split())
    final_text = " ".join((final or "").split())
    if not chosen_text:
        return first_text, final_text
    if not first_text:
        return chosen_text, chosen_text
    return first_text, chosen_text


def eval_sheet_row(
    *,
    logged_on: str,
    message_id: str,
    sender: str,
    subject: str,
    result: str,
    reason: str,
    entry_id: str = "",
    first_category: str = "",
    category_source: str = "",
    final_category: str = "",
    purchase: bool = False,
) -> list[str]:
    """One Eval Log row. There is no body column and no card-number column."""
    passed = result == "pass"
    source = ""
    first = ""
    final = ""
    saved_entry = entry_id if passed else ""
    if passed and purchase:
        source = category_source if category_source in CATEGORY_SOURCES else "none"
        first = " ".join((first_category or "").split())
        final = " ".join((final_category or first).split())
    return [
        logged_on,
        message_id,
        clip_text(sender, SENDER_LIMIT),
        clip_text(subject, SUBJECT_LIMIT),
        "pass" if passed else "fail",
        reason,
        saved_entry,
        first,
        source,
        final,
    ]


def handled_reversal_row_numbers(raw_rows: list[list[str]] | None) -> list[int]:
    """Rows whose charge was removed, saved before that counted as handled.

    Reason ``reversal`` is stored only when the original charge was removed.
    Reason ``reversal_missing`` means that charge was not found, so it stays
    a fail. The subject is not used.
    """
    return [
        row.row_number
        for row in parse_eval_rows(raw_rows)
        if row.reason == REASON_REVERSAL and row.result != "pass"
    ]


def parse_eval_rows(raw_rows: list[list[str]] | None) -> list[EvalRow]:
    parsed: list[EvalRow] = []
    for index, raw in enumerate(raw_rows or [], start=2):
        row = _parse_eval_row(index, raw)
        if row is not None:
            parsed.append(row)
    return parsed


def eval_view(
    raw_rows: list[list[str]] | None,
    records,
    card_usage,
    marks: dict[str, str],
    today,
) -> dict:
    shops: dict[str, str] = {}
    for record in records or []:
        entry_id = str(getattr(record, "entry_id", "") or "")
        if entry_id:
            shops[entry_id.casefold()] = str(getattr(record, "description", "") or "")
    clocks: dict[str, str] = {}
    for record in list(records or []) + list(card_usage or []):
        entry_id = str(getattr(record, "entry_id", "") or "").casefold()
        if entry_id and entry_id not in clocks:
            clocks[entry_id] = str(getattr(record, "timestamp", "") or "")
    emails = []
    purchases = []
    for row in parse_eval_rows(raw_rows):
        emails.append(
            {
                "date": row.logged_on,
                "sender": row.sender,
                "subject": row.subject,
                "result": row.result,
                "reason": plain_reason(row.reason),
                "message_id": row.message_id,
            }
        )
        if not row.purchase:
            continue
        purchases.append(
            (
                (row.logged_on or "", clocks.get(row.entry_id.casefold(), ""), row.entry_id or ""),
                {
                    "date": row.logged_on,
                    "shop": shops.get(row.entry_id.casefold(), ""),
                    "first_category": row.first_category,
                    "final_category": row.final_category,
                    "changed": is_category_miss(row.first_category, row.final_category, row.category_source),
                },
            )
        )
    purchases.sort(key=lambda item: item[0], reverse=True)
    purchases = [item[1] for item in purchases]
    return {
        "today": today.isoformat(),
        "emails": emails,
        "purchases": purchases,
        "group_messages": group_message_rows(records, card_usage, marks),
    }


def group_message_rows(records, card_usage, marks: dict[str, str]) -> list[dict]:
    """Logged notes only. A row with no mark is left out."""
    ranked: list[tuple[tuple[str, str, str], dict]] = []
    for record in records or []:
        row = _group_note(record, "expense_date", marks)
        if row is not None:
            ranked.append((_note_key(record, "expense_date"), row))
    for record in card_usage or []:
        row = _group_note(record, "usage_date", marks)
        if row is not None:
            ranked.append((_note_key(record, "usage_date"), row))
    ranked.sort(key=lambda item: item[0], reverse=True)
    return [row for _key, row in ranked]


def _group_note(record, date_name: str, marks: dict[str, str]) -> dict | None:
    if str(getattr(record, "status", "")).casefold() != "confirmed":
        return None
    status = message_status_for(str(getattr(record, "entry_id", "") or ""), marks)
    if status not in {MESSAGE_SENT, MESSAGE_FAIL}:
        return None
    return {
        "date": str(getattr(record, date_name, "") or ""),
        "shop": str(getattr(record, "description", "") or ""),
        "amount": f"{getattr(record, 'amount'):.2f}",
        "logged_by": str(getattr(record, "logged_by", "") or ""),
        "sent": status == MESSAGE_SENT,
    }


def _note_key(record, date_name: str) -> tuple[str, str, str]:
    return (
        str(getattr(record, date_name, "") or ""),
        str(getattr(record, "timestamp", "") or ""),
        str(getattr(record, "entry_id", "") or ""),
    )


def remember_category_choice(sheets, entry_id: str, category: str) -> None:
    """Update the Eval Log category. A failure leaves the expense row as saved."""
    updater = getattr(sheets, "update_eval_category", None)
    if updater is None:
        return
    try:
        updater(entry_id, category)
    except Exception:
        LOGGER.exception("Could not update the Eval Log category. The expense row is already saved.")


def failed_message_ids(raw_rows: list[list[str]] | None) -> set[str]:
    return {row.message_id for row in parse_eval_rows(raw_rows) if row.result != "pass" and row.message_id}


_AMOUNT_RE = re.compile(
    r"(?i)(?:S\$|US\$|SGD|USD|MYR|EUR|JPY|THB|GBP|AUD|HKD|IDR|KRW|TWD|CNY|\$)\s*\d|\d+\.\d{2}"
)
_FORWARD_RE = re.compile(r"^-{5,}\s*forwarded message\s*-{5,}\s*$", re.IGNORECASE)
_FORWARD_HEADER_RE = re.compile(r"^(?:from|date|subject|to)\s*:", re.IGNORECASE)
_FOOTER_MARKERS = (
    "thank you for banking with us",
    "thank you for using citi alerts",
    "this is an auto-generated message",
    "please do not reply",
    "uob email disclaimer",
    "this e-mail is confidential",
    "if you received this email at a different address",
)


def display_mail_text(text: str) -> str:
    collapsed = _collapse_blank_lines(text or "")
    trimmed = _collapse_blank_lines(_cut_footer(_drop_repeated_copy(_drop_forward_header(collapsed))))
    if trimmed.strip():
        return trimmed.strip()
    return collapsed.strip()


def present_mail(text: str) -> tuple[str, str]:
    raw = text or ""
    shown = limit_mail_text(display_mail_text(raw))
    full = limit_mail_text(raw)
    if not shown.strip():
        shown = full
    return shown, full


def limit_mail_text(text: str) -> str:
    masked = mask_card_digits(text or "")
    if len(masked) <= MAIL_TEXT_LIMIT:
        return masked
    return masked[:MAIL_TEXT_LIMIT].rstrip() + "\n\nThe rest of this mail is not shown."


def _collapse_blank_lines(text: str) -> str:
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    kept: list[str] = []
    previous_blank = False
    for line in lines:
        if line.strip():
            kept.append(line.rstrip())
            previous_blank = False
            continue
        if previous_blank:
            continue
        kept.append("")
        previous_blank = True
    return "\n".join(kept).strip()


def _drop_forward_header(text: str) -> str:
    lines = text.splitlines()
    kept: list[str] = []
    index = 0
    while index < len(lines):
        if _FORWARD_RE.match(lines[index].strip()):
            index += 1
            while index < len(lines) and (not lines[index].strip() or _FORWARD_HEADER_RE.match(lines[index].strip())):
                index += 1
            continue
        kept.append(lines[index])
        index += 1
    return "\n".join(kept)


def _drop_repeated_copy(text: str) -> str:
    lines = text.splitlines()
    norms = [" ".join(line.split()) for line in lines]
    content = [index for index, line in enumerate(norms) if line]
    if len(content) < 2:
        return text
    first = norms[content[0]]
    for pos in range(1, len(content)):
        start = content[pos]
        if norms[start] != first:
            continue
        head = [norms[index] for index in content[:pos]]
        tail = [norms[index] for index in content[pos:]]
        if tail[: len(head)] != head:
            continue
        end = pos + len(head)
        if end < len(content):
            kept = lines[:start] + lines[content[end] :]
        else:
            kept = lines[:start]
        return "\n".join(kept)
    return text


def _cut_footer(text: str) -> str:
    lines = text.splitlines()
    amount_at = None
    for index, line in enumerate(lines):
        if _AMOUNT_RE.search(line):
            amount_at = index
            break
    if amount_at is None:
        return text
    for index in range(amount_at + 1, len(lines)):
        stripped = lines[index].strip()
        if stripped and _is_footer(stripped):
            return "\n".join(lines[:index])
    return text


def _is_footer(line: str) -> bool:
    folded = line.casefold()
    return any(marker in folded for marker in _FOOTER_MARKERS)


def _parse_eval_row(row_number: int, raw: list[str]) -> EvalRow | None:
    cells = [_cell(raw, index) for index in range(len(EVAL_HEADERS))]
    if cells[0] == EVAL_HEADERS[0] and cells[1] == EVAL_HEADERS[1]:
        return None
    if not cells[0] and not cells[1]:
        return None
    result = "pass" if cells[4] == "pass" else "fail"
    source = cells[8] if cells[8] in CATEGORY_SOURCES else ""
    return EvalRow(
        row_number=row_number,
        logged_on=cells[0],
        message_id=cells[1],
        sender=cells[2],
        subject=cells[3],
        result=result,
        reason=cells[5],
        entry_id=cells[6],
        first_category=cells[7],
        category_source=source,
        final_category=cells[9],
    )


def _cell(row: list[str], index: int) -> str:
    if index >= len(row):
        return ""
    return str(row[index] or "").strip()
