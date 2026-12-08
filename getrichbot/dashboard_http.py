from __future__ import annotations

import json
import logging
import os
import threading
from dataclasses import dataclass, replace
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from getrichbot.dashboard_auth import (
    AuthFailure,
    TelegramIdentity,
    clear_session_cookie,
    issue_session_token,
    read_cookie,
    read_session_token,
    session_cookie,
    verify_login_widget,
    verify_webapp_init_data,
)
from getrichbot.dashboard_expense import command_reply, submit_callback, submit_text, text_is_command, text_is_sendable
from getrichbot.dashboard_view import build_dashboard_payload, cards_scope_allowed, named_household_labels, recent_scope_allowed
from getrichbot.eval_diagnosis import diagnoses_by_message
from getrichbot.eval_log import failed_message_ids
from getrichbot.eval_log import limit_mail_text
from getrichbot.eval_log import remember_category_choice
from getrichbot.eval_log import valid_message_id
from getrichbot.group_post import marks_from_state_rows
from getrichbot.models import CardUsageRecord, CardUsageRow, ExpenseRecord, ExpenseRow
from getrichbot.row_edits import (
    card_usage_from_expense,
    claim_success_message,
    expense_from_card_usage,
    expense_kind,
    fixed_confirmation_in_month,
    fixed_double_count_message,
    format_saved_row,
    is_fixed_category,
    plan_claim,
    plan_edit,
)
from getrichbot.sheets import CATEGORY_SHEET_READ_TIMEOUT_SECONDS
from getrichbot.shop_category import apply_email_shop_correction
from getrichbot.summary import build_monthly_summary_table

LOGGER = logging.getLogger(__name__)
SINGAPORE_TZ = ZoneInfo("Asia/Singapore")


def _edited_expense(record, planned):
    """The row already written, used when the sheet cannot be read back."""
    changes = {}
    if planned.amount is not None:
        changes["amount"] = planned.amount
    if planned.category is not None:
        changes["category"] = planned.category
    if planned.description is not None:
        changes["description"] = planned.description
    if planned.transaction_type is not None:
        changes["transaction_type"] = planned.transaction_type
    if planned.touch_payment:
        changes["payment_method"] = planned.payment_method or ""
        changes["payment_owner"] = planned.payment_owner or ""
        changes["payment_channel"] = planned.payment_channel or ""
    if not changes:
        return record
    return replace(record, **changes)


def _edited_card_usage(record, planned):
    changes = {}
    if planned.amount is not None:
        changes["amount"] = planned.amount
    if planned.description is not None:
        changes["description"] = planned.description
    if planned.touch_payment:
        changes["payment_method"] = planned.payment_method or ""
        changes["payment_owner"] = planned.payment_owner or ""
        changes["payment_channel"] = planned.payment_channel or ""
    if not changes:
        return record
    return replace(record, **changes)


def _usage_record_from_row(row: CardUsageRow) -> CardUsageRecord:
    stamp = row.timestamp
    return CardUsageRecord(
        row_number=0,
        entry_id=row.entry_id,
        timestamp=stamp.strftime("%H:%M:%S"),
        usage_date=stamp.strftime("%Y-%m-%d"),
        month=stamp.strftime("%Y-%m"),
        logged_by=row.logged_by,
        raw_input=row.raw_input,
        amount=row.amount,
        payment_method=row.payment_method,
        description=row.description,
        usage_type=row.usage_type,
        status=row.status,
        payment_owner=row.payment_owner,
        payment_channel=row.payment_channel,
        telegram_chat_id=str(row.telegram_chat_id),
        telegram_message_id=str(row.telegram_message_id),
        kept_category=row.kept_category,
        kept_input_type=row.kept_input_type,
    )


def _expense_record_from_row(row: ExpenseRow) -> ExpenseRecord:
    stamp = row.timestamp
    return ExpenseRecord(
        row_number=0,
        entry_id=row.entry_id,
        timestamp=stamp.strftime("%H:%M:%S"),
        expense_date=stamp.strftime("%Y-%m-%d"),
        month=stamp.strftime("%Y-%m"),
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
        telegram_message_id=str(row.telegram_message_id),
        telegram_chat_id=str(row.telegram_chat_id),
    )
_MAX_BODY_BYTES = 20_000
_PACKAGE_DIR = Path(__file__).resolve().parent
_STATIC = {
    "/dashboard.css": ("text/css; charset=utf-8", _PACKAGE_DIR / "dashboard.css"),
    "/dashboard.js": ("text/javascript; charset=utf-8", _PACKAGE_DIR / "dashboard.js"),
    "/": ("text/html; charset=utf-8", _PACKAGE_DIR / "dashboard_page.html"),
}


@dataclass
class DashboardContext:
    bot_token: str
    allowed_user_ids: set[int]
    label_for_user: Callable[[int], str | None]
    raw_sheet: str
    card_usage_sheet: str
    payment_methods_sheet: str
    card_limits_sheet: str
    sheets: object
    monthly_summary_sheet: str = "Monthly Summary"
    category_keywords_sheet: str = "Category Keywords"
    bot_state_sheet: str = "Bot State"
    household_order: tuple[str, ...] = ()
    today: Callable[[], date] | None = None


