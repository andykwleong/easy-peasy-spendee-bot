from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import queue
import threading
import time
from dataclasses import dataclass
from dataclasses import replace
from datetime import date
from datetime import datetime
from decimal import Decimal
from decimal import InvalidOperation
from typing import Callable

from google.auth.exceptions import RefreshError

from getrichbot import categories as category_lists
from getrichbot.email_mail import REASON_DUPLICATE
from getrichbot.email_mail import REASON_LOGGED
from getrichbot.email_mail import REASON_NOT_FOUND
from getrichbot.email_mail import REASON_NOT_WRITTEN
from getrichbot.email_mail import REASON_NO_INCOME_MISC
from getrichbot.email_mail import REASON_REVERSAL
from getrichbot.email_mail import REASON_REVERSAL_MISSING
from getrichbot.email_mail import REASON_SHEET_UNREADABLE
from getrichbot.email_mail import EmailDecision
from getrichbot.email_mail import INCOME_MISC
from getrichbot.email_mail import SINGAPORE_TZ
from getrichbot.email_mail import _entry_id
from getrichbot.email_mail import build_expense_row
from getrichbot.email_mail import email_logged_text
from getrichbot.ai import AIInterpreter
from getrichbot.eval_diagnosis import CODE_FIXES
from getrichbot.eval_diagnosis import DIAGNOSE_REASONS
from getrichbot.eval_diagnosis import MAIL_GONE
from getrichbot.eval_diagnosis import OPENAI_UNAVAILABLE
from getrichbot.eval_diagnosis import STATUS_APPROVED
from getrichbot.eval_diagnosis import STATUS_DISMISSED
from getrichbot.eval_diagnosis import Diagnosis
from getrichbot.eval_diagnosis import DiagnosisOutcome
from getrichbot.eval_diagnosis import cursor_prompt
from getrichbot.eval_diagnosis import diagnose_unlogged
from getrichbot.eval_diagnosis import diagnosis_key
from getrichbot.eval_diagnosis import expense_row_for
from getrichbot.eval_diagnosis import parse_diagnosis
from getrichbot.eval_diagnosis import recheck_stored_proposal
from getrichbot.eval_diagnosis import why_for
from getrichbot.eval_log import eval_sheet_row
from getrichbot.eval_log import failed_message_ids
from getrichbot.eval_log import limit_mail_text
from getrichbot.eval_log import mask_card_digits
from getrichbot.eval_log import parse_eval_rows
from getrichbot.eval_log import valid_message_id
from getrichbot.shop_category import apply_shop_keyword
from getrichbot.shop_category import email_shop_match
from getrichbot.shop_category import shop_choice_state_key
from getrichbot.shop_category import stop_shop_keyword
from getrichbot.shop_lookup import lookup_shop_text
from getrichbot.ai import pick_existing_category
from getrichbot.email_mail import REVERSAL_MISSING_TEXT
from getrichbot.email_mail import decide_mail
from getrichbot.email_mail import REASON_UNKNOWN
from getrichbot.email_mail import skip_marker
from getrichbot.own_accounts import household_accounts
from getrichbot.own_accounts import warn_if_own_accounts_blank
from getrichbot.fx import RateUnavailable
from getrichbot.fx import UnknownCurrency
from getrichbot.fx import bare_sgd_amount
from getrichbot.fx import estimate_sgd
from getrichbot.shop_category import purchase_category
from getrichbot.email_mail import mixed_shop_notice
from getrichbot.gmail_api import GmailApiMailbox
from getrichbot.gmail_api import HistoryExpired
from getrichbot.gmail_api import _is_not_found
from getrichbot.gmail_api import verify_pubsub_token
from getrichbot.models import ExpenseRow

LOGGER = logging.getLogger(__name__)

HISTORY_KEY = "gmail_history_id"
PAUSED_KEY = "gmail_paused"
BACKLOG_KEY = "gmail_backlog_ids"
FX_HOLD_KEY = "fx_hold"
PENDING_CHANNEL_KEY = "gmail_pending_channel"
GMAIL_STOPPED_KEY = "gmail_reading_stopped"
GMAIL_STOPPED_TEXT = "Gmail reading has stopped. You need to sign in again."
_DONE = {"logged", "ignored", "asked", "skipped"}
_DAY_SECONDS = 24 * 60 * 60
_BACKLOG_TEXT = (
    "There is mail I have not logged. "
    "Reply log email backlog to log it, or skip email backlog to leave it."
)
# One background thread handles taps. It does not stop after a few tries,
# because Google already received HTTP 200 and will not retry the tap.
# Waits are 2s, 4s, 8s, then 1, 5, and 15 minutes. After that the same wait
# repeats every 30 minutes. The history bookmark is not moved. A new tap
# wakes the wait early. This is not a second scheduler; the thread sleeps
# between tries. An empty wait list, used by tests, tries once and stops.
PUSH_RETRY_WAITS_SECONDS = (2.0, 4.0, 8.0, 60.0, 300.0, 900.0, 1800.0)
_PROCESSING_PREFIX = "processing:"


@dataclass(frozen=True)
class EmailSettings:
    enabled: bool
    client_id: str
    client_secret: str
    refresh_token: str
    topic: str
    audience: str
    push_service_account: str
    forwarders: dict[str, str]
    chat_id: int | str
    me_label: str
    wife_label: str
    own_account_last4s: str = ""
    own_account_names: str = ""
    own_mobile_last4s: str = ""

    @property
    def active(self) -> bool:
        return bool(self.enabled and self.client_id and self.client_secret and self.refresh_token and self.topic)

    @classmethod
    def from_bot_settings(cls, settings) -> "EmailSettings":
        audience = (getattr(settings, "gmail_pubsub_audience", None) or "").strip()
        public_url = (getattr(settings, "dashboard_public_url", None) or "").strip().rstrip("/")
        if not audience and public_url:
            audience = f"{public_url}/gmail/push"
        forwarders: dict[str, str] = {}
        me_email = (getattr(settings, "me_forwarder_email", None) or "").strip().casefold()
        wife_email = (getattr(settings, "wife_forwarder_email", None) or "").strip().casefold()
        if me_email:
            forwarders[me_email] = settings.me_label
        if wife_email:
            forwarders[wife_email] = settings.wife_label
        return cls(
            enabled=bool(getattr(settings, "email_logging_enabled", False)),
            client_id=(getattr(settings, "gmail_oauth_client_id", None) or "").strip(),
            client_secret=(getattr(settings, "gmail_oauth_client_secret", None) or "").strip(),
            refresh_token=(getattr(settings, "gmail_oauth_refresh_token", None) or "").strip(),
            topic=(getattr(settings, "gmail_pubsub_topic", None) or "").strip(),
            audience=audience,
            push_service_account=(getattr(settings, "gmail_pubsub_service_account", None) or "").strip(),
            forwarders=forwarders,
            chat_id=getattr(settings, "telegram_chat_id", None) or "email",
            me_label=settings.me_label,
            wife_label=settings.wife_label,
            own_account_last4s=(getattr(settings, "own_account_last4s", None) or "").strip(),
            own_account_names=(getattr(settings, "own_account_names", None) or "").strip(),
            own_mobile_last4s=(getattr(settings, "own_mobile_last4s", None) or "").strip(),
        )


@dataclass(frozen=True)
class WriteOutcome:
    logged: bool
    text: str


@dataclass(frozen=True)
class DiagnosisSettle:
    ok: bool
    message: str
    logged: bool = False


@dataclass(frozen=True)
class PushNote:
    history_id: str


class GmailReadingStopped(Exception):
    """Raised after Google rejects the Gmail sign-in. The message is safe to show."""


class _HistoryNotReady(Exception):
    """A tap arrived before the mailbox bookmark was saved. The worker tries again."""


class _GmailReads:
    """Mailbox boundary. A rejected sign-in is noted once. A successful read clears it."""

    def __init__(self, mailbox, service):
        self._mailbox = mailbox
        self._service = service

    def watch(self, topic: str) -> str:
        return self._read(lambda: self._mailbox.watch(topic))

    def stop(self) -> None:
        return self._rejected(lambda: self._mailbox.stop())

    def added_since(self, start_history_id: str):
        return self._read(lambda: self._mailbox.added_since(start_history_id))

    def recent_ids(self, limit: int = 20):
        return self._read(lambda: self._mailbox.recent_ids(limit))

    def fetch(self, message_id: str):
        return self._read(lambda: self._mailbox.fetch(message_id))

    def _read(self, call):
        try:
            result = call()
        except RefreshError:
            self._service._note_gmail_stopped()
            raise GmailReadingStopped(GMAIL_STOPPED_TEXT) from None
        self._service._clear_gmail_stopped()
        return result

    def _rejected(self, call):
        try:
            return call()
        except RefreshError:
            self._service._note_gmail_stopped()
            raise GmailReadingStopped(GMAIL_STOPPED_TEXT) from None


