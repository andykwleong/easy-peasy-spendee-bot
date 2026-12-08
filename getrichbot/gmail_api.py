from __future__ import annotations

import base64
import html
import logging
import re
import threading
import time
from dataclasses import dataclass

from google.auth.transport import requests as google_requests
from google.oauth2 import id_token
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

from getrichbot.email_mail import addresses_in_text

LOGGER = logging.getLogger(__name__)
# Google's cert endpoint usually sends Cache-Control max-age. When it does not,
# keep the certs for one hour. Never keep them longer than a day.
_CERT_CACHE_FALLBACK_SECONDS = 60 * 60
_CERT_CACHE_MAX_SECONDS = 24 * 60 * 60
_MAX_AGE_RE = re.compile(r"(?:^|,\s*)max-age=(\d+)")
_HTML_HEAD_RE = re.compile(r"(?is)<head\b[^>]*>.*?</head>")
_HTML_STYLE_RE = re.compile(r"(?is)<style\b[^>]*>.*?</style>")
_HTML_SCRIPT_RE = re.compile(r"(?is)<script\b[^>]*>.*?</script>")
_HTML_COMMENT_RE = re.compile(r"(?is)<!--.*?-->")
_HTML_BREAK_RE = re.compile(r"(?i)<br\s*/?>|</(?:p|div|tr|li|table)\s*>")
_HTML_CELL_RE = re.compile(r"(?i)</(?:td|th)\s*>")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_HEADER_NAMES = {
    "from",
    "reply-to",
    "resent-from",
    "x-forwarded-for",
    "x-forwarded-to",
    "to",
    "cc",
    "delivered-to",
    "x-original-to",
    "return-path",
}


class HistoryExpired(Exception):
    pass


class HistoryUnlisted(Exception):
    """Another history page was announced, but this page named no record to stop on."""


@dataclass(frozen=True)
class FetchedMail:
    subject: str
    body: str
    addresses: tuple[str, ...]
    sender: str = ""


class GmailApiMailbox:
    """Reads one mailbox. The spreadsheet key is not used."""

    def __init__(self, client_id: str, client_secret: str, refresh_token: str):
        self.client_id = client_id
        self.client_secret = client_secret
        self.refresh_token = refresh_token
        self._service = None

    def watch(self, topic: str) -> str:
        response = (
            self._gmail()
            .users()
            .watch(
                userId="me",
                body={
                    "topicName": topic,
                    "labelIds": ["INBOX"],
                    "labelFilterBehavior": "INCLUDE",
                },
            )
            .execute()
        )
        return str(response.get("historyId") or "")

    def stop(self) -> None:
        self._gmail().users().stop(userId="me").execute()

    def added_since(self, start_history_id: str) -> tuple[list[str], str]:
        message_ids: list[str] = []
        page_token = None
        history_id = start_history_id
        for _page in range(5):
            request = {"userId": "me", "startHistoryId": start_history_id}
            if page_token:
                request["pageToken"] = page_token
            try:
                response = self._gmail().users().history().list(**request).execute()
            except Exception as exc:
                if _is_not_found(exc):
                    raise HistoryExpired(start_history_id) from exc
                raise
            records = response.get("history") or []
            for item in records:
                for message_id in _inbox_message_ids(item):
                    if message_id not in message_ids:
                        message_ids.append(message_id)
            page_token = response.get("nextPageToken")
            if not page_token:
                # The mailbox history id is safe to store only after every page has been read.
                return message_ids, str(response.get("historyId") or history_id)
            history_id = _last_record_id(records)
            if not history_id:
                raise HistoryUnlisted(start_history_id)
        return message_ids, history_id

    def recent_ids(self, limit: int = 20) -> list[str]:
        response = (
            self._gmail()
            .users()
            .messages()
            .list(userId="me", labelIds=["INBOX"], maxResults=limit)
            .execute()
        )
        return [str(item.get("id")) for item in response.get("messages", []) if item.get("id")]

    def fetch(self, message_id: str) -> tuple[str, str, tuple[str, ...]]:
        message = self._gmail().users().messages().get(userId="me", id=message_id, format="full").execute()
        fetched = parse_gmail_message(message)
        return fetched.subject, fetched.body, fetched.addresses, fetched.sender

    def _gmail(self):
        if self._service is None:
            credentials = Credentials(
                token=None,
                refresh_token=self.refresh_token,
                token_uri="https://oauth2.googleapis.com/token",
                client_id=self.client_id,
                client_secret=self.client_secret,
            )
            self._service = build("gmail", "v1", credentials=credentials, cache_discovery=False)
        return self._service


