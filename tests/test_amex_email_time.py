from __future__ import annotations

import base64
import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from getrichbot.email_mail import SINGAPORE_TZ
from getrichbot.fx import clear_rate_cache
from getrichbot.gmail_api import FetchedMail
from getrichbot.gmail_api import GmailApiMailbox
from getrichbot.gmail_api import parse_gmail_message
from getrichbot.gmail_watch import HISTORY_KEY
from test_email_mail import config_with
from test_email_mail import service_for

SGT = ZoneInfo("Asia/Singapore")
NOW = datetime(2026, 12, 11, 0, 17, 55, tzinfo=SGT)
EMAIL_AT = datetime(2026, 12, 11, 0, 17, 36, tzinfo=SGT)
HEADER_UTC = "Thu, 10 Dec 2026 16:17:36 +0000"
INTERNAL_MS = "1796919456000"
AMEX_BODY = (
    "A transaction of SGD36.45 has been approved on your American Express Card "
    "ending in 1234 at SAMPLE SHOP on 10 Dec 2026 9:17:36 AM."
)
UOB_BODY = (
    "A transaction of SGD 36.45 was made with your UOB Card ending 1234 "
    "on 10 Dec 2026 at SAMPLE SHOP."
)
USD_BODY = (
    "A transaction of USD 20.00 has been approved on your American Express Card "
    "ending in 1234 at SAMPLE SHOP on 10 Dec 2026 9:17:36 AM."
)
LOOSE_BODY = "Charged 36.45 at SAMPLE SHOP on 10 Dec 2026. Card ending 1234."


def _message(body: str, sender: str, date_header: str | None, internal_ms: str | None = None) -> dict:
    headers = [
        {"name": "Subject", "value": "Card Transaction Update"},
        {"name": "From", "value": sender},
        {"name": "To", "value": "person-a@example.com"},
    ]
    if date_header is not None:
        headers.append({"name": "Date", "value": date_header})
    encoded = base64.urlsafe_b64encode(body.encode()).decode().rstrip("=")
    message = {
        "payload": {
            "mimeType": "text/plain",
            "headers": headers,
            "body": {"data": encoded},
        }
    }
    if internal_ms is not None:
        message["internalDate"] = internal_ms
    return message


class _Execute:
    def __init__(self, payload):
        self.payload = payload

    def execute(self):
        return self.payload


class _Messages:
    def __init__(self, payload):
        self.payload = payload

    def get(self, **_kwargs):
        return _Execute(self.payload)


class _Users:
    def __init__(self, payload):
        self._messages = _Messages(payload)

    def messages(self):
        return self._messages


class _Service:
    def __init__(self, payload):
        self._users = _Users(payload)

    def users(self):
        return self._users


def _fetch(message: dict):
    mailbox = GmailApiMailbox("client", "secret", "refresh")
    mailbox._service = _Service(message)
    return mailbox.fetch("mail-1")


def _sheet_when(row) -> tuple[str, str]:
    values = row.to_sheet_row()
    return values[2], values[1]


class GmailTimestampTests(unittest.TestCase):
    def test_fetched_mail_without_a_timestamp_still_constructs(self):
        mail = FetchedMail("Subject", "body", ("person-a@example.com",))
        self.assertEqual(mail.sender, "")
        self.assertIsNone(mail.received_at)
        named = FetchedMail("Subject", "body", (), "AmericanExpress@welcome.americanexpress.com")
        self.assertEqual(named.sender, "AmericanExpress@welcome.americanexpress.com")
        self.assertIsNone(named.received_at)

    def test_date_header_with_a_timezone_offset_becomes_singapore_time(self):
        message = _message(AMEX_BODY, "AmericanExpress@welcome.americanexpress.com", HEADER_UTC)
        fetched = parse_gmail_message(message)
        self.assertEqual(fetched.received_at, EMAIL_AT)
        subject, body, addresses, sender, received_at = _fetch(message)
        self.assertEqual(subject, "Card Transaction Update")
        self.assertIn("SAMPLE SHOP", body)
        self.assertIn("americanexpress@welcome.americanexpress.com", addresses)
        self.assertIn("AmericanExpress", sender)
        self.assertEqual(received_at, EMAIL_AT)

    def test_a_naive_date_header_is_read_as_utc(self):
        message = _message(AMEX_BODY, "AmericanExpress@welcome.americanexpress.com", "11 Dec 2026 00:17:36")
        self.assertEqual(
            parse_gmail_message(message).received_at,
            datetime(2026, 12, 11, 8, 17, 36, tzinfo=SINGAPORE_TZ),
        )

    def test_an_invalid_date_header_uses_internal_date(self):
        message = _message(
            AMEX_BODY,
            "AmericanExpress@welcome.americanexpress.com",
            "not a date",
            INTERNAL_MS,
        )
        self.assertEqual(parse_gmail_message(message).received_at, EMAIL_AT)

    def test_a_missing_date_header_uses_internal_date(self):
        message = _message(AMEX_BODY, "AmericanExpress@welcome.americanexpress.com", None, INTERNAL_MS)
        self.assertEqual(parse_gmail_message(message).received_at, EMAIL_AT)

    def test_missing_date_and_internal_date_have_no_timestamp(self):
        message = _message(AMEX_BODY, "AmericanExpress@welcome.americanexpress.com", None)
        self.assertIsNone(parse_gmail_message(message).received_at)
        broken = _message(AMEX_BODY, "AmericanExpress@welcome.americanexpress.com", "not a date", "later")
        self.assertIsNone(parse_gmail_message(broken).received_at)


