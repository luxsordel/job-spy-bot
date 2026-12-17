"""Официальные RSS вакансий в играх и на удалёнке. Одна загрузка на все запросы."""

from __future__ import annotations

import hashlib
import re
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from html import unescape
from typing import ClassVar

import httpx

from jobspybot.models import Vacancy
from jobspybot.sources.base import register
from jobspybot.sources.boards import BoardFeed, public_link
from jobspybot.text import clean_ws, html_to_text, parse_iso

_INDY = re.compile(
    r"^(?P<company>.+?) is hiring (?:an? )?(?P<title>.+?) to work from (?P<region>.+)$", re.I
)
_ENCLOSURE = re.compile(r"<enclosure\b[^>]*?/\s*>", re.I)
_UNSAFE_XML = re.compile(r"<!\s*(?:doctype|entity)\b", re.I)


def _pubdate(value: str) -> datetime | None:
    try:
        posted = parsedate_to_datetime(value)
    except (ValueError, TypeError, OverflowError):
        return parse_iso(value)
    return posted if posted.tzinfo else posted.replace(tzinfo=UTC)


def _parts(value: str) -> tuple[str, str]:
    title, _, company = value.rpartition(" at ")
    return (title, company) if title and company else (value, "")


class RssBoard(BoardFeed):
    countries = frozenset({"REMOTE"})
    feed_ttl = 6 * 3600

    def parse_board(self, board: str, response: httpx.Response) -> list[Vacancy]:
        xml = response.text
        if _UNSAFE_XML.search(xml):
            raise ValueError("RSS с DTD")
        if self.name == "realworkfromanywhere":
            # В URL логотипов встречается неэкранированный &. Медиа не используем.
            xml = _ENCLOSURE.sub("", xml)
        channel = ET.fromstring(xml).find("./channel")
        if channel is None:
            raise ValueError("В ответе нет канала RSS")
        result = []
        for item in channel.iterfind("item"):
            title = clean_ws(unescape(item.findtext("title") or ""))
            link = (item.findtext("link") or "").strip()
            if not title or not public_link(link):
                continue
            guid = (item.findtext("guid") or link).strip()
            if "/" in guid or len(guid) > 70:
                guid = hashlib.sha256(guid.encode()).hexdigest()[:24]
            job = Vacancy(
                self.name,
                guid,
                title,
                link,
                published_at=_pubdate(item.findtext("pubDate") or ""),
                description=html_to_text(item.findtext("description"))[:4000],
            )
            self.enrich(job, item)
            job.snippet = (job.description or "")[:360]
            result.append(job)
        return result

    def enrich(self, job: Vacancy, item: ET.Element) -> None:
        """У площадок различается способ записи компании и ограничений на удалёнку."""


@register
class FindGameJobs(RssBoard):
    name = "findgamejobs"
    title = "FindGameJobs"
    boards: ClassVar[dict[str, str]] = {
        tag: f"https://findgamejobs.com/feeds/{tag}.xml"
        for tag in ("animation", "art", "entry-level", "engineering")
    }

    def enrich(self, job: Vacancy, item: ET.Element) -> None:
        job.title, job.company = _parts(job.title)
        parts = re.match(r"^([^:\n]{1,110}):\s+(.+)$", job.description or "", re.S)
        if not parts:
            return
        prefix, job.description = parts.groups()
        job.location = prefix.partition(" · ")[0].strip()
        match = re.fullmatch(r"Remote(?:\s*[-–—:·(]\s*(.+?)\)?)?", job.location, re.I)
        if match:
            job.remote = True
            job.work_formats = ("remote",)
            job.country = "REMOTE"
            if region := match[1]:
                job.regions = (region,)


@register
class WorkWithIndies(RssBoard):
    name = "workwithindies"
    title = "Work With Indies"
    boards: ClassVar[dict[str, str]] = {"careers": "https://www.workwithindies.com/careers/rss.xml"}
    feed_ttl = 2 * 3600

    def enrich(self, job: Vacancy, item: ET.Element) -> None:
        if found := _INDY.fullmatch(job.title):
            job.title, job.company = found["title"], found["company"]
            job.location = found["region"].strip()
            # «to work from» ограничивает место работы. Это не обещание worldwide.
            job.regions = (job.location,)
            if job.location.lower() in {"anywhere", "worldwide", "remote"}:
                job.remote = True
                job.work_formats = ("remote",)
                job.country = "REMOTE"


@register
class GamesCareer(RssBoard):
    name = "gamescareer"
    title = "Games-Career"
    countries = frozenset({"DE", "REMOTE"})
    boards: ClassVar[dict[str, str]] = {"jobs": "https://www.games-career.com/rss/Joboffer"}

    def enrich(self, job: Vacancy, item: ET.Element) -> None:
        company, _, title = job.title.partition(": ")
        if title:
            job.title, job.company = title, company


@register
class RealWorkFromAnywhere(RssBoard):
    name = "realworkfromanywhere"
    title = "Real Work From Anywhere"
    boards: ClassVar[dict[str, str]] = {"all": "https://www.realworkfromanywhere.com/rss.xml"}

    def enrich(self, job: Vacancy, item: ET.Element) -> None:
        job.title, company = _parts(job.title)
        job.company = clean_ws(item.findtext("author") or company)
        job.remote = True
        job.country = "REMOTE"
        job.location = "Worldwide"
        job.regions = (job.location,)
        job.work_formats = ("remote",)
