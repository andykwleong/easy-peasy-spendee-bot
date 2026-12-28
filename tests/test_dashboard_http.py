from __future__ import annotations

import hashlib
import hmac
import json
import threading
import time
import unittest
from unittest.mock import patch
from dataclasses import replace
from datetime import date
from decimal import Decimal
from http.client import HTTPConnection
from urllib.parse import urlencode

from telegram.error import TelegramError

from getrichbot.cards import CardLimit, CardLimitUsage, parse_payment_config
from getrichbot.sheet_changes import SheetChanges
from getrichbot.sheets import SheetsClient
from getrichbot.dashboard_auth import issue_session_token
from getrichbot.dashboard_bot import _DASHBOARD_REPLY_TEXT, configure_dashboard_menu, dashboard_prompt, reply_with_dashboard
from getrichbot.dashboard_http import (
    DashboardApp,
    DashboardContext,
    DashboardHTTPServer,
    _expense_record_from_row,
    _usage_record_from_row,
)
from getrichbot.models import CardUsageRecord
from getrichbot.models import ExpenseRecord

TOKEN = "test-bot-token"
NOW = int(time.time())


def sign_webapp(user_id: int, token: str = TOKEN, auth_date: int = NOW) -> str:
    user = json.dumps({"id": user_id, "first_name": "Alex"}, separators=(",", ":"))
    fields = {"auth_date": str(auth_date), "user": user}
    data_check = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    digest = hmac.new(secret, data_check.encode(), hashlib.sha256).hexdigest()
    return urlencode({**fields, "hash": digest})


def sign_widget(user_id: int, auth_date: int = NOW, first_name: str = "Alex") -> dict:
    fields = {"auth_date": str(auth_date), "first_name": first_name, "id": str(user_id)}
    data_check = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
    secret = hashlib.sha256(TOKEN.encode()).digest()
    digest = hmac.new(secret, data_check.encode(), hashlib.sha256).hexdigest()
    return {"auth_date": auth_date, "first_name": first_name, "id": user_id, "hash": digest}


class FakeSheets:
    def __init__(self):
        self.calls: list[str] = []
        self.records = [
            ExpenseRecord(
                row_number=2,
                entry_id="aa1001",
                timestamp="12:00:00",
                expense_date="2026-09-20",
                month="2026-09",
                logged_by="Alex",
                raw_input="sample",
                amount=Decimal("18.50"),
                category="Food",
                description="Sample cafe",
                input_type="text",
                status="Confirmed",
                transaction_type="Expense",
                payment_method="Sample Visa",
                payment_owner="Alex",
            )
        ]
        self.usage = []
        self.config = parse_payment_config(
            [
                ["Payment Method", "Owner", "Type", "Cycle Type", "Cycle Start Day", "Active"],
                ["Sample Visa", "Alex", "Credit Card", "Calendar", "1", "TRUE"],
            ],
            [
                ["Payment Method", "Owner", "Category", "Limit Amount", "Active"],
                ["Sample Visa", "Alex", "All", "100", "TRUE"],
            ],
        )

    def get_expense_records(self, sheet_name, timeout_seconds=None):
        self.calls.append("get_expense_records")
        return list(self.records)

    def get_card_usage_records(self, sheet_name):
        self.calls.append("get_card_usage_records")
        return list(self.usage)

    def get_payment_config(self, payment_methods_sheet, card_limits_sheet):
        self.calls.append("get_payment_config")
        if getattr(self, "payment_error", None):
            raise ValueError(self.payment_error)
        return self.config

    def append_expense(self, *args, **kwargs):
        raise AssertionError("dashboard must not write")

    def update_expense_record(self, *args, **kwargs):
        raise AssertionError("dashboard must not write")

    def delete_entry_by_id(self, *args, **kwargs):
        raise AssertionError("dashboard must not write")


class EditableSheets(FakeSheets):
    def __init__(self):
        super().__init__()
        self.writes = []
        self.deletes = []
        self.keywords = []
        self.appends = []
        self.block_delete = set()
        self.fail_appends = set()
        self.config = parse_payment_config(
            [
                ["Payment Method", "Owner", "Type", "Cycle Type", "Cycle Start Day", "Active"],
                ["Sample Visa", "Alex", "Credit Card", "Calendar", "1", "TRUE"],
                ["Sample Mastercard", "Sam", "Credit Card", "Calendar", "1", "TRUE"],
            ],
            [
                ["Payment Method", "Owner", "Category", "Payment Channel", "Limit Amount", "Active"],
                ["Sample Visa", "Alex", "All", "All", "100", "TRUE"],
                ["Sample Mastercard", "Sam", "All", "PayWave", "200", "TRUE"],
            ],
        )

    def update_expense_record(self, sheet_name, row_number, **kwargs):
        self.writes.append(("expense", row_number, kwargs))
        updated = []
        for record in self.records:
            if record.row_number == row_number:
                changes = {key: value for key, value in kwargs.items() if value is not None and key in record.__dataclass_fields__}
                record = replace(record, **changes)
            updated.append(record)
        self.records = updated

    def upsert_category_keyword(self, sheet_name, keyword, category):
        self.keywords.append((sheet_name, keyword, category))

    def update_card_usage_record(self, sheet_name, row_number, **kwargs):
        self.writes.append(("card_usage", row_number, kwargs))
        updated = []
        for record in self.usage:
            if record.row_number == row_number:
                changes = {
                    key: value
                    for key, value in kwargs.items()
                    if value is not None and key in record.__dataclass_fields__
                }
                record = replace(record, **changes)
            updated.append(record)
        self.usage = updated

    def update_monthly_summary(self, sheet_name, rows, timeout_seconds=None):
        self.summary_rows = rows

    def append_card_usage(self, sheet_name, row):
        self.appends.append((sheet_name, row.entry_id))
        if sheet_name in self.fail_appends:
            raise RuntimeError("sheet down")
        self.usage.append(_usage_record_from_row(row))

    def append_expense(self, sheet_name, row):
        self.appends.append((sheet_name, row.entry_id))
        if sheet_name in self.fail_appends:
            raise RuntimeError("sheet down")
        self.records.append(_expense_record_from_row(row))

    def delete_entry_by_id(self, sheet_name, entry_id, logged_by=None):
        self.deletes.append((sheet_name, entry_id))
        if sheet_name in self.block_delete:
            return False
        if sheet_name == "Card Usage":
            before = len(self.usage)
            self.usage = [row for row in self.usage if row.entry_id.lower() != entry_id.lower()]
            return len(self.usage) != before
        before = len(self.records)
        self.records = [row for row in self.records if row.entry_id.lower() != entry_id.lower()]
        return len(self.records) != before


def labels(user_id: int) -> str | None:
    if user_id == 111:
        return "Alex"
    if user_id == 222:
        return "Sam"
    return None


class _SheetValues:
    def __init__(self, sheets: dict[str, list]):
        self._sheets = sheets

    def get(self, **kwargs):
        title, _cells = kwargs["range"].split("!", 1)
        return _SheetRequest(self._sheets[title])


class _SheetRequest:
    def __init__(self, values):
        self._values = values

    def execute(self):
        return {"values": self._values}


class _SheetSpreadsheets:
    def __init__(self, sheets: dict[str, list]):
        self._values = _SheetValues(sheets)

    def values(self):
        return self._values


class _SheetService:
    def __init__(self, sheets: dict[str, list]):
        self._spreadsheets = _SheetSpreadsheets(sheets)

    def spreadsheets(self):
        return self._spreadsheets


def app_for(sheets: FakeSheets | None = None) -> tuple[DashboardApp, FakeSheets]:
    sheets = sheets or FakeSheets()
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
    return DashboardApp(context), sheets


def body_json(payload: bytes) -> dict:
    return json.loads(payload.decode())


