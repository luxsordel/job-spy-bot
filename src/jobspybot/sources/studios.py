"""Открытые вакансии работодателей. У каждой студии своя доска, общий поиск по ней локально."""

from __future__ import annotations

import re
from abc import abstractmethod
from datetime import UTC, datetime
from html import unescape
from typing import Any, ClassVar

import httpx

from jobspybot.models import Vacancy
from jobspybot.sources.base import register
from jobspybot.sources.boards import BoardFeed, public_link
from jobspybot.text import clean_ws, html_to_text, parse_iso

_GH_API = "https://boards-api.greenhouse.io/v1/boards"
_GH = {
    "tripledotstudios": "Tripledot Studios",
    "dynamitegames": "Dynamite Games",
    "riotgames": "Riot Games",
    "betsson": "Betsson Group",
    "atomiccartoons": "Atomic Cartoons",
    "sonypicturesanimation": "Sony Pictures Animation",
    "spcareers": "Socialpoint",
}
_LEVER = {
    "easybrain": "Easybrain",
    "jamcity": "Jam City",
    "spyke-games": "Spyke Games",
    "grand": "Grand Games",
    "idt": "IDT",
}
_ASHBY = {
    "playson": "Playson",
    "voodoo": "Voodoo",
    "arenanet": "ArenaNet",
    "PaveBank": "Pave Bank",
    "sensor-tower": "Sensor Tower",
    "elevenlabs": "ElevenLabs",
    "biggergames": "Bigger Games",
}
_FORMATS = {"remote": "remote", "hybrid": "hybrid", "onsite": "office", "on-site": "office"}
_REGION = re.compile(r"^remote\s*[-–—:,/(]?\s*|\s*[-–—:,/(]?\s*remote\)?$", re.I)
_PLACES = {
    "poland": "PL",
    "warsaw": "PL",
    "belarus": "BY",
    "minsk": "BY",
    "tbilisi": "GE",
    "georgia": "GE",
    "kazakhstan": "KZ",
    "almaty": "KZ",
    "russia": "RU",
    "cyprus": "CY",
    "malaysia": "MY",
    "united states": "US",
    "united kingdom": "GB",
    "germany": "DE",
    "turkey": "TR",
    "spain": "ES",
    "france": "FR",
    "netherlands": "NL",
    "canada": "CA",
    "indonesia": "ID",
}


def _location(job: Vacancy, location: str, workplace: str = "", country: str = "") -> None:
    if not all(isinstance(value, str) for value in (location, workplace, country)):
        raise ValueError("Неверный формат локации")
    job.location = clean_ws(location)
    mode = _FORMATS.get(workplace.lower())
    if not mode and re.search(r"\bremote\b", job.location, re.I):
        mode = "remote"
    if mode:
        job.work_formats = (mode,)
        job.remote = mode == "remote"
    region = _REGION.sub("", job.location).strip(" ()")
    if mode == "remote" and region:
        job.regions = (region,)
    if len(country) == 2 and country.isalpha():
        job.country = country.upper()
    elif mode == "remote":
        job.country = "REMOTE"
    else:
        job.country = _PLACES.get(region.rsplit(",", 1)[-1].strip().lower(), "")


