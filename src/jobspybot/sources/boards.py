"""Публичные RSS и API с несколькими независимыми лентами на площадку."""

from __future__ import annotations

import time
from abc import abstractmethod
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import ClassVar
from urllib.parse import urlsplit
from xml.etree.ElementTree import ParseError

import httpx

from jobspybot.config import Settings
from jobspybot.http import Http, HttpError
from jobspybot.models import Vacancy
from jobspybot.sources.base import FeedSource

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def public_link(value: str) -> bool:
    """Ссылки из внешней ленты попадают в Telegram как кликабельные адреса."""
    if not isinstance(value, str) or not value.isprintable():
        return False
    try:
        parts = urlsplit(value)
        return bool(
            parts.scheme == "https"
            and parts.hostname
            and not parts.username
            and not parts.password
            and not any(c.isspace() for c in value)
            and len(value) <= 2048
        )
    except ValueError:
        return False


@dataclass
class _Snapshot:
    jobs: list[Vacancy]
    headers: dict[str, str]


class BoardFeed(FeedSource):
    """По одному запросу на ленту, для всех пользователей. Без догрузки страниц."""

    boards: ClassVar[dict[str, str]]
    feed_ttl = 3600

    def __init__(self, http: Http, settings: Settings) -> None:
        super().__init__(http, settings)
        self._cache: dict[str, _Snapshot] = {}
        self._excluded_until: dict[str, tuple[float, str]] = {}

    @abstractmethod
    def parse_board(self, board: str, response: httpx.Response) -> list[Vacancy]:
        """Неверная структура — ошибка. Пустой список вакансий допустим."""

    async def _refresh(self, board: str, url: str) -> list[Vacancy]:
        previous = self._cache.get(board)
        response = await self.http.request("GET", url, headers=previous.headers if previous else {})
        if response.status_code == 304:
            if previous is None:
                raise ValueError("304 без сохранённой ленты")
            self.not_modified += 1
            return previous.jobs
        jobs = self.parse_board(board, response)
        headers = {}
        if etag := response.headers.get("etag"):
            headers["If-None-Match"] = etag
        if modified := response.headers.get("last-modified"):
            headers["If-Modified-Since"] = modified
        # Подменяем валидаторы только вместе с успешно разобранным результатом.
        self._cache[board] = _Snapshot(jobs, headers)
        return jobs

    async def fetch_feed(self) -> list[Vacancy]:
        self.partial_errors = {}
        self.not_modified = 0
        self.retry_until = 0.0
        found: dict[str, Vacancy] = {}
        error: Exception | None = None
        loaded = False
        for board, url in self.boards.items():
            until, reason = self._excluded_until.get(board, (0.0, ""))
            if until > time.monotonic():
                self.partial_errors[board] = reason
                continue
            try:
                jobs = await self._refresh(board, url)
            except HttpError as exc:
                error = exc
                reason = f"HTTP {exc.status}"
                self.partial_errors[board] = reason
                if exc.retry_after:
                    # Все каналы конкретного адаптера работают на одном хосте.
                    self.retry_until = time.monotonic() + exc.retry_after
                    break
                if exc.status in (401, 403, 404, 410):
                    delay = 86400 if exc.status in (404, 410) else 21600
                    self._excluded_until[board] = (time.monotonic() + delay, reason)
                continue
            except (
                httpx.HTTPError,
                ValueError,
                TypeError,
                KeyError,
                AttributeError,
                OverflowError,
                ParseError,
            ) as exc:
                error = exc
                self.partial_errors[board] = type(exc).__name__
                continue
            loaded = True
            for job in jobs:
                found.setdefault(job.uid, job)
        if not loaded:
            if error is not None:
                raise error
            raise ValueError("Все ленты временно недоступны")
        return sorted(found.values(), key=lambda v: v.published_at or _EPOCH, reverse=True)
