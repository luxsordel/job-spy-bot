"""Gaming Industry Job Tracker — https://jobs.christran.gg/docs."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import ClassVar

import httpx

from jobspybot.geo import place_code
from jobspybot.models import Level, Vacancy
from jobspybot.sources.base import register
from jobspybot.sources.boards import BoardFeed, public_link
from jobspybot.text import clean_ws, html_to_text, parse_iso

_BASE = "https://jobs.christran.gg"
_LIST = f"{_BASE}/api/jobs?is_active=true&per_page=100&sort_by=posted&fields=description&"
_LEVELS = {
    "intern": Level.INTERN,
    "junior": Level.JUNIOR,
    "mid-level": Level.MIDDLE,
    "senior": Level.SENIOR,
    "lead": Level.LEAD,
}

_WORLDWIDE_OFFER = re.compile(
    r"^[•*-]? *work remotely from anywhere in the world(?: on your own schedule)?[.;!]?$",
    re.IGNORECASE | re.MULTILINE,
)
_RESTRICTION = re.compile(
    r"\b(?:hybrid|on[- ]?site only|remote (?:only )?(?:in|within)|"
    r"must (?:be based|reside|live|be located) in|"
    r"candidates (?:based|located) in|only (?:available )?(?:in|from)|except|\w+ only[.!;]?$)\b",
    re.IGNORECASE | re.MULTILINE,
)


def _text(value: object) -> str:
    return clean_ws(value) if isinstance(value, str) else ""


@register
class GamingTracker(BoardFeed):
    name = "gametracker"
    title = "Gaming Job Tracker"
    attribution_url = _BASE
    countries = frozenset({"REMOTE", "PL", "GE", "KZ", "BY", "RU"})
    # Фиксированные выборки для всех пользователей. Новые страницы не обходим.
    boards: ClassVar[dict[str, str]] = {
        "animation": _LIST + "search=animator",
        "2d": _LIST + "search=2D",
        "art": _LIST + "job_family=Art%20%26%20Animation&remote=true",
        "remote": _LIST + "remote=true",
    }

    def parse_board(self, board: str, response: httpx.Response) -> list[Vacancy]:
        data = response.json()
        if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
            raise ValueError("Ожидался список вакансий Gaming Industry Job Tracker")
        now = datetime.now(UTC)
        jobs = []
        for row in data["jobs"]:
            if not isinstance(row, dict) or row.get("isActive") is not True or row.get("closedAt"):
                continue
            key, url = row.get("id"), row.get("jobUrl")
            if type(key) is not int or key <= 0 or not public_link(url):
                continue
            title, company = _text(row.get("title")), _text(row.get("companyName"))
            # firstSeenAt может быть намного позже публикации у работодателя.
            posted = parse_iso(_text(row.get("releasedDate")))
            if not title or not company or not posted or posted > now:
                continue
            country = _text(row.get("locationCountry"))
            location = _text(row.get("locationRaw")) or country
            remote, hybrid = row.get("isRemote"), row.get("isHybrid")
            raw = row.get("description")
            text = html_to_text(raw) if isinstance(raw, str) else ""
            description = text[:4000]
            # Город студии сам по себе не ограничивает явно предложенную работу из любой страны.
            worldwide = (
                remote is False
                and hybrid is False
                and bool(_WORLDWIDE_OFFER.search(text))
                and (
                    (location.lower() == "remote" and not country)
                    or not re.search(r"\b(?:remote|only|hybrid)\b", location, re.IGNORECASE)
                )
                and not _RESTRICTION.search(text)
            )
            if worldwide:
                remote = True
            formats = ()
            if remote is True:
                formats = ("remote",)
            elif hybrid is True:
                formats = ("hybrid",)
            elif remote is False and hybrid is False:
                formats = ("office",)
            region = country or location
            restricted = remote is True and not worldwide and region.lower() not in ("", "remote")
            tools = row.get("tagsTools")
            skills = (
                tuple(_text(t)[:60] for t in tools if _text(t)) if isinstance(tools, list) else ()
            )
            jobs.append(
                Vacancy(
                    self.name,
                    str(key),
                    title[:240],
                    url,
                    company=company[:140],
                    location=location[:220],
                    country=place_code(country or location) or ("REMOTE" if remote is True else ""),
                    work_formats=formats,
                    remote=remote if isinstance(remote, bool) else None,
                    regions=(region,) if restricted else (),
                    published_at=posted,
                    level=_LEVELS.get(_text(row.get("experienceLevel")).lower()),
                    skills=skills[:20],
                    description=description or None,
                    snippet=description[:360],
                )
            )
        return jobs
