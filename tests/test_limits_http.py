"""Сайт задаёт длительность паузы. Не занимаем весь цикл снами и повторами."""

from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import httpx
import pytest

from jobspybot.ai.client import LLMError, LLMRouter
from jobspybot.http import HttpError
from jobspybot.sources import build_sources
from tests.conftest import make_http
from tests.test_ai import _route


async def test_rate_limit_shared_per_host_works_with_http_date(monkeypatch):
    hits = []
    until = format_datetime(datetime.now(UTC) + timedelta(hours=2), usegmt=True)

    async def no_wait(_):
        pytest.fail("the source should yield immediately on 429")

    monkeypatch.setattr("jobspybot.http.asyncio.sleep", no_wait)

    def serve(r):
        hits.append(r.url.host)
        if r.url.host == "feed.test":
            return httpx.Response(429, headers={"Retry-After": until}, text="private body")
        return httpx.Response(200, text="fine")

    http = make_http(serve)
    for path in ("search?q=private", "details"):
        with pytest.raises(HttpError) as err:
            await http.get_text("https://feed.test/" + path)
        assert err.value.status == 429 and err.value.retry_after > 7100
        assert "private" not in str(err.value)
    assert await http.get_text("https://other.test/x") == "fine"
    assert hits == ["feed.test", "other.test"]
    await http.aclose()


async def test_retry_after_seconds_also_respected_by_last_model():
    requests = []

    def limited(r):
        requests.append(r)
        return httpx.Response(429, headers={"Retry-After": "7200"})

    router = LLMRouter([_route("only", limited)], clock=lambda: 0)
    for _ in range(2):
        with pytest.raises(LLMError):
            await router.chat("system", "prompt", max_tokens=50)
    assert len(requests) == 1 and router.status()[0]["resting_s"] == 7200


async def test_paid_fallback_cannot_retry_rate_limited_account():
    from jobspybot.ai.client import Route

    requests = []

    def limited(r):
        requests.append(r)
        return httpx.Response(429, headers={"Retry-After": "120"})

    first = _route("paid", limited)
    router = LLMRouter([first, Route("paid-fallback", first.client, "spare")])
    with pytest.raises(LLMError):
        await router.chat("system", "prompt", max_tokens=50)
    assert len(requests) == 1


def test_restricted_aggregator_not_polled_even_if_left_in_configuration(settings):
    http = make_http(lambda _: pytest.fail("no external request"))
    assert "hirify" not in build_sources(http, settings)


async def test_gone_endpoint_cools_down_across_cycles_without_losing_other_results(db, settings):
    from jobspybot.filters import UserFilters
    from jobspybot.pipeline import Pipeline
    from tests.test_pipeline import FakeNotifier, FakeSource

    db.ensure_user(1, allowed=True)
    db.save_filters(1, UserFilters(queries=["Python"]))
    src = FakeSource("a", HttpError(410, "https://example.test/"))
    p = Pipeline(db, {"a": src}, FakeNotifier(), settings)
    stats = await p.run_cycle()
    assert "a" in stats.errors
    assert p.status["a"].retry_at > datetime.now(UTC) + timedelta(hours=20)
    p = Pipeline(db, {"a": src}, FakeNotifier(), settings)
    await p.run_cycle()
    assert src.calls == ["python"]
