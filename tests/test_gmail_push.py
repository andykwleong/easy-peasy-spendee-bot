from __future__ import annotations

import base64
import json
import threading
import time
import unittest
from datetime import datetime
from unittest.mock import patch

from getrichbot.bot import EMAIL_SUMMARY_DEBOUNCE_SECONDS
from getrichbot.bot import FinanceBot
from getrichbot.gmail_api import clear_cert_cache
from getrichbot.gmail_api import verify_pubsub_token
from getrichbot.gmail_watch import BACKLOG_KEY
from getrichbot.gmail_watch import HISTORY_KEY
from getrichbot.gmail_watch import PUSH_RETRY_WAITS_SECONDS
from getrichbot.gmail_watch import EmailService
from getrichbot.gmail_watch import WriteOutcome
from getrichbot.gmail_watch import entry_id_for_gmail_message
from getrichbot.models import ExpenseRow
from getrichbot.sheets import SheetsClient
from test_email_duplicate import Settings
from test_email_duplicate import email_row
from test_email_mail import FOODPANDA_BODY
from test_email_mail import PURCHASE_SUBJECT
from test_email_mail import SINGAPORE
from test_email_mail import Context
from test_email_mail import FakeMailbox
from test_email_mail import MemoryState
from test_email_mail import active_settings
from test_email_mail import config_with
from test_email_mail import service_for


class _Exec:
    def __init__(self, action):
        self._action = action

    def execute(self):
        return self._action()


class ImmediatePushTests(unittest.TestCase):
    def test_push_returns_200_before_the_mailbox_work_and_stays_one_at_a_time(self):
        service, mailbox, state, _writer = service_for(config_with())
        state.set(HISTORY_KEY, "100")
        gate = threading.Event()
        started = threading.Event()
        depth = {"current": 0, "max": 0}
        lock = threading.Lock()

        def added_since(start_history_id):
            mailbox.history_calls += 1
            mailbox.start_history = start_history_id
            with lock:
                depth["current"] += 1
                depth["max"] = max(depth["max"], depth["current"])
            started.set()
            self.assertTrue(gate.wait(2))
            with lock:
                depth["current"] -= 1
            return [], "150"

        mailbox.added_since = added_since
        try:
            began = time.monotonic()
            status, payload = service.handle_http("POST", {}, _body())
            elapsed = time.monotonic() - began
            self.assertEqual(status, 200)
            self.assertTrue(payload["ok"])
            self.assertLess(elapsed, 0.3)
            self.assertTrue(started.wait(1))
            self.assertFalse(gate.is_set())

            again = time.monotonic()
            status, payload = service.handle_http("POST", {}, _body())
            self.assertEqual(status, 200)
            self.assertTrue(payload["ok"])
            self.assertLess(time.monotonic() - again, 0.3)
            time.sleep(0.05)
            self.assertEqual(depth["max"], 1)
            self.assertEqual(depth["current"], 1)
        finally:
            gate.set()
        self.assertTrue(service.wait_for_pushes())
        self.assertEqual(depth["max"], 1)

    def test_a_failed_push_is_retried_and_the_bookmark_moves_only_after_success(self):
        service, mailbox, state, writer = service_for(config_with())
        state.set(HISTORY_KEY, "100")
        mailbox.messages["buy"] = (PURCHASE_SUBJECT, FOODPANDA_BODY, ("person-a@example.com",))
        mailbox.next_history = "250"
        attempts = {"count": 0}
        slept = []

        def added_since(start_history_id):
            attempts["count"] += 1
            mailbox.start_history = start_history_id
            if attempts["count"] < 3:
                raise RuntimeError("temporary mailbox problem")
            return ["buy"], "250"

        mailbox.added_since = added_since
        service.push_retry_waits = PUSH_RETRY_WAITS_SECONDS
        service.push_retry_sleep = slept.append

        status, payload = service.handle_http("POST", {}, _body())
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertTrue(service.wait_for_pushes())

        self.assertEqual(PUSH_RETRY_WAITS_SECONDS[:3], (2.0, 4.0, 8.0))
        self.assertEqual(PUSH_RETRY_WAITS_SECONDS[-1], 1800.0)
        self.assertEqual(slept, [2.0, 4.0])
        self.assertEqual(attempts["count"], 3)
        self.assertEqual(len(writer.rows), 1)
        self.assertEqual(state.get(HISTORY_KEY), "250")
        self.assertEqual(writer.rows[0].entry_id, entry_id_for_gmail_message("buy"))