class DashboardApp:
    """Private page. Reading does not write. A finished row correction writes that row back. Delete writes only after confirm."""

    def __init__(self, context: DashboardContext):
        self.context = context
        self._username_lock = threading.Lock()
        self._sheet_lock = threading.Lock()
        self._expense_lock = threading.Lock()
        self._expense_bot = None
        self._expense_message_id = 0
        self._bot_username: str | None = None
        self._changes_missing_logged = False
        self.gmail_push = None
        self.read_mail = None
        self.email_service = None
        self._gmail_lock = threading.Lock()
        self._static = {
            path: (content_type, file_path.read_bytes())
            for path, (content_type, file_path) in _STATIC.items()
        }

    def attach_expense_bot(self, bot: object) -> None:
        with self._expense_lock:
            self._expense_bot = bot

    def set_bot_username(self, username: str) -> None:
        cleaned = username.strip().lstrip("@")
        with self._username_lock:
            self._bot_username = cleaned or None

    def bot_username(self) -> str | None:
        with self._username_lock:
            return self._bot_username

    def handle(self, method: str, target: str, headers: dict[str, str], body: bytes, *, secure: bool) -> tuple[int, list[tuple[str, str]], bytes]:
        normalized = {key.lower(): value for key, value in headers.items()}
        path, query = _split_target(target)
        if method == "GET" and path in self._static:
            content_type, payload = self._static[path]
            return 200, _page_headers(content_type), payload
        if method == "GET" and path == "/api/config":
            return _json(200, {"bot_username": self.bot_username()})
        if method == "GET" and path == "/api/session":
            return self._session_status(normalized)
        if method == "POST" and path == "/api/session/logout":
            return _json(200, {"ok": True}, [(_set_cookie(clear_session_cookie(secure=secure)))])
        if method == "POST" and path == "/api/session/webapp":
            return self._login_webapp(body, secure)
        if method == "POST" and path == "/api/session/widget":
            return self._login_widget(body, secure)
        if method == "GET" and path == "/api/dashboard":
            return self._dashboard(normalized, query)
        if method == "GET" and path == "/api/dashboard/eval-mail":
            return self._eval_mail(normalized, query)
        if method == "POST" and path == "/api/dashboard/eval-diagnosis":
            return self._eval_diagnosis(normalized, body)
        if method == "GET" and path == "/api/dashboard/changes":
            return self._changes(normalized, query)
        if method == "POST" and path == "/api/dashboard/edit":
            return self._edit(normalized, body)
        if method == "POST" and path == "/api/dashboard/delete":
            return self._delete(normalized, body)
        if method == "POST" and path == "/api/dashboard/expense":
            return self._expense(normalized, body)
        if path == "/gmail/push":
            with self._gmail_lock:
                handler = self.gmail_push
            if handler is None:
                return _json(503, {"ok": False})
            status, payload = handler(method, normalized, body)
            return _json(status, payload if isinstance(payload, dict) else {"ok": False})
        if method not in {"GET", "POST"}:
            return _json(405, {"ok": False, "error": "locked"})
        return _json(404, {"ok": False, "error": "locked"})

    def _expense(self, headers: dict[str, str], body: bytes) -> tuple[int, list[tuple[str, str]], bytes]:
        identity = self._identity_from_headers(headers)
        if identity is None or self.context.label_for_user(identity.user_id) is None:
            return _json(401, {"ok": False, "error": "locked"})
        payload = _json_object(body)
        if payload is None:
            return _json(400, {"ok": False, "error": "invalid"})
        has_text = "text" in payload
        has_callback = "callback" in payload
        if has_text == has_callback:
            return _json(400, {"ok": False, "error": "invalid"})
        with self._expense_lock:
            bot = self._expense_bot
            if bot is None:
                return _json(503, {"ok": False, "error": "unavailable"})
            self._expense_message_id += 1
            message_id = self._expense_message_id
            try:
                if has_text:
                    text = payload.get("text")
                    if not isinstance(text, str) or not text_is_sendable(text):
                        return _json(400, {"ok": False, "error": "invalid"})
                    if text_is_command(text):
                        replies = command_reply()
                    else:
                        replies = submit_text(bot, identity.user_id, text.strip(), message_id)
                else:
                    callback = payload.get("callback")
                    if not isinstance(callback, str):
                        return _json(400, {"ok": False, "error": "invalid"})
                    replies = submit_callback(bot, identity.user_id, callback, message_id)
            except Exception:
                LOGGER.exception("Dashboard expense did not finish.")
                return _json(500, {"ok": False, "error": "sheet"})
        return _json(200, {"ok": True, "replies": replies})

    def _session_status(self, headers: dict[str, str]) -> tuple[int, list[tuple[str, str]], bytes]:
        identity = self._identity_from_headers(headers)
        if identity is None:
            return _json(401, {"ok": False, "error": "locked"})
        label = self.context.label_for_user(identity.user_id)
        if label is None:
            return _json(401, {"ok": False, "error": "not_allowed"})
        return _json(200, {"ok": True, "label": label})

    def _login_webapp(self, body: bytes, secure: bool) -> tuple[int, list[tuple[str, str]], bytes]:
        payload = _json_object(body)
        if payload is None:
            return _json(401, {"ok": False, "error": "invalid"})
        init_data = payload.get("init_data")
        if not isinstance(init_data, str):
            return _json(401, {"ok": False, "error": "invalid"})
        result = verify_webapp_init_data(
            init_data,
            self.context.bot_token,
            now=_now(),
            allowed_user_ids=self.context.allowed_user_ids,
        )
        return self._login_result(result, secure)

    def _login_widget(self, body: bytes, secure: bool) -> tuple[int, list[tuple[str, str]], bytes]:
        payload = _json_object(body)
        if payload is None:
            return _json(401, {"ok": False, "error": "invalid"})
        result = verify_login_widget(
            payload,
            self.context.bot_token,
            now=_now(),
            allowed_user_ids=self.context.allowed_user_ids,
        )
        return self._login_result(result, secure)

    def _login_result(self, result: TelegramIdentity | AuthFailure, secure: bool) -> tuple[int, list[tuple[str, str]], bytes]:
        if isinstance(result, AuthFailure):
            return _json(401, {"ok": False, "error": result.reason})
        label = self.context.label_for_user(result.user_id)
        if label is None:
            return _json(401, {"ok": False, "error": "not_allowed"})
        token = issue_session_token(result.user_id, self.context.bot_token, now=_now())
        return _json(200, {"ok": True, "label": label}, [(_set_cookie(session_cookie(token, secure=secure)))])

    def _dashboard(self, headers: dict[str, str], query: dict[str, str]) -> tuple[int, list[tuple[str, str]], bytes]:
        identity = self._identity_from_headers(headers)
        if identity is None:
            return _json(401, {"ok": False, "error": "locked"})
        label = self.context.label_for_user(identity.user_id)
        if label is None:
            return _json(401, {"ok": False, "error": "not_allowed"})
        scope = query.get("scope", "both")
        if not recent_scope_allowed(scope, self._household_labels()):
            return _json(400, {"ok": False, "error": "scope"})
        cards_scope = query.get("cards", "mine")
        if not cards_scope_allowed(cards_scope, self._household_labels()):
            return _json(400, {"ok": False, "error": "cards"})
        cycle_offset = cycle_offset_from_value(query.get("cycle"))
        try:
            payload = self._read_sheet(
                label,
                scope,
                cards_scope,
                _missing_category_flag(query.get("missing")),
                cycle_offset,
            )
        except ValueError:
            return _json(400, {"ok": False, "error": "cards"})
        except Exception:
            LOGGER.exception("Dashboard could not read the Google Sheet. Nothing was changed.")
            return _json(500, {"ok": False, "error": "sheet"})
        return _json(200, payload)

    def _changes(self, headers: dict[str, str], query: dict[str, str]) -> tuple[int, list[tuple[str, str]], bytes]:
        """Same identity check as the dashboard. This wait never reads Google Sheets."""
        identity = self._identity_from_headers(headers)
        if identity is None:
            return _json(401, {"ok": False, "error": "locked"})
        if self.context.label_for_user(identity.user_id) is None:
            return _json(401, {"ok": False, "error": "not_allowed"})
        changes = getattr(self.context.sheets, "changes", None)
        if changes is None:
            if not self._changes_missing_logged:
                self._changes_missing_logged = True
                LOGGER.error("Dashboard change mark is missing. Open pages will stop watching.")
            return _json(503, {"ok": False, "error": "changes"})
        mark = changes.wait_past(query.get("since", ""))
        if mark is None:
            return _json(429, {"ok": False, "error": "busy"})
        return _json(200, {"ok": True, "mark": mark})

    def _edit(self, headers: dict[str, str], body: bytes) -> tuple[int, list[tuple[str, str]], bytes]:
        identity = self._identity_from_headers(headers)
        if identity is None:
            return _json(401, {"ok": False, "error": "locked"})
        label = self.context.label_for_user(identity.user_id)
        if label is None:
            return _json(401, {"ok": False, "error": "not_allowed"})
        payload = _json_object(body)
        if payload is None:
            return _json(400, {"ok": False, "error": "invalid"})
        entry_id = payload.get("id")
        source = payload.get("source")
        field = payload.get("field")
        value = payload.get("value")
        owner = payload.get("owner")
        scope = payload.get("scope", "both")
        cards_scope = payload.get("cards", "mine")
        missing_category = _missing_category_flag(payload.get("missing"))
        if not isinstance(entry_id, str) or not entry_id.strip() or len(entry_id) > 40:
            return _json(400, {"ok": False, "error": "invalid"})
        if source not in {"expense", "card_usage"} or field not in {"category", "amount", "card", "channel", "claim", "title"}:
            return _json(400, {"ok": False, "error": "invalid"})
        if field == "claim" and value not in {"claim", "expense"}:
            return _json(400, {"ok": False, "error": "invalid"})
        if not isinstance(value, str) or not isinstance(scope, str) or not isinstance(cards_scope, str):
            return _json(400, {"ok": False, "error": "invalid"})
        if owner is not None and not isinstance(owner, str):
            return _json(400, {"ok": False, "error": "invalid"})
        if not recent_scope_allowed(scope, self._household_labels()) or not cards_scope_allowed(cards_scope, self._household_labels()):
            return _json(400, {"ok": False, "error": "scope"})
        cycle_offset = cycle_offset_from_value(payload.get("cycle"))
        confirm_double = payload.get("confirm_double") is True
        try:
            result = self._write_edit(
                label,
                entry_id.strip(),
                source,
                field,
                value,
                owner.strip() if isinstance(owner, str) and owner.strip() else None,
                scope,
                cards_scope,
                missing_category,
                cycle_offset,
                confirm_double,
            )
        except ValueError:
            return _json(400, {"ok": False, "error": "cards"})
        except Exception:
            LOGGER.exception("Dashboard could not update the Google Sheet.")
            return _json(500, {"ok": False, "error": "sheet", "message": "I could not update the Google Sheet just now. Try again in a moment."})
        if result is None:
            return _json(404, {"ok": False, "error": "not_found", "message": "I could not find that row."})
        status, body_payload = result
        if not body_payload.get("ok"):
            return _json(status, body_payload)
        return _json(200, body_payload)

    def _write_edit(
        self,
        label: str,
        entry_id: str,
        source: str,
        field: str,
        value: str,
        owner: str | None,
        scope: str,
        cards_scope: str,
        missing_category: bool = False,
        cycle_offset: int = 0,
        confirm_double: bool = False,
    ) -> tuple[int, dict] | None:
        with self._sheet_lock:
            records = self.context.sheets.get_expense_records(self.context.raw_sheet)
            card_usage = self.context.sheets.get_card_usage_records(self.context.card_usage_sheet)
            payment_config = None
            try:
                payment_config = self.context.sheets.get_payment_config(
                    self.context.payment_methods_sheet,
                    self.context.card_limits_sheet,
                )
            except (RuntimeError, ValueError):
                LOGGER.warning("Dashboard could not read payment setup.")
            if source == "expense":
                record = next((item for item in reversed(records) if item.entry_id.lower() == entry_id.lower()), None)
                if record is None:
                    return None
                kind = expense_kind(record.transaction_type, record.input_type)
                current_method = "" if kind == "income" else record.payment_method
                current_owner = "" if kind == "income" else (record.payment_owner or record.logged_by)
                current_channel = "" if kind == "income" else record.payment_channel
                current_amount = record.amount
                current_category = record.category
                current_date = record.expense_date
                row_number = record.row_number
            else:
                record = next((item for item in reversed(card_usage) if item.entry_id.lower() == entry_id.lower()), None)
                if record is None:
                    return None
                kind = "card_only"
                current_method = record.payment_method
                current_owner = record.payment_owner or record.logged_by
                current_channel = record.payment_channel
                current_amount = record.amount
                current_category = ""
                current_date = record.usage_date
                row_number = record.row_number
            if field == "claim":
                return self._move_claim(
                    label,
                    value,
                    scope,
                    cards_scope,
                    missing_category,
                    records,
                    card_usage,
                    payment_config,
                    record,
                    kind,
                    cycle_offset,
                )
            if field in {"card", "channel"} and payment_config is None:
                return 400, {
                    "ok": False,
                    "error": "sheet",
                    "message": "I could not read the card list just now. Nothing was changed.",
                }
            planned = plan_edit(
                kind=kind,
                field=field,
                value=value,
                owner=owner,
                current_method=current_method,
                current_owner=current_owner,
                current_channel=current_channel,
                payment_config=payment_config,
                allow_fixed_category=kind == "expense",
            )
            if not planned.ok:
                return 400, {"ok": False, "error": planned.error, "message": planned.message}
            if (
                source == "expense"
                and planned.category
                and is_fixed_category(planned.category)
                and not confirm_double
                and fixed_confirmation_in_month(records, planned.category, current_date, entry_id)
            ):
                return 409, {
                    "ok": False,
                    "error": "fixed_double",
                    "message": fixed_double_count_message(planned.category),
                }
            title_only = (
                planned.description is not None
                and planned.amount is None
                and planned.category is None
                and planned.transaction_type is None
                and not planned.touch_payment
            )
            if source == "expense":
                self.context.sheets.update_expense_record(
                    self.context.raw_sheet,
                    row_number,
                    amount=planned.amount,
                    category=planned.category,
                    description=planned.description,
                    transaction_type=planned.transaction_type,
                    payment_method=planned.payment_method if planned.touch_payment else None,
                    payment_owner=planned.payment_owner if planned.touch_payment else None,
                    payment_channel=planned.payment_channel if planned.touch_payment else None,
                )
                mark_after_write = _sheet_change_mark(self.context.sheets)
                if planned.category is not None and not is_fixed_category(planned.category):
                    apply_email_shop_correction(
                        self.context.sheets,
                        self.context.category_keywords_sheet,
                        record,
                        planned.category,
                        records,
                    )
                if planned.category is not None:
                    remember_category_choice(self.context.sheets, record.entry_id, planned.category)
                if not title_only:
                    try:
                        self._refresh_monthly_summary(timeout_seconds=CATEGORY_SHEET_READ_TIMEOUT_SECONDS)
                    except Exception:
                        LOGGER.exception("Monthly summary was not rewritten. The row is already saved.")
            else:
                self.context.sheets.update_card_usage_record(
                    self.context.card_usage_sheet,
                    row_number,
                    amount=planned.amount,
                    description=planned.description,
                    payment_method=planned.payment_method if planned.touch_payment else None,
                    payment_owner=planned.payment_owner if planned.touch_payment else None,
                    payment_channel=planned.payment_channel if planned.touch_payment else None,
                )
                mark_after_write = _sheet_change_mark(self.context.sheets)
            saved = format_saved_row(
                amount=planned.amount if planned.amount is not None else current_amount,
                category=planned.category if planned.category is not None else current_category,
                expense_date=current_date,
                entry_id=entry_id,
                kind=kind,
                payment_method=planned.payment_method if planned.touch_payment else current_method,
                payment_owner=planned.payment_owner if planned.touch_payment else current_owner,
                payment_channel=planned.payment_channel if planned.touch_payment else current_channel,
                showed_payment=planned.touch_payment,
                title=planned.description,
            )
            try:
                dashboard = self._read_sheet_unlocked(label, scope, cards_scope, missing_category, cycle_offset)
            except ValueError:
                raise
            except Exception:
                LOGGER.exception("The row is already saved. The page could not be reloaded from the sheet.")
                if source == "expense":
                    records = [
                        _edited_expense(item, planned) if item.row_number == row_number else item
                        for item in records
                    ]
                else:
                    card_usage = [
                        _edited_card_usage(item, planned) if item.row_number == row_number else item
                        for item in card_usage
                    ]
                today = self.context.today() if self.context.today is not None else datetime.now(SINGAPORE_TZ).date()
                dashboard = build_dashboard_payload(
                    viewer_label=label,
                    scope=scope,
                    records=records,
                    card_usage=card_usage,
                    payment_config=payment_config,
                    today=today,
                    cards_scope=cards_scope,
                    household_labels=self._household_labels(),
                    missing_category=missing_category,
                    cycle_offset=cycle_offset,
                )
                if mark_after_write is not None:
                    dashboard["change_mark"] = mark_after_write
        dashboard["ok"] = True
        dashboard["message"] = saved
        return 200, dashboard

    def _move_claim(
        self,
        label: str,
        direction: str,
        scope: str,
        cards_scope: str,
        missing_category: bool,
        records: list,
        card_usage: list,
        payment_config,
        record,
        kind: str,
        cycle_offset: int = 0,
    ) -> tuple[int, dict]:
        """Move one purchase between Raw Expenses and Card Usage.

        The new row is written first. The old row is removed only after that
        write succeeds. If the removal fails, the new row is removed again and
        the reply does not say the purchase moved.
        """
        entry_id = record.entry_id
        planned = plan_claim(
            kind=kind,
            direction=direction,
            payment_method=record.payment_method,
            payment_owner=record.payment_owner,
            logged_by=record.logged_by,
            payment_config=payment_config,
        )
        if not planned.ok:
            return 400, {"ok": False, "error": planned.error, "message": planned.message}

        if direction == "claim":
            if not isinstance(record, ExpenseRecord):
                return 400, {"ok": False, "error": "invalid", "message": "That change does not apply to this row."}
            if any(item.entry_id.lower() == entry_id.lower() for item in card_usage):
                return 400, {
                    "ok": False,
                    "error": "invalid",
                    "message": "That purchase is already on the card list. Nothing was changed.",
                }
            try:
                destination = card_usage_from_expense(
                    record,
                    card_name=planned.card_name,
                    card_owner=planned.card_owner,
                )
            except ValueError:
                return 400, {
                    "ok": False,
                    "error": "invalid",
                    "message": "I could not read that purchase date. Nothing was changed.",
                }
            inserted, removed = self._insert_then_delete(
                self.context.card_usage_sheet,
                destination,
                self.context.raw_sheet,
                entry_id,
                to_card_usage=True,
            )
            if not inserted or not removed:
                return self._claim_failure(inserted, removed, entry_id, to_card_usage=True)
            kept_category = record.category
            fallback_records = [item for item in records if item.entry_id.lower() != entry_id.lower()]
            fallback_usage = [item for item in card_usage if item.entry_id.lower() != entry_id.lower()]
            fallback_usage.append(_usage_record_from_row(destination))
        else:
            if not isinstance(record, CardUsageRecord):
                return 400, {"ok": False, "error": "invalid", "message": "That change does not apply to this row."}
            if any(item.entry_id.lower() == entry_id.lower() for item in records):
                return 400, {
                    "ok": False,
                    "error": "invalid",
                    "message": "That purchase is already a household expense. Nothing was changed.",
                }
            try:
                destination = expense_from_card_usage(
                    record,
                    card_name=planned.card_name,
                    card_owner=planned.card_owner,
                )
            except ValueError:
                return 400, {
                    "ok": False,
                    "error": "invalid",
                    "message": "I could not read that purchase date. Nothing was changed.",
                }
            inserted, removed = self._insert_then_delete(
                self.context.raw_sheet,
                destination,
                self.context.card_usage_sheet,
                entry_id,
                to_card_usage=False,
            )
            if not inserted or not removed:
                return self._claim_failure(inserted, removed, entry_id, to_card_usage=False)
            kept_category = record.kept_category
            fallback_usage = [item for item in card_usage if item.entry_id.lower() != entry_id.lower()]
            fallback_records = [item for item in records if item.entry_id.lower() != entry_id.lower()]
            fallback_records.append(_expense_record_from_row(destination))

        try:
            self._refresh_monthly_summary(timeout_seconds=CATEGORY_SHEET_READ_TIMEOUT_SECONDS)
        except Exception:
            LOGGER.exception("Monthly summary was not rewritten. The purchase is already moved.")
        saved = claim_success_message(
            direction=direction,
            amount=record.amount,
            card_name=planned.card_name,
            category=kept_category,
            entry_id=entry_id,
        )
        try:
            dashboard = self._read_sheet_unlocked(label, scope, cards_scope, missing_category, cycle_offset)
        except ValueError:
            raise
        except Exception:
            LOGGER.exception("The purchase is already moved. The page could not be reloaded from the sheet.")
            today = self.context.today() if self.context.today is not None else datetime.now(SINGAPORE_TZ).date()
            dashboard = build_dashboard_payload(
                viewer_label=label,
                scope=scope,
                records=fallback_records,
                card_usage=fallback_usage,
                payment_config=payment_config,
                today=today,
                cards_scope=cards_scope,
                household_labels=self._household_labels(),
                missing_category=missing_category,
                cycle_offset=cycle_offset,
            )
            mark_after_write = _sheet_change_mark(self.context.sheets)
            if mark_after_write is not None:
                dashboard["change_mark"] = mark_after_write
        dashboard["ok"] = True
        dashboard["message"] = saved
        return 200, dashboard

    def _insert_then_delete(
        self,
        insert_sheet: str,
        row,
        delete_sheet: str,
        entry_id: str,
        *,
        to_card_usage: bool,
    ) -> tuple[bool, bool]:
        try:
            if to_card_usage:
                self.context.sheets.append_card_usage(insert_sheet, row)
            else:
                self.context.sheets.append_expense(insert_sheet, row)
        except Exception:
            LOGGER.exception("Dashboard could not add the moved purchase. The original row was left in place.")
            return False, False
        try:
            removed = bool(self.context.sheets.delete_entry_by_id(delete_sheet, entry_id))
        except Exception:
            LOGGER.exception("Dashboard could not remove the original purchase after adding it on the other tab.")
            return True, False
        return True, removed

    def _claim_failure(self, inserted: bool, removed: bool, entry_id: str, *, to_card_usage: bool) -> tuple[int, dict]:
        if inserted and not removed:
            undo_sheet = self.context.card_usage_sheet if to_card_usage else self.context.raw_sheet
            undone = self._undo_inserted_row(undo_sheet, entry_id)
        else:
            undone = not inserted
        if to_card_usage:
            message = (
                "I could not move that purchase. It is still a household expense."
                if undone
                else "I could not finish moving that purchase. It was not marked as a claim."
            )
        else:
            message = (
                "I could not move that purchase. It is still card-only."
                if undone
                else "I could not finish moving that purchase. It was not marked as an expense."
            )
        return 500, {"ok": False, "error": "sheet", "message": message}

    def _undo_inserted_row(self, sheet_name: str, entry_id: str) -> bool:
        try:
            return bool(self.context.sheets.delete_entry_by_id(sheet_name, entry_id))
        except Exception:
            LOGGER.exception("Could not remove the row just added after the move failed.")
            return False

    def _delete(self, headers: dict[str, str], body: bytes) -> tuple[int, list[tuple[str, str]], bytes]:
        identity = self._identity_from_headers(headers)
        if identity is None:
            return _json(401, {"ok": False, "error": "locked"})
        label = self.context.label_for_user(identity.user_id)
        if label is None:
            return _json(401, {"ok": False, "error": "not_allowed"})
        payload = _json_object(body)
        if payload is None:
            return _json(400, {"ok": False, "error": "invalid"})
        if payload.get("confirm") is not True:
            return _json(400, {
                "ok": False,
                "error": "confirm",
                "message": "Nothing was deleted. Confirm in the popup first.",
            })
        entry_id = payload.get("id")
        source = payload.get("source")
        scope = payload.get("scope", "both")
        cards_scope = payload.get("cards", "mine")
        missing_category = _missing_category_flag(payload.get("missing"))
        if not isinstance(entry_id, str) or not entry_id.strip() or len(entry_id) > 40:
            return _json(400, {"ok": False, "error": "invalid"})
        if source not in {"expense", "card_usage"}:
            return _json(400, {"ok": False, "error": "invalid"})
        if not isinstance(scope, str) or not isinstance(cards_scope, str):
            return _json(400, {"ok": False, "error": "invalid"})
        if not recent_scope_allowed(scope, self._household_labels()) or not cards_scope_allowed(cards_scope, self._household_labels()):
            return _json(400, {"ok": False, "error": "scope"})
        cycle_offset = cycle_offset_from_value(payload.get("cycle"))
        try:
            result = self._write_delete(
                label,
                entry_id.strip(),
                source,
                scope,
                cards_scope,
                missing_category,
                cycle_offset,
            )
        except ValueError:
            return _json(400, {"ok": False, "error": "cards"})
        except Exception:
            LOGGER.exception("Dashboard could not delete the Google Sheet row.")
            return _json(500, {
                "ok": False,
                "error": "sheet",
                "message": "I could not delete that row just now. It is still there.",
            })
        if result is None:
            return _json(404, {"ok": False, "error": "not_found", "message": "I could not find that row."})
        status, body_payload = result
        return _json(status, body_payload)

    def _write_delete(
        self,
        label: str,
        entry_id: str,
        source: str,
        scope: str,
        cards_scope: str,
        missing_category: bool = False,
        cycle_offset: int = 0,
    ) -> tuple[int, dict] | None:
        with self._sheet_lock:
            if source == "expense":
                records = self.context.sheets.get_expense_records(self.context.raw_sheet)
                record = next((item for item in reversed(records) if item.entry_id.lower() == entry_id.lower()), None)
                if record is None:
                    return None
                deleted = self.context.sheets.delete_entry_by_id(self.context.raw_sheet, record.entry_id)
                if not deleted:
                    return None
                self._refresh_monthly_summary()
            else:
                card_usage = self.context.sheets.get_card_usage_records(self.context.card_usage_sheet)
                record = next((item for item in reversed(card_usage) if item.entry_id.lower() == entry_id.lower()), None)
                if record is None:
                    return None
                deleted = self.context.sheets.delete_entry_by_id(self.context.card_usage_sheet, record.entry_id)
                if not deleted:
                    return None
            dashboard = self._read_sheet_unlocked(label, scope, cards_scope, missing_category, cycle_offset)
        dashboard["ok"] = True
        dashboard["message"] = "Deleted that row."
        return 200, dashboard

    def _refresh_monthly_summary(self, *, timeout_seconds: float | None = None) -> None:
        records = self.context.sheets.get_expense_records(
            self.context.raw_sheet,
            timeout_seconds=timeout_seconds,
        )
        table = build_monthly_summary_table(records)
        self.context.sheets.update_monthly_summary(
            self.context.monthly_summary_sheet,
            table,
            timeout_seconds=timeout_seconds,
        )

    def _read_sheet(
        self,
        label: str,
        scope: str,
        cards_scope: str = "mine",
        missing_category: bool = False,
        cycle_offset: int = 0,
    ) -> dict:
        with self._sheet_lock:
            return self._read_sheet_unlocked(label, scope, cards_scope, missing_category, cycle_offset)

    def _read_sheet_unlocked(
        self,
        label: str,
        scope: str,
        cards_scope: str,
        missing_category: bool = False,
        cycle_offset: int = 0,
    ) -> dict:
        change_mark = _sheet_change_mark(self.context.sheets)
        records = self.context.sheets.get_expense_records(self.context.raw_sheet)
        card_usage = self.context.sheets.get_card_usage_records(self.context.card_usage_sheet)
        payment_config = None
        cards_error = None
        try:
            payment_config = self.context.sheets.get_payment_config(
                self.context.payment_methods_sheet,
                self.context.card_limits_sheet,
            )
        except (RuntimeError, ValueError):
            LOGGER.warning("Dashboard could not read payment setup. Other sections are still shown.")
            cards_error = "Card setup could not be read. Nothing was changed."
        today = self.context.today() if self.context.today is not None else datetime.now(SINGAPORE_TZ).date()
        state_rows = self._state_rows()
        payload = build_dashboard_payload(
            viewer_label=label,
            scope=scope,
            records=records,
            card_usage=card_usage,
            payment_config=payment_config,
            today=today,
            cards_error=cards_error,
            cards_scope=cards_scope,
            household_labels=self._household_labels(),
            missing_category=missing_category,
            message_marks=marks_from_state_rows(state_rows),
            eval_rows=self._eval_rows(),
            cycle_offset=cycle_offset,
        )
        self._attach_diagnoses(payload, state_rows)
        if change_mark is not None:
            payload["change_mark"] = change_mark
        return payload

    def _eval_mail(self, headers: dict[str, str], query: dict[str, str]) -> tuple[int, list[tuple[str, str]], bytes]:
        """One failed mail, read when that row is opened. A miss does not blank the Eval tab."""
        identity = self._identity_from_headers(headers)
        if identity is None:
            return _json(401, {"ok": False, "error": "locked"})
        if self.context.label_for_user(identity.user_id) is None:
            return _json(401, {"ok": False, "error": "not_allowed"})
        message_id = query.get("id", "")
        if not valid_message_id(message_id):
            return _json(200, {"ok": False, "message": "I could not read that mail."})
        try:
            allowed = message_id in failed_message_ids(self._eval_rows())
        except Exception:
            LOGGER.warning("Dashboard could not check Eval Log for one mail. The rest of Eval is unchanged.")
            return _json(200, {"ok": False, "message": "I could not read that mail."})
        if not allowed:
            return _json(200, {"ok": False, "message": "I could not read that mail."})
        service = self.email_service
        if service is not None and hasattr(service, "open_unlogged"):
            try:
                opened = service.open_unlogged(message_id)
            except Exception:
                LOGGER.exception("Dashboard could not read that one mail. The rest of Eval is unchanged.")
                return _json(200, {"ok": False, "message": "I could not read that mail."})
            if not isinstance(opened, dict) or not opened.get("ok"):
                message = opened.get("message") if isinstance(opened, dict) else ""
                return _json(200, {"ok": False, "message": message or "I could not read that mail."})
            return _json(200, opened)
        reader = self.read_mail
        if reader is None:
            return _json(200, {"ok": False, "message": "I could not read that mail."})
        try:
            body = reader(message_id)
        except Exception:
            LOGGER.exception("Dashboard could not read that one mail. The rest of Eval is unchanged.")
            return _json(200, {"ok": False, "message": "I could not read that mail."})
        return _json(200, {"ok": True, "body": limit_mail_text(str(body or ""))})

    def _eval_diagnosis(self, headers: dict[str, str], body: bytes) -> tuple[int, list[tuple[str, str]], bytes]:
        identity = self._identity_from_headers(headers)
        if identity is None:
            return _json(401, {"ok": False, "error": "locked"})
        label = self.context.label_for_user(identity.user_id)
        if label is None:
            return _json(401, {"ok": False, "error": "not_allowed"})
        payload = _json_object(body)
        if payload is None:
            return _json(400, {"ok": False, "error": "invalid"})
        message_id = payload.get("id")
        action = payload.get("action")
        if not isinstance(message_id, str) or action not in {"approve", "dismiss"}:
            return _json(400, {"ok": False, "error": "invalid"})
        service = self.email_service
        if service is None:
            return _json(200, {"ok": False, "message": "I could not update that mail. I did not log it."})
        try:
            if action == "approve":
                result = service.approve_diagnosis(message_id)
            else:
                result = service.dismiss_diagnosis(message_id)
        except Exception:
            LOGGER.exception("Dashboard could not update that mail diagnosis.")
            return _json(200, {"ok": False, "message": "I could not update that mail. I did not log it."})
        if not getattr(result, "ok", False):
            return _json(200, {"ok": False, "message": getattr(result, "message", "") or "I did not log this mail."})
        scope = payload.get("scope", "both")
        cards_scope = payload.get("cards", "mine")
        if not isinstance(scope, str) or not isinstance(cards_scope, str):
            return _json(200, {"ok": True, "message": result.message})
        if not recent_scope_allowed(scope, self._household_labels()) or not cards_scope_allowed(cards_scope, self._household_labels()):
            return _json(200, {"ok": True, "message": result.message})
        try:
            dashboard = self._read_sheet(label, scope, cards_scope, _missing_category_flag(payload.get("missing")))
        except Exception:
            LOGGER.exception("The mail was updated, but the dashboard could not be read again.")
            return _json(200, {"ok": True, "message": result.message})
        dashboard["ok"] = True
        dashboard["message"] = result.message
        return _json(200, dashboard)

    def _attach_diagnoses(self, payload: dict, rows: list[list[str]]) -> None:
        by_message = diagnoses_by_message(rows)
        emails = payload.get("agent_eval", {}).get("emails")
        if not isinstance(emails, list):
            return
        for email in emails:
            if not isinstance(email, dict):
                continue
            found = by_message.get(str(email.get("message_id") or ""))
            if found:
                email["diagnosis"] = found

    def _eval_rows(self) -> list[list[str]]:
        sheets = self.context.sheets
        # Prefer the corrector. It reads the same tab and rewrites only an old
        # reversal whose charge was removed. A sheet without that method keeps
        # the plain read.
        reader = getattr(sheets, "mark_handled_reversals", None)
        if reader is None:
            reader = getattr(sheets, "get_eval_log_rows", None)
        if reader is None:
            return []
        try:
            rows = reader()
        except Exception:
            LOGGER.warning("Dashboard could not read Eval Log. The other numbers are still shown.")
            return []
        if not isinstance(rows, list):
            return []
        return rows

    def _state_rows(self) -> list[list[str]]:
        reader = getattr(self.context.sheets, "get_state_rows", None)
        if reader is None:
            return []
        try:
            rows = reader(self.context.bot_state_sheet)
        except Exception:
            LOGGER.warning("Dashboard could not read Bot State. Rows are shown without a status dot.")
            return []
        if not isinstance(rows, list):
            return []
        return rows

    def _household_labels(self) -> tuple[str, ...]:
        ordered = named_household_labels(self.context.household_order)
        if ordered:
            return ordered
        labels: list[str] = []
        for user_id in sorted(self.context.allowed_user_ids):
            label = self.context.label_for_user(user_id)
            if label and label not in labels:
                labels.append(label)
        return tuple(labels)

    def _identity_from_headers(self, headers: dict[str, str]) -> TelegramIdentity | None:
        init_data = headers.get("x-telegram-init-data", "").strip()
        if init_data:
            result = verify_webapp_init_data(
                init_data,
                self.context.bot_token,
                now=_now(),
                allowed_user_ids=self.context.allowed_user_ids,
            )
            if isinstance(result, TelegramIdentity):
                return result
        token = read_cookie(headers.get("cookie"))
        if not token:
            return None
        result = read_session_token(
            token,
            self.context.bot_token,
            now=_now(),
            allowed_user_ids=self.context.allowed_user_ids,
        )
        if isinstance(result, TelegramIdentity):
            return result
        return None