class DashboardHttpTests(unittest.TestCase):
    def test_locked_visit_has_no_rows(self):
        app, sheets = app_for()

        status, _, payload = app.handle("GET", "/api/dashboard", {}, b"", secure=False)
        page_status, _, page = app.handle("GET", "/", {}, b"", secure=False)

        self.assertEqual(status, 401)
        self.assertNotIn(b"Sample cafe", payload)
        self.assertEqual(sheets.calls, [])
        self.assertEqual(page_status, 200)
        self.assertIn(b"TallyBot", page)
        self.assertNotIn(b"Sample cafe", page)

    def test_user_id_alone_does_not_open_the_page(self):
        app, _sheets = app_for()

        status, _, payload = app.handle(
            "GET",
            "/api/dashboard?user_id=111&label=Alex",
            {"X-User-Id": "111"},
            b"",
            secure=False,
        )

        self.assertEqual(status, 401)
        self.assertNotIn(b"18.50", payload)

    def test_signed_webapp_login_reads_the_sheet_and_does_not_write(self):
        app, sheets = app_for()
        init_data = sign_webapp(111)

        status, headers, payload = app.handle(
            "POST",
            "/api/session/webapp",
            {"Content-Type": "application/json"},
            json.dumps({"init_data": init_data}).encode(),
            secure=True,
        )
        dashboard_status, _, dashboard = app.handle(
            "GET",
            "/api/dashboard?scope=both&label=Sam",
            {"X-Telegram-Init-Data": init_data},
            b"",
            secure=True,
        )

        self.assertEqual(status, 200)
        self.assertIn("Secure", dict(headers)["Set-Cookie"])
        self.assertEqual(body_json(payload)["label"], "Alex")
        self.assertEqual(dashboard_status, 200)
        self.assertEqual(body_json(dashboard)["viewer_label"], "Alex")
        self.assertEqual(body_json(dashboard)["recent"][0]["description"], "Sample cafe")
        self.assertEqual(sheets.calls, ["get_expense_records", "get_card_usage_records", "get_payment_config"])
        self.assertFalse(body_json(dashboard)["agent_eval"]["scoring"])

    def test_recent_request_can_show_only_rows_with_no_category(self):
        app, sheets = app_for()
        sheets.records.append(
            ExpenseRecord(
                row_number=3,
                entry_id="bb2002",
                timestamp="13:00:00",
                expense_date="2026-09-21",
                month="2026-09",
                logged_by="Alex",
                raw_input="email: Sample stall",
                amount=Decimal("9.99"),
                category="",
                description="Sample stall",
                input_type="Email",
                status="Confirmed",
                transaction_type="Expense",
                payment_method="Sample Visa",
                payment_owner="Alex",
            )
        )
        init_data = sign_webapp(111)
        headers = {"X-Telegram-Init-Data": init_data}

        full_status, _, full = app.handle("GET", "/api/dashboard?scope=both", headers, b"", secure=True)
        filtered_status, _, filtered = app.handle(
            "GET",
            "/api/dashboard?scope=both&missing=1",
            headers,
            b"",
            secure=True,
        )

        self.assertEqual(full_status, 200)
        self.assertEqual(filtered_status, 200)
        full_ids = [row["id"] for row in body_json(full)["recent"]]
        self.assertEqual(full_ids, ["bb2002", "aa1001"])
        self.assertEqual([row["id"] for row in body_json(filtered)["recent"]], ["bb2002"])
        self.assertEqual(body_json(filtered)["recent"][0]["category"], "")

    def test_either_signed_in_person_can_read_the_other_persons_recent_rows(self):
        sheets = EditableSheets()
        sheets.records.extend(
            [
                ExpenseRecord(
                    row_number=3,
                    entry_id="bb2002",
                    timestamp="15:00:00",
                    expense_date="2026-09-21",
                    month="2026-09",
                    logged_by="Sam",
                    raw_input="sample",
                    amount=Decimal("12.40"),
                    category="Groceries",
                    description="Sample market",
                    input_type="text",
                    status="Confirmed",
                    transaction_type="Expense",
                    payment_method="Sample Mastercard",
                    payment_owner="Sam",
                ),
                ExpenseRecord(
                    row_number=4,
                    entry_id="cc3003",
                    timestamp="11:00:00",
                    expense_date="2026-09-19",
                    month="2026-09",
                    logged_by="Alex",
                    raw_input="sample",
                    amount=Decimal("7.00"),
                    category="Food",
                    description="Sample gift",
                    input_type="text",
                    status="Confirmed",
                    transaction_type="Expense",
                    payment_method="Sample Mastercard",
                    payment_owner="Sam",
                ),
                ExpenseRecord(
                    row_number=5,
                    entry_id="dd4004",
                    timestamp="16:00:00",
                    expense_date="2026-09-22",
                    month="2026-09",
                    logged_by="Sam",
                    raw_input="sample",
                    amount=Decimal("4.00"),
                    category="",
                    description="Sample stall",
                    input_type="text",
                    status="Confirmed",
                    transaction_type="Expense",
                    payment_method="Sample Visa",
                    payment_owner="Alex",
                ),
            ]
        )
        app, _sheets = app_for(sheets)
        alex = {"X-Telegram-Init-Data": sign_webapp(111)}
        sam = {"X-Telegram-Init-Data": sign_webapp(222)}

        alex_status, _, alex_payload = app.handle("GET", "/api/dashboard", alex, b"", secure=True)
        sam_status, _, sam_payload = app.handle("GET", "/api/dashboard", sam, b"", secure=True)
        alex_body = body_json(alex_payload)
        sam_body = body_json(sam_payload)

        self.assertEqual(alex_status, 200)
        self.assertEqual(sam_status, 200)
        self.assertEqual(alex_body["scope"], "both")
        self.assertEqual(sam_body["scope"], "both")
        self.assertEqual(alex_body["household_labels"], ["Alex", "Sam"])
        self.assertEqual(sam_body["household_labels"], ["Alex", "Sam"])
        self.assertEqual(alex_body["viewer_label"], "Alex")
        self.assertEqual(sam_body["viewer_label"], "Sam")
        self.assertEqual(alex_body["person_filters"], sam_body["person_filters"])
        self.assertEqual(
            alex_body["person_filters"],
            [{"scope": "Alex", "label": "Andy"}, {"scope": "Sam", "label": "FX"}],
        )
        self.assertEqual(alex_body["recent"][0]["message_status"], "")
        self.assertEqual(alex_body["agent_eval"]["messages_sent"], 0)
        self.assertEqual(alex_body["agent_eval"]["description"], "Telegram accepted the group post.")
        self.assertNotIn("message_status", alex_body["agent_eval"])
        self.assertEqual(
            [row["id"] for row in alex_body["recent"]],
            ["dd4004", "bb2002", "aa1001", "cc3003"],
        )
        self.assertEqual([row["id"] for row in sam_body["recent"]], [row["id"] for row in alex_body["recent"]])

        sam_for_alex_status, _, sam_for_alex = app.handle("GET", "/api/dashboard?scope=Sam", alex, b"", secure=True)
        alex_for_sam_status, _, alex_for_sam = app.handle("GET", "/api/dashboard?scope=Alex", sam, b"", secure=True)
        missing_status, _, missing = app.handle(
            "GET",
            "/api/dashboard?scope=Sam&missing=1",
            alex,
            b"",
            secure=True,
        )

        self.assertEqual(sam_for_alex_status, 200)
        self.assertEqual(alex_for_sam_status, 200)
        self.assertEqual(missing_status, 200)
        self.assertEqual([row["id"] for row in body_json(sam_for_alex)["recent"]], ["dd4004", "bb2002"])
        self.assertTrue(all(row["logged_by"] == "Sam" for row in body_json(sam_for_alex)["recent"]))
        self.assertEqual([row["id"] for row in body_json(alex_for_sam)["recent"]], ["aa1001", "cc3003"])
        gift = next(row for row in body_json(alex_for_sam)["recent"] if row["id"] == "cc3003")
        self.assertEqual(gift["logged_by"], "Alex")
        self.assertEqual(gift["payment_owner"], "Sam")
        self.assertEqual([row["id"] for row in body_json(missing)["recent"]], ["dd4004"])
        self.assertEqual(body_json(sam_for_alex)["cards"]["showing"], "mine")
        self.assertEqual(body_json(sam_for_alex)["cards"]["owner"], "Alex")

        calls_before = len(sheets.calls)
        mine_status, _, mine_body = app.handle("GET", "/api/dashboard?scope=mine", sam, b"", secure=True)
        self.assertEqual(mine_status, 400)
        self.assertEqual(body_json(mine_body)["error"], "scope")
        self.assertNotIn(b"Sample cafe", mine_body)
        self.assertEqual(len(sheets.calls), calls_before)

        edit_status, _, edit_body = app.handle(
            "POST",
            "/api/dashboard/edit",
            {"Content-Type": "application/json", **alex},
            json.dumps({
                "id": "aa1001",
                "source": "expense",
                "field": "amount",
                "value": "9.00",
                "scope": "mine",
            }).encode(),
            secure=True,
        )
        delete_status, _, delete_body = app.handle(
            "POST",
            "/api/dashboard/delete",
            {"Content-Type": "application/json", **alex},
            json.dumps({
                "id": "aa1001",
                "source": "expense",
                "confirm": True,
                "scope": "someone-else",
            }).encode(),
            secure=True,
        )
        self.assertEqual(edit_status, 400)
        self.assertEqual(body_json(edit_body)["error"], "scope")
        self.assertEqual(delete_status, 400)
        self.assertEqual(body_json(delete_body)["error"], "scope")
        self.assertEqual(sheets.writes, [])
        self.assertEqual(sheets.deletes, [])

    def test_recent_page_does_not_use_a_viewer_relative_scope(self):
        app, _sheets = app_for()

        status, _, payload = app.handle("GET", "/dashboard.js", {}, b"", secure=False)

        self.assertEqual(status, 200)
        script = payload.decode()
        self.assertIn("person_filters", script)
        recent = script.split("function renderTransaction", 1)[1].split("function deleteButton", 1)[0]
        self.assertIn("displayLoggedBy(row.logged_by)", recent)
        self.assertNotIn('"Logged by " + row.logged_by', recent)
        helper = script.split("function displayLoggedBy", 1)[1].split("function ", 1)[0]
        self.assertIn("personFilters()", helper)
        self.assertIn("item.scope === name", helper)
        self.assertIn("item.label", helper)
        self.assertNotIn("household_labels", script)
        self.assertNotIn('viewer_label + " only"', script)
        self.assertNotIn('name + " only"', script)
        self.assertNotIn('scope: "mine"', script)
        self.assertNotIn('state.scope = "mine"', script)
        self.assertIn("No category", script)
        self.assertNotIn('["mine", cards.viewer_label]', script)
        self.assertIn('["eval", "Eval"]', script)
        self.assertIn('["recent", "Transactions"]', script)
        self.assertNotIn('["recent", "Recent"]', script)
        self.assertIn('aria-label", "Search transactions"', script)
        self.assertIn("Search shop, category, or amount", script)
        self.assertIn('"No transactions found"', script)
        search = script.split("function onRecentSearch", 1)[1].split("function ", 1)[0]
        self.assertNotIn("loadDashboard", search)
        self.assertNotIn("fetch(", search)
        path = script.split("function dashboardPath()", 1)[1].split("function ", 1)[0]
        self.assertNotIn("recentQuery", path)
        self.assertNotIn("pickedMonth", path)
        self.assertNotIn("pickedYear", path)
        period = script.split("function onTransactionPeriod", 1)[1].split("function ", 1)[0]
        self.assertNotIn("loadDashboard", period)
        self.assertNotIn("fetch(", period)
        self.assertNotIn("Showing the latest", script)
        for name in ("renderCards", "renderMonth", "renderEval"):
            body = script.split(f"function {name}()", 1)[1].split("function ", 1)[0]
            self.assertNotIn("recentSearchBox", body)
            self.assertNotIn("Search transactions", body)
        self.assertIn('row.message_status === "Message sent"', script)
        self.assertIn('row.message_status !== "message fail"', script)
        self.assertNotIn("guesses were right or wrong", script)

    def test_widget_login_sets_a_thirty_day_cookie_and_logout_clears_it(self):
        app, _sheets = app_for()

        status, headers, _payload = app.handle(
            "POST",
            "/api/session/widget",
            {"Content-Type": "application/json"},
            json.dumps(sign_widget(111)).encode(),
            secure=False,
        )
        cookie = dict(headers)["Set-Cookie"]
        token = cookie.split(";", 1)[0].split("=", 1)[1]
        dashboard_status, _, dashboard = app.handle(
            "GET",
            "/api/dashboard",
            {"Cookie": f"grb_session={token}"},
            b"",
            secure=False,
        )
        logout_status, logout_headers, _logout = app.handle("POST", "/api/session/logout", {}, b"", secure=False)
        forgotten_status, _, forgotten = app.handle("GET", "/api/dashboard", {}, b"", secure=False)

        self.assertEqual(status, 200)
        self.assertIn("Max-Age=2592000", cookie)
        self.assertNotIn("Secure", cookie)
        self.assertEqual(dashboard_status, 200)
        self.assertIn("Sample cafe", dashboard.decode())
        self.assertEqual(logout_status, 200)
        self.assertIn("Max-Age=0", dict(logout_headers)["Set-Cookie"])
        self.assertEqual(forgotten_status, 401)
        self.assertNotIn(b"Sample cafe", forgotten)

    def test_other_telegram_account_stays_locked(self):
        app, sheets = app_for()

        status, _, payload = app.handle(
            "POST",
            "/api/session/widget",
            {"Content-Type": "application/json"},
            json.dumps(sign_widget(333)).encode(),
            secure=False,
        )

        self.assertEqual(status, 401)
        self.assertEqual(body_json(payload)["error"], "not_allowed")
        self.assertNotIn(b"Sample cafe", payload)
        self.assertEqual(sheets.calls, [])

    def test_expired_cookie_and_bad_scope_do_not_return_rows(self):
        app, sheets = app_for()
        expired = issue_session_token(111, TOKEN, now=10, ttl_seconds=10)

        expired_status, _, expired_body = app.handle(
            "GET",
            "/api/dashboard",
            {"Cookie": f"grb_session={expired}"},
            b"",
            secure=False,
        )
        scope_status, _, scope_body = app.handle(
            "GET",
            "/api/dashboard?scope=someone-else",
            {"X-Telegram-Init-Data": sign_webapp(111)},
            b"",
            secure=False,
        )

        self.assertEqual(expired_status, 401)
        self.assertNotIn(b"Sample cafe", expired_body)
        self.assertEqual(scope_status, 400)
        self.assertNotIn(b"Sample cafe", scope_body)
        self.assertEqual(sheets.calls, [])

    def test_nan_limit_does_not_blank_the_page_and_blank_limit_stays_uncapped(self):
        expense = [[
            "aa1001", "12:00:00", "2026-09-20", "2026-09", "Alex", "sample", "18.50", "Food", "Sample cafe",
            "Alex", "Sample Visa", "", "Expense", "text", "Confirmed", "1", "2",
        ]]
        methods = [
            ["Payment Method", "Owner", "Type", "Cycle Type", "Cycle Start Day", "Active"],
            ["Sample Visa", "Alex", "Credit Card", "Calendar", "1", "TRUE"],
            ["Sample Cashback", "Alex", "Credit Card", "Calendar", "1", "TRUE"],
        ]
        limits = [
            ["Payment Method", "Owner", "Category", "Payment Channel", "Limit Amount", "Active"],
            ["Sample Visa", "Alex", "All", "All", "", "TRUE"],
            ["Sample Cashback", "Alex", "All", "All", "NaN", "TRUE"],
        ]
        client = SheetsClient("sheet-id")
        client.service = _SheetService({
            "Raw Expenses": expense,
            "Card Usage": [],
            "Payment Methods": methods,
            "Card Limits": limits,
        })
        app, _sheets = app_for(client)
        token = issue_session_token(111, TOKEN, now=NOW)
        status, _, payload = app.handle(
            "GET",
            "/api/dashboard?scope=both&cards=mine",
            {"cookie": f"grb_session={token}"},
            b"",
            secure=False,
        )
        body = body_json(payload)
        self.assertEqual(status, 200)
        self.assertNotEqual(body.get("error"), "sheet")
        self.assertEqual(body["recent"][0]["id"], "aa1001")
        uncapped = {card["name"] for card in body["cards"]["uncapped"]}
        self.assertIn("Sample Visa", uncapped)
        self.assertIn("Sample Cashback", uncapped)
        self.assertEqual(body["cards"]["capped"], [])
        self.assertIsNone(body["cards"]["error"])
        safe = CardLimitUsage(CardLimit("Sample Visa", "Alex", "All", Decimal("0")), Decimal("10"))
        self.assertEqual(safe.percent, Decimal("0"))

    def test_sheet_failure_does_not_echo_private_details_or_write(self):
        sheets = FakeSheets()

        def explode(_sheet_name):
            raise RuntimeError("private-sheet-id")

        sheets.get_expense_records = explode
        app, _sheets = app_for(sheets)

        status, _, payload = app.handle(
            "GET",
            "/api/dashboard",
            {"X-Telegram-Init-Data": sign_webapp(111)},
            b"",
            secure=False,
        )

        self.assertEqual(status, 500)
        self.assertEqual(body_json(payload)["error"], "sheet")
        self.assertNotIn(b"private-sheet-id", payload)

    def test_card_setup_problem_keeps_the_other_sections(self):
        sheets = FakeSheets()
        sheets.payment_error = "private card setup detail"
        app, _sheets = app_for(sheets)

        status, _, payload = app.handle(
            "GET",
            "/api/dashboard",
            {"X-Telegram-Init-Data": sign_webapp(111)},
            b"",
            secure=False,
        )
        data = body_json(payload)

        self.assertEqual(status, 200)
        self.assertEqual(data["recent"][0]["description"], "Sample cafe")
        self.assertEqual(data["cards"]["capped"], [])
        self.assertNotIn("private card setup detail", payload.decode())

    def test_there_is_no_write_route(self):
        app, _sheets = app_for()

        for path in ("/api/dashboard", "/api/fix", "/api/expenses"):
            status, _, payload = app.handle("POST", path, {}, b"{}", secure=False)
            self.assertIn(status, {404, 405})
            self.assertNotIn(b"Sample cafe", payload)

    def test_live_server_sets_the_login_cookie(self):
        app, _sheets = app_for()
        server = DashboardHTTPServer("127.0.0.1", 0, app)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            connection = HTTPConnection("127.0.0.1", port)
            connection.request(
                "POST",
                "/api/session/widget",
                json.dumps(sign_widget(222)).encode(),
                {"Content-Type": "application/json"},
            )
            response = connection.getresponse()
            raw = response.read()
            cookie = response.getheader("Set-Cookie")
        finally:
            server.shutdown()
            server.server_close()

        self.assertEqual(response.status, 200)
        self.assertEqual(json.loads(raw)["label"], "Sam")
        self.assertIsNotNone(cookie)
        self.assertIn("grb_session=", cookie or "")
        self.assertIn("HttpOnly", cookie or "")

    def test_tidy_dashboard_page_hides_explanations_and_keeps_colour_rules(self):
        app, _sheets = app_for()

        script_status, _, script_payload = app.handle("GET", "/dashboard.js", {}, b"", secure=False)
        css_status, _, css_payload = app.handle("GET", "/dashboard.css", {}, b"", secure=False)

        self.assertEqual(script_status, 200)
        self.assertEqual(css_status, 200)
        script = script_payload.decode()
        css = css_payload.decode()
        self.assertNotIn('["later", "Agent eval"]', script)
        self.assertIn('["eval", "Eval"]', script)
        self.assertNotIn("guesses were right or wrong", script)
        self.assertNotIn("section.append(legend())", script)
        self.assertNotIn("bandText(limit.band)", script)
        self.assertNotIn("The same rows as the record book", script)
        self.assertNotIn("Household income, expenses, and what is left", script)
        self.assertNotIn("Colours match the bot", script)
        self.assertNotIn("Card Usage counts toward the card", script)
        self.assertNotIn('["raw", "Raw entries"]', script)
        self.assertNotIn("raw-frame", script)
        self.assertNotIn("bindRawPan", script)
        self.assertNotIn('shell.classList.add("app-fill")', script)
        self.assertIn("limit.percent_label", script)
        self.assertIn("No cap", script)
        self.assertNotIn(".raw-frame", css)
        self.assertIn("overflow: hidden", css)
        self.assertNotIn("overflow: scroll", css)
        self.assertNotIn("::-webkit-scrollbar", css)

    def test_saved_row_stays_saved_when_the_month_rewrite_cannot_reread_the_sheet(self):
        sheets = EditableSheets()
        sheets.records[0] = replace(
            sheets.records[0],
            description="Sample stall",
            amount=Decimal("9.99"),
            category="Food",
            payment_method="Sample Store Card",
            payment_owner="Alex",
            logged_by="Alex",
        )
        reads = {"count": 0}
        original = sheets.get_expense_records

        def fail_after_the_row_is_loaded(sheet_name, timeout_seconds=None):
            reads["count"] += 1
            if reads["count"] > 1:
                raise TimeoutError("Google Sheet read exceeded 20 seconds.")
            return original(sheet_name, timeout_seconds)

        sheets.get_expense_records = fail_after_the_row_is_loaded
        app, _sheets = app_for(sheets)
        _status, headers, _payload = app.handle(
            "POST",
            "/api/session/widget",
            {"Content-Type": "application/json"},
            json.dumps(sign_widget(111)).encode(),
            secure=True,
        )
        cookie = dict(headers)["Set-Cookie"].split(";", 1)[0]

        status, _, payload = app.handle(
            "POST",
            "/api/dashboard/edit",
            {"Content-Type": "application/json", "Cookie": cookie},
            json.dumps({
                "id": "aa1001",
                "source": "expense",
                "field": "category",
                "value": "Groceries",
            }).encode(),
            secure=True,
        )

        saved = body_json(payload)
        self.assertEqual(status, 200, saved)
        self.assertTrue(saved["ok"])
        self.assertNotIn("could not update the Google Sheet", saved["message"])
        shown = next(item for item in saved["recent"] if item["id"] == "aa1001")
        self.assertEqual(shown["category"], "Groceries")
        self.assertEqual(shown["amount"], "9.99")
        self.assertEqual(shown["payment_method"], "Sample Store Card")
        self.assertEqual(shown["payment_owner"], "Alex")
        self.assertFalse(any(card["name"] == "Sample Store Card" for card in saved["edit_choices"]["cards"]))
        stored = sheets.records[0]
        self.assertEqual(stored.category, "Groceries")
        self.assertEqual(stored.payment_method, "Sample Store Card")
        self.assertEqual(stored.payment_owner, "Alex")
        self.assertIsNone(sheets.writes[0][2]["payment_method"])
        self.assertIsNone(sheets.writes[0][2]["payment_owner"])

    def test_changes_wait_does_not_read_the_sheet_when_the_mark_matches(self):
        sheets = FakeSheets()
        sheets.changes = _FastChanges(frozenset({"Raw Expenses", "Card Usage"}))
        app, _sheets = app_for(sheets)
        shown = sheets.changes.mark()

        status, _, payload = app.handle(
            "GET",
            "/api/dashboard/changes?since=" + shown,
            {"X-Telegram-Init-Data": sign_webapp(111)},
            b"",
            secure=False,
        )

        body = body_json(payload)
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["mark"], shown)
        self.assertEqual(sheets.calls, [])

    def test_changes_route_checks_identity_and_a_full_wait_queue(self):
        app, sheets = app_for()
        locked, _, locked_body = app.handle("GET", "/api/dashboard/changes?since=boot.0", {}, b"", secure=False)
        self.assertEqual(locked, 401)
        self.assertEqual(body_json(locked_body)["error"], "locked")
        self.assertEqual(sheets.calls, [])

        denied, _sheets = app_for()
        denied.context.label_for_user = lambda user_id: None
        status, _, payload = denied.handle(
            "GET",
            "/api/dashboard/changes?since=boot.0",
            {"X-Telegram-Init-Data": sign_webapp(111)},
            b"",
            secure=False,
        )
        self.assertEqual(status, 401)
        self.assertEqual(body_json(payload)["error"], "not_allowed")

        missing, missing_sheets = app_for()
        with self.assertLogs("getrichbot.dashboard_http", level="ERROR") as logs:
            first, _, first_body = missing.handle(
                "GET",
                "/api/dashboard/changes?since=boot.0",
                {"X-Telegram-Init-Data": sign_webapp(111)},
                b"",
                secure=False,
            )
            second, _, second_body = missing.handle(
                "GET",
                "/api/dashboard/changes?since=boot.0",
                {"X-Telegram-Init-Data": sign_webapp(111)},
                b"",
                secure=False,
            )
        self.assertEqual(first, 503)
        self.assertEqual(second, 503)
        self.assertEqual(body_json(first_body)["error"], "changes")
        self.assertEqual(body_json(second_body)["error"], "changes")
        self.assertEqual(len(logs.records), 1)
        self.assertEqual(missing_sheets.calls, [])

        busy_sheets = FakeSheets()
        busy_sheets.changes = _BusyChanges()
        busy, _busy_sheets = app_for(busy_sheets)
        status, _, payload = busy.handle(
            "GET",
            "/api/dashboard/changes?since=boot.0",
            {"X-Telegram-Init-Data": sign_webapp(111)},
            b"",
            secure=False,
        )
        self.assertEqual(status, 429)
        self.assertEqual(body_json(payload)["error"], "busy")
        self.assertEqual(busy_sheets.calls, [])

    def test_change_mark_is_taken_before_the_sheet_read(self):
        sheets = FakeSheets()
        sheets.changes = SheetChanges(frozenset({"Raw Expenses", "Card Usage"}))
        original = sheets.get_expense_records

        def read_and_move(sheet_name, timeout_seconds=None):
            sheets.sampled = sheets.changes.mark()
            sheets.changes.note_write("Raw Expenses")
            return original(sheet_name, timeout_seconds)

        sheets.get_expense_records = read_and_move
        app, _sheets = app_for(sheets)

        status, _, payload = app.handle(
            "GET",
            "/api/dashboard?scope=both&cards=mine",
            {"X-Telegram-Init-Data": sign_webapp(111)},
            b"",
            secure=False,
        )

        body = body_json(payload)
        self.assertEqual(status, 200)
        self.assertEqual(body["change_mark"], sheets.sampled)
        self.assertNotEqual(body["change_mark"], sheets.changes.mark())

    def test_edit_and_delete_replies_carry_the_change_mark(self):
        sheets = EditableSheets()
        sheets.changes = SheetChanges(frozenset({"Raw Expenses", "Card Usage"}))
        app, _sheets = app_for(sheets)
        headers = {
            "Content-Type": "application/json",
            "X-Telegram-Init-Data": sign_webapp(111),
        }

        edit_status, _, edit_body = app.handle(
            "POST",
            "/api/dashboard/edit",
            headers,
            json.dumps({"id": "aa1001", "source": "expense", "field": "amount", "value": "9.00"}).encode(),
            secure=False,
        )
        edited = body_json(edit_body)
        self.assertEqual(edit_status, 200, edited)
        self.assertEqual(edited["change_mark"], sheets.changes.mark())

        delete_status, _, delete_body = app.handle(
            "POST",
            "/api/dashboard/delete",
            headers,
            json.dumps({"id": "aa1001", "source": "expense", "confirm": True}).encode(),
            secure=False,
        )
        deleted = body_json(delete_body)
        self.assertEqual(delete_status, 200, deleted)
        self.assertEqual(deleted["change_mark"], sheets.changes.mark())
        self.assertTrue(all(item["id"] != "aa1001" for item in deleted["recent"]))

    def test_edit_fallback_keeps_the_mark_from_just_after_the_write(self):
        sheets = EditableSheets()
        changes = SheetChanges(frozenset({"Raw Expenses", "Card Usage"}))
        sheets.changes = changes
        before = changes.mark()
        reads = {"count": 0}
        original = sheets.get_expense_records

        def fail_after_the_row_is_loaded(sheet_name, timeout_seconds=None):
            reads["count"] += 1
            if reads["count"] > 1:
                changes.note_write("Raw Expenses")
                raise TimeoutError("Google Sheet read exceeded 20 seconds.")
            return original(sheet_name, timeout_seconds)

        sheets.get_expense_records = fail_after_the_row_is_loaded
        app, _sheets = app_for(sheets)

        status, _, payload = app.handle(
            "POST",
            "/api/dashboard/edit",
            {"Content-Type": "application/json", "X-Telegram-Init-Data": sign_webapp(111)},
            json.dumps({"id": "aa1001", "source": "expense", "field": "amount", "value": "9.00"}).encode(),
            secure=False,
        )

        saved = body_json(payload)
        self.assertEqual(status, 200, saved)
        self.assertEqual(saved["change_mark"], before)
        self.assertNotEqual(changes.mark(), before)
        shown = next(item for item in saved["recent"] if item["id"] == "aa1001")
        self.assertEqual(shown["amount"], "9.00")

    def test_dashboard_script_reloads_quietly_when_the_mark_moves(self):
        app, _sheets = app_for()

        status, _, payload = app.handle("GET", "/dashboard.js", {}, b"", secure=False)

        self.assertEqual(status, 200)
        script = payload.decode()
        self.assertIn("Reading the sheet...", script)
        self.assertIn("/api/dashboard/changes?since=", script)
        self.assertIn("loadDashboard({ quiet: true })", script)
        self.assertIn("state.editingId", script)
        self.assertIn("state.pendingDelete", script)
        self.assertIn("state.deleting", script)
        self.assertIn('active.tagName !== "INPUT"', script)
        self.assertIn('active.tagName !== "SELECT"', script)
        self.assertIn("Could not refresh. The list on screen is unchanged.", script)

    def test_a_noted_write_is_visible_on_the_next_dashboard_read(self):
        sheets = FakeSheets()
        sheets.changes = SheetChanges(frozenset({"Raw Expenses", "Card Usage"}))
        app, _sheets = app_for(sheets)
        headers = {"X-Telegram-Init-Data": sign_webapp(111)}

        first_status, _, first_payload = app.handle(
            "GET",
            "/api/dashboard?scope=both",
            headers,
            b"",
            secure=False,
        )
        first = body_json(first_payload)
        self.assertEqual(first_status, 200)
        before = first["change_mark"]
        self.assertNotIn("Fresh buns", first_payload.decode())

        sheets.records.append(
            ExpenseRecord(
                row_number=4,
                entry_id="cc3003",
                timestamp="18:00:00",
                expense_date="2026-09-26",
                month="2026-09",
                logged_by="Alex",
                raw_input="fresh buns",
                amount=Decimal("7.25"),
                category="Food",
                description="Fresh buns",
                input_type="text",
                status="Confirmed",
                transaction_type="Expense",
                payment_method="Sample Visa",
                payment_owner="Alex",
            )
        )
        sheets.changes.note_write("Raw Expenses")

        change_status, _, change_payload = app.handle(
            "GET",
            "/api/dashboard/changes?since=" + before,
            headers,
            b"",
            secure=False,
        )
        changed = body_json(change_payload)
        self.assertEqual(change_status, 200, changed)
        self.assertNotEqual(changed["mark"], before)
        self.assertEqual(sheets.calls, ["get_expense_records", "get_card_usage_records", "get_payment_config"])

        next_status, _, next_payload = app.handle(
            "GET",
            "/api/dashboard?scope=Alex",
            headers,
            b"",
            secure=False,
        )
        nxt = body_json(next_payload)
        self.assertEqual(next_status, 200)
        self.assertTrue(any(row["description"] == "Fresh buns" and row["logged_by"] == "Alex" for row in nxt["recent"]))
        self.assertTrue(all(row["description"] != "Sample market" for row in nxt["recent"]))

    def test_message_marks_keep_a_blank_row_blank_and_count_only_sent(self):
        sheets = FakeSheets()
        sheets.records.append(
            ExpenseRecord(
                row_number=3,
                entry_id="bb2002",
                timestamp="15:00:00",
                expense_date="2026-09-21",
                month="2026-09",
                logged_by="Sam",
                raw_input="sample",
                amount=Decimal("4.00"),
                category="Food",
                description="Sample market",
                input_type="text",
                status="Confirmed",
                transaction_type="Expense",
                payment_method="Sample Visa",
                payment_owner="Sam",
            )
        )

        def get_state_rows(sheet_name):
            self.assertEqual(sheet_name, "Bot State")
            return [
                ["group_post:aa1001", "Message sent"],
                ["group_post:bb2002", "Message sent"],
                ["group_post:cc3003", "message fail"],
                ["group_post:dd4004", ""],
                ["last_bot_message_id", "10"],
                ["group_post:ee5005", "guessed"],
            ]

        sheets.get_state_rows = get_state_rows
        app, _sheets = app_for(sheets)

        status, _, payload = app.handle(
            "GET",
            "/api/dashboard?scope=both",
            {"X-Telegram-Init-Data": sign_webapp(222)},
            b"",
            secure=True,
        )
        body = body_json(payload)
        by_id = {row["id"]: row for row in body["recent"]}

        self.assertEqual(status, 200)
        self.assertEqual(by_id["aa1001"]["message_status"], "Message sent")
        self.assertEqual(by_id["bb2002"]["message_status"], "Message sent")
        self.assertEqual(body["agent_eval"]["messages_sent"], 2)
        self.assertEqual(body["agent_eval"]["description"], "Telegram accepted the group post.")
        self.assertFalse(body["agent_eval"]["scoring"])
        self.assertNotIn("recent", body["agent_eval"])
        failed = app.handle(
            "GET",
            "/api/dashboard?cards=Sam",
            {"X-Telegram-Init-Data": sign_webapp(111)},
            b"",
            secure=True,
        )
        self.assertEqual(failed[0], 200)
        self.assertEqual(body_json(failed[2])["cards"]["owner"], "Sam")

    def test_unreadable_message_marks_leave_rows_without_a_dot(self):
        sheets = FakeSheets()

        def get_state_rows(_sheet_name):
            raise RuntimeError("private bot state")

        sheets.get_state_rows = get_state_rows
        app, _sheets = app_for(sheets)
        status, _, payload = app.handle(
            "GET",
            "/api/dashboard",
            {"X-Telegram-Init-Data": sign_webapp(111)},
            b"",
            secure=True,
        )
        body = body_json(payload)

        self.assertEqual(status, 200)
        self.assertEqual(body["recent"][0]["message_status"], "")
        self.assertEqual(body["agent_eval"]["messages_sent"], 0)
        self.assertNotIn(b"private bot state", payload)

    def test_title_edit_writes_only_the_description_cell(self):
        sheets = EditableSheets()
        sheets.records.append(
            ExpenseRecord(
                row_number=3,
                entry_id="bb2002",
                timestamp="09:00:00",
                expense_date="2026-09-18",
                month="2026-09",
                logged_by="Sam",
                raw_input="email: ",
                amount=Decimal("12.40"),
                category="Groceries",
                description="email:",
                input_type="Email",
                status="Confirmed",
                transaction_type="Expense",
                payment_method="PayNow",
                payment_owner="",
            )
        )
        sheets.usage.append(
            CardUsageRecord(
                row_number=2,
                entry_id="cc3003",
                timestamp="11:00:00",
                usage_date="2026-09-19",
                month="2026-09",
                logged_by="Sam",
                raw_input="card only",
                amount=Decimal("4.00"),
                payment_method="Sample Mastercard",
                description="Sample stall",
                usage_type="Claimable",
                status="Confirmed",
                payment_owner="Sam",
                payment_channel="PayWave",
            )
        )
        app, _sheets = app_for(sheets)
        headers = {
            "Content-Type": "application/json",
            "X-Telegram-Init-Data": sign_webapp(222),
        }

        status, _, payload = app.handle(
            "POST",
            "/api/dashboard/edit",
            headers,
            json.dumps({
                "id": "aa1001",
                "source": "expense",
                "field": "title",
                "value": "  SAMPLE PERSON  ",
            }).encode(),
            secure=False,
        )

        saved = body_json(payload)
        self.assertEqual(status, 200, saved)
        self.assertTrue(saved["ok"])
        self.assertIn("SAMPLE PERSON", saved["message"])
        shown = next(item for item in saved["recent"] if item["id"] == "aa1001")
        self.assertEqual(shown["description"], "SAMPLE PERSON")
        self.assertEqual(shown["amount"], "18.50")
        self.assertEqual(shown["category"], "Food")
        self.assertEqual(shown["date"], "2026-09-20")
        stored = next(row for row in sheets.records if row.entry_id == "aa1001")
        self.assertEqual(stored.description, "SAMPLE PERSON")
        self.assertEqual(stored.amount, Decimal("18.50"))
        self.assertEqual(stored.category, "Food")
        self.assertEqual(stored.expense_date, "2026-09-20")
        self.assertEqual(stored.status, "Confirmed")
        self.assertEqual(stored.raw_input, "sample")
        self.assertEqual(stored.payment_method, "Sample Visa")
        expense_write = next(item for item in sheets.writes if item[0] == "expense")
        self.assertEqual(expense_write[1], 2)
        self.assertEqual(expense_write[2]["description"], "SAMPLE PERSON")
        for key in ("amount", "category", "transaction_type", "payment_method", "payment_owner", "payment_channel"):
            self.assertIsNone(expense_write[2][key])
        self.assertNotIn("expense_date", expense_write[2])
        self.assertNotIn("status", expense_write[2])
        self.assertEqual(sheets.keywords, [])
        self.assertFalse(hasattr(sheets, "summary_rows"))

        partner, _, partner_body = app.handle(
            "POST",
            "/api/dashboard/edit",
            {"Content-Type": "application/json", "X-Telegram-Init-Data": sign_webapp(111)},
            json.dumps({
                "id": "bb2002",
                "source": "expense",
                "field": "title",
                "value": "SAMPLE PERSON",
            }).encode(),
            secure=False,
        )
        partner_saved = body_json(partner_body)
        self.assertEqual(partner, 200, partner_saved)
        partner_row = next(row for row in sheets.records if row.entry_id == "bb2002")
        self.assertEqual(partner_row.description, "SAMPLE PERSON")
        self.assertEqual(partner_row.logged_by, "Sam")
        self.assertEqual(partner_row.amount, Decimal("12.40"))
        self.assertEqual(partner_row.category, "Groceries")
        self.assertEqual(partner_row.status, "Confirmed")

        card_status, _, card_body = app.handle(
            "POST",
            "/api/dashboard/edit",
            headers,
            json.dumps({
                "id": "cc3003",
                "source": "card_usage",
                "field": "title",
                "value": "SAMPLE STALL",
            }).encode(),
            secure=False,
        )
        card_saved = body_json(card_body)
        self.assertEqual(card_status, 200, card_saved)
        card_write = next(item for item in sheets.writes if item[0] == "card_usage")
        self.assertEqual(card_write[2]["description"], "SAMPLE STALL")
        self.assertIsNone(card_write[2]["amount"])
        self.assertIsNone(card_write[2]["payment_method"])
        self.assertEqual(sheets.usage[0].description, "SAMPLE STALL")
        self.assertEqual(sheets.usage[0].amount, Decimal("4.00"))
        self.assertEqual(sheets.usage[0].status, "Confirmed")
        self.assertFalse(hasattr(sheets, "summary_rows"))
        self.assertEqual(sheets.keywords, [])

        script_status, _, script_payload = app.handle("GET", "/dashboard.js", {}, b"", secure=False)
        script = script_payload.decode()
        self.assertEqual(script_status, 200)
        self.assertIn('aria-label", "Title"', script)
        self.assertIn("input.placeholder = currentTitle ? \"Title\" : titleHint(row)", script)
        self.assertIn("node.textContent = text", script)
        self.assertNotIn("innerHTML", script)
        self.assertIn('maxLength = 80', script)

    def test_empty_title_is_rejected(self):
        sheets = EditableSheets()
        app, _sheets = app_for(sheets)
        headers = {
            "Content-Type": "application/json",
            "X-Telegram-Init-Data": sign_webapp(111),
        }

        status, _, payload = app.handle(
            "POST",
            "/api/dashboard/edit",
            headers,
            json.dumps({
                "id": "aa1001",
                "source": "expense",
                "field": "title",
                "value": "   ",
            }).encode(),
            secure=False,
        )

        body = body_json(payload)
        self.assertEqual(status, 400)
        self.assertFalse(body["ok"])
        self.assertIn("empty", body["message"].casefold())
        self.assertEqual(sheets.writes, [])
        self.assertEqual(sheets.records[0].description, "Sample cafe")
        self.assertEqual(sheets.records[0].amount, Decimal("18.50"))
        self.assertEqual(sheets.records[0].category, "Food")
        self.assertEqual(sheets.records[0].status, "Confirmed")

        long_status, _, long_payload = app.handle(
            "POST",
            "/api/dashboard/edit",
            headers,
            json.dumps({
                "id": "aa1001",
                "source": "expense",
                "field": "title",
                "value": "S" * 81,
            }).encode(),
            secure=False,
        )
        long_body = body_json(long_payload)
        self.assertEqual(long_status, 400)
        self.assertIn("80", long_body["message"])
        self.assertEqual(sheets.writes, [])
        self.assertEqual(sheets.records[0].description, "Sample cafe")