class EmailService:
    def __init__(
        self,
        config: EmailSettings,
        mailbox,
        state,
        context,
        writer: Callable[[ExpenseRow], WriteOutcome],
        *,
        authorize: Callable[[dict[str, str]], bool] | None = None,
        renew_every_seconds: int = _DAY_SECONDS,
        now: Callable[[], datetime] | None = None,
    ):
        self.config = config
        self.mailbox = _GmailReads(mailbox, self)
        self.state = state
        self.context = context
        self.writer = writer
        self._authorize = authorize
        self.renew_every_seconds = renew_every_seconds
        self._now = now or (lambda: datetime.now(SINGAPORE_TZ))
        self._notify = lambda _text: None
        self._notifier_bound = False
        self._queued_notices: list[str] = []
        # Failure sentences already sent since the last successful tap.
        # There is no timer. A tap that returns 200 forgets them, and so does a restart.
        self._told_tap_failures: set[str] = set()
        # Where this thread is in the current tap: before a mail, inside consume,
        # or after consume returned. It is not shared across threads and it is
        # reset on the next tap. There is no timer.
        self._tap_stage = threading.local()
        self._lock = threading.RLock()
        self.eval_log = None
        self.fx_fetch = None
        self.diagnosis_enabled = False
        self.ask_model = None
        self.mark_eval = None
        self.eval_rows = None
        self._diagnosis_queue: queue.Queue = queue.Queue()
        self._diagnosis_lock = threading.Lock()
        self._diagnosis_worker: threading.Thread | None = None
        self._diagnosis_worker_guard = threading.Lock()
        self._approve_guard = threading.Lock()
        self._approve_locks: dict[str, threading.Lock] = {}
        # Taps are answered before this work runs. One daemon thread, started
        # on the first accepted tap, waits until a tap arrives and then runs
        # one at a time. Restarting the bot drops a tap that had not finished.
        # The next tap, or startup catch-up, reads from the saved bookmark.
        self.push_retry_waits = PUSH_RETRY_WAITS_SECONDS
        self.push_retry_sleep = self._sleep_until_retry
        self._push_cv = threading.Condition()
        self._push_needed = False
        self._push_busy = False
        self._push_started = False
        self._push_worker: threading.Thread | None = None

    def bind_notifier(self, loop, send) -> None:
        def notify(text: str) -> None:
            if not text:
                return
            asyncio.run_coroutine_threadsafe(send(text), loop)

        with self._lock:
            self._notify = notify
            self._notifier_bound = True
            queued = list(self._queued_notices)
            self._queued_notices.clear()
        for text in queued:
            if text != GMAIL_STOPPED_TEXT:
                notify(text)
                continue
            if not self._remember_gmail_stopped():
                continue
            try:
                notify(text)
            except Exception:
                self._forget_gmail_stopped()
                LOGGER.error("The Gmail sign-in notice was not sent. Telegram keeps running.")

    def _tell(self, text: str) -> None:
        if not text:
            return
        with self._lock:
            if not self._notifier_bound:
                self._queued_notices.append(text)
                return
            notify = self._notify
        notify(text)

    def _gmail_stopped_marked(self) -> bool:
        return (self.state.get(GMAIL_STOPPED_KEY) or "") == "yes"

    def _remember_gmail_stopped(self) -> bool:
        try:
            with self._lock:
                if self._gmail_stopped_marked():
                    return False
                self.state.set(GMAIL_STOPPED_KEY, "yes")
            return True
        except Exception:
            LOGGER.error("Could not remember that Gmail reading stopped.")
            return False

    def _forget_gmail_stopped(self) -> None:
        try:
            with self._lock:
                if self._gmail_stopped_marked():
                    self.state.set(GMAIL_STOPPED_KEY, "")
        except Exception:
            LOGGER.error("Could not clear the Gmail sign-in marker.")

    def _note_gmail_stopped(self) -> None:
        try:
            with self._lock:
                if self._gmail_stopped_marked():
                    return
                if not self._notifier_bound:
                    if GMAIL_STOPPED_TEXT not in self._queued_notices:
                        self._queued_notices.append(GMAIL_STOPPED_TEXT)
                    return
                notify = self._notify
        except Exception:
            LOGGER.error("Could not remember that Gmail reading stopped.")
            return
        if not self._remember_gmail_stopped():
            return
        try:
            notify(GMAIL_STOPPED_TEXT)
        except Exception:
            self._forget_gmail_stopped()
            LOGGER.error("The Gmail sign-in notice was not sent. Telegram keeps running.")

    def _clear_gmail_stopped(self) -> None:
        with self._lock:
            self._queued_notices = [text for text in self._queued_notices if text != GMAIL_STOPPED_TEXT]
            try:
                marked = self._gmail_stopped_marked()
            except Exception:
                LOGGER.error("Could not read the Gmail sign-in marker.")
                return
            if not marked:
                return
        self._forget_gmail_stopped()

    def _tell_tap_failure(self, text: str) -> None:
        """Send this failure sentence once until a tap succeeds. The next tap is still tried."""
        with self._lock:
            if text in self._told_tap_failures:
                return
            self._told_tap_failures.add(text)
        self._tell(text)

    def _forget_tap_failures(self) -> None:
        with self._lock:
            self._told_tap_failures.clear()

    def start_tap(self, *, pause: Callable[[float], None] | None = None, retry_seconds: float = 15) -> None:
        """Ask Gmail to tap this process. A slow category sheet does not delay this."""
        warn_if_own_accounts_blank(self.config.own_account_last4s, self.config.own_account_names)
        if pause is None:
            pause = time.sleep
        if retry_seconds <= 0:
            raise ValueError("Gmail tap retry wait must be greater than zero.")

        def attempt() -> None:
            while True:
                try:
                    ready = self.open_gmail_tap()
                except GmailReadingStopped:
                    LOGGER.error(GMAIL_STOPPED_TEXT)
                    pause(retry_seconds)
                    continue
                except Exception:
                    LOGGER.exception(
                        "Gmail tap did not start. The page stays up and the tap will be tried again."
                    )
                    pause(retry_seconds)
                    continue
                if ready:
                    return
                pause(retry_seconds)

        threading.Thread(target=attempt, name="gmail-tap", daemon=True).start()

    def open_gmail_tap(self) -> bool:
        """Register the Gmail tap. True means a history bookmark is already in place."""
        with self._lock:
            if not self.config.active or self._paused():
                return True
            topic = self.config.topic
            had_history = bool(self.state.get(HISTORY_KEY))
        history_id = self.mailbox.watch(topic)
        if had_history:
            return True
        if not history_id:
            return False
        with self._lock:
            if not self.state.get(HISTORY_KEY):
                self.state.set(HISTORY_KEY, history_id)
            return bool(self.state.get(HISTORY_KEY))

    def start(self) -> list[str]:
        with self._lock:
            return self._start()

    def _start(self) -> list[str]:
        warn_if_own_accounts_blank(self.config.own_account_last4s, self.config.own_account_names)
        if not self.config.active:
            LOGGER.info("Email logging is off. Gmail watch was not started.")
            return []
        if not self.config.audience:
            LOGGER.warning("The Gmail tap address is not set. Taps will be ignored until it is. The bot still starts.")
        if self._paused():
            LOGGER.info("Email logging is paused. Gmail watch was not started.")
            return self._pending_channel_reminders()
        if not self.state.get(HISTORY_KEY):
            try:
                history_id = self.mailbox.watch(self.config.topic)
            except GmailReadingStopped:
                LOGGER.error(GMAIL_STOPPED_TEXT)
                return []
            except Exception:
                LOGGER.exception("Gmail watch did not start. Telegram still runs.")
                return ["Email logging is turned on, but I could not start the Gmail tap. The chat still works."]
            if history_id:
                self.state.set(HISTORY_KEY, history_id)
            try:
                recent = [message_id for message_id in self.mailbox.recent_ids() if _valid_id(message_id)]
            except GmailReadingStopped:
                LOGGER.error(GMAIL_STOPPED_TEXT)
                recent = []
            except Exception:
                LOGGER.exception("Could not see whether mail was already waiting.")
                recent = []
            messages = self._pending_channel_reminders()
            fresh = [message_id for message_id in recent if not self._done(message_id)]
            if fresh:
                self._hold(fresh)
                messages.append(_BACKLOG_TEXT)
            return messages
        messages = self._pending_channel_reminders()
        # Reading the mail here would block Telegram. The gmail-push thread
        # does that work after start() releases its lock, then sends the lines.
        self._enqueue_push()
        self._renew_quietly()
        return messages

    def renew_watch(self) -> None:
        with self._lock:
            if not self.config.active or self._paused():
                return
            self.mailbox.watch(self.config.topic)

    async def run_daily_renewal(self) -> None:
        while True:
            await asyncio.sleep(self.renew_every_seconds)
            if not self.config.active:
                return
            self.run_daily_catch_up()

    def run_daily_catch_up(self) -> None:
        """Renew the tap, then run the same mail catch-up as a push.

        Once a day, so a tap that is still failing cannot wait longer than that.
        Paused mail is not logged. The catch-up itself runs on gmail-push.
        """
        try:
            self.renew_watch()
        except GmailReadingStopped:
            LOGGER.error(GMAIL_STOPPED_TEXT)
        except Exception:
            LOGGER.exception("Daily Gmail watch renewal failed")
        with self._lock:
            if not self.config.active or self._paused() or not self.state.get(HISTORY_KEY):
                return
        self._enqueue_push()

    def pause(self) -> list[str]:
        with self._lock:
            return self._pause()

    def _pause(self) -> list[str]:
        if not self.config.active:
            return ["Email logging is off."]
        try:
            self.mailbox.stop()
        except GmailReadingStopped:
            LOGGER.error(GMAIL_STOPPED_TEXT)
            self.state.set(PAUSED_KEY, "yes")
            return []
        except Exception:
            LOGGER.exception("Gmail stop failed")
            self.state.set(PAUSED_KEY, "yes")
            return [
                "Email logging is paused here, so I will not log new mail. "
                "I could not reach Gmail to stop the tap. Google may keep tapping for a few minutes. "
                "Nothing was deleted."
            ]
        self.state.set(PAUSED_KEY, "yes")
        return [
            "Email logging is paused. I asked Gmail to stop tapping. "
            "Mail in the mailbox stays, and rows already in the sheet stay."
        ]

    def resume(self) -> list[str]:
        with self._lock:
            return self._resume()

    def _resume(self) -> list[str]:
        if not self.config.active:
            return ["Email logging is off."]
        self.state.set(PAUSED_KEY, "no")
        try:
            message_ids, history_id = self.mailbox.added_since(self.state.get(HISTORY_KEY) or "0")
        except HistoryExpired:
            recovered = self._recover_expired_history()
            if not recovered:
                return []
            return ["Email logging is on again.", *recovered]
        except GmailReadingStopped:
            LOGGER.error(GMAIL_STOPPED_TEXT)
            return []
        except Exception:
            LOGGER.exception("Gmail resume could not look for piled-up mail")
            self._renew_quietly()
            return ["Email logging is on again, but I could not check mail that arrived while it was paused."]
        fresh = [message_id for message_id in message_ids if not self._done(message_id)]
        if fresh:
            self._hold(fresh)
        if history_id:
            self.state.set(HISTORY_KEY, history_id)
        self._renew_quietly()
        messages = ["Email logging is on again."]
        if fresh:
            messages.append(_BACKLOG_TEXT)
        return messages

    def log_backlog(self) -> list[str]:
        with self._lock:
            return self._log_backlog()

    def _log_backlog(self) -> list[str]:
        try:
            message_ids = self._backlog_ids()
        except Exception as exc:
            LOGGER.exception("Could not read the saved mail pile")
            return [_backlog_unread_text(exc)]
        if not message_ids:
            return ["There is no mail pile waiting."]
        notes: list[str] = []
        try:
            for message_id in message_ids:
                notes.extend(self._consume(message_id))
            self.state.set(BACKLOG_KEY, "")
        except GmailReadingStopped:
            LOGGER.error(GMAIL_STOPPED_TEXT)
            return notes
        except Exception as exc:
            LOGGER.exception("Could not log the saved mail pile")
            notes.append(_backlog_failed_text(exc))
            return notes
        notes.append("I finished that mail pile.")
        return notes

    def skip_backlog(self) -> list[str]:
        with self._lock:
            return self._skip_backlog()

    def _skip_backlog(self) -> list[str]:
        message_ids = self._backlog_ids()
        if not message_ids:
            return ["There is no mail pile waiting."]
        for message_id in message_ids:
            self.state.set(_message_key(message_id), "skipped")
        self.state.set(BACKLOG_KEY, "")
        return ["I left that mail pile alone. Nothing new was logged."]

    def choose_channel(self, raw_channel: str) -> list[str]:
        with self._lock:
            return self._choose_channel(raw_channel)

    def _choose_channel(self, raw_channel: str) -> list[str]:
        pending = self._pending_channels()
        if not pending:
            return ["There is no email waiting for a channel."]
        wanted = " ".join(raw_channel.strip().split())
        current = pending[0]
        match = next((channel for channel in current.get("channels", []) if channel.casefold() == wanted.casefold()), None)
        if match is None:
            choices = " or ".join(f"email channel {channel}" for channel in current.get("channels", []))
            return [f"Reply {choices}."]
        amount = _decimal(current.get("amount"))
        if not isinstance(amount, Decimal):
            return ["I could not read the amount for that email, so I have not logged it."]
        decision = EmailDecision(
            action="log",
            kind="purchase",
            amount=amount,
            shop=str(current.get("shop") or ""),
            expense_date=_date(current.get("date")),
            category=str(current.get("category") or ""),
            logged_by=str(current.get("logged_by") or ""),
            payment_method=str(current.get("payment_method") or ""),
            payment_owner=str(current.get("payment_owner") or ""),
            payment_channel=match,
            description=str(current.get("shop") or ""),
        )
        text = self._write(decision, str(current.get("message_id") or ""), "", "")
        self._save_pending(pending[1:])
        return [text] if text else []

    def handle_command(self, text: str) -> list[str]:
        lowered = " ".join(text.casefold().split())
        if lowered == "pause email":
            return self.pause()
        if lowered == "resume email":
            return self.resume()
        if lowered == "log email backlog":
            try:
                return self.log_backlog()
            except GmailReadingStopped:
                LOGGER.error(GMAIL_STOPPED_TEXT)
                return []
            except Exception as exc:
                LOGGER.exception("Could not log the saved mail pile")
                return [_backlog_failed_text(exc)]
        if lowered == "skip email backlog":
            return self.skip_backlog()
        if lowered.startswith("email channel "):
            return self.choose_channel(" ".join(text.split()[2:]))
        return []

    def handle_http(self, method: str, headers: dict[str, str], body: bytes) -> tuple[int, dict]:
        if method != "POST":
            return 405, {"ok": False}
        if not self.config.active:
            return 200, {"ok": True}
        if not self._authorized(headers):
            return 401, {"ok": False}
        note = decode_pubsub_notification(body)
        if note is None:
            return 400, {"ok": False}
        # The signature is good. Answer before any mailbox or sheet work.
        # The tap's history id is not the list to read. The saved bookmark is.
        del note
        self._enqueue_push()
        return 200, {"ok": True}

    def wait_for_pushes(self, timeout: float = 5.0) -> bool:
        """Block until the background tap worker has nothing left to do."""
        deadline = time.monotonic() + timeout
        with self._push_cv:
            while self._push_needed or self._push_busy:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._push_cv.wait(remaining)
            return True

    def _enqueue_push(self) -> None:
        with self._push_cv:
            self._push_needed = True
            LOGGER.info("Gmail push accepted. Work continues on the gmail-push thread.")
            worker = self._push_worker
            if worker is None or not worker.is_alive():
                self._push_started = True
                self._push_worker = threading.Thread(
                    target=self._push_loop,
                    name="gmail-push",
                    daemon=True,
                )
                self._push_worker.start()
            else:
                self._push_cv.notify_all()

    def _push_loop(self) -> None:
        while True:
            with self._push_cv:
                while not self._push_needed:
                    self._push_busy = False
                    self._push_cv.notify_all()
                    self._push_cv.wait()
                self._push_needed = False
                self._push_busy = True
            try:
                self._run_push_attempts()
            except Exception:
                LOGGER.exception("Gmail push worker hit an unexpected error.")
            finally:
                with self._push_cv:
                    self._push_busy = False
                    self._push_cv.notify_all()

    def _sleep_until_retry(self, delay: float) -> None:
        """Wait before the next try. A new tap ends the wait early."""
        if delay <= 0:
            return
        deadline = time.monotonic() + delay
        with self._push_cv:
            while time.monotonic() < deadline:
                if self._push_needed:
                    self._push_needed = False
                    return
                remaining = deadline - time.monotonic()
                self._push_cv.wait(timeout=remaining)

    def _run_push_attempts(self) -> None:
        attempt = 0
        while True:
            attempt += 1
            self._tap_stage.where = "before"
            try:
                self.process_notification("push")
            except HistoryExpired:
                self._recover_expired_on_worker()
                return
            except _HistoryNotReady:
                if not self._retry_push(attempt, "the history bookmark is not ready"):
                    return
                continue
            except GmailReadingStopped:
                LOGGER.error(GMAIL_STOPPED_TEXT)
                if not self._retry_push(attempt, "Gmail sign-in was rejected"):
                    return
                continue
            except Exception as exc:
                where = getattr(self._tap_stage, "where", "before")
                self._tell_tap_failure(_tap_failure_text(exc, where))
                LOGGER.exception("Gmail push work failed on attempt %s.", attempt)
                if not self._retry_push(attempt, "the tap failed"):
                    return
                continue
            self._forget_tap_failures()
            return

    def _recover_expired_on_worker(self) -> None:
        with self._lock:
            texts = self._recover_expired_history()
        for text in texts:
            self._tell(text)

    def _retry_push(self, attempt: int, why: str) -> bool:
        waits = tuple(self.push_retry_waits)
        if not waits:
            LOGGER.error(
                "Gmail push work stopped after %s attempts (%s). The history bookmark was not moved.",
                attempt,
                why,
            )
            return False
        delay = waits[min(attempt - 1, len(waits) - 1)]
        LOGGER.info(
            "Gmail push work will try again in %s seconds (attempt %s, %s). The history bookmark was not moved.",
            delay,
            attempt,
            why,
        )
        self.push_retry_sleep(delay)
        return True

    def process_notification(self, pushed_history_id: str) -> None:
        with self._lock:
            self._process_notification(pushed_history_id)

    def _process_notification(self, _pushed_history_id: str) -> None:
        # The tap carries a history id, not the mail. Listing starts from the id stored earlier.
        for text in self._take_new_mail():
            self._tell(text)

    def _take_new_mail(self) -> list[str]:
        """Log mail since the saved bookmark. The bookmark moves only after that succeeds.

        Caller holds ``_lock``. A backlog pile still parks new ids instead of logging them.
        """
        if not self.config.active or self._paused():
            return []
        stored = self.state.get(HISTORY_KEY)
        if not stored:
            raise _HistoryNotReady()
        message_ids, history_id = self.mailbox.added_since(stored)
        fresh = [message_id for message_id in message_ids if not self._done(message_id)]
        if self._backlog_ids():
            extra = [message_id for message_id in fresh if message_id not in self._backlog_ids()]
            texts: list[str] = []
            if extra:
                self._hold(extra)
                texts.append("More mail arrived while a pile is waiting. I have not logged it.")
            if history_id:
                self.state.set(HISTORY_KEY, history_id)
            return texts
        texts = []
        for message_id in fresh:
            self._tap_stage.where = "message"
            texts.extend(self._consume(message_id))
            self._tap_stage.where = "after"
        if history_id:
            self.state.set(HISTORY_KEY, history_id)
        return texts

    def _consume(self, message_id: str) -> list[str]:
        if self._done(message_id):
            return []
        started = time.perf_counter()
        try:
            fetched = self.mailbox.fetch(message_id)
        except Exception as exc:
            _log_mail_step(message_id, "fetch", started)
            if not _is_not_found(exc):
                raise
            self.state.set(_message_key(message_id), "skipped")
            LOGGER.info("Gmail message %s is no longer in the mailbox, so it was skipped.", message_id)
            self._record_eval(message_id, "", "", result="fail", reason=REASON_NOT_FOUND)
            return []
        started = _log_mail_step(message_id, "fetch", started)
        subject, body, addresses = fetched[0], fetched[1], tuple(fetched[2])
        sender = fetched[3] if len(fetched) > 3 else ""
        if not sender and addresses:
            sender = str(addresses[0])
        try:
            decision = self._decide(subject, body, addresses)
        except Exception:
            _log_mail_step(message_id, "decide", started)
            raise
        _log_mail_step(message_id, "decide", started)
        if decision.action == "skip":
            self.state.set(_message_key(message_id), skip_marker(decision.reason))
            return []
        if decision.action == "review":
            self.state.set(_message_key(message_id), "review")
            self._record_eval(
                message_id,
                sender,
                subject,
                result="fail",
                reason=REASON_UNKNOWN,
                body=body,
                addresses=addresses,
            )
            return []
        if decision.action == "ignore":
            self.state.set(_message_key(message_id), "ignored")
            self._record_eval(
                message_id,
                sender,
                subject,
                result="fail",
                reason=decision.reason or REASON_NOT_WRITTEN,
                body=body,
                addresses=addresses,
            )
            return []
        if decision.action == "ask":
            if decision.fx_hold:
                self._remember_fx(message_id, decision)
            if decision.kind == "channel":
                self._remember_channel(message_id, decision)
                self.state.set(_message_key(message_id), "channel")
            else:
                self.state.set(_message_key(message_id), "asked")
            self._record_eval(
                message_id,
                sender,
                subject,
                result="fail",
                reason=decision.reason or REASON_NOT_WRITTEN,
                body=body,
                addresses=addresses,
            )
            return [decision.text] if decision.text else []
        if decision.action == "reverse":
            removed, text = self._reverse(decision)
            self.state.set(_message_key(message_id), "logged" if removed else "asked")
            if removed:
                reason = REASON_REVERSAL
                result = "pass"
            elif text == REVERSAL_MISSING_TEXT:
                reason = REASON_REVERSAL_MISSING
                result = "fail"
            elif "could not read" in (text or "").casefold():
                reason = REASON_SHEET_UNREADABLE
                result = "fail"
            else:
                reason = REASON_NOT_WRITTEN
                result = "fail"
            self._record_eval(
                message_id,
                sender,
                subject,
                result=result,
                reason=reason,
                body=body,
                addresses=addresses,
            )
            return [text] if text else []
        if decision.action == "log":
            text = self._write(decision, message_id, subject, sender, body, addresses)
            return [text] if text else []
        return []

    def _reverse(self, decision: EmailDecision) -> tuple[bool, str]:
        try:
            records = list(self.context.expense_records())
            methods = tuple(self.context.methods())
        except Exception:
            LOGGER.exception("Could not read expenses for a reversal. Nothing was written.")
            return False, "I could not read the sheet, so I have not removed a row and I have not logged a new one."
        match = match_reversal(
            records,
            methods,
            amount=decision.amount,
            last4=decision.last4,
            shop=decision.shop,
        )
        if match is None:
            return False, REVERSAL_MISSING_TEXT
        try:
            deleted = bool(self.context.delete_expense(match.entry_id))
        except Exception:
            LOGGER.exception("Could not remove the reversed charge. Nothing new was written.")
            return False, "I found the original charge but could not remove it. I have not logged a new row."
        if not deleted:
            return False, REVERSAL_MISSING_TEXT
        return True, reversal_removed_text(match)

    def _write(
        self,
        decision: EmailDecision,
        message_id: str,
        subject: str = "",
        sender: str = "",
        body: str = "",
        addresses: tuple[str, ...] = (),
    ) -> str:
        if decision.category == INCOME_MISC and not self.context.has_income_misc():
            self.state.set(_message_key(message_id), "asked")
            self._record_eval(
                message_id,
                sender,
                subject,
                result="fail",
                reason=REASON_NO_INCOME_MISC,
                body=body,
                addresses=addresses,
            )
            return (
                "I have not logged this. The sheet has no category named exactly "
                "Income - misc, and I will not invent one."
            )
        prior = self._processing_entry_id(message_id)
        if prior:
            # This mail already claimed the id. An existing row is this attempt,
            # not some other expense that happens to share the id.
            entry_id = prior
            found, readable = self._records_for_entry(entry_id)
            if not readable:
                raise RuntimeError("Could not read expenses before logging this mail.")
            already = bool(found)
        else:
            entry_id = self._free_entry_id(message_id)
            already = False
        # Remember the chosen id before the sheet append. A retry reuses it.
        self.state.set(_message_key(message_id), f"{_PROCESSING_PREFIX}{entry_id}")
        row = build_expense_row(
            decision,
            chat_id=self.config.chat_id,
            now=self._now(),
            entry_id=entry_id,
        )
        if already:
            self._drop_later_copies(row)
            self.state.set(_message_key(message_id), "logged")
            self._store_shop_choices(row, decision)
            return email_logged_text(row)
        started = time.perf_counter()
        try:
            outcome = self.writer(row)
        except Exception:
            _log_mail_step(message_id, "append", started)
            raise
        started = _log_mail_step(message_id, "append", started)
        if outcome.logged:
            self._drop_later_copies(row)
        self.state.set(_message_key(message_id), "logged" if outcome.logged else "asked")
        _log_mail_step(message_id, "mark", started)
        started = time.perf_counter()
        text = outcome.text
        if outcome.logged and decision.shop_choices:
            text = mixed_shop_notice(text)
            try:
                self.state.set(shop_choice_state_key(row.entry_id), json.dumps(list(decision.shop_choices)))
            except Exception:
                LOGGER.exception("Could not store the shop category buttons. The purchase is still logged.")
        if outcome.logged:
            reason = decision.reason or REASON_LOGGED
        elif "duplicate" in (outcome.text or "").casefold():
            reason = REASON_DUPLICATE
        else:
            reason = REASON_NOT_WRITTEN
        self._record_eval(
            message_id,
            sender,
            subject,
            result="pass" if outcome.logged else "fail",
            reason=reason,
            entry_id=row.entry_id if outcome.logged else "",
            first_category=decision.category if outcome.logged else "",
            category_source=decision.category_source if outcome.logged else "",
            final_category=decision.category if outcome.logged else "",
            purchase=outcome.logged and decision.kind == "purchase",
            body=body,
            addresses=addresses,
        )
        _log_mail_step(message_id, "eval", started)
        return text

    def _processing_entry_id(self, message_id: str) -> str:
        current = self.state.get(_message_key(message_id)) or ""
        if not current.startswith(_PROCESSING_PREFIX):
            return ""
        saved = current[len(_PROCESSING_PREFIX) :]
        if _is_entry_id(saved):
            return saved
        return ""

    def _free_entry_id(self, message_id: str) -> str:
        """Pick a 6-character id that is not already on the sheet.

        A row is trusted only when this mail's marker is already
        processing:<that id>. Any other row with the hash is a collision.
        """
        seen: set[str] = set()
        for salt in range(32):
            candidate = entry_id_for_gmail_message(message_id, salt)
            if candidate in seen:
                continue
            seen.add(candidate)
            found, readable = self._records_for_entry(candidate)
            if not readable:
                raise RuntimeError("Could not read expenses before logging this mail.")
            if not found:
                return candidate
            LOGGER.info(
                "Gmail mail %s entry id %s is already on the sheet. Choosing another.",
                message_id,
                candidate,
            )
        raise RuntimeError("Could not choose a free entry id for this mail.")

    def _records_for_entry(self, entry_id: str) -> tuple[list, bool]:
        reader = getattr(self.context, "expense_records", None)
        if reader is None:
            return [], True
        try:
            records = list(reader())
        except Exception:
            LOGGER.exception("Could not read expenses before logging this mail.")
            return [], False
        wanted = entry_id.casefold()
        found = [
            record
            for record in records
            if str(getattr(record, "entry_id", "") or "").casefold() == wanted
        ]
        return found, True

    def _drop_later_copies(self, row: ExpenseRow) -> None:
        """If a deploy wrote the same entry id twice, keep the first row.

        The delete itself reads again and refuses to remove the earliest row.
        If that still leaves no row, this writes the kept row once more.
        """
        entry_id = row.entry_id
        deleter = getattr(self.context, "delete_later_duplicate", None)
        removed = 0
        saw_rows = False
        while removed < 5:
            found, readable = self._records_for_entry(entry_id)
            if not readable or len(found) <= 1:
                break
            saw_rows = True
            if deleter is None:
                LOGGER.error(
                    "Gmail entry %s was written %s times and the extra rows could not be removed.",
                    entry_id,
                    len(found),
                )
                return
            try:
                if not deleter(entry_id):
                    break
            except Exception:
                LOGGER.exception("Could not remove a duplicate email row %s.", entry_id)
                return
            removed += 1
        found, readable = self._records_for_entry(entry_id)
        if removed and found:
            LOGGER.info(
                "Removed %s duplicate email row(s) for entry %s. The first row was kept.",
                removed,
                entry_id,
            )
        if not readable or found or not (saw_rows or removed):
            return
        LOGGER.error("Gmail entry %s had no row left after cleanup. Writing it again.", entry_id)
        appender = getattr(self.context, "append_expense", None)
        if appender is None:
            raise RuntimeError("Could not write the email row again after cleanup.")
        appender(row)

    def _store_shop_choices(self, row: ExpenseRow, decision: EmailDecision) -> None:
        if not decision.shop_choices:
            return
        try:
            self.state.set(shop_choice_state_key(row.entry_id), json.dumps(list(decision.shop_choices)))
        except Exception:
            LOGGER.exception("Could not store the shop category buttons. The purchase is still logged.")

    def _record_eval(
        self,
        message_id: str,
        sender: str,
        subject: str,
        *,
        result: str,
        reason: str,
        entry_id: str = "",
        first_category: str = "",
        category_source: str = "",
        final_category: str = "",
        purchase: bool = False,
        body: str = "",
        addresses: tuple[str, ...] = (),
    ) -> None:
        """Append one Eval Log row. A failed append is logged and does not stop the mail."""
        writer = self.eval_log
        row = eval_sheet_row(
            logged_on=self._now().date().isoformat(),
            message_id=message_id,
            sender=sender,
            subject=subject,
            result=result,
            reason=reason,
            entry_id=entry_id,
            first_category=first_category,
            category_source=category_source,
            final_category=final_category,
            purchase=purchase,
        )
        if writer is not None:
            try:
                writer(row)
            except Exception:
                LOGGER.exception("Could not write the Eval Log row. The mail handling was not changed.")
        if result == "pass" or not self.diagnosis_enabled or not (body or "").strip():
            return
        if reason and reason not in DIAGNOSE_REASONS:
            return
        self._enqueue_diagnosis(message_id, subject, body, addresses, reason)

    def open_unlogged(self, message_id: str) -> dict:
        if not valid_message_id(message_id):
            return {"ok": False, "message": "I could not read that mail."}
        try:
            subject, body, addresses = self._fetched_parts(message_id)
        except Exception as exc:
            if _is_not_found(exc) or isinstance(exc, KeyError):
                LOGGER.info("Gmail message %s is no longer in the mailbox.", message_id)
                return {"ok": False, "message": MAIL_GONE}
            LOGGER.exception("Could not read one unlogged mail.")
            return {"ok": False, "message": "I could not read that mail."}
        if not (body or "").strip():
            return {"ok": False, "message": MAIL_GONE}
        reason = self._eval_reason(message_id)
        outcome = self._ensure_diagnosis(message_id, subject, body, addresses, reason)
        prompt = ""
        if outcome.diagnosis is not None:
            public = outcome.diagnosis.eval_page_fields()
            if outcome.diagnosis.prompt_reason:
                expected = outcome.diagnosis.what_i_will_do
                if not outcome.diagnosis.approve:
                    expected = f"Do not log a guessed amount. {outcome.diagnosis.failed_check}".strip()
                prompt = cursor_prompt(outcome.diagnosis.prompt_reason, body, expected)
        else:
            public = {
                "status": "",
                "what_went_wrong": outcome.notice or "I could not check this mail just now.",
                "why_it_failed": why_for(reason) if reason else "",
                "what_i_will_do": "I will not log this mail.",
                "approve": False,
                "failed_check": outcome.notice or OPENAI_UNAVAILABLE,
                "data_fix": "",
                "prompt_reason": reason if reason in CODE_FIXES and outcome.notice == OPENAI_UNAVAILABLE else "",
            }
            if public["prompt_reason"]:
                prompt = cursor_prompt(reason, body, "Do not log a guessed amount.")
        return {
            "ok": True,
            "body": limit_mail_text(body),
            "diagnosis": public,
            "cursor_prompt": prompt,
        }

    def approve_diagnosis(self, message_id: str) -> DiagnosisSettle:
        with self._approve_lock(message_id):
            return self._approve_diagnosis_locked(message_id)

    def _approve_lock(self, message_id: str) -> threading.Lock:
        with self._approve_guard:
            lock = self._approve_locks.get(message_id)
            if lock is None:
                lock = threading.Lock()
                self._approve_locks[message_id] = lock
            return lock

    def _approve_diagnosis_locked(self, message_id: str) -> DiagnosisSettle:
        diagnosis = self._load_diagnosis(message_id)
        if diagnosis is None:
            return DiagnosisSettle(False, "I have not checked this mail yet.")
        if diagnosis.status == STATUS_DISMISSED:
            return DiagnosisSettle(False, "This mail was dismissed. I did not log it.")
        if diagnosis.status == STATUS_APPROVED:
            self._mark_fixed(message_id, diagnosis)
            self._send_notice_once(message_id, diagnosis)
            return DiagnosisSettle(True, "Already approved. I did not log it again.")
        try:
            _subject, body, _addresses = self._fetched_parts(message_id)
        except Exception as exc:
            if _is_not_found(exc) or isinstance(exc, KeyError):
                LOGGER.info("Gmail message %s is no longer in the mailbox.", message_id)
                return DiagnosisSettle(False, MAIL_GONE)
            LOGGER.exception("Could not read a mail before approval.")
            return DiagnosisSettle(False, "I could not read that mail. I did not log an amount.")
        if not (body or "").strip():
            return DiagnosisSettle(False, MAIL_GONE)
        try:
            methods = tuple(self.context.methods())
            categories = tuple(self.context.categories())
        except Exception:
            LOGGER.exception("Could not read cards or categories before approval.")
            return DiagnosisSettle(False, "I could not read the sheet, so I did not log it.")
        reviewed = recheck_stored_proposal(
            diagnosis,
            mask_card_digits(body),
            methods,
            categories,
            getattr(self.context, "channels_for", None),
            self._now().date(),
            fx_fetch=self.fx_fetch,
        )
        if not reviewed.approve or reviewed.proposal is None:
            self._save_diagnosis(message_id, reviewed)
            return DiagnosisSettle(False, reviewed.failed_check or "I will not log this mail.")
        entry_id = reviewed.proposal.entry_id or _entry_id()
        claimed = replace(reviewed, proposal=replace(reviewed.proposal, entry_id=entry_id))
        self._save_diagnosis(message_id, claimed)
        exists, readable = self._entry_state(entry_id)
        if not readable:
            return DiagnosisSettle(False, "I could not read the sheet, so I did not log it.")
        row = expense_row_for(claimed, chat_id=self.config.chat_id, now=self._now())
        if row is None:
            return DiagnosisSettle(False, "I will not log this mail.")
        if exists:
            text = claimed.notice or email_logged_text(row)
            self._finish(message_id, claimed, text, tell=not claimed.told)
            return DiagnosisSettle(True, "Already logged. I did not log it again.")
        if not self._still_unlogged(message_id):
            return DiagnosisSettle(False, "This mail is not waiting to be logged.")
        outcome = self.writer(row)
        if not outcome.logged:
            return DiagnosisSettle(False, outcome.text or "I did not log this mail.")
        text = outcome.text or email_logged_text(row)
        self._finish(message_id, claimed, text, tell=True)
        return DiagnosisSettle(True, text, logged=True)

    def dismiss_diagnosis(self, message_id: str) -> DiagnosisSettle:
        diagnosis = self._load_diagnosis(message_id)
        if diagnosis is None:
            return DiagnosisSettle(False, "I have not checked this mail yet.")
        if diagnosis.status == STATUS_APPROVED:
            return DiagnosisSettle(False, "This mail is already logged. I did not dismiss it.")
        if diagnosis.status == STATUS_DISMISSED:
            return DiagnosisSettle(True, "Already dismissed. I did not log it.")
        self._save_diagnosis(message_id, replace(diagnosis, status=STATUS_DISMISSED, approve=False))
        return DiagnosisSettle(True, "Dismissed. I did not log this mail.")

    def _enqueue_diagnosis(self, message_id: str, subject: str, body: str, addresses: tuple[str, ...], reason: str) -> None:
        self._diagnosis_queue.put((message_id, subject, body, tuple(addresses), reason))
        self._ensure_diagnosis_worker()

    def _ensure_diagnosis_worker(self) -> None:
        with self._diagnosis_worker_guard:
            worker = self._diagnosis_worker
            if worker is not None and worker.is_alive():
                return
            worker = threading.Thread(target=self._diagnosis_loop, name="eval-diagnosis", daemon=True)
            self._diagnosis_worker = worker
            worker.start()

    def _diagnosis_loop(self) -> None:
        while True:
            item = self._diagnosis_queue.get()
            try:
                message_id, subject, body, addresses, reason = item
                self._ensure_diagnosis(message_id, subject, body, addresses, reason)
            except Exception:
                LOGGER.exception("Could not diagnose an unlogged mail. Nothing extra was logged.")
            finally:
                self._diagnosis_queue.task_done()

    def _ensure_diagnosis(self, message_id: str, subject: str, body: str, addresses: tuple[str, ...], reason: str) -> DiagnosisOutcome:
        with self._diagnosis_lock:
            return self._ensure_diagnosis_now(message_id, subject, body, addresses, reason)

    def _ensure_diagnosis_now(self, message_id: str, subject: str, body: str, addresses: tuple[str, ...], reason: str) -> DiagnosisOutcome:
        existing = self._load_diagnosis(message_id)
        if existing is not None:
            return DiagnosisOutcome(existing, "")
        if not self.diagnosis_enabled:
            return DiagnosisOutcome(None, "")
        outcome = self._run_diagnosis(subject, body, addresses, reason)
        if outcome.diagnosis is not None:
            try:
                self._save_diagnosis(message_id, outcome.diagnosis)
            except Exception:
                LOGGER.exception("Could not store the diagnosis. The mail was not logged.")
                return DiagnosisOutcome(None, OPENAI_UNAVAILABLE)
        return outcome

    def _run_diagnosis(self, subject: str, body: str, addresses: tuple[str, ...], reason: str) -> DiagnosisOutcome:
        def ask(text: str, categories: tuple[str, ...]):
            if self.ask_model is None:
                raise RuntimeError("The model is not configured.")
            return self.ask_model(text, categories)

        try:
            methods = tuple(self.context.methods())
            categories = tuple(self.context.categories())
        except Exception:
            LOGGER.exception("Could not read cards or categories for a diagnosis.")
            return DiagnosisOutcome(None, OPENAI_UNAVAILABLE)
        return diagnose_unlogged(
            reason_code=reason,
            subject=subject,
            body=body,
            addresses=addresses,
            forwarders=self.config.forwarders,
            methods=methods,
            categories=categories,
            channels_for=getattr(self.context, "channels_for", None),
            category_for=getattr(self.context, "category_for", None),
            today=self._now().date(),
            ask_model=ask,
            remember_category=getattr(self.context, "remember_category", None),
            expense_records=getattr(self.context, "expense_records", None),
            stop_keyword=getattr(self.context, "stop_shop_keyword", None),
            fx_fetch=self.fx_fetch,
            own_accounts=self._own_accounts(),
        )

    def _finish(self, message_id: str, diagnosis: Diagnosis, text: str, *, tell: bool) -> None:
        ready = replace(diagnosis, status=STATUS_APPROVED, notice=text, approve=False)
        self._save_diagnosis(message_id, ready)
        self._mark_fixed(message_id, ready)
        if not tell or not text:
            return
        self._tell(text)
        self._save_diagnosis(message_id, replace(ready, told=True))

    def _send_notice_once(self, message_id: str, diagnosis: Diagnosis) -> None:
        if diagnosis.told or not diagnosis.notice:
            return
        self._tell(diagnosis.notice)
        self._save_diagnosis(message_id, replace(diagnosis, told=True))

    def _mark_fixed(self, message_id: str, diagnosis: Diagnosis) -> None:
        marker = self.mark_eval
        entry_id = diagnosis.proposal.entry_id if diagnosis.proposal else ""
        if marker is None or not entry_id:
            return
        try:
            marker(message_id, entry_id)
        except Exception:
            LOGGER.exception("Could not mark the Eval Log row as fixed. The expense row was not written again.")

    def _still_unlogged(self, message_id: str) -> bool:
        reader = self.eval_rows
        if reader is None:
            return True
        try:
            rows = reader()
        except Exception:
            LOGGER.exception("Could not read Eval Log before approval.")
            return False
        return message_id in failed_message_ids(rows)

    def _entry_state(self, entry_id: str) -> tuple[bool, bool]:
        reader = getattr(self.context, "expense_records", None)
        if reader is None:
            return False, True
        try:
            records = list(reader())
        except Exception:
            LOGGER.exception("Could not read expenses before logging an approved mail.")
            return False, False
        found = any(str(getattr(record, "entry_id", "") or "") == entry_id for record in records)
        return found, True

    def _eval_reason(self, message_id: str) -> str:
        reader = self.eval_rows
        if reader is None:
            return ""
        try:
            rows = reader()
        except Exception:
            LOGGER.exception("Could not read Eval Log for a diagnosis.")
            return ""
        for row in parse_eval_rows(rows):
            if row.message_id == message_id:
                return row.reason
        return ""

    def _fetched_parts(self, message_id: str) -> tuple[str, str, tuple[str, ...]]:
        fetched = self.mailbox.fetch(message_id)
        subject = str(fetched[0] if fetched else "")
        body = str(fetched[1] if len(fetched) > 1 else "")
        addresses = tuple(fetched[2]) if len(fetched) > 2 else ()
        return subject, body, addresses

    def _load_diagnosis(self, message_id: str) -> Diagnosis | None:
        if not valid_message_id(message_id):
            return None
        raw = self.state.get(diagnosis_key(message_id))
        if not raw:
            return None
        return parse_diagnosis(raw)

    def _save_diagnosis(self, message_id: str, diagnosis: Diagnosis) -> None:
        encoded = diagnosis.to_json()
        if "body" in json.loads(encoded):
            raise RuntimeError("A diagnosis must not store the mail.")
        self.state.set(diagnosis_key(message_id), encoded)

    def read_failed_mail(self, message_id: str) -> str:
        fetched = self.mailbox.fetch(message_id)
        return str(fetched[1] if len(fetched) > 1 else "")

    def _decide(self, subject: str, body: str, addresses: tuple[str, ...]) -> EmailDecision:
        try:
            methods = tuple(self.context.methods())
            categories = tuple(self.context.categories())
        except Exception:
            LOGGER.exception("Could not read card or category setup for an email")
            return EmailDecision(
                action="ask",
                kind="unclear",
                text="I got mail but could not read the card list. I have not logged it.",
                reason=REASON_SHEET_UNREADABLE,
            )
        return decide_mail(
            subject,
            body,
            addresses,
            forwarders=self.config.forwarders,
            methods=methods,
            categories=categories,
            channels_for=self.context.channels_for,
            category_for=self.context.category_for,
            today=self._now().date(),
            fx_fetch=self.fx_fetch,
            remember_category=getattr(self.context, "remember_category", None),
            expense_records=getattr(self.context, "expense_records", None),
            stop_keyword=getattr(self.context, "stop_shop_keyword", None),
            own_accounts=self._own_accounts(),
        )

    def _remember_fx(self, message_id: str, decision: EmailDecision) -> None:
        """One open foreign-amount question. A newer mail replaces it.

        The marker keeps the amount, the date, the shop, and the last 4 digits.
        It does not keep the mail body or the full card number. A restart still
        has it, because it lives in Bot State. Answering clears it.
        """
        payload = {
            "message_id": message_id,
            "kind": decision.fx_hold,
            "amount": format(decision.original_amount or decision.amount or Decimal("0"), "f"),
            "currency": decision.original_currency,
            "date": decision.expense_date.isoformat() if decision.expense_date else "",
            "shop": decision.shop,
            "last4": decision.last4,
            "logged_by": decision.logged_by,
            "payment_method": decision.payment_method,
            "payment_owner": decision.payment_owner,
            "payment_channel": decision.payment_channel,
            "with_fee": (decision.payment_method or "").casefold() != "paynow",
        }
        self.state.set(FX_HOLD_KEY, json.dumps(payload))

    def complete_fx_reply(self, text: str) -> str | None:
        raw = self.state.get(FX_HOLD_KEY)
        if not raw:
            return None
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            return None
        if not isinstance(payload, dict):
            return None
        cleaned = " ".join((text or "").strip().split())
        kind = payload.get("kind")
        if kind == "yen":
            choice = cleaned.casefold()
            if choice not in {"jpy", "cny"}:
                return None
            return self._finish_fx_hold(payload, choice.upper(), None)
        if kind == "rate":
            typed = bare_sgd_amount(cleaned)
            if typed is None:
                return None
            return self._finish_fx_hold(payload, str(payload.get("currency") or ""), typed)
        return None

    def _finish_fx_hold(self, payload: dict, currency: str, typed_sgd: Decimal | None) -> str | None:
        try:
            when = date.fromisoformat(str(payload.get("date") or ""))
            original = Decimal(str(payload.get("amount") or "0"))
        except (ValueError, InvalidOperation):
            return None
        code = (currency or str(payload.get("currency") or "")).upper()
        if typed_sgd is None:
            try:
                estimate = estimate_sgd(
                    original,
                    code,
                    when,
                    fetch=self.fx_fetch,
                    with_fee=bool(payload.get("with_fee", True)),
                )
            except (RateUnavailable, UnknownCurrency):
                return (
                    f"I could not get the {code} rate just now. Nothing was logged. "
                    "Send the SGD amount instead."
                )
            amount = estimate.sgd
            note = estimate.note
            original_currency = code
        else:
            amount = typed_sgd
            original_currency = str(payload.get("currency") or code)
            note = f"{original_currency} {original:.2f} entered as SGD {typed_sgd:.2f} (estimate)"
        try:
            categories = tuple(self.context.categories())
        except Exception:
            LOGGER.exception("Could not read categories while finishing a foreign amount.")
            return "I could not read the category list. Nothing was logged."
        shop = str(payload.get("shop") or "")
        logged_by = str(payload.get("logged_by") or "")
        chosen = purchase_category(
            "",
            shop,
            logged_by,
            categories,
            self.context.category_for,
            getattr(self.context, "remember_category", None),
            getattr(self.context, "expense_records", None),
            getattr(self.context, "stop_shop_keyword", None),
        )
        decision = EmailDecision(
            action="log",
            kind="purchase",
            amount=amount,
            shop=shop,
            last4=str(payload.get("last4") or ""),
            expense_date=when,
            category=chosen.category or "",
            logged_by=logged_by,
            payment_method=str(payload.get("payment_method") or ""),
            payment_owner=str(payload.get("payment_owner") or ""),
            payment_channel=str(payload.get("payment_channel") or ""),
            shop_choices=chosen.choices,
            reason=REASON_LOGGED,
            category_source=chosen.source or "none",
            fx_note=note,
            original_amount=original,
            original_currency=original_currency,
        )
        row = build_expense_row(decision, chat_id=self.config.chat_id, now=self._now())
        outcome = self.writer(row)
        self.state.set(FX_HOLD_KEY, "")
        message_id = str(payload.get("message_id") or "")
        if message_id:
            self.state.set(_message_key(message_id), "logged" if outcome.logged else "asked")
        text = outcome.text
        if outcome.logged and decision.shop_choices:
            text = mixed_shop_notice(text)
            try:
                self.state.set(shop_choice_state_key(row.entry_id), json.dumps(list(decision.shop_choices)))
            except Exception:
                LOGGER.exception("Could not store the shop category buttons. The purchase is still logged.")
        return text

    def _authorized(self, headers: dict[str, str]) -> bool:
        if self._authorize is not None:
            return bool(self._authorize(headers))
        if not self.config.audience:
            return False
        header = headers.get("authorization", "")
        if not header.casefold().startswith("bearer "):
            return False
        token = header.split(" ", 1)[1].strip()
        if not token:
            return False
        return verify_pubsub_token(token, self.config.audience, self.config.push_service_account or None)

    def _recover_expired_history(self) -> list[str]:
        try:
            recent = [message_id for message_id in self.mailbox.recent_ids() if _valid_id(message_id)]
            history_id = self.mailbox.watch(self.config.topic)
        except GmailReadingStopped:
            LOGGER.error(GMAIL_STOPPED_TEXT)
            return []
        except Exception:
            LOGGER.exception("Gmail history expired and the watch could not be renewed")
            return ["I lost my place in the mailbox and could not renew the tap. I have not logged old mail."]
        if history_id:
            self.state.set(HISTORY_KEY, history_id)
        fresh = [message_id for message_id in recent if not self._done(message_id)]
        if fresh:
            self._hold(fresh)
            return ["I lost my place in the mailbox. I have not logged the mail that is already there.", _BACKLOG_TEXT]
        return ["I lost my place in the mailbox. There was no mail pile to log."]

    def _renew_quietly(self) -> None:
        try:
            self.renew_watch()
        except GmailReadingStopped:
            LOGGER.error(GMAIL_STOPPED_TEXT)
        except Exception:
            LOGGER.exception("Gmail watch renewal failed")

    def _hold(self, message_ids: list[str]) -> None:
        merged = list(self._backlog_ids())
        for message_id in message_ids:
            if message_id in merged or self._done(message_id):
                continue
            merged.append(message_id)
            if not _handled_marker(self.state.get(_message_key(message_id)) or ""):
                self.state.set(_message_key(message_id), "backlog")
        self.state.set(BACKLOG_KEY, ",".join(merged))

    def _backlog_ids(self) -> list[str]:
        raw = self.state.get(BACKLOG_KEY) or ""
        return [part for part in raw.split(",") if _valid_id(part)]

    def _paused(self) -> bool:
        return (self.state.get(PAUSED_KEY) or "").casefold() == "yes"

    def _own_accounts(self):
        return household_accounts(
            self.config.own_account_last4s,
            self.config.own_account_names,
            self.config.own_mobile_last4s,
        )

    def _done(self, message_id: str) -> bool:
        return _handled_marker(self.state.get(_message_key(message_id)) or "")

    def _remember_channel(self, message_id: str, decision: EmailDecision) -> None:
        pending = [
            item
            for item in self._pending_channels()
            if item.get("message_id") != message_id
        ]
        pending.append(
            {
                "message_id": message_id,
                "amount": f"{decision.amount:.2f}" if decision.amount is not None else "",
                "shop": decision.shop,
                "date": decision.expense_date.isoformat() if decision.expense_date else "",
                "category": decision.category,
                "logged_by": decision.logged_by,
                "payment_method": decision.payment_method,
                "payment_owner": decision.payment_owner,
                "channels": list(decision.channels),
            }
        )
        self._save_pending(pending)

    def _pending_channels(self) -> list[dict]:
        raw = self.state.get(PENDING_CHANNEL_KEY) or ""
        if not raw:
            return []
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return []
        if not isinstance(data, list):
            return []
        return [item for item in data if isinstance(item, dict)]

    def _save_pending(self, pending: list[dict]) -> None:
        if pending:
            self.state.set(PENDING_CHANNEL_KEY, json.dumps(pending))
            return
        self.state.set(PENDING_CHANNEL_KEY, "")

    def _pending_channel_reminders(self) -> list[str]:
        pending = self._pending_channels()
        if not pending:
            return []
        current = pending[0]
        shop = current.get("shop") or "that shop"
        choices = " or ".join(f"email channel {channel}" for channel in current.get("channels", []))
        return [f"A purchase at {shop} is still waiting for a channel. Reply {choices}."]