class StartupCatchUpTests(unittest.TestCase):
    def test_startup_catch_up_logs_mail_instead_of_parking_it(self):
        service, mailbox, state, writer = service_for(config_with())
        state.set(HISTORY_KEY, "100")
        mailbox.next_history = "180"
        mailbox.added = ["buy"]
        mailbox.messages["buy"] = (PURCHASE_SUBJECT, FOODPANDA_BODY, ("person-a@example.com",))

        with self.assertLogs("getrichbot.gmail_watch", level="INFO") as logs:
            messages = service.start()
            self.assertTrue(service.wait_for_pushes())

        self.assertEqual(len(writer.rows), 1)
        self.assertEqual(writer.rows[0].description, "fp*Food Panda")
        self.assertEqual(writer.rows[0].entry_id, entry_id_for_gmail_message("buy"))
        self.assertIsNone(state.get(BACKLOG_KEY))
        self.assertEqual(state.get(HISTORY_KEY), "180")
        self.assertEqual(state.get("gmail_message_id:buy"), "logged")
        self.assertFalse(any("backlog" in message.casefold() for message in messages))
        steps = [line for line in logs.output if "step=" in line]
        text = "\n".join(steps)
        self.assertIn("step=fetch", text)
        self.assertIn("step=decide", text)
        self.assertIn("step=append", text)
        self.assertIn("step=mark", text)
        self.assertNotIn("1234", text)
        self.assertNotIn("Food Panda", text)
        self.assertNotIn("18.50", text)

    def test_startup_catch_up_leaves_the_bookmark_when_a_mail_fails(self):
        service, mailbox, state, writer = service_for(config_with())
        state.set(HISTORY_KEY, "100")
        mailbox.added = ["buy"]
        mailbox.messages["buy"] = (PURCHASE_SUBJECT, FOODPANDA_BODY, ("person-a@example.com",))

        def fetch(message_id):
            mailbox.fetch_calls += 1
            raise RuntimeError(f"could not open {message_id}")

        mailbox.fetch = fetch
        service.start()
        self.assertTrue(service.wait_for_pushes())

        self.assertEqual(writer.rows, [])
        self.assertEqual(state.get(HISTORY_KEY), "100")
        self.assertIsNone(state.get(BACKLOG_KEY))


class ReplayTests(unittest.TestCase):
    def test_a_rerun_after_the_append_does_not_write_a_second_row(self):
        mailbox = FakeMailbox()
        mailbox.added = ["crash-mail"]
        mailbox.messages["crash-mail"] = (PURCHASE_SUBJECT, FOODPANDA_BODY, ("person-a@example.com",))
        state = MemoryState()
        state.set(HISTORY_KEY, "100")
        sheet = _SheetRows()

        class Looking(Context):
            def expense_records(self):
                return list(sheet.rows)

        calls = {"n": 0}

        def write(row):
            calls["n"] += 1
            sheet.rows.append(row)
            raise RuntimeError("died after append")

        service = EmailService(
            active_settings(),
            mailbox,
            state,
            Looking(config_with(), ("Food",)),
            write,
            now=lambda: datetime(2026, 10, 5, 9, 0, tzinfo=SINGAPORE),
        )

        with self.assertRaises(RuntimeError):
            service.process_notification("200")

        self.assertEqual(calls["n"], 1)
        self.assertEqual(len(sheet.rows), 1)
        self.assertEqual(state.get(HISTORY_KEY), "100")
        self.assertEqual(
            state.get("gmail_message_id:crash-mail"),
            f"processing:{entry_id_for_gmail_message('crash-mail')}",
        )

        def appended_again(_row):
            raise AssertionError("appended again")

        service.writer = appended_again
        service.process_notification("200")

        self.assertEqual(len(sheet.rows), 1)
        self.assertEqual(sheet.rows[0].entry_id, entry_id_for_gmail_message("crash-mail"))
        self.assertEqual(state.get("gmail_message_id:crash-mail"), "logged")
        self.assertEqual(state.get(HISTORY_KEY), "200")


