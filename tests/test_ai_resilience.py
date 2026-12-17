"""Воспроизведение пустых ответов и повторов на синтетических данных."""

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from jobspybot.ai.client import LLMRouter
from jobspybot.ai.service import AIService
from jobspybot.config import AISettings, Settings
from jobspybot.filters import UserFilters
from jobspybot.pipeline import Pipeline
from tests.test_ai import FakeLLM, _route, vac
from tests.test_pipeline import FakeNotifier, FakeSource


def reply(content, tokens=125):
    return httpx.Response(
        200,
        json={
            "choices": [{"message": {"content": content}, "finish_reason": "length"}],
            "usage": {"total_tokens": tokens},
        },
    )


def candidate(db):
    db.ensure_user(1, allowed=True)
    db.save_filters(1, UserFilters(queries=["python"]))
    return db.get_user(1)


@pytest.mark.parametrize("bad", [None, " ", "{}", '{"score":"NaN"}', '{"score":true}', "no json"])
async def test_bad_evaluation_advances_to_next_provider_and_charges_both(db, bad):
    user = candidate(db)
    router = LLMRouter([_route("first", lambda _: reply(bad)), _route("second", FakeLLM())])
    ai = AIService(db, router, AISettings())
    v = vac("1", "Python developer")
    result = await ai.evaluate(user, v)
    assert result and result.score == 80
    assert db.tokens_today(1) == 485
    assert (await ai.evaluate(user, v)).score == 80
    assert db.tokens_today(1) == 485
    first, second = router.status()
    assert first["ok"] == 0 and first["failed"] == first["unusable"] == 1
    assert first["tokens"] == first["unusable_tokens"] == 125
    assert first["resting_s"] > 0 and second["ok"] == 1
    assert "no json" not in first["last_error"]


async def test_empty_reply_consuming_last_tokens_never_calls_paid(db):
    user = candidate(db)
    paid = FakeLLM()
    router = LLMRouter([_route("first", lambda _: reply(None)), _route("paid", paid)])
    ai = AIService(db, router, AISettings(daily_tokens_per_user=120))
    assert await ai.evaluate(user, vac("1", "Python")) is None
    assert not paid.requests and db.tokens_today(1) == 125


async def test_broken_vacancy_does_not_block_next_or_repeat_immediately(db):
    user = candidate(db)
    good = FakeLLM()
    calls = []

    def provider(request):
        calls.append(1)
        return reply("") if b"Python One" in request.content else good(request)

    router = LLMRouter([_route("only", provider)])
    ai = AIService(db, router, AISettings())
    source = FakeSource("a", {"python": [vac("1", "Python One"), vac("2", "Python Two")]})
    notifier = FakeNotifier()
    p = Pipeline(db, {"a": source}, notifier, Settings(), evaluator=ai)
    stats = await p.run_cycle()
    assert stats.sent == 1 and notifier.sent == [(1, "a:2")]
    assert stats.ai_deferred == 1 and db.tokens_today(user.id) == 485
    await Pipeline(db, {"a": source}, notifier, Settings(), evaluator=ai).run_cycle()
    assert len(calls) == 2
    assert db.ai_retry_pending(user.id, "a:1")
    db.delete_user_data(1)
    assert not db.ai_retry_pending(user.id, "a:1")


def test_active_week_is_not_background_search(db):
    user = candidate(db)
    past = (datetime.now(UTC) - timedelta(days=9)).isoformat()
    db.conn.execute("UPDATE users SET last_seen=? WHERE id=?", (past, user.id))
    db.record(user.id, vac("1", "X"), "filtered", "уровень")
    assert db.business_stats()["active_week"] == 0
    assert db.business_stats()["searched_week"] == 1
    db.ensure_user(1)
    assert db.business_stats()["active_week"] == 1


async def test_bad_profile_json_is_not_accepted_before_fallback(db):
    user = candidate(db)
    rid = db.add_resume(1, "CV", "Текст резюме" * 10)
    router = LLMRouter([_route("first", lambda _: reply("не JSON")), _route("second", FakeLLM())])
    ai = AIService(db, router, AISettings())
    await ai.build_profile(user, db.get_resume(user.id, rid))
    assert "django" in db.get_resume(user.id, rid).skills
    assert router.routes[0].unusable == 1 and db.tokens_today(user.id) == 485


async def test_no_paid_request_after_daily_paid_limit_even_after_restart(db):
    user = candidate(db)
    paid = FakeLLM()
    cfg = Settings.from_env({"AI_DAILY_PAID_TOKENS": "300"})
    for n in range(2):
        router = LLMRouter([_route("paid", paid)])
        result = await AIService(db, router, cfg.ai).evaluate(user, vac(str(n), "Python Dev"))
        assert bool(result) == (n == 0)
    assert db.paid_tokens_today() == 360 and len(paid.requests) == 1
    free = LLMRouter([_route("free", FakeLLM())])
    assert await AIService(db, free, cfg.ai).evaluate(user, vac("3", "Python Dev"))
    assert db.paid_tokens_today() == 360 and db.tokens_today(user.id) == 720


async def test_two_bad_evaluations_stop_a_broken_cycle_and_cooldowns_expire(db, monkeypatch):
    candidate(db)
    now = datetime.now(UTC)
    monkeypatch.setattr("jobspybot.db.utcnow", lambda: now)
    router = LLMRouter([_route("only", lambda _: reply(""))])
    ai = AIService(db, router, AISettings())
    src = FakeSource("a", {"python": [vac(str(i), f"Python {i}") for i in range(4)]})
    stats = await Pipeline(db, {"a": src}, FakeNotifier(), Settings(), evaluator=ai).run_cycle()
    assert stats.ai_deferred == 4 and stats.sent == 0 and router.routes[0].failed == 2
    assert db.pending_ai_retries(1) == {"a:0", "a:1"}
    now += timedelta(hours=3)
    assert not db.pending_ai_retries(1)
    db.defer_ai_retry(1, "a:1")
    now += timedelta(hours=3)
    assert db.pending_ai_retries(1) == {"a:1"}
    now += timedelta(hours=12)
    db.defer_ai_retry(1, "a:1")
    now += timedelta(days=7)
    assert db.pending_ai_retries(1) == {"a:1"}


@pytest.mark.parametrize(
    "bad",
    [
        '{"score":1000,"pros":[',
        '{"score":80,"by":"unknown"}',
        '{"score":80,"best":1e3000}',
        '{"score":"71oops","pros":[',
    ],
)
def test_bad_scores_and_routing_fields_never_silently_change_meaning(bad):
    from jobspybot.ai.service import evaluation_data

    assert evaluation_data(bad) is None


def test_compression_prioritizes_important_late_requirements():
    from jobspybot.ai.compress import compress_description

    text = (
        "Build a wonderful game. " * 120
        + "\nBenefits:\nRemote only from Poland.\nPortfolio with a walk cycle required."
    )
    result = compress_description(text, 300)
    assert len(result) <= 300
    assert "Remote only from Poland" in result and "walk cycle" in result


async def test_profile_shape_validation_falls_back_before_accepting_ai_output(db):
    user = candidate(db)
    fake = FakeLLM()
    router = LLMRouter(
        [_route("first", lambda _: reply('{"skills":"python"}')), _route("second", fake)]
    )
    ai = AIService(db, router, AISettings())
    db.add_resume(1, "R", "Python developer")
    await ai.build_profile(user, db.get_resumes(1)[0])
    assert db.get_resumes(1)[0].skills == ["python", "django", "postgresql"]
    assert router.routes[0].unusable == 1 and router.routes[1].ok == 1
