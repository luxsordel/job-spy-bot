"""Jobicy. Публичный Jobs API, с сохранением атрибуции и ссылки на Jobicy."""

from __future__ import annotations

from datetime import UTC, datetime
from html import unescape
from typing import ClassVar

import httpx

from jobspybot.models import Level, Vacancy, normalize_currency
from jobspybot.sources.base import register
from jobspybot.sources.boards import BoardFeed, public_link
from jobspybot.text import html_to_text, parse_iso

_PERIOD = {"annual": 1 / 12, "yearly": 1 / 12, "monthly": 1, "weekly": 52 / 12, "hourly": 168}
_LEVELS = {
    "intern": Level.INTERN,
    "entry-level": Level.JUNIOR,
    "junior": Level.JUNIOR,
    "entry-level, junior": Level.JUNIOR,
    "midlevel": Level.MIDDLE,
    "mid-level": Level.MIDDLE,
    "senior": Level.SENIOR,
    "director": Level.LEAD,
    "lead": Level.LEAD,
}


def _salary(value: object, factor: float) -> int | None:
    if isinstance(value, (int, float)) and 0 < value < 1_000_000_000 and factor:
        return round(value * factor)
    return None


@register
class Jobicy(BoardFeed):
    name = "jobicy"
    title = "Jobicy"
    countries = frozenset({"REMOTE"})
    boards: ClassVar[dict[str, str]] = {
        "all": "https://jobicy.com/api/jobs?count=100",
        "design": "https://jobicy.com/api/jobs?count=100&industry=design-multimedia",
    }

    def parse_board(self, board: str, response: httpx.Response) -> list[Vacancy]:
        data = response.json()
        if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
            raise ValueError("Ожидался jobs в Jobicy API")
        result = []
        now = datetime.now(UTC)
        for item in data["jobs"]:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            url = item.get("url") or ""
            title = unescape(item.get("jobTitle") or "").strip()
            expiry = parse_iso(item.get("expiryDate"))
            if not title or not public_link(url) or (expiry and expiry <= now):
                continue
            region = (item.get("jobGeo") or "").strip()
            description = html_to_text(item.get("jobDescription") or item.get("jobExcerpt"))[:4000]
            factor = _PERIOD.get((item.get("salaryPeriod") or "").lower(), 0.0)
            lo, hi = (_salary(item.get(k), factor) for k in ("salaryMin", "salaryMax"))
            result.append(
                Vacancy(
                    self.name,
                    str(item["id"]),
                    title,
                    url,
                    company=unescape(item.get("companyName") or "").strip(),
                    remote=True,
                    country="REMOTE",
                    location=region or "Remote",
                    work_formats=("remote",),
                    regions=(region,) if region else (),
                    published_at=parse_iso(item.get("pubDate")),
                    level=_LEVELS.get((item.get("jobLevel") or "").lower()),
                    salary_from=lo,
                    salary_to=hi if hi != lo else None,
                    currency=normalize_currency(item.get("salaryCurrency")) if lo or hi else None,
                    snippet=description[:360],
                    description=description or None,
                )
            )
        return result