def match_reversal(records, methods, *, amount: Decimal | None, last4: str, shop: str):
    """Return the latest expense whose amount, card last 4, and shop text match."""
    needle = " ".join((shop or "").casefold().split())
    if amount is None or len(last4) != 4 or not last4.isdigit() or len(needle) < 3:
        return None
    found = None
    for record in records:
        if (record.status or "").casefold() != "confirmed":
            continue
        if (record.transaction_type or "Expense").casefold() == "income":
            continue
        if record.amount != amount:
            continue
        if _record_last4(record, methods) != last4:
            continue
        if not _shop_contained(needle, record):
            continue
        found = record
    return found


def reversal_removed_text(record) -> str:
    try:
        when = datetime.fromisoformat(record.expense_date).strftime("%-d %B %Y")
    except ValueError:
        when = record.expense_date
    place = f" at {record.description}" if (record.description or "").strip() else ""
    return (
        "The original charge was reversed and removed. "
        f"Deleted ${record.amount:.2f}{place} logged as {record.category} - {when} [{record.entry_id}]."
    )


def _record_last4(record, methods) -> str:
    name = (record.payment_method or "").casefold()
    if not name:
        return ""
    owner = (record.payment_owner or record.logged_by or "").casefold()
    for method in methods:
        if method.name.casefold() == name and method.owner.casefold() == owner:
            return method.last4 or ""
    return ""