class AmexSavedClockTests(unittest.TestCase):
    def setUp(self):
        clear_rate_cache()

    def _save(self, message_id: str, fetched, fx_fetch=None):
        service, mailbox, state, writer = service_for(config_with(last4="1234"))
        service._now = lambda: NOW
        service.fx_fetch = fx_fetch
        state.set(HISTORY_KEY, "100")
        mailbox.added = [message_id]
        mailbox.messages[message_id] = fetched
        service.process_notification("200")
        return writer

    def test_an_amex_charge_after_midnight_uses_the_email_time(self):
        message = _message(AMEX_BODY, "AmericanExpress@welcome.americanexpress.com", HEADER_UTC)
        writer = self._save("amex-night", _fetch(message))
        self.assertEqual(len(writer.rows), 1)
        self.assertEqual(_sheet_when(writer.rows[0]), ("2026-12-11", "00:17:36"))

    def test_amex_fx_uses_the_singapore_email_date(self):
        calls = []

        def fetch(url):
            calls.append(url)
            return '{"base":"USD","quote":"SGD","rate":"1.2900"}'

        message = _message(USD_BODY, "AmericanExpress@welcome.americanexpress.com", HEADER_UTC)
        writer = self._save("amex-usd", _fetch(message), fx_fetch=fetch)
        self.assertEqual(len(writer.rows), 1)
        self.assertEqual(calls, ["https://api.frankfurter.dev/v2/rate/usd/sgd?date=2026-12-11"])
        self.assertEqual(_sheet_when(writer.rows[0]), ("2026-12-11", "00:17:36"))

    def test_amex_without_an_email_timestamp_uses_singapore_now(self):
        message = _message(AMEX_BODY, "AmericanExpress@welcome.americanexpress.com", None)
        writer = self._save("amex-now", _fetch(message))
        self.assertEqual(len(writer.rows), 1)
        self.assertEqual(_sheet_when(writer.rows[0]), ("2026-12-11", "00:17:55"))

    def test_a_uob_charge_keeps_the_date_printed_in_the_body(self):
        message = _message(UOB_BODY, "unialerts@uobgroup.com", HEADER_UTC)
        writer = self._save("uob-night", _fetch(message))
        self.assertEqual(len(writer.rows), 1)
        self.assertEqual(_sheet_when(writer.rows[0]), ("2026-12-10", "00:17:55"))


class AmexApprovalClockTests(unittest.TestCase):
    def test_approving_an_unlogged_amex_mail_uses_the_email_time(self):
        message = _message(LOOSE_BODY, "AmericanExpress@welcome.americanexpress.com", HEADER_UTC)
        service, mailbox, _state, writer = service_for(config_with(last4="1234"))
        service._now = lambda: datetime(2026, 12, 11, 8, 0, 0, tzinfo=SGT)
        service.diagnosis_enabled = True
        service.ask_model = lambda _text, _categories: {
            "what_went_wrong": "The amount rules missed this charge.",
            "amount": "36.45",
            "currency": "SGD",
            "expense_date": "2026-12-10",
            "shop": "SAMPLE SHOP",
            "card_last4": "1234",
            "category": "Food",
            "confidence": 0.8,
        }
        mailbox.messages["amex-loose"] = _fetch(message)
        opened = service.open_unlogged("amex-loose")
        self.assertTrue(opened["ok"])
        self.assertTrue(opened["diagnosis"]["approve"])
        self.assertIn("11 Dec", opened["diagnosis"]["what_i_will_do"])
        result = service.approve_diagnosis("amex-loose")
        self.assertTrue(result.logged)
        self.assertEqual(len(writer.rows), 1)
        self.assertEqual(_sheet_when(writer.rows[0]), ("2026-12-11", "00:17:36"))


if __name__ == "__main__":
    unittest.main()
