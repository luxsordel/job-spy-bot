"""Общий HTTP-клиент: один пул соединений, ретраи, вежливая пауза между запросами к хосту."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlsplit

import httpx

log = logging.getLogger(__name__)

RETRY_STATUSES = frozenset({500, 502, 503, 504})


def retry_delay(value: str) -> float:
    """Retry-After допускает и секунды, и HTTP-date (RFC 9110, §10.2.3)."""
    value = value.strip()
    if value.isascii() and value.isdigit():
        return float(min(int(value[:12]), 10**10))
    try:
        until = parsedate_to_datetime(value)
        if until.tzinfo is None:
            until = until.replace(tzinfo=UTC)
        return max(0.0, (until - datetime.now(UTC)).total_seconds())
    except (ValueError, TypeError, OverflowError):
        return 0.0


class HttpError(Exception):
    def __init__(self, status: int, url: str, body: str = "", *, retry_after: float = 0) -> None:
        super().__init__(f"HTTP {status} ({urlsplit(url).hostname})")
        self.retry_after = retry_after
        self.status = status
        self.url = url
        self.body = body


class Http:
    def __init__(
        self,
        *,
        user_agent: str,
        timeout: float = 20.0,
        retries: int = 3,
        min_interval: float = 1.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._client = httpx.AsyncClient(
            headers={"User-Agent": user_agent, "Accept-Language": "ru,en;q=0.8"},
            timeout=timeout,
            follow_redirects=True,
            limits=httpx.Limits(max_connections=8, max_keepalive_connections=4),
            transport=transport,
        )
        self._retries = retries
        self._min_interval = min_interval
        self._last_hit: dict[str, float] = {}
        self._blocked: dict[str, tuple[float, int]] = {}
        self._host_locks: dict[str, asyncio.Lock] = {}

    @property
    def client(self) -> httpx.AsyncClient:
        return self._client

    async def _polite(self, url: str) -> None:
        host = urlsplit(url).netloc
        lock = self._host_locks.setdefault(host, asyncio.Lock())
        async with lock:
            wait = self._last_hit.get(host, 0.0) + self._min_interval - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            until, code = self._blocked.get(host, (0, 0))
            remaining = until - time.monotonic()
            if remaining > 0:
                raise HttpError(code, url, retry_after=remaining)
            self._last_hit[host] = time.monotonic()

    async def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        delay = 2.0
        for attempt in range(1, self._retries + 1):
            await self._polite(url)
            try:
                resp = await self._client.request(method, url, **kwargs)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                if attempt == self._retries:
                    raise
                log.info(
                    "%s %s: %s, повтор %d",
                    method,
                    urlsplit(url).hostname,
                    type(exc).__name__,
                    attempt,
                )
            else:
                if resp.status_code < 400:
                    return resp
                pause = retry_delay(resp.headers.get("Retry-After", ""))
                if resp.status_code == 429 or pause:
                    pause = pause or 30 * 60
                    host = urlsplit(url).netloc
                    until = max(self._blocked.get(host, (0, 0))[0], time.monotonic() + pause)
                    self._blocked[host] = (until, resp.status_code)
                    raise HttpError(resp.status_code, str(resp.url), retry_after=pause)
                if resp.status_code not in RETRY_STATUSES or attempt == self._retries:
                    raise HttpError(resp.status_code, str(resp.url), resp.text)
                log.info(
                    "%s %s: HTTP %d, повтор %d",
                    method,
                    urlsplit(url).hostname,
                    resp.status_code,
                    attempt,
                )
            await asyncio.sleep(delay)
            delay *= 2
        raise AssertionError("unreachable")

    async def get_json(self, url: str, **kwargs: Any) -> Any:
        return (await self.request("GET", url, **kwargs)).json()

    async def post_json(self, url: str, **kwargs: Any) -> Any:
        return (await self.request("POST", url, **kwargs)).json()

    async def get_text(self, url: str, **kwargs: Any) -> str:
        return (await self.request("GET", url, **kwargs)).text

    async def aclose(self) -> None:
        await self._client.aclose()