class DashboardHTTPServer(ThreadingHTTPServer):
    def __init__(self, host: str, port: int, app: DashboardApp):
        self.dashboard_app = app
        super().__init__((host, port), _DashboardHandler)


class _DashboardHandler(BaseHTTPRequestHandler):
    server: DashboardHTTPServer

    def do_GET(self) -> None:
        self._dispatch()

    def do_POST(self) -> None:
        self._dispatch()

    def log_message(self, format: str, *args) -> None:
        return

    def _dispatch(self) -> None:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length < 0 or length > _MAX_BODY_BYTES:
            status, headers, payload = _json(401, {"ok": False, "error": "invalid"})
            self._send(status, headers, payload)
            return
        body = self.rfile.read(length) if length else b""
        secure = _request_is_https(self.headers)
        status, headers, payload = self.server.dashboard_app.handle(
            self.command,
            self.path,
            {key: value for key, value in self.headers.items()},
            body,
            secure=secure,
        )
        self._send(status, headers, payload)

    def _send(self, status: int, headers: list[tuple[str, str]], payload: bytes) -> None:
        self.send_response(status)
        for key, value in headers:
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def context_from_settings(settings, sheets) -> DashboardContext:
    return DashboardContext(
        bot_token=settings.telegram_bot_token,
        allowed_user_ids=set(settings.me_telegram_ids) | set(settings.wife_telegram_ids),
        label_for_user=settings.label_for_user,
        raw_sheet=settings.raw_expenses_sheet,
        card_usage_sheet=settings.card_usage_sheet,
        payment_methods_sheet=settings.payment_methods_sheet,
        card_limits_sheet=settings.card_limits_sheet,
        sheets=sheets,
        monthly_summary_sheet=settings.monthly_summary_sheet,
        category_keywords_sheet=settings.category_keywords_sheet,
        bot_state_sheet=getattr(settings, "bot_state_sheet", "Bot State"),
        household_order=(getattr(settings, "me_label", ""), getattr(settings, "wife_label", "")),
    )


