# SPDX-License-Identifier: GPL-3.0-or-later
"""Shared HTTP GET helpers: User-Agent, throttle, safe URLs, size limits, retries."""

from __future__ import annotations

import json
import logging
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from ready2rip import config
from ready2rip.util import (
    MAX_DOWNLOAD_BYTES,
    drain_http_error,
    is_safe_http_url,
    read_limited,
)

log = logging.getLogger(__name__)

USER_AGENT = f'Ready2Rip/{config.APPLICATION_VERSION} ( https://github.com/gnostiko/ready2rip )'

__all__ = [
    'USER_AGENT',
    'HttpFetchError',
    'HttpResponse',
    'RateLimiter',
    'http_get_bytes',
    'http_get_json',
    'is_transient_network',
    'retry_delay_seconds',
]


@dataclass(frozen=True)
class HttpResponse:
    """Successful GET body plus redirect-resolved URL."""

    body: bytes
    final_url: str
    content_type: str = ''


class HttpFetchError(Exception):
    """HTTP or network failure from :func:`http_get_bytes` / :func:`http_get_json`."""

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        retry_after: str | None = None,
        detail: str = '',
        transient: bool = False,
        body: bytes = b'',
    ) -> None:
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after
        self.detail = detail
        self.transient = transient
        self.body = body


class RateLimiter:
    """Serialize requests with a minimum interval between starts."""

    def __init__(self, min_interval: float) -> None:
        self.min_interval = float(min_interval)
        self._lock = threading.Lock()
        self._last = 0.0

    def wait(
        self,
        *,
        sleep: Callable[[float], None] | None = None,
        check_cancel: Callable[[], None] | None = None,
    ) -> None:
        """Block until the next request slot; *check_cancel* may raise."""
        sleep_fn = sleep or time.sleep
        with self._lock:
            now = time.monotonic()
            wait = self.min_interval - (now - self._last)
            if wait > 0:
                if check_cancel is not None:
                    check_cancel()
                sleep_fn(wait)
                if check_cancel is not None:
                    check_cancel()
            else:
                if check_cancel is not None:
                    check_cancel()
            self._last = time.monotonic()


def retry_delay_seconds(
    retry_after: str | None,
    attempt: int,
    *,
    cap: float = 30.0,
    default_base: float = 1.0,
) -> float:
    """Parse ``Retry-After`` or fall back to exponential backoff for *attempt*."""
    if retry_after:
        try:
            return max(1.0, min(cap, float(str(retry_after).strip())))
        except ValueError:
            pass
    return min(cap, default_base * (2**attempt))


def is_transient_network(exc: BaseException) -> bool:
    """True when *exc* looks like a brief connectivity glitch worth retrying."""
    if isinstance(exc, TimeoutError):
        return True
    if isinstance(exc, HttpFetchError):
        return bool(exc.transient) or exc.status in (429, 503)
    text = str(exc).casefold()
    return any(
        s in text
        for s in (
            'timed out',
            'temporary failure',
            'network is unreachable',
            'connection reset',
            'broken pipe',
        )
    )