class RetryScheduleTests(unittest.TestCase):
    def test_retries_continue_past_the_short_waits_and_repeat_the_last_delay(self):
        service, mailbox, state, _writer = service_for(config_with())
        state.set(HISTORY_KEY, "100")
        mailbox.next_history = "180"
        attempts = {"count": 0}
        slept = []

        def added_since(start_history_id):
            attempts["count"] += 1
            if attempts["count"] < 5:
                raise RuntimeError("still down")
            return [], "180"

        mailbox.added_since = added_since
        service.push_retry_waits = (2.0, 4.0)
        service.push_retry_sleep = slept.append
        sent = []
        service._notify = sent.append
        service._notifier_bound = True

        status, payload = service.handle_http("POST", {}, _body())
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertTrue(service.wait_for_pushes())

        self.assertEqual(slept, [2.0, 4.0, 4.0, 4.0])
        self.assertEqual(state.get(HISTORY_KEY), "180")
        self.assertEqual(sent, ["The sheet connection failed before a mail was opened. I will try again."])

    def test_the_daily_job_runs_the_same_catch_up_as_a_tap(self):
        service, mailbox, state, writer = service_for(config_with())
        state.set(HISTORY_KEY, "100")
        mailbox.added = ["buy"]
        mailbox.messages["buy"] = (PURCHASE_SUBJECT, FOODPANDA_BODY, ("person-a@example.com",))

        service.run_daily_catch_up()
        self.assertTrue(service.wait_for_pushes())

        self.assertEqual(mailbox.watch_calls, 1)
        self.assertEqual(len(writer.rows), 1)
        self.assertEqual(state.get(HISTORY_KEY), "200")

        service.pause()
        mailbox.watch_calls = 0
        mailbox.added = ["later"]
        service.run_daily_catch_up()
        self.assertTrue(service.wait_for_pushes())
        self.assertEqual(mailbox.watch_calls, 0)
        self.assertEqual(len(writer.rows), 1)


class CollisionTests(unittest.TestCase):
    def test_a_taken_entry_id_is_not_treated_as_this_mail(self):
        mailbox = FakeMailbox()
        mailbox.added = ["crash-mail"]
        mailbox.messages["crash-mail"] = (PURCHASE_SUBJECT, FOODPANDA_BODY, ("person-a@example.com",))
        state = MemoryState()
        state.set(HISTORY_KEY, "100")
        taken = entry_id_for_gmail_message("crash-mail", 0)
        sheet = _SheetRows()
        sheet.rows.append(_Row(taken))
        context = _Remembering(config_with(), ("Food",), sheet)
        calls = {"n": 0}

        def write(row):
            calls["n"] += 1
            sheet.rows.append(row)
            raise RuntimeError("died after append")

        service = EmailService(
            active_settings(),
            mailbox,
            state,
            context,
            write,
            now=lambda: datetime(2026, 10, 5, 9, 0, tzinfo=SINGAPORE),
        )
        service.push_retry_waits = ()
        chosen = entry_id_for_gmail_message("crash-mail", 1)

        with self.assertRaises(RuntimeError):
            service.process_notification("200")

        self.assertEqual(calls["n"], 1)
        self.assertEqual(state.get("gmail_message_id:crash-mail"), f"processing:{chosen}")
        self.assertEqual([row.entry_id for row in sheet.rows], [taken, chosen])
        self.assertEqual(state.get(HISTORY_KEY), "100")

        def appended_again(_row):
            raise AssertionError("appended again")

        service.writer = appended_again
        service.process_notification("200")

        self.assertEqual([row.entry_id for row in sheet.rows], [taken, chosen])
        self.assertEqual(len(chosen), 6)
        self.assertEqual(state.get("gmail_message_id:crash-mail"), "logged")
        self.assertEqual(state.get(HISTORY_KEY), "200")

    def test_a_second_copy_of_the_same_entry_id_is_removed(self):
        mailbox = FakeMailbox()
        mailbox.added = ["twice"]
        mailbox.messages["twice"] = (PURCHASE_SUBJECT, FOODPANDA_BODY, ("person-a@example.com",))
        state = MemoryState()
        state.set(HISTORY_KEY, "100")
        sheet = _SheetRows()
        context = _Remembering(config_with(), ("Food",), sheet)

        def write(row):
            sheet.rows.append(row)
            sheet.rows.append(_Row(row.entry_id))
            return WriteOutcome(True, "logged")

        service = EmailService(
            active_settings(),
            mailbox,
            state,
            context,
            write,
            now=lambda: datetime(2026, 10, 5, 9, 0, tzinfo=SINGAPORE),
        )
        service.push_retry_waits = ()
        with self.assertLogs("getrichbot.gmail_watch", level="INFO") as logs:
            service.process_notification("200")

        self.assertEqual(len(sheet.rows), 1)
        self.assertEqual(sheet.rows[0].entry_id, entry_id_for_gmail_message("twice", 0))
        self.assertTrue(any("Removed 1 duplicate" in line for line in logs.output))
        self.assertNotIn("1234", "\n".join(logs.output))

    def test_two_cleanups_on_one_sheet_leave_the_first_row(self):
        entry_id = "abc123"
        shared = _CellSheet([[entry_id, "first"], [entry_id, "second"]])
        client = SheetsClient("sheet-id")
        client.service = _SheetApi(shared)
        kept = email_row(entry_id)
        services = [
            _cleanup_service(_SheetContext(client, shared), MemoryState()),
            _cleanup_service(_SheetContext(client, shared), MemoryState()),
        ]

        services[0]._drop_later_copies(kept)
        services[1]._drop_later_copies(kept)

        matches = [row for row in shared.rows if row[0] == entry_id]
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0][1], "first")

    def test_cleanup_writes_the_row_again_when_none_remain(self):
        entry_id = "abc123"
        sheet = _SheetRows()
        sheet.rows.append(_Row(entry_id))
        sheet.rows.append(_Row(entry_id))
        context = _Remembering(config_with(), ("Food",), sheet)

        def wipe(wanted: str) -> bool:
            sheet.rows[:] = [row for row in sheet.rows if str(row.entry_id).casefold() != wanted.casefold()]
            return True

        context.delete_later_duplicate = wipe
        service = _cleanup_service(context, MemoryState())
        kept = email_row(entry_id)
        service._drop_later_copies(kept)

        self.assertEqual([row.entry_id for row in sheet.rows], [entry_id])