def start_dashboard_server(
    settings,
    sheets,
    *,
    host: str = "0.0.0.0",
    port: int | None = None,
    gmail_push=None,
    read_mail=None,
) -> DashboardHTTPServer | None:
    if port is None:
        raw_port = os.getenv("PORT", "8080").strip() or "8080"
        try:
            port = int(raw_port)
        except ValueError:
            LOGGER.warning("PORT is not a number. The dashboard page did not start. Telegram chat is unchanged.")
            return None
    app = DashboardApp(context_from_settings(settings, sheets))
    app.gmail_push = gmail_push
    app.read_mail = read_mail
    try:
        server = DashboardHTTPServer(host, port, app)
    except OSError:
        LOGGER.exception("The dashboard page could not listen for visitors. Telegram chat is unchanged.")
        return None
    thread = threading.Thread(target=server.serve_forever, name="dashboard-http", daemon=True)
    thread.start()
    LOGGER.info("Dashboard page is listening on port %s.", server.server_address[1])
    return server


def _sheet_change_mark(sheets: object) -> str | None:
    changes = getattr(sheets, "changes", None)
    if changes is None:
        return None
    mark = changes.mark()
    if not isinstance(mark, str) or not mark:
        return None
    return mark


def _missing_category_flag(value: object) -> bool:
    """The Recent control asks for rows whose category cell is blank."""
    return value is True or value == "1"