def _shop_contained(needle: str, record) -> bool:
    for raw in (record.description, record.raw_input):
        haystack = " ".join((raw or "").casefold().split())
        if len(haystack) < 3:
            continue
        if needle in haystack or haystack in needle:
            return True
    return False


class SheetBotState:
    def __init__(self, sheets, sheet_name: str):
        self.sheets = sheets
        self.sheet_name = sheet_name

    def get(self, key: str) -> str | None:
        return self.sheets.get_state_value(self.sheet_name, key)

    def set(self, key: str, value: str) -> None:
        self.sheets.set_state_value(self.sheet_name, key, value)


class BotEmailContext:
    def __init__(self, bot):
        self.bot = bot

    def methods(self):
        return self.bot._load_payment_config().payment_methods

    def categories(self) -> tuple[str, ...]:
        if category_lists.CONFIG_SOURCE == "fallback":
            return ()
        return tuple(category_lists.ALL_CATEGORIES)

    def has_income_misc(self) -> bool:
        return INCOME_MISC in self.categories()

    def channels_for(self, owner: str, payment_method: str) -> tuple[str, ...]:
        return self.bot._load_payment_config().channel_options_for(owner, payment_method)

    def expense_records(self):
        return self.bot.sheets.get_expense_records(self.bot.settings.raw_expenses_sheet)

    def delete_expense(self, entry_id: str) -> bool:
        deleted = self.bot.sheets.delete_entry_by_id(self.bot.settings.raw_expenses_sheet, entry_id)
        if deleted:
            self.bot._refresh_monthly_summary()
        return deleted

    def delete_later_duplicate(self, entry_id: str) -> bool:
        return bool(
            self.bot.sheets.delete_later_duplicate(self.bot.settings.raw_expenses_sheet, entry_id)
        )

    def append_expense(self, row: ExpenseRow) -> None:
        self.bot.sheets.append_expense(self.bot.settings.raw_expenses_sheet, row)

    def remember_category(self, keyword: str, category: str) -> None:
        settings = self.bot.settings
        apply_shop_keyword(self.bot.sheets, settings.category_keywords_sheet, keyword, category)

    def stop_shop_keyword(self, shop: str) -> None:
        settings = self.bot.settings
        stop_shop_keyword(self.bot.sheets, settings.category_keywords_sheet, shop)

    def category_for(self, shop: str, logged_by: str, body: str = "") -> str | None:
        del body
        if not self.categories():
            return None
        settings = self.bot.settings

        def save(keyword: str, category: str) -> None:
            apply_shop_keyword(self.bot.sheets, settings.category_keywords_sheet, keyword, category)

        def lookup(query: str) -> str | None:
            return lookup_shop_text(query, settings.exa_api_key)

        def ask(query: str, description: str, categories: tuple[str, ...]) -> str | None:
            return pick_existing_category(
                query,
                description,
                categories,
                settings.openai_api_key,
                settings.openai_model,
            )

        matched = email_shop_match(
            shop,
            logged_by,
            settings.me_label,
            settings.wife_label,
            self.categories(),
            lookup,
            save,
            ask,
        )
        category = matched.category or ""
        source = matched.source if category else "none"
        return category, source


