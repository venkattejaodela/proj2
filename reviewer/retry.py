"""Bounded retries for read requests and model inference."""

import random
import time
from contextvars import ContextVar
from threading import Event
from collections.abc import Callable
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import TypeVar

import httpx

T = TypeVar("T")


class ReviewStopped(httpx.HTTPError):
    """Non-retryable signal handled by the existing partial-review path."""


class ReviewBudget:
    def __init__(self, seconds: float):
        self.deadline = time.monotonic() + seconds
        self.cancel = Event()

    def check(self, delay: float = 0):
        remaining = self.deadline - time.monotonic()
        if self.cancel.is_set():
            raise ReviewStopped("Stopped by user")
        if remaining <= 0:
            raise ReviewStopped("Review time limit reached")
        if delay > 0:
            self.cancel.wait(min(remaining, delay))
            self.check()


budget: ContextVar[ReviewBudget | None] = ContextVar("review_budget", default=None)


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
    except (ValueError, TypeError, AttributeError, httpx.ResponseNotRead):
        pass
    secondary_limit = (
        response.status_code == 403 and response.is_stream_consumed
        and _secondary_limit(response)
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


def _secondary_limit(response: httpx.Response) -> bool:
    try:
        return b"secondary rate limit" in response.content.lower()
    except httpx.ResponseNotRead:
        return False


def retry_http(operation: Callable[[], T], attempts: int, max_wait: float = 60) -> T:
    active = budget.get()
    for attempt in range(attempts):
        if active:
            active.check()
        try:
            return operation()
        except httpx.HTTPError as error:
            delay = retry_delay(error)
            if delay is None or delay > max_wait or attempt + 1 == attempts:
                raise
            pause = max(delay, random.uniform(0.5, 1) * min(max_wait, 2 ** attempt))
            if active:
                active.check(pause)
            else:
                time.sleep(pause)
    raise ValueError("Retry attempts must be positive")


def safe_error(error: Exception) -> str:
    if isinstance(error, ReviewStopped):
        return str(error)
    if isinstance(error, httpx.HTTPStatusError):
        try:
            payload = error.response.json()
            detail = payload.get("error", {})
            message = detail.get("message")
            code = detail.get("code")
            if isinstance(message, str) and message:
                suffix = f" ({code})" if isinstance(code, str) and code else ""
                return f"HTTP {error.response.status_code}: {message[:240]}{suffix}"
        except (ValueError, TypeError, AttributeError, httpx.ResponseNotRead):
            pass
        return f"HTTP {error.response.status_code}"
    return type(error).__name__


class RequestPacer:
    def __init__(self, requests_per_minute: int):
        self.interval = 60 / requests_per_minute
        self.next_request = 0.0

    def __call__(self, request: httpx.Request) -> None:
        delay = self.next_request - time.monotonic()
        if active := budget.get():
            active.check(delay)
        elif delay > 0:
            time.sleep(delay)
        self.next_request = time.monotonic() + self.interval