def _inbox_message_ids(item: dict) -> list[str]:
    found: list[str] = []
    for added in item.get("messagesAdded") or []:
        message = added.get("message") or {}
        if _explicit_labels_omit_inbox(message.get("labelIds")):
            continue
        _append_message_id(found, message.get("id"))
    for added in item.get("labelsAdded") or []:
        message = added.get("message") or {}
        if not _labels_mark_inbox(message.get("labelIds"), added.get("labelIds")):
            continue
        _append_message_id(found, message.get("id"))
    if _history_item_names_a_change(item):
        return found
    for message in item.get("messages") or []:
        if _explicit_labels_omit_inbox(message.get("labelIds")):
            continue
        _append_message_id(found, message.get("id"))
    return found


def _explicit_labels_omit_inbox(labels: object) -> bool:
    """A message with its own labels and no INBOX is not inbox mail. Missing labels are not a refusal."""
    if not isinstance(labels, list) or not labels:
        return False
    return all(str(label) != "INBOX" for label in labels)


def _labels_mark_inbox(own_labels: object, added_labels: object) -> bool:
    """INBOX on the message itself counts. Added labels count only when the message has none of its own."""
    if isinstance(own_labels, list) and own_labels:
        return any(str(label) == "INBOX" for label in own_labels)
    if not isinstance(added_labels, list):
        return False
    return any(str(label) == "INBOX" for label in added_labels)


def _last_record_id(records: list) -> str:
    for item in reversed(records):
        if not isinstance(item, dict):
            continue
        record_id = str(item.get("id") or "")
        if record_id:
            return record_id
    return ""


def _history_item_names_a_change(item: dict) -> bool:
    return any(item.get(key) for key in ("messagesAdded", "messagesDeleted", "labelsAdded", "labelsRemoved"))


def _append_message_id(found: list[str], raw: object) -> None:
    message_id = str(raw or "")
    if message_id and message_id not in found:
        found.append(message_id)


def parse_gmail_message(message: dict) -> FetchedMail:
    payload = message.get("payload") or {}
    headers = payload.get("headers") or []
    subject = _header(headers, "Subject")
    address_blob = "\n".join(_header(headers, name) for name in _HEADER_NAMES)
    addresses = addresses_in_text(address_blob + "\n" + _plain_text(payload))
    return FetchedMail(
        subject=subject,
        body=_plain_text(payload),
        addresses=addresses,
        sender=_header(headers, "From"),
    )


class _CertCache:
    """Remembers one Google cert response per URL until its TTL passes.

    The cache lives for the process. Restarting the bot clears it. There is
    no timer. A later verify reads the saved response instead of downloading
    the certs again.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._saved: dict[str, tuple[float, object]] = {}

    def get(self, url: str):
        now = time.monotonic()
        with self._lock:
            saved = self._saved.get(url)
            if saved is None or saved[0] <= now:
                return None
            return saved[1]

    def store(self, url: str, response, ttl_seconds: int) -> None:
        if ttl_seconds <= 0:
            return
        expires = time.monotonic() + ttl_seconds
        with self._lock:
            self._saved[url] = (expires, response)

    def clear(self) -> None:
        with self._lock:
            self._saved.clear()


class _CachingCertRequest:
    """Wraps Google's HTTP request so public cert downloads are reused."""

    def __init__(self, request, cache: _CertCache):
        self._request = request
        self._cache = cache

    def __call__(self, url, method="GET", body=None, headers=None, timeout=None, **kwargs):
        if str(method).upper() == "GET":
            cached = self._cache.get(url)
            if cached is not None:
                return cached
        # Leave timeout unset so Google's request keeps its own default.
        call = {"method": method, "body": body, "headers": headers, **kwargs}
        if timeout is not None:
            call["timeout"] = timeout
        response = self._request(url, **call)
        if str(method).upper() == "GET" and getattr(response, "status", None) == 200:
            self._cache.store(url, response, _cert_ttl_seconds(getattr(response, "headers", None)))
        return response