class EmployerBoard(BoardFeed):
    countries = frozenset({"REMOTE", "GE", "PL"})
    companies: ClassVar[dict[str, str]]
    url_field: ClassVar[str]
    title_field: ClassVar[str] = "title"

    def parse_board(self, board: str, response: httpx.Response) -> list[Vacancy]:
        data = response.json()
        rows = data.get("jobs") if isinstance(data, dict) and self.name != "lever" else data
        if not isinstance(rows, list):
            raise ValueError("Ожидался список вакансий работодателя")
        result = []
        now = datetime.now(UTC)
        for row in rows:
            if not isinstance(row, dict) or not row.get("id"):
                continue
            if self.name == "ashby" and row.get("isListed") is not True:
                continue
            deadline = parse_iso(row.get("application_deadline"))
            if deadline and deadline <= now:
                continue
            link = row.get(self.url_field) or ""
            title = clean_ws(row.get(self.title_field) or "")
            if not public_link(link) or not title:
                continue
            job = Vacancy(
                self.name,
                f"{board}/{row['id']}",
                title,
                link,
                company=row.get("company_name") or self.companies[board],
            )
            self.enrich(job, row)
            if job.description:
                job.description = job.description[:4000]
                job.snippet = job.description[:360]
            result.append(job)
        return result

    @abstractmethod
    def enrich(self, job: Vacancy, row: dict[str, Any]) -> None:
        """Только поля опубликованного объявления."""


@register
class Greenhouse(EmployerBoard):
    name = "greenhouse"
    title = "Greenhouse"
    companies = _GH
    boards: ClassVar[dict[str, str]] = {slug: f"{_GH_API}/{slug}/jobs" for slug in _GH}
    url_field = "absolute_url"

    def enrich(self, job: Vacancy, row: dict[str, Any]) -> None:
        # updated_at сдвигается при правках старых вакансий.
        job.published_at = parse_iso(row.get("first_published"))
        _location(job, (row.get("location") or {}).get("name") or "")

    async def fetch_description(self, vacancy: Vacancy) -> str:
        # Не ходим по ссылкам из ленты. Только известный хост API и числовой id.
        board, _, job_id = vacancy.external_id.partition("/")
        if board not in self.boards or not re.fullmatch(r"[0-9]{1,20}", job_id):
            return vacancy.snippet
        data = await self.http.get_json(f"{self.boards[board]}/{job_id}")
        return html_to_text(unescape(data.get("content") or ""))[:10000] or vacancy.snippet


@register
class Lever(EmployerBoard):
    name = "lever"
    title = "Lever"
    companies = _LEVER
    boards: ClassVar[dict[str, str]] = {
        slug: f"https://api.lever.co/v0/postings/{slug}?mode=json" for slug in _LEVER
    }
    url_field = "hostedUrl"
    title_field = "text"

    def enrich(self, job: Vacancy, row: dict[str, Any]) -> None:
        value = row.get("createdAt")
        if isinstance(value, (int, float)) and 0 < value < 10**13:
            job.published_at = datetime.fromtimestamp(value / 1000, UTC)
        _location(
            job,
            (row.get("categories") or {}).get("location") or "",
            row.get("workplaceType") or "",
            row.get("country") or "",
        )
        parts = [
            row.get("descriptionPlain")
            or row.get("descriptionBodyPlain")
            or html_to_text(row.get("description"))
        ]
        for section in row.get("lists") or []:
            if isinstance(section, dict):
                parts.append(html_to_text(section.get("content")))
        job.description = clean_ws("\n".join(parts)) or None


@register
class Ashby(EmployerBoard):
    name = "ashby"
    title = "Ashby"
    companies = _ASHBY
    boards: ClassVar[dict[str, str]] = {
        slug: f"https://api.ashbyhq.com/posting-api/job-board/{slug}" for slug in _ASHBY
    }
    url_field = "jobUrl"

    def enrich(self, job: Vacancy, row: dict[str, Any]) -> None:
        job.published_at = parse_iso(row.get("publishedAt"))
        workplace = row.get("workplaceType") or ("remote" if row.get("isRemote") else "")
        _location(job, row.get("location") or "", workplace)
        if job.remote:
            secondary = [
                s.get("location")
                for s in row.get("secondaryLocations") or []
                if isinstance(s, dict) and isinstance(s.get("location"), str)
            ]
            job.regions = tuple(dict.fromkeys([*job.regions, *filter(None, secondary)]))
        job.description = clean_ws(row.get("descriptionPlain") or "") or html_to_text(
            row.get("descriptionHtml")
        )