class _FastChanges(SheetChanges):
    def wait_past(self, since: str, *, timeout: float = 25.0) -> str | None:
        return super().wait_past(since, timeout=0.05)


class _BusyChanges:
    def wait_past(self, since: str, *, timeout: float = 25.0) -> str | None:
        return None


class DashboardPromptTests(unittest.IsolatedAsyncioTestCase):
    def test_button_stays_off_until_an_https_address_is_set(self):
        for value in (None, "", "   ", "http://your-app.example.com"):
            text, url = dashboard_prompt(value)
            self.assertIsNone(url)
            self.assertIn("does nothing useful", text)

        text, url = dashboard_prompt("https://your-app.example.com")
        self.assertEqual(url, "https://your-app.example.com")
        self.assertEqual(text, "open the dashboard here:")
        self.assertEqual(text, _DASHBOARD_REPLY_TEXT)
        self.assertNotIn("\u200b", text)
        self.assertNotEqual(text, "Dashboard")
        self.assertNotIn("30 days", text)
        self.assertNotIn("Log out", text)

    async def test_private_chat_includes_the_link_and_a_mini_app_button(self):
        sent = []

        class Message:
            async def reply_text(self, text, reply_markup=None):
                sent.append((text, reply_markup))

        class Update:
            def __init__(self, user_id, chat_type="private"):
                self.message = Message()
                self.effective_user = type("User", (), {"id": user_id})()
                self.effective_chat = type("Chat", (), {"type": chat_type})()

        class Settings:
            dashboard_public_url = "https://your-app.example.com"

            def label_for_user(self, user_id):
                return "Alex" if user_id == 111 else None

        await reply_with_dashboard(Update(111), Settings())
        await reply_with_dashboard(Update(333), Settings())

        text, markup = sent[0]
        self.assertEqual(text, "open the dashboard here:")
        self.assertEqual(len(markup.inline_keyboard), 1)
        self.assertEqual(len(markup.inline_keyboard[0]), 1)
        button = markup.inline_keyboard[0][0]
        self.assertEqual(button.text, "Open dashboard")
        self.assertEqual(button.web_app.url, "https://your-app.example.com")
        self.assertIsNone(button.url)
        self.assertNotIn("reply_keyboard", markup.to_dict())
        self.assertIn("do not recognize", sent[1][0])
        self.assertIsNone(sent[1][1])

    async def test_group_reply_is_one_browser_link_button(self):
        sent = []

        class Message:
            async def reply_text(self, text, reply_markup=None):
                sent.append((text, reply_markup))

        class Update:
            def __init__(self, chat_type):
                self.message = Message()
                self.effective_user = type("User", (), {"id": 111})()
                self.effective_chat = type("Chat", (), {"type": chat_type})()

        class Settings:
            dashboard_public_url = "https://your-app.example.com"

            def label_for_user(self, user_id):
                return "Alex"

        for chat_type in ("group", "supergroup"):
            await reply_with_dashboard(Update(chat_type), Settings())

        self.assertEqual(len(sent), 2)
        for text, markup in sent:
            self.assertEqual(text, "open the dashboard here:")
            self.assertEqual(len(markup.inline_keyboard), 1)
            self.assertEqual(len(markup.inline_keyboard[0]), 1)
            button = markup.inline_keyboard[0][0]
            self.assertEqual(button.text, "Open dashboard")
            self.assertEqual(button.url, "https://your-app.example.com")
            self.assertIsNone(button.web_app)

    async def test_rejected_private_button_still_sends_the_link(self):
        sent = []

        class Message:
            async def reply_text(self, text, reply_markup=None):
                if reply_markup is not None:
                    raise TelegramError("web_app buttons are only allowed in private chats")
                sent.append(text)

        class Update:
            message = Message()
            effective_user = type("User", (), {"id": 111})()
            effective_chat = type("Chat", (), {"type": "private"})()

        class Settings:
            dashboard_public_url = "https://your-app.example.com"

            def label_for_user(self, user_id):
                return "Alex"

        await reply_with_dashboard(Update(), Settings())

        self.assertEqual(sent, ["open the dashboard here:"])

    async def test_menu_button_is_not_set_without_https(self):
        calls = []

        class Bot:
            async def set_chat_menu_button(self, menu_button=None):
                calls.append(menu_button)

        class Application:
            bot = Bot()

        class Dashboard:
            def set_bot_username(self, username):
                self.username = username

        class Server:
            dashboard_app = Dashboard()

        settings = type("Settings", (), {"dashboard_public_url": ""})()
        server = Server()
        await configure_dashboard_menu(Application(), settings, server, "sample_bot")

        self.assertEqual(calls, [])
        self.assertEqual(server.dashboard_app.username, "sample_bot")

        settings.dashboard_public_url = "https://your-app.example.com"
        await configure_dashboard_menu(Application(), settings, server, "sample_bot")
        self.assertEqual(calls[0].text, "Dashboard")
        self.assertEqual(calls[0].web_app.url, "https://your-app.example.com")

    def test_either_person_can_fix_a_row_and_a_locked_visit_cannot(self):
        sheets = EditableSheets()
        app, _sheets = app_for(sheets)
        _status, headers, _payload = app.handle(
            "POST",
            "/api/session/widget",
            {"Content-Type": "application/json"},
            json.dumps(sign_widget(111)).encode(),
            secure=True,
        )
        cookie = dict(headers)["Set-Cookie"].split(";", 1)[0]

        locked, _, locked_body = app.handle(
            "POST",
            "/api/dashboard/edit",
            {"Content-Type": "application/json"},
            json.dumps({"id": "aa1001", "source": "expense", "field": "amount", "value": "9.00"}).encode(),
            secure=True,
        )
        self.assertEqual(locked, 401)
        self.assertEqual(sheets.writes, [])
        self.assertNotIn(b"Sample cafe", locked_body)

        saved_status, _, saved_body = app.handle(
            "POST",
            "/api/dashboard/edit",
            {"Content-Type": "application/json", "Cookie": cookie},
            json.dumps({
                "id": "aa1001",
                "source": "expense",
                "field": "card",
                "value": "Sample Mastercard",
                "owner": "Sam",
                "scope": "both",
                "cards": "other",
            }).encode(),
            secure=True,
        )

        self.assertEqual(saved_status, 200)
        saved = body_json(saved_body)
        self.assertTrue(saved["ok"])
        self.assertEqual(saved["cards"]["owner"], "Sam")
        self.assertEqual(sheets.writes[0][2]["payment_owner"], "Sam")
        self.assertEqual(sheets.writes[0][2]["payment_method"], "Sample Mastercard")
        self.assertNotIn("logged_by", sheets.writes[0][2])
        self.assertEqual(sheets.records[0].logged_by, "Alex")
        self.assertEqual(sheets.records[0].payment_owner, "Sam")

    def test_income_card_edit_does_not_write(self):
        sheets = EditableSheets()
        sheets.records.append(
            ExpenseRecord(
                row_number=3,
                entry_id="aa1005",
                timestamp="13:00:00",
                expense_date="2026-09-20",
                month="2026-09",
                logged_by="Alex",
                raw_input="sample pay",
                amount=Decimal("100.00"),
                category="Income - Sample Pay",
                description="Sample pay",
                input_type="text",
                status="Confirmed",
                transaction_type="Income",
            )
        )
        app, _sheets = app_for(sheets)
        _status, headers, _payload = app.handle(
            "POST",
            "/api/session/widget",
            {"Content-Type": "application/json"},
            json.dumps(sign_widget(111)).encode(),
            secure=True,
        )
        cookie = dict(headers)["Set-Cookie"].split(";", 1)[0]

        status, _, payload = app.handle(
            "POST",
            "/api/dashboard/edit",
            {"Content-Type": "application/json", "Cookie": cookie},
            json.dumps({"id": "aa1005", "source": "expense", "field": "card", "value": "Sample Visa", "owner": "Alex"}).encode(),
            secure=True,
        )

        self.assertEqual(status, 400)
        self.assertEqual(body_json(payload)["message"], "Income has no card.")
        self.assertEqual(sheets.writes, [])

    def test_fix_tagging_switches_transaction_type_and_lists_expenses_first(self):
        from getrichbot import categories
        from getrichbot.categories import configure_category_config

        original = {
            "variable_categories": list(categories.VARIABLE_CATEGORIES),
            "fixed_categories": list(categories.FIXED_CATEGORIES),
            "category_keywords": {key: list(value) for key, value in categories.CATEGORY_KEYWORDS.items()},
            "priority_keywords": [
                {"category": category, "keywords": list(keywords)}
                for category, keywords in categories.BILL_PRIORITY_KEYWORDS
            ],
            "shopping_keywords": list(categories.SHOPPING_KEYWORDS),
            "shopping_categories": dict(categories.SHOPPING_CATEGORIES),
            "category_aliases": dict(categories.CATEGORY_ALIASES),
            "source": "test",
        }
        configure_category_config(
            {
                "variable_categories": ["Food", "Transport", "Income - Misc"],
                "fixed_categories": ["Rent or mortgage"],
                "category_keywords": {"Transport": ["transport"]},
                "priority_keywords": [],
                "shopping_keywords": [],
                "shopping_categories": {},
                "category_aliases": {},
                "source": "test",
            }
        )
        try:
            sheets = EditableSheets()
            sheets.records.append(
                ExpenseRecord(
                    row_number=8,
                    entry_id="cc3111",
                    timestamp="14:42:00",
                    expense_date="2026-09-13",
                    month="2026-09",
                    logged_by="Alex",
                    raw_input="email: GPAY NETWORK (S) PTE L Singapore SGP",
                    amount=Decimal("9.60"),
                    category="Income - Misc",
                    description="GPAY NETWORK (S) PTE L Singapore SGP",
                    input_type="Email",
                    status="Confirmed",
                    transaction_type="Income",
                    payment_method="Sample Visa",
                    payment_owner="Alex",
                    payment_channel="All",
                )
            )

            rewrite_calls = []

            def rewrite_month(sheet_name, rows, timeout_seconds=None):
                rewrite_calls.append(timeout_seconds)
                raise TimeoutError("Monthly summary rewrite exceeded 20 seconds.")

            sheets.update_monthly_summary = rewrite_month
            app, _sheets = app_for(sheets)
            _status, headers, _payload = app.handle(
                "POST",
                "/api/session/widget",
                {"Content-Type": "application/json"},
                json.dumps(sign_widget(111)).encode(),
                secure=True,
            )
            cookie = dict(headers)["Set-Cookie"].split(";", 1)[0]
            signed = {"Content-Type": "application/json", "Cookie": cookie}

            expense_status, _, expense_body = app.handle(
                "POST",
                "/api/dashboard/edit",
                signed,
                json.dumps({
                    "id": "cc3111",
                    "source": "expense",
                    "field": "category",
                    "value": "Transport",
                }).encode(),
                secure=True,
            )
            self.assertEqual(expense_status, 200)
            expense_saved = body_json(expense_body)
            self.assertEqual(expense_saved["edit_choices"]["category_picker"], ["Food", "Transport", "Income - Misc"])
            self.assertLess(
                expense_saved["edit_choices"]["category_picker"].index("Food"),
                expense_saved["edit_choices"]["category_picker"].index("Income - Misc"),
            )
            income_write = sheets.writes[0][2]
            self.assertEqual(income_write["category"], "Transport")
            self.assertEqual(income_write["transaction_type"], "Expense")
            self.assertIsNone(income_write["payment_method"])
            self.assertIsNone(income_write["payment_owner"])
            self.assertIsNone(income_write["payment_channel"])
            changed = next(row for row in sheets.records if row.entry_id == "cc3111")
            self.assertEqual(changed.transaction_type, "Expense")
            self.assertEqual(changed.payment_method, "Sample Visa")
            shown = next(item for item in expense_saved["recent"] if item["id"] == "cc3111")
            self.assertEqual(shown["category"], "Transport")
            self.assertEqual(shown["kind"], "expense")
            self.assertEqual(shown["payment_method"], "Sample Visa")
            self.assertEqual(rewrite_calls[0], 20)
            self.assertFalse(hasattr(sheets, "summary_rows"))
            self.assertEqual(changed.payment_owner, "Alex")
            self.assertEqual(
                sheets.keywords,
                [("Category Keywords", "gpay network (s) pte l singapore sgp", "Transport")],
            )

            income_status, _, income_body = app.handle(
                "POST",
                "/api/dashboard/edit",
                signed,
                json.dumps({
                    "id": "aa1001",
                    "source": "expense",
                    "field": "category",
                    "value": "Income - Misc",
                }).encode(),
                secure=True,
            )
            self.assertEqual(income_status, 200)
            self.assertEqual(body_json(income_body)["edit_choices"]["category_picker"][0], "Food")
            cleared = sheets.writes[1][2]
            self.assertEqual(cleared["category"], "Income - Misc")
            self.assertEqual(cleared["transaction_type"], "Income")
            self.assertEqual(cleared["payment_method"], "")
            self.assertEqual(cleared["payment_owner"], "")
            self.assertEqual(cleared["payment_channel"], "")
            original_row = next(row for row in sheets.records if row.entry_id == "aa1001")
            self.assertEqual(original_row.transaction_type, "Income")
            self.assertEqual(original_row.payment_method, "")
            self.assertEqual(original_row.payment_owner, "")
            self.assertEqual(original_row.payment_channel, "")
        finally:
            configure_category_config(original)

    def test_delete_does_not_run_until_confirm(self):
        sheets = EditableSheets()
        sheets.records.append(
            ExpenseRecord(
                row_number=4,
                entry_id="bb2002",
                timestamp="15:00:00",
                expense_date="2026-09-21",
                month="2026-09",
                logged_by="Sam",
                raw_input="sample books",
                amount=Decimal("12.00"),
                category="Shopping - Person B",
                description="Sample books",
                input_type="text",
                status="Confirmed",
                transaction_type="Expense",
                payment_method="Sample Mastercard",
                payment_owner="Sam",
            )
        )
        app, _sheets = app_for(sheets)
        _status, headers, _payload = app.handle(
            "POST",
            "/api/session/widget",
            {"Content-Type": "application/json"},
            json.dumps(sign_widget(111)).encode(),
            secure=True,
        )
        cookie = dict(headers)["Set-Cookie"].split(";", 1)[0]
        signed = {"Content-Type": "application/json", "Cookie": cookie}

        locked, _, _locked_body = app.handle(
            "POST",
            "/api/dashboard/delete",
            {"Content-Type": "application/json"},
            json.dumps({"id": "aa1001", "source": "expense", "confirm": True}).encode(),
            secure=True,
        )
        self.assertEqual(locked, 401)

        for extra in ({}, {"confirm": False}, {"confirm": "yes"}):
            status, _, payload = app.handle(
                "POST",
                "/api/dashboard/delete",
                signed,
                json.dumps({"id": "aa1001", "source": "expense", "scope": "both", **extra}).encode(),
                secure=True,
            )
            self.assertEqual(status, 400)
            self.assertEqual(body_json(payload)["error"], "confirm")
            self.assertIn(b"Nothing was deleted", payload)

        self.assertEqual(sheets.deletes, [])
        self.assertEqual([record.entry_id for record in sheets.records], ["aa1001", "bb2002"])
        self.assertFalse(hasattr(sheets, "summary_rows"))

        deleted_status, _, deleted_body = app.handle(
            "POST",
            "/api/dashboard/delete",
            signed,
            json.dumps({
                "id": "aa1001",
                "source": "expense",
                "confirm": True,
                "scope": "both",
            }).encode(),
            secure=True,
        )

        self.assertEqual(deleted_status, 200)
        deleted = body_json(deleted_body)
        self.assertTrue(deleted["ok"])
        self.assertEqual(sheets.deletes, [("Raw Expenses", "aa1001")])
        self.assertEqual([record.entry_id for record in sheets.records], ["bb2002"])
        self.assertTrue(all(item["id"] != "aa1001" for item in deleted["recent"]))
        self.assertTrue(any(item["id"] == "bb2002" and item["logged_by"] == "Sam" for item in deleted["recent"]))
        self.assertTrue(hasattr(sheets, "summary_rows"))
        self.assertEqual([item["label"] for item in deleted["person_filters"]], ["Andy", "FX"])
        self.assertEqual([item["scope"] for item in deleted["person_filters"]], ["Alex", "Sam"])

    def test_delete_loading_copy_keeps_the_row_until_the_sheet_answers(self):
        app, _sheets = app_for()

        status, _, payload = app.handle("GET", "/dashboard.js", {}, b"", secure=False)

        self.assertEqual(status, 200)
        script = payload.decode()
        confirm = script.split("async function confirmDelete()", 1)[1].split("function renderEditor", 1)[0]
        self.assertNotIn("Deleting...", script)
        self.assertIn('el("button", "primary danger", "Delete")', script)
        self.assertIn('el("div", "delete-spin")', script)
        self.assertLess(confirm.index("await fetch"), confirm.index("state.payload = body"))
        self.assertIn("if (!response.ok || !body.ok)", confirm[: confirm.index("state.payload = body")])
        self.assertIn("state.deleteError = body.message", confirm)
        self.assertNotIn("state.payload = null", confirm)

    async def test_menu_button_failure_does_not_stop_startup(self):
        class Bot:
            async def set_chat_menu_button(self, menu_button=None):
                raise TelegramError("menu button failed")

        class Application:
            bot = Bot()

        class Dashboard:
            def set_bot_username(self, username):
                self.username = username

        class Server:
            dashboard_app = Dashboard()

        settings = type("Settings", (), {"dashboard_public_url": "https://your-app.example.com"})()
        await configure_dashboard_menu(Application(), settings, Server(), "sample_bot")