def attach_email(bot, settings, sheets) -> EmailService:
    config = EmailSettings.from_bot_settings(settings)
    if config.active:
        mailbox = GmailApiMailbox(config.client_id, config.client_secret, config.refresh_token)
    else:
        mailbox = InactiveMailbox()
    service = EmailService(
        config=config,
        mailbox=mailbox,
        state=SheetBotState(sheets, settings.bot_state_sheet),
        context=BotEmailContext(bot),
        writer=bot.log_email_row,
    )
    service.eval_log = sheets.append_eval_log
    service.diagnosis_enabled = True
    service.eval_rows = sheets.get_eval_log_rows
    service.mark_eval = sheets.mark_eval_fixed

    def ask(text: str, categories: tuple[str, ...]):
        key = (getattr(settings, "openai_api_key", None) or "").strip()
        model = getattr(settings, "openai_model", "") or ""
        if not key or not model:
            raise RuntimeError("The model is not configured.")
        return AIInterpreter(key, model).read_unlogged_mail(text, categories)

    service.ask_model = ask
    bot.email_service = service
    return service


class InactiveMailbox:
    def watch(self, topic: str) -> str:
        raise RuntimeError("Email logging is off.")

    def stop(self) -> None:
        raise RuntimeError("Email logging is off.")

    def added_since(self, start_history_id: str) -> tuple[list[str], str]:
        raise RuntimeError("Email logging is off.")

    def recent_ids(self, limit: int = 20) -> list[str]:
        raise RuntimeError("Email logging is off.")

    def fetch(self, message_id: str) -> tuple[str, str, tuple[str, ...]]:
        raise RuntimeError("Email logging is off.")