class SummaryDebounceTests(unittest.TestCase):
    def test_a_burst_of_emails_rebuilds_the_monthly_summary_once(self):
        sheets = _SummarySheets()
        bot = FinanceBot(Settings(), sheets)
        self.assertEqual(bot.email_summary_debounce_seconds, EMAIL_SUMMARY_DEBOUNCE_SECONDS)
        self.assertEqual(EMAIL_SUMMARY_DEBOUNCE_SECONDS, 2.0)
        bot.email_summary_debounce_seconds = 30

        bot.log_email_row(email_row("one111"))
        bot.log_email_row(email_row("two222"))
        bot.log_email_row(email_row("thr333"))

        self.assertEqual(len(sheets.rows), 3)
        self.assertEqual(sheets.summary_calls, 0)
        self.assertIsNotNone(bot._summary_timer)
        self.assertEqual(bot._summary_timer.interval, 30)
        bot._summary_timer.cancel()
        bot._run_email_summary()
        self.assertEqual(sheets.summary_calls, 1)


class CertCacheTests(unittest.TestCase):
    def tearDown(self):
        clear_cert_cache()

    def test_public_certs_follow_max_age_and_are_not_downloaded_again(self):
        clear_cert_cache()
        calls = []

        class Response:
            status = 200
            headers = {"Cache-Control": "public, max-age=120"}
            data = b"{}"

        def fake(_self, url, method="GET", **_kwargs):
            calls.append((method, url))
            return Response()

        with patch("google.auth.transport.requests.Request.__call__", fake):
            self.assertFalse(verify_pubsub_token("not-a-token", "https://example.test/gmail/push", None))
            self.assertFalse(verify_pubsub_token("not-a-token", "https://example.test/gmail/push", None))

        self.assertEqual(len(calls), 1)
        self.assertIn("certs", calls[0][1])

    def test_max_age_zero_does_not_keep_the_certs(self):
        clear_cert_cache()
        calls = []

        class Response:
            status = 200
            headers = {"Cache-Control": "max-age=0"}
            data = b"{}"

        def fake(_self, url, method="GET", **_kwargs):
            calls.append(url)
            return Response()

        with patch("google.auth.transport.requests.Request.__call__", fake):
            verify_pubsub_token("not-a-token", "https://example.test/gmail/push", None)
            verify_pubsub_token("not-a-token", "https://example.test/gmail/push", None)

        self.assertEqual(len(calls), 2)


class EvalHideTests(unittest.TestCase):
    def test_an_existing_eval_log_tab_is_not_hidden_again(self):
        client = SheetsClient("sheet-id")
        probe = _SheetProbe()
        client.service = probe
        client._tab_ids["Eval Log"] = 9

        self.assertEqual(client._ensure_hidden_sheet("Eval Log"), 9)
        self.assertEqual(probe.batch, [])

        client._tab_ids.clear()
        created = client._ensure_hidden_sheet("Eval Log")

        self.assertEqual(created, 3)
        added = probe.batch[0]["requests"][0]["addSheet"]["properties"]
        self.assertEqual(added["title"], "Eval Log")
        self.assertTrue(added["hidden"])
        probe.batch.clear()
        self.assertEqual(client._ensure_hidden_sheet("Eval Log"), 3)
        self.assertEqual(probe.batch, [])