class ClaimMoveTests(unittest.TestCase):
    def _cookie(self, app, user_id=111):
        _status, headers, _payload = app.handle(
            "POST",
            "/api/session/widget",
            {"Content-Type": "application/json"},
            json.dumps(sign_widget(user_id)).encode(),
            secure=True,
        )
        return dict(headers)["Set-Cookie"].split(";", 1)[0]

    def _post(self, app, cookie, payload):
        headers = {"Content-Type": "application/json"}
        if cookie:
            headers["Cookie"] = cookie
        return app.handle("POST", "/api/dashboard/edit", headers, json.dumps(payload).encode(), secure=True)

    def _expense(self):
        sheets = EditableSheets()
        sheets.records[0] = replace(
            sheets.records[0],
            payment_owner="",
            payment_channel="Online",
            input_type="Email",
            telegram_message_id="4242",
            telegram_chat_id="-100",
        )
        return sheets

    def test_recent_row_itself_has_no_claim_button(self):
        app, _sheets = app_for()
        status, _, payload = app.handle("GET", "/dashboard.js", {}, b"", secure=False)
        self.assertEqual(status, 200)
        script = payload.decode()
        row = script.split("function renderTransaction", 1)[1].split("function deleteButton", 1)[0]
        self.assertNotIn("Claim", row)
        self.assertNotIn("claimButton", row)
        self.assertIn("This purchase has no card, so it cannot be a claim.", script)
        self.assertIn('claimButton(row, "Claim", "claim")', script)
        self.assertIn('claimButton(row, "Add a category - not claimable", "expense")', script)
        self.assertNotIn('claimButton(row, "Expense", "expense")', script)
        self.assertIn("Claimable - Added to card expense only", script)
        self.assertNotIn("Card only · not an expense", script)
        self.assertIn('aria-label", "Close"', script)
        self.assertIn("openOnSignedInPerson", script)
        self.assertIn('state.scope = label || "both"', script)
        claim = script.split("function claimButton", 1)[1].split("function expenseHasCard", 1)[0]
        self.assertIn("deleteSpinner()", claim)
        self.assertIn('saving.field === "claim"', claim)

    def test_claim_moves_to_card_only_and_expense_moves_back(self):
        sheets = self._expense()
        app, _sheets = app_for(sheets)
        cookie = self._cookie(app)
        claim_status, _, claim_body = self._post(app, cookie, {
            "id": "aa1001",
            "source": "expense",
            "field": "claim",
            "value": "claim",
        })

        self.assertEqual(claim_status, 200)
        claimed = body_json(claim_body)
        self.assertTrue(claimed["ok"])
        self.assertIn("off household expenses", claimed["message"])
        self.assertIn("Sample Visa", claimed["message"])
        self.assertNotIn("Claim", claimed["edit_choices"]["expense_categories"])
        self.assertNotIn("Claim", claimed["edit_choices"]["category_picker"])
        self.assertEqual([item["label"] for item in claimed["person_filters"]], ["Andy", "FX"])
        self.assertEqual(sheets.records, [])
        self.assertEqual(len(sheets.usage), 1)
        usage = sheets.usage[0]
        self.assertEqual(usage.entry_id, "aa1001")
        self.assertEqual(usage.logged_by, "Alex")
        self.assertEqual(usage.payment_owner, "Alex")
        self.assertEqual(usage.payment_method, "Sample Visa")
        self.assertEqual(usage.payment_channel, "Online")
        self.assertEqual(usage.amount, Decimal("18.50"))
        self.assertEqual(usage.usage_date, "2026-09-20")
        self.assertEqual(usage.description, "Sample cafe")
        self.assertEqual(usage.kept_category, "Food")
        self.assertEqual(usage.kept_input_type, "Email")
        self.assertEqual(usage.telegram_message_id, "4242")
        self.assertEqual(usage.telegram_chat_id, "-100")
        self.assertEqual(usage.usage_type, "Claimable")
        shown = next(item for item in claimed["recent"] if item["id"] == "aa1001")
        self.assertEqual(shown["kind"], "card_only")
        self.assertEqual(shown["category"], "")
        self.assertEqual(shown["source"], "card_usage")
        self.assertEqual(shown["logged_by"], "Alex")
        september = next(month for month in claimed["months"] if month["label"] == "September 2026")
        self.assertEqual(september["total_expenses"], "0.00")
        self.assertFalse(any(item["category"] == "Food" for item in september["expenses"]))
        visa = next(card for card in claimed["cards"]["capped"] if card["name"] == "Sample Visa")
        self.assertEqual(visa["spent"], "18.50")
        self.assertEqual(visa["transactions"][0]["shop"], "Sample cafe")
        self.assertEqual(sheets.keywords, [])
        self.assertNotIn("18.50", " ".join(" ".join(row) for row in sheets.summary_rows))

        back_status, _, back_body = self._post(app, cookie, {
            "id": "aa1001",
            "source": "card_usage",
            "field": "claim",
            "value": "expense",
        })

        self.assertEqual(back_status, 200)
        restored = body_json(back_body)
        self.assertIn("back to Food", restored["message"])
        self.assertEqual(sheets.usage, [])
        self.assertEqual(len(sheets.records), 1)
        row = sheets.records[0]
        self.assertEqual(row.entry_id, "aa1001")
        self.assertEqual(row.category, "Food")
        self.assertEqual(row.logged_by, "Alex")
        self.assertEqual(row.payment_owner, "Alex")
        self.assertEqual(row.payment_method, "Sample Visa")
        self.assertEqual(row.payment_channel, "Online")
        self.assertEqual(row.amount, Decimal("18.50"))
        self.assertEqual(row.expense_date, "2026-09-20")
        self.assertEqual(row.input_type, "Email")
        self.assertEqual(row.transaction_type, "Expense")
        self.assertEqual(row.telegram_message_id, "4242")
        self.assertEqual(row.telegram_chat_id, "-100")
        self.assertEqual(row.description, "Sample cafe")
        again = next(item for item in restored["recent"] if item["id"] == "aa1001")
        self.assertEqual(again["kind"], "expense")
        self.assertEqual(again["category"], "Food")
        self.assertEqual(again["source"], "expense")
        september = next(month for month in restored["months"] if month["label"] == "September 2026")
        self.assertEqual(september["total_expenses"], "18.50")
        self.assertTrue(any(item["category"] == "Food" and item["amount"] == "18.50" for item in september["expenses"]))
        visa = next(card for card in restored["cards"]["capped"] if card["name"] == "Sample Visa")
        self.assertEqual(visa["spent"], "18.50")
        self.assertEqual(sheets.appends, [("Card Usage", "aa1001"), ("Raw Expenses", "aa1001")])
        self.assertEqual(sheets.deletes, [("Raw Expenses", "aa1001"), ("Card Usage", "aa1001")])
        self.assertIn("18.50", " ".join(" ".join(line) for line in sheets.summary_rows))

    def test_blank_kept_category_comes_back_blank(self):
        from getrichbot.models import CardUsageRecord

        sheets = EditableSheets()
        sheets.records = []
        sheets.usage = [
            CardUsageRecord(
                row_number=2,
                entry_id="cc3003",
                timestamp="12:00:00",
                usage_date="2026-09-20",
                month="2026-09",
                logged_by="Alex",
                raw_input="card only",
                amount=Decimal("9.00"),
                payment_method="Sample Visa",
                description="Sample clinic",
                usage_type="Claimable",
                status="Confirmed",
                payment_owner="Alex",
                payment_channel="",
                kept_category="",
                kept_input_type="",
            )
        ]
        app, _sheets = app_for(sheets)
        status, _, payload = self._post(app, self._cookie(app), {
            "id": "cc3003",
            "source": "card_usage",
            "field": "claim",
            "value": "expense",
        })

        self.assertEqual(status, 200)
        body = body_json(payload)
        self.assertIn("back to a household expense", body["message"])
        self.assertNotIn("Food", body["message"])
        self.assertEqual(sheets.usage, [])
        self.assertEqual(sheets.records[0].category, "")
        self.assertEqual(sheets.records[0].input_type, "Text")
        self.assertEqual(sheets.records[0].payment_method, "Sample Visa")
        self.assertEqual(sheets.records[0].logged_by, "Alex")

    def test_claim_refuses_income_fixed_and_a_row_with_no_card(self):
        sheets = EditableSheets()
        sheets.records.append(
            ExpenseRecord(
                row_number=3,
                entry_id="aa1005",
                timestamp="13:00:00",
                expense_date="2026-09-20",
                month="2026-09",
                logged_by="Alex",
                raw_input="sample pay",
                amount=Decimal("100.00"),
                category="Income - Sample Pay",
                description="Sample pay",
                input_type="text",
                status="Confirmed",
                transaction_type="Income",
                payment_method="Sample Visa",
                payment_owner="Alex",
            )
        )
        sheets.records.append(
            ExpenseRecord(
                row_number=4,
                entry_id="aa1009",
                timestamp="13:00:00",
                expense_date="2026-09-30",
                month="2026-09",
                logged_by="Alex",
                raw_input="rent",
                amount=Decimal("20.00"),
                category="Rent or mortgage",
                description="Sample rent",
                input_type="fixed",
                status="Confirmed",
                transaction_type="Fixed",
            )
        )
        app, _sheets = app_for(sheets)
        cookie = self._cookie(app)
        income_status, _, income_body = self._post(app, cookie, {
            "id": "aa1005", "source": "expense", "field": "claim", "value": "claim",
        })
        fixed_status, _, fixed_body = self._post(app, cookie, {
            "id": "aa1009", "source": "expense", "field": "claim", "value": "claim",
        })
        sheets.records[0] = replace(sheets.records[0], payment_method="", payment_owner="", payment_channel="")
        missing_status, _, missing_body = self._post(app, cookie, {
            "id": "aa1001", "source": "expense", "field": "claim", "value": "claim",
        })
        sheets.records[0] = replace(sheets.records[0], payment_method="PayNow", payment_owner="", payment_channel="")
        paynow_status, _, paynow_body = self._post(app, cookie, {
            "id": "aa1001", "source": "expense", "field": "claim", "value": "claim",
        })

        self.assertEqual(income_status, 400)
        self.assertEqual(body_json(income_body)["message"], "Income cannot be a claim.")
        self.assertEqual(fixed_status, 400)
        self.assertEqual(body_json(fixed_body)["message"], "A fixed expense cannot be a claim.")
        self.assertEqual(missing_status, 400)
        self.assertEqual(body_json(missing_body)["message"], "This purchase has no card, so it cannot be a claim.")
        self.assertEqual(paynow_status, 400)
        self.assertEqual(body_json(paynow_body)["message"], "This purchase has no card, so it cannot be a claim.")
        self.assertEqual(sheets.appends, [])
        self.assertEqual(sheets.deletes, [])
        self.assertEqual(len(sheets.records), 3)

    def test_failed_delete_does_not_leave_both_tabs_changed(self):
        sheets = self._expense()
        sheets.block_delete.add("Raw Expenses")
        app, _sheets = app_for(sheets)
        status, _, payload = self._post(app, self._cookie(app), {
            "id": "aa1001", "source": "expense", "field": "claim", "value": "claim",
        })

        self.assertEqual(status, 500)
        body = body_json(payload)
        self.assertFalse(body["ok"])
        self.assertNotIn("Moved", body["message"])
        self.assertIn("still a household expense", body["message"])
        self.assertEqual(len(sheets.records), 1)
        self.assertEqual(sheets.records[0].entry_id, "aa1001")
        self.assertEqual(sheets.usage, [])
        self.assertEqual(sheets.deletes, [("Raw Expenses", "aa1001"), ("Card Usage", "aa1001")])

    def test_failed_insert_leaves_the_expense_in_place(self):
        sheets = self._expense()
        sheets.fail_appends.add("Card Usage")
        app, _sheets = app_for(sheets)
        status, _, payload = self._post(app, self._cookie(app), {
            "id": "aa1001", "source": "expense", "field": "claim", "value": "claim",
        })

        self.assertEqual(status, 500)
        body = body_json(payload)
        self.assertFalse(body["ok"])
        self.assertNotIn("Moved", body["message"])
        self.assertEqual(len(sheets.records), 1)
        self.assertEqual(sheets.usage, [])
        self.assertEqual(sheets.deletes, [])

    def test_locked_visit_cannot_mark_a_claim(self):
        sheets = self._expense()
        app, _sheets = app_for(sheets)
        status, _, payload = self._post(app, "", {
            "id": "aa1001", "source": "expense", "field": "claim", "value": "claim",
        })

        self.assertEqual(status, 401)
        self.assertNotIn(b"Sample cafe", payload)
        self.assertEqual(sheets.appends, [])
        self.assertEqual(sheets.deletes, [])
        self.assertEqual(len(sheets.records), 1)


