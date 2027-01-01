"""Bounded retries for read requests and model inference."""

import random
import time
from collections.abc import Callable
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import TypeVar

import httpx

T = TypeVar("T")


def retry_delay(error: httpx.HTTPError) -> float | None:
    if isinstance(error, (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError)):
        return 0
    if not isinstance(error, httpx.HTTPStatusError):
        return None
    response = error.response
    headers = response.headers
    try:
        payload = response.json()
        error_code = payload.get("error", {}).get("code")
        error_type = payload.get("error", {}).get("type")
        if error_code in {"insufficient_quota", "credit_balance_exhausted"} or error_type == "insufficient_quota":
            return None
    except (ValueError, TypeError, AttributeError):
        pass
    secondary_limit = (
        response.status_code == 403 and response.is_stream_consumed
        and b"secondary rate limit" in response.content.lower()
    )
    rate_limited = response.status_code == 403 and (
        "retry-after" in headers or headers.get("x-ratelimit-remaining") == "0"
        or secondary_limit
    )
    if not rate_limited and response.status_code not in {408, 429, 500, 502, 503, 504}:
        return None
    if "retry-after" in headers:
        raw = headers["retry-after"]
        try:
            return max(0.0, float(raw))
        except ValueError:
            try:
                return max(0.0, (parsedate_to_datetime(raw) - datetime.now(timezone.utc)).total_seconds())
            except (ValueError, TypeError, OverflowError):
                pass
    if headers.get("x-ratelimit-remaining") == "0":
        try:
            return max(0.0, float(headers["x-ratelimit-reset"]) - time.time())
        except (KeyError, ValueError):
            pass
    return 60 if rate_limited else 0


def retry_http(operation: Callable[[], T], attempts: int, max_wait: float = 60) -> T:
    for attempt in range(attempts):
        try:
            return operation()
        except httpx.HTTPError as error:
            delay = retry_delay(error)
            if delay is None or delay > max_wait or attempt + 1 == attempts:
                raise
            time.sleep(max(delay, random.uniform(0.5, 1) * min(max_wait, 2 ** attempt)))
    raise ValueError("Retry attempts must be positive")


def safe_error(error: Exception) -> str:
    if isinstance(error, httpx.HTTPStatusError):
        try:
            payload = error.response.json()
            detail = payload.get("error", {})
            message = detail.get("message")
            code = detail.get("code")
            if isinstance(message, str) and message:
                suffix = f" ({code})" if isinstance(code, str) and code else ""
                return f"HTTP {error.response.status_code}: {message[:240]}{suffix}"
        except (ValueError, TypeError, AttributeError):
            pass
        return f"HTTP {error.response.status_code}"
    return type(error).__name__


class RequestPacer:
    def __init__(self, requests_per_minute: int):
        self.interval = 60 / requests_per_minute
        self.next_request = 0.0

    def __call__(self, request: httpx.Request) -> None:
        delay = self.next_request - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        self.next_request = time.monotonic() + self.interval