def _now() -> int:
    return int(datetime.now(tz=SINGAPORE_TZ).timestamp())


def _request_is_https(headers) -> bool:
    forwarded = headers.get("X-Forwarded-Proto", "")
    return forwarded.split(",")[0].strip().lower() == "https"


def cycle_offset_from_value(value: object) -> int:
    """Current cycle is 0. Previous cycle is -1. Anything else stays on the current cycle."""
    if isinstance(value, str) and value in {"0", "-1"}:
        return int(value)
    if isinstance(value, int) and not isinstance(value, bool) and value in {0, -1}:
        return value
    return 0


def _split_target(target: str) -> tuple[str, dict[str, str]]:
    parts = urlsplit(target)
    query = {key: values[-1] for key, values in parse_qs(parts.query, keep_blank_values=True).items()}
    path = parts.path or "/"
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")
    return path, query


def _json_object(body: bytes) -> dict | None:
    if len(body) > _MAX_BODY_BYTES:
        return None
    try:
        payload = json.loads(body.decode())
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    return payload


def _json(status: int, payload: dict, extra: list[tuple[str, str]] | None = None) -> tuple[int, list[tuple[str, str]], bytes]:
    headers = _page_headers("application/json; charset=utf-8")
    if extra:
        headers.extend(extra)
    return status, headers, json.dumps(payload).encode()


def _page_headers(content_type: str) -> list[tuple[str, str]]:
    return [
        ("Content-Type", content_type),
        ("Cache-Control", "no-store"),
        ("X-Robots-Tag", "noindex"),
        ("Referrer-Policy", "no-referrer"),
        ("X-Content-Type-Options", "nosniff"),
    ]


def _set_cookie(value: str) -> tuple[str, str]:
    return ("Set-Cookie", value)