class DashboardCycleHttpTests(unittest.TestCase):
    def test_cycle_query_uses_previous_or_current_and_does_not_write(self):
        app, sheets = app_for()
        sheets.records.append(
            ExpenseRecord(
                row_number=3,
                entry_id="aug001",
                timestamp="09:00:00",
                expense_date="2026-08-10",
                month="2026-08",
                logged_by="Alex",
                raw_input="sample",
                amount=Decimal("40.00"),
                category="Food",
                description="August shop",
                input_type="text",
                status="Confirmed",
                transaction_type="Expense",
                payment_method="Sample Visa",
                payment_owner="Alex",
            )
        )
        headers = {"X-Telegram-Init-Data": sign_webapp(111)}

        def spend(query):
            with patch("getrichbot.cards.card_use_warning", side_effect=AssertionError("reminder")):
                status, _, payload = app.handle("GET", "/api/dashboard?" + query, headers, b"", secure=True)
            self.assertEqual(status, 200)
            body = body_json(payload)
            visa = next(card for card in body["cards"]["capped"] if card["name"] == "Sample Visa")
            return body, visa

        current, current_visa = spend("scope=both&cards=Alex")
        previous, previous_visa = spend("scope=both&cards=Alex&cycle=-1")
        words, words_visa = spend("scope=Sam&cards=Alex&cycle=later")
        number, number_visa = spend("scope=both&cards=Alex&cycle=1")
        blank, blank_visa = spend("scope=both&cards=Alex&cycle=")

        self.assertEqual(current["cards"]["cycle"], 0)
        self.assertEqual(current["cards"]["title"], "Card summary")
        self.assertEqual(current_visa["spent"], "18.50")
        self.assertEqual(previous["cards"]["cycle"], -1)
        self.assertEqual(previous["cards"]["title"], "Card summary - Last cycle")
        self.assertEqual(previous_visa["period_start"], "2026-08-01")
        self.assertEqual(previous_visa["period_end"], "2026-08-31")
        self.assertEqual(previous_visa["spent"], "40.00")
        self.assertEqual(words["cards"]["cycle"], 0)
        self.assertEqual(words_visa["spent"], current_visa["spent"])
        self.assertEqual(number_visa["spent"], current_visa["spent"])
        self.assertEqual(blank_visa["spent"], current_visa["spent"])
        andy = next(item for item in previous["person_totals"] if item["label"] == "Andy")
        fx = next(item for item in previous["person_totals"] if item["label"] == "FX")
        self.assertEqual(andy["spent"], "40.00")
        self.assertEqual(fx["spent"], "0.00")
        self.assertEqual(
            sheets.calls,
            ["get_expense_records", "get_card_usage_records", "get_payment_config"] * 5,
        )

    def test_cards_and_month_controls_do_not_add_a_sheet_read_of_their_own(self):
        app, _sheets = app_for()
        status, _, payload = app.handle("GET", "/dashboard.js", {}, b"", secure=False)
        script = payload.decode()
        self.assertEqual(status, 200)
        cards = script.split("function renderCards()", 1)[1].split("function cycleChip", 1)[0]
        self.assertIn("Current", cards)
        self.assertIn("Previous", cards)
        self.assertIn("person_totals", script)
        self.assertIn("cards.title", cards)
        path = script.split("function dashboardPath()", 1)[1].split("function ", 1)[0]
        self.assertIn("cycle", path)
        toggle = script.split("function toggleMonth", 1)[1].split("function ", 1)[0]
        self.assertNotIn("loadDashboard", toggle)
        self.assertNotIn("fetch(", toggle)
        self.assertIn("renderMonthTransactions", script)
        self.assertIn("amount-btn", script)