def decode_pubsub_notification(body: bytes) -> PushNote | None:
    try:
        payload = json.loads(body.decode())
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    message = payload.get("message")
    if not isinstance(message, dict):
        return None
    data = message.get("data")
    if not isinstance(data, str) or not data:
        return None
    padded = data + "=" * (-len(data) % 4)
    try:
        decoded = json.loads(base64.urlsafe_b64decode(padded.encode()).decode())
    except Exception:
        return None
    if not isinstance(decoded, dict):
        return None
    history_id = str(decoded.get("historyId") or "")
    if not history_id:
        return None
    return PushNote(history_id=history_id)


def is_email_command(text: str) -> bool:
    lowered = " ".join(text.casefold().split())
    return lowered in {
        "pause email",
        "resume email",
        "log email backlog",
        "skip email backlog",
    } or lowered.startswith("email channel ")


def _response_status(exc: Exception) -> str:
    status = getattr(exc, "status_code", None) or getattr(getattr(exc, "resp", None), "status", None)
    return str(status or "")


def _backlog_unread_text(exc: Exception) -> str:
    if _response_status(exc) == "429":
        return "The sheet limit stopped me from reading the mail pile, so nothing was logged."
    return "I could not read the mail pile, so nothing was logged."


def _backlog_failed_text(exc: Exception) -> str:
    if _response_status(exc) == "429":
        return "The sheet limit stopped me, so the mail pile was not logged."
    return "The mail pile was not logged."