class _Row:
    def __init__(self, entry_id: str):
        self.entry_id = entry_id


class _Remembering(Context):
    def __init__(self, config, categories, sheet):
        super().__init__(config, categories)
        self.sheet = sheet

    def expense_records(self):
        return list(self.sheet.rows)

    def delete_later_duplicate(self, entry_id: str) -> bool:
        matches = [
            index
            for index, row in enumerate(self.sheet.rows)
            if str(row.entry_id).casefold() == entry_id.casefold()
        ]
        if len(matches) < 2:
            return False
        del self.sheet.rows[matches[-1]]
        return True

    def append_expense(self, row) -> None:
        self.sheet.rows.append(row)


class _SheetRows:
    def __init__(self):
        self.rows = []


class _SummarySheets:
    def __init__(self):
        self.rows = []
        self.summary_calls = 0

    def append_expense(self, sheet_name, row):
        self.rows.append((sheet_name, row))

    def get_expense_records(self, sheet_name, timeout_seconds=None):
        return []

    def update_monthly_summary(self, sheet_name, rows, timeout_seconds=None):
        self.summary_calls += 1


class _SheetProbe:
    def __init__(self):
        self.batch = []
        self.titles: dict[str, int] = {}

    def spreadsheets(self):
        return self

    def get(self, **_kwargs):
        titles = dict(self.titles)

        def run():
            return {
                "sheets": [
                    {"properties": {"title": title, "sheetId": sheet_id}}
                    for title, sheet_id in titles.items()
                ]
            }

        return _Exec(run)

    def batchUpdate(self, **kwargs):
        self.batch.append(kwargs["body"])

        def run():
            for request in kwargs["body"]["requests"]:
                props = request.get("addSheet", {}).get("properties", {})
                title = props.get("title")
                if title:
                    self.titles[title] = 3
            return {}

        return _Exec(run)


def _body() -> bytes:
    encoded = base64.urlsafe_b64encode(
        json.dumps({"emailAddress": "mailbox@example.com", "historyId": "200"}).encode()
    ).decode()
    return json.dumps({"message": {"data": encoded, "messageId": "1"}}).encode()


def _cleanup_service(context, state: MemoryState) -> EmailService:
    service = EmailService(
        active_settings(),
        FakeMailbox(),
        state,
        context,
        lambda row: WriteOutcome(True, "logged"),
        now=lambda: datetime(2026, 10, 5, 9, 0, tzinfo=SINGAPORE),
    )
    service.push_retry_waits = ()
    return service


class _CellSheet:
    def __init__(self, rows: list[list[str]]):
        self.rows = rows


class _SheetValues:
    def __init__(self, sheet: _CellSheet):
        self.sheet = sheet

    def get(self, **_kwargs):
        def run():
            return {"values": [list(row) for row in self.sheet.rows]}

        return _Exec(run)


class _SheetSpreadsheets:
    def __init__(self, sheet: _CellSheet):
        self.sheet = sheet
        self._values = _SheetValues(sheet)

    def values(self):
        return self._values

    def get(self, **_kwargs):
        def run():
            return {"sheets": [{"properties": {"title": "Raw Expenses", "sheetId": 7}}]}

        return _Exec(run)

    def batchUpdate(self, **kwargs):
        def run():
            for request in kwargs["body"]["requests"]:
                start = request["deleteDimension"]["range"]["startIndex"]
                del self.sheet.rows[start - 1]
            return {}

        return _Exec(run)


class _SheetApi:
    def __init__(self, sheet: _CellSheet):
        self._spreadsheets = _SheetSpreadsheets(sheet)

    def spreadsheets(self):
        return self._spreadsheets


class _SheetContext:
    def __init__(self, client: SheetsClient, sheet: _CellSheet):
        self.client = client
        self.sheet = sheet

    def expense_records(self):
        return [_Row(row[0]) for row in self.sheet.rows]

    def delete_later_duplicate(self, entry_id: str) -> bool:
        return bool(self.client.delete_later_duplicate("Raw Expenses", entry_id))

    def append_expense(self, row: ExpenseRow) -> None:
        self.sheet.rows.append([row.entry_id, "restored"])