_cert_cache = _CertCache()
_cert_request = _CachingCertRequest(google_requests.Request(), _cert_cache)


def clear_cert_cache() -> None:
    _cert_cache.clear()


def _cert_ttl_seconds(headers) -> int:
    raw = _cache_control(headers)
    match = _MAX_AGE_RE.search(raw)
    if match is None:
        return _CERT_CACHE_FALLBACK_SECONDS
    seconds = int(match.group(1))
    if seconds <= 0:
        return 0
    return min(seconds, _CERT_CACHE_MAX_SECONDS)


def _cache_control(headers) -> str:
    if not headers:
        return ""
    try:
        pairs = headers.items()
    except AttributeError:
        return ""
    for key, value in pairs:
        if str(key).casefold() == "cache-control":
            return str(value or "")
    return ""


def verify_pubsub_token(token: str, audience: str, expected_email: str | None) -> bool:
    try:
        claim = id_token.verify_oauth2_token(token, _cert_request, audience)
    except Exception:
        LOGGER.info("Rejected a Gmail tap because the Google signature did not match.")
        return False
    if not claim.get("email_verified"):
        return False
    if expected_email and str(claim.get("email", "")).casefold() != expected_email.casefold():
        return False
    return True


def _plain_text(payload: dict) -> str:
    mime = str(payload.get("mimeType") or "")
    data = (payload.get("body") or {}).get("data")
    if mime == "text/plain" and data:
        return _decode_body(str(data))
    parts = [_plain_text(part) for part in payload.get("parts") or []]
    text = "\n".join(part for part in parts if part)
    if text:
        return text
    if data:
        raw = _decode_body(str(data))
        if mime == "text/html":
            return html_to_text(raw)
        return raw
    return ""


def html_to_text(raw: str) -> str:
    """Turn one HTML bank mail into lines a label can start.

    A DBS alert is HTML only. Replacing every tag with a space put To: in the
    middle of a long line, so the name was missed. Style and the page head are
    dropped first, so a To: inside CSS is not a recipient.
    """
    text = raw or ""
    text = _HTML_HEAD_RE.sub(" ", text)
    text = _HTML_STYLE_RE.sub(" ", text)
    text = _HTML_SCRIPT_RE.sub(" ", text)
    text = _HTML_COMMENT_RE.sub(" ", text)
    text = _HTML_BREAK_RE.sub("\n", text)
    text = _HTML_CELL_RE.sub("\t", text)
    text = _HTML_TAG_RE.sub("", text)
    text = html.unescape(text)
    text = text.replace("\u200c", "").replace("\u00a0", " ")
    return "\n".join(line.strip() for line in text.splitlines())


def _header(headers: list[dict], name: str) -> str:
    for item in headers:
        if str(item.get("name", "")).casefold() == name.casefold():
            return str(item.get("value") or "")
    return ""


def _decode_body(data: str) -> str:
    padded = data + "=" * (-len(data) % 4)
    try:
        return base64.urlsafe_b64decode(padded.encode()).decode("utf-8", errors="replace")
    except Exception:
        return ""


def _is_not_found(exc: Exception) -> bool:
    status = getattr(exc, "status_code", None) or getattr(getattr(exc, "resp", None), "status", None)
    return str(status) == "404"