def _email_failure_text(exc: Exception) -> str:
    if _response_status(exc) == "429":
        return "The sheet limit stopped me from logging this mail."
    return "This mail was not logged."


def _tap_failure_text(exc: Exception, where: str) -> str:
    """A tap that failed before a mail was opened must not say that mail was not logged."""
    if where != "before":
        return _email_failure_text(exc)
    if _response_status(exc) == "429":
        return "The sheet limit stopped the tap before a mail was opened."
    return "The sheet connection failed before a mail was opened. I will try again."


def _handled_marker(value: str) -> bool:
    marker = value or ""
    return marker in _DONE or marker == "review" or marker.startswith("skipped:")


def _message_key(message_id: str) -> str:
    return f"gmail_message_id:{message_id}"


def entry_id_for_gmail_message(message_id: str, salt: int = 0) -> str:
    """6-character entry id for one Gmail message and one salt.

    Raw Expenses already has an entry id column, so nothing new is added.
    The id is the first 6 hex characters of sha256("gmail:" + message id + ":" + salt).
    Salt 0 is the first try. A higher salt is used only when that id is already
    on the sheet and this mail has not claimed it. The mail body and card
    digits are not part of the id.
    """
    digest = hashlib.sha256(f"gmail:{message_id}:{salt}".encode("utf-8")).hexdigest()
    return digest[:6]


def _is_entry_id(value: str) -> bool:
    return len(value) == 6 and all(char in "0123456789abcdef" for char in value)


def _log_mail_step(message_id: str, step: str, started: float) -> float:
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    LOGGER.info("Gmail mail %s step=%s ms=%s", message_id, step, elapsed_ms)
    return time.perf_counter()


def _valid_id(message_id: str) -> bool:
    return bool(message_id) and all(char.isalnum() or char in "-_" for char in message_id)


def _decimal(value) -> Decimal | None:
    try:
        return Decimal(str(value))
    except Exception:
        return None


def _date(value) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        return None
