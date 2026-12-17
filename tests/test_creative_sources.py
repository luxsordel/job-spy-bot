from datetime import UTC, datetime

import httpx
import pytest

from jobspybot.filters import UserFilters, check
from jobspybot.sources import REGISTRY, build_sources
from jobspybot.telegram.render import vacancy_card
from tests.conftest import fixture_json, fixture_text, make_http

RSS_NAMES = {"findgamejobs", "gamescareer", "workwithindies", "realworkfromanywhere"}
JSON_NAMES = {"greenhouse", "lever", "ashby", "jobicy"}


def test_public_boards_enabled_without_keys(settings):
    names = build_sources(make_http(lambda _: httpx.Response(400)), settings).keys()
    assert names >= RSS_NAMES | JSON_NAMES
    assert "hirify" not in names and "telegram" not in names


def parse(name, settings, *, board=None, data=None):
    feed = REGISTRY[name](make_http(lambda _: httpx.Response(400)), settings)
    if name in RSS_NAMES:
        response = httpx.Response(200, text=data or fixture_text("creative_rss.xml"))
    else:
        response = httpx.Response(200, json=data or fixture_json("creative_boards.json")[name])
    return feed.parse_board(board or next(iter(feed.boards)), response)


def test_animation_feed_keeps_origin_and_location(settings):
    jobs = parse("findgamejobs", settings)
    assert len(jobs) == 4
    first = jobs[0]
    assert first.title == "2D Animator" and first.company == "Example Studio"
    assert first.location == "Remote" and first.remote is True
    assert first.snippet == "Harmony & TVPaint"
    assert first.published_at == datetime(2026, 12, 11, 6, 59, 8, tzinfo=UTC)
    assert first.uid == "findgamejobs:anim-1"
    assert not first.regions
    assert "FindGameJobs" in vacancy_card(first)


def test_indie_and_games_career_formats(settings):
    indie = parse("workwithindies", settings)[1]
    assert (indie.title, indie.company) == ("Illustrator", "Studio")
    assert indie.regions == ("United Kingdom",)
    assert check(indie, UserFilters(home_country="BY"), now=indie.published_at).startswith(
        "удалёнка"
    )
    game = parse("gamescareer", settings)[2]
    assert game.title == "Gameplay and Technical Animator (m/f/d)" and game.company == "Studio"
    assert game.remote is None and game.published_at.tzinfo


def test_invalid_image_enclosure_is_ignored_but_unexpected_html_is_not(settings):
    xml = fixture_text("creative_rss.xml").replace(
        "<author>", '<enclosure url="https://example.test/?x=1&y=3"/><author>'
    )
    job = parse("realworkfromanywhere", settings, data=xml)[3]
    assert job.company == "Sample LLC" and job.title == "Data Analyst"
    assert job.remote and job.regions == ("Worldwide",)
    with pytest.raises(ValueError):
        parse("realworkfromanywhere", settings, data="<html><body>captcha</body></html>")
    with pytest.raises(ValueError):
        parse(
            "findgamejobs", settings, data='<!DOCTYPE rss [<!ENTITY x "a">]><rss><channel/></rss>'
        )


def test_jobicy_attribution_salary_and_regions(settings):
    (job,) = parse("jobicy", settings)
    assert job.salary_from == 3000 and job.salary_to == 4000 and job.currency == "USD"
    assert job.regions == ("USA",) and job.remote is True
    assert job.title == "2D Animator & Artist" and job.description == "Use TVPaint"
    assert "Jobicy" in vacancy_card(job) and job.url in vacancy_card(job)


async def test_greenhouse_uses_first_publication_and_lazy_detail_from_api_only(settings):
    first, second = parse("greenhouse", settings, board="dynamitegames")
    assert first.external_id == "dynamitegames/123"
    assert first.published_at.date().isoformat() == "2026-11-02" and first.regions == ("Poland",)
    assert second.published_at is None and second.country == "GE"
    urls = []

    def handler(req):
        urls.append(str(req.url))
        return httpx.Response(200, json={"content": "&lt;p&gt;TVPaint &amp;amp; Harmony&lt;/p&gt;"})

    src = REGISTRY["greenhouse"](make_http(handler), settings)
    assert await src.fetch_description(first) == "TVPaint & Harmony"
    first.external_id = "../../bad/123"
    assert await src.fetch_description(first) == first.snippet
    assert urls == ["https://boards-api.greenhouse.io/v1/boards/dynamitegames/jobs/123"]


def test_lever_uses_job_link_and_utc_milliseconds(settings):
    first, second = parse("lever", settings, board="easybrain")
    assert first.company == "Easybrain" and first.work_formats == ("hybrid",)
    assert first.country == "PL" and first.location == "Warsaw"
    assert first.published_at.timestamp() == pytest.approx(1666961202.409, abs=0.001, rel=0)
    assert "Photoshop" in first.description and "Draw heroes" in first.description
    assert second.remote and second.regions == ("United States",)
    assert second.published_at is None


def test_ashby_only_explicitly_listed_with_remote_regions(settings):
    (job,) = parse("ashby", settings, board="playson")
    assert job.remote and job.regions == ("European Union",) and job.company == "Playson"
    assert check(job, UserFilters(home_country="BY"), now=job.published_at).startswith("удалёнка")
    assert job.description == "Paint characters."


@pytest.mark.parametrize("name", sorted(JSON_NAMES))
def test_invalid_shape_and_untrusted_links_do_not_become_jobs(name, settings):
    with pytest.raises(ValueError):
        parse(name, settings, data={"page": "challenge"})
    data = fixture_json("creative_boards.json")[name]
    jobs = data if isinstance(data, list) else data["jobs"]
    jobs[0].update(
        url="data:bad",
        jobUrl="javascript:bad",
        absolute_url="//example.test",
        hostedUrl="https://user:pass@example.test",
    )
    assert all(
        v.url.startswith("https://") and "@" not in v.url for v in parse(name, settings, data=data)
    )