class SpendChartScriptTests(unittest.TestCase):
    def test_month_chart_sits_above_the_table_opens_on_this_month_and_only_draws(self):
        app, sheets = app_for()
        status, _, payload = app.handle("GET", "/dashboard.js", {}, b"", secure=False)
        script = payload.decode()

        self.assertEqual(status, 200)
        self.assertEqual(sheets.calls, [])
        self.assertIn("Spending by category", script)
        initial = script.split("const state = {", 1)[1].split("};", 1)[0]
        self.assertIn('spendChart: "this"', initial)
        bodies = {
            name: script.split(f"function {name}(", 1)[1].split("\nfunction ", 1)[0].split("\nasync function ", 1)[0]
            for name in ("loadDashboard", "logout", "renderMonth", "renderSpendChart", "spendLegend", "spendChartChip")
        }
        self.assertIn('state.spendChart = "this"', bodies["logout"])
        self.assertNotIn("spendChart", bodies["loadDashboard"])
        month = bodies["renderMonth"]
        self.assertLess(month.index("renderMonthSummary(months)"), month.index("renderSpendChart(months)"))
        self.assertLess(month.index("renderSpendChart(months)"), month.index("From the raw rows"))
        chart = script.split("function renderSpendChart(", 1)[1].split("function monthRows(", 1)[0]
        self.assertNotIn("fetch(", chart)
        self.assertNotIn("loadDashboard", chart)
        self.assertIn("conic-gradient", chart)
        self.assertIn('"Last month"', bodies["renderSpendChart"])
        self.assertIn('"This month"', bodies["renderSpendChart"])
        self.assertIn('slice.category + " on the spending chart"', bodies["spendLegend"])
        self.assertIn('toggleMonth(slice.category, "expenses", month)', bodies["spendLegend"])

    def test_month_summary_cards_follow_the_chips_and_use_the_month_totals(self):
        app, sheets = app_for()
        status, _, payload = app.handle("GET", "/dashboard.js", {}, b"", secure=False)
        css_status, _, css_payload = app.handle("GET", "/dashboard.css", {}, b"", secure=False)
        script = payload.decode()
        css = css_payload.decode()

        self.assertEqual(status, 200)
        self.assertEqual(css_status, 200)
        self.assertEqual(sheets.calls, [])
        bodies = {
            name: script.split(f"function {name}(", 1)[1].split("\nfunction ", 1)[0]
            for name in ("selectedMonth", "renderMonthSummary", "monthSummaryCard", "renderSpendChart", "spendChartChip")
        }
        self.assertIn('state.spendChart === "this" ? months[1] : months[0]', bodies["selectedMonth"])
        self.assertIn("selectedMonth(months)", bodies["renderMonthSummary"])
        self.assertIn("selectedMonth(months)", bodies["renderSpendChart"])
        self.assertIn('monthSummaryCard("Income", month && month.total_income, "money in", false)', bodies["renderMonthSummary"])
        self.assertIn('monthSummaryCard("Spent", month && month.total_expenses, "money out", false)', bodies["renderMonthSummary"])
        self.assertIn('monthSummaryCard("Left over", month && month.net, "income - spent", true)', bodies["renderMonthSummary"])
        self.assertIn('raw.startsWith("-") ? "is-negative" : "is-positive"', bodies["monthSummaryCard"])
        self.assertIn('amount == null || amount === "" ? "0.00"', bodies["monthSummaryCard"])
        self.assertNotIn("Overspent", bodies["renderMonthSummary"])
        self.assertNotIn("fetch(", bodies["renderMonthSummary"])
        self.assertIn("state.spendChart = id", bodies["spendChartChip"])
        self.assertIn("grid-template-columns: repeat(3, minmax(0, 1fr))", css)
        self.assertIn("white-space: nowrap", css)
        self.assertIn(".month-summary-value.is-positive { color: #1b6b45; }", css)
        self.assertIn(".month-summary-value.is-negative { color: #c44747; }", css)


