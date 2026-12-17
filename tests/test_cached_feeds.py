"""Общий кэш публичных лент и проверка их доступности без запросов к реальным сайтам."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import ClassVar

import httpx
import pytest

from jobspybot import __main__ as cli
from jobspybot.models import Vacancy
from jobspybot.pipeline import CycleStats, Pipeline
from jobspybot.sources.boards import BoardFeed
from tests.conftest import make_http


class Studios(BoardFeed):
    name = "studio"
    title = "Studios"
    countries = frozenset({"REMOTE"})
    boards: ClassVar[dict[str, str]] = {"a": "https://studio.test/a", "b": "https://studio.test/b"}

    def parse_board(self, board, response):
        return [
            Vacancy(self.name, item["id"], item["title"], "https://example.test")
            for item in response.json()
        ]


def ok():
    return httpx.Response(
        200,
        json=[{"id": "1", "title": "2D Animator"}],
        headers={"ETag": '"abc"', "Last-Modified": "Wed, 02 Dec 2026 10:00:00 GMT"},
    )


async def test_conditional_feed_refresh_and_concurrent_searches(settings):
    requests = []

    def handler(request):
        requests.append(request)
        return ok() if len(requests) <= 2 else httpx.Response(304)

    source = Studios(make_http(handler), settings)
    art, other = await asyncio.gather(source.search("2d animator"), source.search("rust"))
    assert [v.uid for v in art] == ["studio:1"] and not other
    assert len(requests) == 2 and source.feed_size == 1
    source._fetched_at -= source.feed_ttl + 1
    assert await source.search("2d animator") == art
    assert len(requests) == 4 and source.not_modified == 2
    for req in requests[2:]:
        assert req.headers["If-None-Match"] == '"abc"'
        assert req.headers["If-Modified-Since"] == "Wed, 02 Dec 2026 10:00:00 GMT"


async def test_per_board_failure_stays_visible_without_stale_jobs(db, settings):
    def handler(request):
        return httpx.Response(404) if request.url.path == "/a" else ok()

    src = Studios(make_http(handler), settings)
    p = Pipeline(db, {"studio": src}, None, settings)
    stats = CycleStats()
    got = await p._fetch_source("studio", {"rust", "2d animator"}, stats)
    assert got["2d animator"] and not got["rust"]
    assert src.partial_errors == {"a": "HTTP 404"}
    status = p.status["studio"]
    assert status.feed_size == 1 and "404" in status.error
    assert not status.retry_at
    assert not p.check_silence(["studio"])


async def test_rate_limit_stops_other_boards_and_persists(db, settings):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(429, headers={"Retry-After": "10800"})

    src = Studios(make_http(handler), settings)
    p = Pipeline(db, {"studio": src}, None, settings)
    assert not await p._fetch_source("studio", {"python", "artist"}, CycleStats())
    assert len(calls) == 1
    restarted = Pipeline(db, {"studio": src}, None, settings)
    assert restarted.status["studio"].retry_at > datetime.now(UTC) + timedelta(hours=2)


async def test_missing_local_cache_cannot_accept_304(settings):
    source = Studios(make_http(lambda _: httpx.Response(304)), settings)
    with pytest.raises(ValueError):
        await source.feed()


@pytest.mark.parametrize(
    ("response", "expected"),
    [(ok, 0), (lambda: httpx.Response(200, json=[]), 1), (lambda: httpx.Response(410), 1)],
)
async def test_strict_check_looks_at_original_feed(monkeypatch, settings, response, expected):
    src = Studios(make_http(lambda _: response()), settings)
    monkeypatch.setattr(cli, "build_sources", lambda *_: {"studio": src})
    assert await cli.check_sources(settings, "python developer", strict=True) == expected


async def test_no_matching_title_is_not_source_silence(db, settings):
    src = Studios(make_http(lambda _: ok()), settings)
    p = Pipeline(db, {"studio": src}, None, settings)
    p.started_at -= timedelta(days=2)
    assert await p._fetch_source("studio", {"rust"}, CycleStats()) == {"rust": []}
    assert p.status["studio"].last_count == 0
    assert not p.check_silence(["studio"])


async def test_rate_limit_after_partial_success_preserves_good_jobs(db, settings):
    def handler(request):
        return (
            ok()
            if request.url.path == "/a"
            else httpx.Response(429, headers={"Retry-After": "8600"})
        )

    source = Studios(make_http(handler), settings)
    pipeline = Pipeline(db, {"studio": source}, None, settings)
    found = await pipeline._fetch_source("studio", {"python", "2d animator"}, CycleStats())
    assert found["2d animator"]
    assert pipeline.status["studio"].retry_at > datetime.now(UTC) + timedelta(hours=2)


async def test_invalid_item_in_one_studio_does_not_break_other_studios(settings):
    from jobspybot.sources.studios import Ashby

    def handler(request):
        item = {
            "title": "Animator",
            "id": "one",
            "isListed": True,
            "location": "Remote",
            "jobUrl": "https://example.test/one",
        }
        if request.url.path.endswith("playson"):
            item["location"] = {"bad": True}
        return httpx.Response(200, json={"jobs": [item]})

    src = Ashby(make_http(handler), settings)
    src.boards = {name: src.boards[name] for name in ("playson", "voodoo")}
    found = await src.feed()
    assert len(found) == 1 and found[0].company == "Voodoo" and "playson" in src.partial_errors


def test_gone_board_is_not_queried_by_default(settings):
    from jobspybot.sources import build_sources

    assert "jobs_ge" not in build_sources(make_http(lambda _: pytest.fail()), settings)
