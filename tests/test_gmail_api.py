from __future__ import annotations

import json
import logging
import threading
import time
import unittest
from io import StringIO
from unittest.mock import patch

import rsa
from google.auth import jwt as google_jwt
from google.auth.crypt import rsa as google_rsa
from google.oauth2 import id_token
from googleapiclient._auth import with_scopes

import getrichbot.gmail_api as gmail_api
from getrichbot.gmail_api import GmailApiMailbox, verify_pubsub_token

_READONLY = "https://www.googleapis.com/auth/gmail.readonly"


class GmailRefreshScopeTests(unittest.TestCase):
    def test_refresh_omits_scope_and_does_not_log_the_token(self):
        refresh_token = "refresh-token-value"
        client_secret = "client-secret-value"
        access_token = "access-token-value"
        built = {}

        def fake_build(api, version, credentials=None, cache_discovery=False):
            built["credentials"] = credentials
            return object()

        bodies = []

        def fake_token_request(request, token_uri, body, headers=None):
            bodies.append(dict(body))
            return True, {"access_token": access_token, "expires_in": 3600}, False

        stream = StringIO()
        handler = logging.StreamHandler(stream)
        root = logging.getLogger()
        root.addHandler(handler)
        previous_level = root.level
        root.setLevel(logging.DEBUG)
        try:
            with patch("getrichbot.gmail_api.build", fake_build):
                mailbox = GmailApiMailbox("client-id-value", client_secret, refresh_token)
                mailbox._gmail()
            credentials = with_scopes(built["credentials"], [_READONLY])
            with patch("google.oauth2._client._token_endpoint_request_no_throw", fake_token_request):
                credentials.refresh(object())
        finally:
            root.removeHandler(handler)
            root.setLevel(previous_level)

        self.assertEqual(len(bodies), 1)
        self.assertNotIn("scope", bodies[0])
        self.assertEqual(bodies[0]["refresh_token"], refresh_token)
        self.assertEqual(bodies[0]["client_secret"], client_secret)
        logged = stream.getvalue()
        self.assertNotIn(refresh_token, logged)
        self.assertNotIn(client_secret, logged)
        self.assertNotIn(access_token, logged)


_AUDIENCE = "https://example.com/gmail/push"
_EMAIL = "push-test@example.com"
_ONE_DAY = 24 * 60 * 60


class _HttpResponse:
    def __init__(self, data: bytes, headers: dict[str, str]):
        self.status = 200
        self.data = data
        self.headers = headers


class _CertHttp:
    """Stand-in for Google's certificate endpoint. Counts real downloads only."""

    def __init__(self, batches: list[tuple[dict[str, str], str | None]]):
        self._batches = list(batches)
        self.calls = 0
        self.urls: list[str] = []
        self.delay = 0.0
        self._lock = threading.Lock()

    def __call__(self, url, method="GET", body=None, headers=None, timeout=None, **kwargs):
        if self.delay:
            time.sleep(self.delay)
        with self._lock:
            self.calls += 1
            self.urls.append(url)
            certs, cache_control = self._batches.pop(0)
        header_map = {}
        if cache_control is not None:
            header_map["Cache-Control"] = cache_control
        return _HttpResponse(json.dumps(certs).encode("utf-8"), header_map)


def _signer(private_pem: bytes, key_id: str):
    return google_rsa.RSASigner.from_string(private_pem, key_id=key_id)


def _public_pem(public_key) -> str:
    pem = public_key.save_pkcs1()
    if isinstance(pem, bytes):
        return pem.decode("ascii")
    return pem


def _token(signer, key_id: str, *, email: str = _EMAIL) -> str:
    now = int(time.time())
    payload = {
        "iss": "https://accounts.google.com",
        "aud": _AUDIENCE,
        "iat": now - 30,
        "exp": now + 600,
        "email": email,
        "email_verified": True,
    }
    return google_jwt.encode(signer, payload, key_id=key_id).decode("ascii")


class GoogleCertCacheTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.public_a, private_a = rsa.newkeys(2048)
        cls.public_b, private_b = rsa.newkeys(2048)
        cls.signer_a = _signer(private_a.save_pkcs1(), "test-key-a")
        cls.signer_b = _signer(private_b.save_pkcs1(), "test-key-b")
        cls.certs_a = {"test-key-a": _public_pem(cls.public_a)}
        cls.certs_both = {
            "test-key-a": _public_pem(cls.public_a),
            "test-key-b": _public_pem(cls.public_b),
        }

    def setUp(self):
        self.clock = 0.0
        gmail_api._cert_cache.certs = None
        gmail_api._cert_cache.until = 0.0
        self._now = patch("getrichbot.gmail_api._now", self._time)
        self._now.start()
        self.assertEqual(gmail_api._GOOGLE_CERTS_URL, id_token._GOOGLE_OAUTH2_CERTS_URL)

    def tearDown(self):
        self._now.stop()
        gmail_api._cert_cache.certs = None
        gmail_api._cert_cache.until = 0.0

    def _time(self) -> float:
        return self.clock

    def _patch(self, http: _CertHttp):
        class FakeRequest:
            def __call__(self, url, method="GET", body=None, headers=None, timeout=None, **kwargs):
                return http(url, method=method, body=body, headers=headers, timeout=timeout, **kwargs)

        return patch("getrichbot.gmail_api.google_requests.Request", FakeRequest)

    def test_cache_hit_does_not_download_again(self):
        http = _CertHttp([(self.certs_a, "public, max-age=3600")] * 3)
        token = _token(self.signer_a, "test-key-a")
        with self._patch(http):
            self.assertTrue(verify_pubsub_token(token, _AUDIENCE, _EMAIL))
            self.clock = 3599
            self.assertTrue(verify_pubsub_token(token, _AUDIENCE, _EMAIL))
            self.assertFalse(verify_pubsub_token(token, _AUDIENCE, "other@example.com"))
        self.assertEqual(http.calls, 1)
        self.assertEqual(http.urls, [gmail_api._GOOGLE_CERTS_URL])

    def test_expired_cache_downloads_again(self):
        http = _CertHttp([(self.certs_a, "max-age=60")] * 3)
        token = _token(self.signer_a, "test-key-a")
        with self._patch(http):
            self.assertTrue(verify_pubsub_token(token, _AUDIENCE, _EMAIL))
            self.clock = 59
            self.assertTrue(verify_pubsub_token(token, _AUDIENCE, _EMAIL))
            self.assertEqual(http.calls, 1)
            self.clock = 60
            self.assertTrue(verify_pubsub_token(token, _AUDIENCE, _EMAIL))
        self.assertEqual(http.calls, 2)

    def test_max_age_is_capped_at_24_hours(self):
        http = _CertHttp([(self.certs_a, "public, max-age=200000, must-revalidate")] * 3)
        token = _token(self.signer_a, "test-key-a")
        with self._patch(http):
            self.assertTrue(verify_pubsub_token(token, _AUDIENCE, _EMAIL))
            self.clock = _ONE_DAY - 1
            self.assertTrue(verify_pubsub_token(token, _AUDIENCE, _EMAIL))
            self.assertEqual(http.calls, 1)
            self.clock = _ONE_DAY
            self.assertTrue(verify_pubsub_token(token, _AUDIENCE, _EMAIL))
        self.assertEqual(http.calls, 2)

    def test_missing_max_age_defaults_to_one_hour(self):
        http = _CertHttp([(self.certs_a, None), (self.certs_a, "s-maxage=30"), (self.certs_a, "max-age=3600")])
        token = _token(self.signer_a, "test-key-a")
        with self._patch(http):
            self.assertTrue(verify_pubsub_token(token, _AUDIENCE, _EMAIL))
            self.clock = 3599
            self.assertTrue(verify_pubsub_token(token, _AUDIENCE, _EMAIL))
            self.assertEqual(http.calls, 1)
            self.clock = 3600
            self.assertTrue(verify_pubsub_token(token, _AUDIENCE, _EMAIL))
            self.assertEqual(http.calls, 2)
            self.clock = 3631
            self.assertTrue(verify_pubsub_token(token, _AUDIENCE, None))
        self.assertEqual(http.calls, 2)

    def test_unknown_key_id_refetches_once_and_then_succeeds(self):
        http = _CertHttp(
            [
                (self.certs_a, "max-age=3600"),
                (self.certs_both, "max-age=3600"),
                (self.certs_both, "max-age=3600"),
            ]
        )
        with self._patch(http):
            self.assertTrue(verify_pubsub_token(_token(self.signer_a, "test-key-a"), _AUDIENCE, _EMAIL))
            self.assertEqual(http.calls, 1)
            self.assertTrue(verify_pubsub_token(_token(self.signer_b, "test-key-b"), _AUDIENCE, _EMAIL))
        self.assertEqual(http.calls, 2)

    def test_bad_token_is_rejected_after_one_refetch(self):
        http = _CertHttp([(self.certs_a, "max-age=3600")] * 4)
        bad = _token(self.signer_b, "test-key-missing")
        with self._patch(http):
            self.assertTrue(verify_pubsub_token(_token(self.signer_a, "test-key-a"), _AUDIENCE, _EMAIL))
            self.assertEqual(http.calls, 1)
            self.assertFalse(verify_pubsub_token(bad, _AUDIENCE, _EMAIL))
            self.assertEqual(http.calls, 2)
            self.assertFalse(verify_pubsub_token("not-a-token", _AUDIENCE, _EMAIL))
            self.assertFalse(
                verify_pubsub_token(_token(self.signer_b, "test-key-a"), _AUDIENCE, _EMAIL)
            )
        self.assertEqual(http.calls, 2)

    def test_concurrent_pushes_share_one_download(self):
        http = _CertHttp([(self.certs_a, "max-age=3600")] * 3)
        http.delay = 0.2
        token = _token(self.signer_a, "test-key-a")
        results: list[bool] = []
        barrier = threading.Barrier(2)

        def _verify():
            barrier.wait(timeout=2)
            results.append(verify_pubsub_token(token, _AUDIENCE, _EMAIL))

        with self._patch(http):
            threads = [threading.Thread(target=_verify), threading.Thread(target=_verify)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=3)
        self.assertEqual(results, [True, True])
        self.assertEqual(http.calls, 1)
