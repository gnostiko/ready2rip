# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for shared HTTP helpers."""

from __future__ import annotations

import io
import json
from email.message import Message
from unittest.mock import MagicMock, patch

import pytest

from ready2rip.http_util import (
    USER_AGENT,
    HttpFetchError,
    RateLimiter,
    http_get_bytes,
    http_get_json,
    is_transient_network,
    retry_delay_seconds,
)


def test_user_agent_identifies_ready2rip() -> None:
    assert USER_AGENT.startswith('Ready2Rip/')
    assert 'github.com/gnostiko/ready2rip' in USER_AGENT


def test_retry_delay_seconds_parses_retry_after() -> None:
    assert retry_delay_seconds('3', 0) == 3.0
    assert retry_delay_seconds('999', 0) == 30.0
    assert retry_delay_seconds('nope', 2) == 4.0
    assert retry_delay_seconds(None, 0) == 1.0
    assert retry_delay_seconds(None, 3) == 8.0


def test_rate_limiter_spaces_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    sleeps: list[float] = []
    clock = {'t': 100.0}

    monkeypatch.setattr('ready2rip.http_util.time.monotonic', lambda: clock['t'])

    def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        clock['t'] += seconds

    limiter = RateLimiter(1.0)
    limiter.wait(sleep=fake_sleep)
    assert sleeps == []
    limiter.wait(sleep=fake_sleep)
    assert sleeps == [1.0]


def test_http_get_bytes_success(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr('ready2rip.http_util.is_safe_http_url', lambda _url: True)

    headers = MagicMock()
    headers.get.return_value = None
    headers.get_content_type.return_value = 'application/json'

    response = MagicMock()
    response.geturl.return_value = 'https://musicbrainz.org/ws/2/release'
    response.headers = headers
    response.read.side_effect = [b'{"ok":true}', b'']

    cm = MagicMock()
    cm.__enter__.return_value = response
    cm.__exit__.return_value = False

    with patch('ready2rip.http_util.urllib.request.urlopen', return_value=cm):
        result = http_get_bytes('https://musicbrainz.org/ws/2/release')

    assert result.body == b'{"ok":true}'
    assert 'musicbrainz.org' in result.final_url


def test_http_get_bytes_refuses_unsafe(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr('ready2rip.http_util.is_safe_http_url', lambda _url: False)
    with pytest.raises(HttpFetchError, match='refused unsafe'):
        http_get_bytes('https://evil.example/')


def test_http_get_bytes_http_error_429(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr('ready2rip.http_util.is_safe_http_url', lambda _url: True)

    import urllib.error

    headers = Message()
    headers['Retry-After'] = '2'
    exc = urllib.error.HTTPError(
        'https://musicbrainz.org/x',
        429,
        'Too Many',
        headers,
        io.BytesIO(b'{}'),
    )
    with (
        patch('ready2rip.http_util.urllib.request.urlopen', side_effect=exc),
        pytest.raises(HttpFetchError) as caught,
    ):
        http_get_bytes('https://musicbrainz.org/x')
    assert caught.value.status == 429
    assert caught.value.retry_after == '2'
    assert caught.value.transient


def test_http_get_json_retries_then_succeeds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr('ready2rip.http_util.is_safe_http_url', lambda _url: True)
    sleeps: list[float] = []

    calls = {'n': 0}

    def fake_get_bytes(*_a, **_k):
        calls['n'] += 1
        if calls['n'] == 1:
            raise HttpFetchError('HTTP 503', status=503, retry_after='1', transient=True)
        return type(
            'R',
            (),
            {'body': json.dumps({'a': 1}).encode(), 'final_url': 'https://x', 'content_type': ''},
        )()

    monkeypatch.setattr('ready2rip.http_util.http_get_bytes', fake_get_bytes)
    data = http_get_json(
        'https://musicbrainz.org/ws/2/x',
        max_retries=2,
        retry_sleep=sleeps.append,
        log_label='Test',
    )
    assert data == {'a': 1}
    assert sleeps == [1.0]


def test_is_transient_network() -> None:
    assert is_transient_network(TimeoutError())
    assert is_transient_network(HttpFetchError('x', status=503, transient=True))
    assert is_transient_network(RuntimeError('connection reset by peer'))
    assert not is_transient_network(RuntimeError('bad request'))