class FixedCategoryOnExpenseTests(unittest.TestCase):
    def test_expense_row_can_use_a_fixed_category_without_becoming_fixed(self):
        from dataclasses import replace

        from getrichbot import categories
        from getrichbot.categories import configure_category_config

        original = {
            "variable_categories": list(categories.VARIABLE_CATEGORIES),
            "fixed_categories": list(categories.FIXED_CATEGORIES),
            "category_keywords": {key: list(value) for key, value in categories.CATEGORY_KEYWORDS.items()},
            "priority_keywords": [
                {"category": category, "keywords": list(keywords)}
                for category, keywords in categories.BILL_PRIORITY_KEYWORDS
            ],
            "shopping_keywords": list(categories.SHOPPING_KEYWORDS),
            "shopping_categories": dict(categories.SHOPPING_CATEGORIES),
            "category_aliases": dict(categories.CATEGORY_ALIASES),
            "source": "test",
        }
        configure_category_config(
            {
                "variable_categories": ["Food", "Transport", "Income - Misc"],
                "fixed_categories": ["Fixed - Sample"],
                "category_keywords": {},
                "priority_keywords": [],
                "shopping_keywords": [],
                "shopping_categories": {},
                "category_aliases": {},
                "source": "test",
            }
        )
        try:
            sheets = EditableSheets()
            sheets.records[0] = replace(sheets.records[0], input_type="Email", description="Sample cafe")
            sheets.records.append(
                ExpenseRecord(
                    row_number=9,
                    entry_id="fx9001",
                    timestamp="09:00:00",
                    expense_date="2026-09-30",
                    month="2026-09",
                    logged_by="Alex",
                    raw_input="Fixed expense confirmation: Fixed - Sample",
                    amount=Decimal("100.00"),
                    category="Fixed - Sample",
                    description="Fixed - Sample",
                    input_type="Fixed",
                    status="Confirmed",
                    transaction_type="Fixed",
                )
            )
            app, _sheets = app_for(sheets)
            _status, headers, _payload = app.handle(
                "POST",
                "/api/session/widget",
                {"Content-Type": "application/json"},
                json.dumps(sign_widget(111)).encode(),
                secure=True,
            )
            cookie = dict(headers)["Set-Cookie"].split(";", 1)[0]
            signed = {"Content-Type": "application/json", "Cookie": cookie}
            body = {
                "id": "aa1001",
                "source": "expense",
                "field": "category",
                "value": "Fixed - Sample",
            }

            saved_status, _, saved_body = app.handle(
                "POST",
                "/api/dashboard/edit",
                signed,
                json.dumps(body).encode(),
                secure=True,
            )
            self.assertEqual(saved_status, 200)
            saved = next(row for row in sheets.records if row.entry_id == "aa1001")
            self.assertEqual(saved.category, "Fixed - Sample")
            self.assertEqual(saved.transaction_type, "Expense")
            self.assertEqual(saved.input_type, "Email")
            self.assertEqual(sheets.keywords, [("Category Keywords", "sample cafe", "Fixed - Sample")])
            shown = next(item for item in body_json(saved_body)["recent"] if item["id"] == "aa1001")
            self.assertEqual(shown["kind"], "expense")
            self.assertEqual(shown["category"], "Fixed - Sample")
        finally:
            configure_category_config(original)


if __name__ == "__main__":
    unittest.main()