def http_get_bytes(
    url: str,
    *,
    user_agent: str = USER_AGENT,
    timeout: float = 20.0,
    headers: Mapping[str, str] | None = None,
    accept: str | None = None,
    max_bytes: int = MAX_DOWNLOAD_BYTES,
    rate_limiter: RateLimiter | None = None,
    sleep: Callable[[float], None] | None = None,
    check_cancel: Callable[[], None] | None = None,
    allow_statuses: frozenset[int] | set[int] | None = None,
) -> HttpResponse:
    """GET *url* with safe-URL checks, size limit, optional throttle.

    Raises :class:`HttpFetchError` on refusal, HTTP errors, or network failure.
    When *allow_statuses* contains the response code, returns an empty body
    instead of raising (caller can treat it as a soft miss).
    """
    if not is_safe_http_url(url):
        raise HttpFetchError(f'refused unsafe URL: {url}', transient=False)

    if rate_limiter is not None:
        rate_limiter.wait(sleep=sleep, check_cancel=check_cancel)

    req_headers: dict[str, str] = {'User-Agent': user_agent}
    if accept:
        req_headers['Accept'] = accept
    if headers:
        req_headers.update(headers)

    request = urllib.request.Request(url, headers=req_headers, method='GET')
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            final = response.geturl() or url
            if final and not is_safe_http_url(final):
                raise HttpFetchError(
                    f'refused unsafe redirect: {final}',
                    transient=False,
                )
            content_type = ''
            try:
                content_type = response.headers.get_content_type() or ''
            except Exception:
                content_type = response.headers.get('Content-Type') or ''
            body = read_limited(response, max_bytes=max_bytes)
            return HttpResponse(body=body, final_url=final, content_type=content_type)
    except HttpFetchError:
        raise
    except urllib.error.HTTPError as exc:
        code = int(exc.code)
        retry_after = None
        try:
            retry_after = exc.headers.get('Retry-After') if exc.headers else None
        except Exception:
            retry_after = None
        detail = ''
        raw = b''
        try:
            raw = exc.read()
            text = raw.decode('utf-8', errors='replace').strip()
            if text.startswith('{'):
                try:
                    err_obj = json.loads(text)
                    detail = str(err_obj.get('error') or '').strip()
                except json.JSONDecodeError:
                    detail = text.splitlines()[0][:160] if text else ''
            elif text:
                detail = text.splitlines()[0][:160]
        except Exception:
            drain_http_error(exc)
        else:
            try:
                exc.close()
            except Exception:
                log.debug('Could not close HTTP error response', exc_info=True)
        if allow_statuses is not None and code in allow_statuses:
            return HttpResponse(body=b'', final_url=url, content_type='')
        raise HttpFetchError(
            f'HTTP {code}' + (f': {detail}' if detail else ''),
            status=code,
            retry_after=retry_after,
            detail=detail,
            transient=code in (429, 503),
            body=raw,
        ) from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        raise HttpFetchError(
            str(exc) or type(exc).__name__,
            transient=is_transient_network(exc),
        ) from exc


def http_get_json(
    url: str,
    *,
    user_agent: str = USER_AGENT,
    timeout: float = 20.0,
    headers: Mapping[str, str] | None = None,
    max_bytes: int = MAX_DOWNLOAD_BYTES,
    rate_limiter: RateLimiter | None = None,
    sleep: Callable[[float], None] | None = None,
    check_cancel: Callable[[], None] | None = None,
    allow_statuses: frozenset[int] | set[int] | None = None,
    max_retries: int = 0,
    retry_sleep: Callable[[float], None] | None = None,
    log_label: str = 'HTTP',
    decode_errors: str = 'replace',
    failures: list[BaseException] | None = None,
    empty_body_is_error: bool = False,
) -> Any | None:
    """GET JSON with optional 429/503 (and transient network) retries.

    Returns ``None`` when the response is empty, allowlisted soft status, or
    all attempts fail (failures are logged). Raises only cancel exceptions from
    *check_cancel* / *sleep*. When *failures* is given, the last exception is
    appended so callers can map it to their own error text.
    """
    sleep_fn = retry_sleep or sleep or time.sleep
    last_err: str | None = None
    attempts = max(1, int(max_retries) + 1)

    def _fail(exc: BaseException) -> None:
        if failures is not None:
            failures.append(exc)

    for attempt in range(attempts):
        try:
            resp = http_get_bytes(
                url,
                user_agent=user_agent,
                timeout=timeout,
                headers=headers,
                accept='application/json',
                max_bytes=max_bytes,
                rate_limiter=rate_limiter,
                sleep=sleep,
                check_cancel=check_cancel,
                allow_statuses=allow_statuses,
            )
        except HttpFetchError as exc:
            last_err = str(exc)
            if attempt + 1 < attempts and (
                exc.status in (429, 503) or (exc.status is None and exc.transient)
            ):
                delay = retry_delay_seconds(exc.retry_after, attempt)
                log.warning(
                    '%s %s — retry %s/%s in %.1fs',
                    log_label,
                    last_err,
                    attempt + 1,
                    attempts - 1,
                    delay,
                )
                if check_cancel is not None:
                    check_cancel()
                sleep_fn(delay)
                continue
            log.warning('%s request failed for %s: %s', log_label, url, exc)
            _fail(exc)
            return None

        if not resp.body.strip() and not empty_body_is_error:
            return None
        try:
            return json.loads(resp.body.decode('utf-8', errors=decode_errors))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            last_err = str(exc)
            log.warning('%s JSON decode failed for %s: %s', log_label, url, exc)
            _fail(exc)
            return None

    log.warning('%s failed after retries: %s', log_label, last_err)
    return None
