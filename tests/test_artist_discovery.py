"""Карточки старше обычной рассылки только по кнопке, без нового сбора."""

from datetime import UTC, datetime, timedelta

import pytest

from jobspybot.billing import Billing
from jobspybot.config import Settings
from jobspybot.filters import UserFilters
from jobspybot.models import Vacancy
from jobspybot.pipeline import Pipeline
from jobspybot.sources import SOURCE_ORDER
from jobspybot.sources.creative_rss import WorkWithIndies
from tests.conftest import make_http
from tests.test_bot import ADMIN, GUEST, buttons, callback, onboarded_user
from tests.test_pipeline import FakeNotifier


def older(n, days=14, title="2D Animator", region="Anywhere"):
    return Vacancy(
        "workwithindies",
        str(n),
        title,
        f"https://example.test/{n}",
        company=f"Studio {n}",
        remote=True,
        regions=(region,),
        published_at=datetime.now(UTC) - timedelta(days=days),
    )


async def make_pipeline(db, user_id, jobs, notifier, *, filters=None):
    settings = Settings()
    source = WorkWithIndies(make_http(lambda _: pytest.fail("unexpected network")), settings)

    async def fetch():
        return jobs

    source.fetch_feed = fetch
    await source.feed()
    db.ensure_user(user_id, allowed=True)
    db.save_filters(
        user_id,
        filters
        or UserFilters(
            queries=["2d animator", "2d artist"],
            levels=["junior", "middle"],
            home_country="BY",
            exclude=["casino"],
        ),
    )
    return Pipeline(db, {source.name: source}, notifier, settings, billing=Billing(db, settings))


async def test_manual_older_only_uses_current_feed_filters_and_remaining_allowance(db):
    jobs = [
        older(1, 2),
        older(2, 46),
        older(3, title="Senior 2D Animator"),
        older(4, title="2D Animator Casino"),
        older(5, region="United Kingdom"),
        older(6, title="2D Artist"),
        older(7),
        older(8),
        older(9, 20),
    ]
    notifier = FakeNotifier()
    p = await make_pipeline(db, GUEST, jobs, notifier)
    user = db.get_user(GUEST)
    for v in jobs:
        db.record(user.id, v, "filtered", "старая")
    db.record(GUEST, jobs[6], "ai_rejected", "не подходит")
    for n in range(10, 14):
        db.record(user.id, older(n), "sent")
    assert await p.send_older(user)
    assert notifier.sent == [(GUEST, jobs[7].uid)]
    assert db.sent_today(GUEST) == 5 and db.get_vacancy(jobs[7].uid).title == "2D Animator"
    assert not await p.send_older(user)
    assert db.get_user(GUEST).filters.queries == ["2d animator", "2d artist"]


async def test_manual_older_no_duplicate_or_unselected_source(db):
    jobs = [older(1), older(2)]
    notifier = FakeNotifier()
    p = await make_pipeline(db, GUEST, jobs, notifier)
    db.record(
        GUEST, Vacancy("other", "123", "2D Animator", "url", company=jobs[1].company), "liked"
    )
    assert await p.send_older(db.get_user(GUEST))
    assert not await p.send_older(db.get_user(GUEST))
    assert len(notifier.sent) == 1
    db.save_filters(GUEST, UserFilters(queries=["2d animator"], sources=["greenhouse"]))
    jobs.append(older(3))
    assert not await p.send_older(db.get_user(GUEST))


async def test_older_is_opt_in_and_expired_cache_is_never_delivered(db):
    notifier = FakeNotifier()
    p = await make_pipeline(db, GUEST, [older(1), older(2)], notifier)
    cycle = await p.run_cycle()
    assert cycle.sent == 0 and not notifier.sent
    src = p.sources["workwithindies"]
    src._fetched_at -= src.feed_ttl + 1
    assert not await p.send_older(db.get_user(GUEST))
    assert not notifier.sent


async def test_archive_menu_is_explicit_and_only_requested_card_is_sent(bot, db, tg):
    onboarded_user(db, ADMIN)
    p = await make_pipeline(db, ADMIN, [older(1), older(2, 20)], bot)
    bot.on_older = p.send_older
    bot.available_sources.append("workwithindies")
    user = db.get_user(ADMIN)
    await bot.show_search(user)
    assert any(b.get("callback_data") == "f:older" for b in buttons(tg))
    await bot.handle_update(callback(ADMIN, "f:older"))
    assert any(b.get("callback_data") == "f:older:one" for b in buttons(tg))
    assert db.sent_today(ADMIN) == 0
    await bot.handle_update(callback(ADMIN, "f:older:one"))
    assert db.sent_today(ADMIN) == 1
    card = tg.texts(ADMIN)[-1]
    assert "Studio 1" in card and "без оценки ИИ" in card


async def test_source_pagination_and_channel_links_leave_selection_untouched(bot, db, tg):
    onboarded_user(db, ADMIN)
    bot.available_sources = [s for s in SOURCE_ORDER if s not in {"telegram", "hirify"}]
    db.save_filters(ADMIN, UserFilters(sources=["hirify", "hh_by"], queries=["2d animator"]))
    await bot.handle_update(callback(ADMIN, "f:src"))
    assert len(buttons(tg)) <= 16
    assert any(b.get("callback_data") == "f:src:next" for b in buttons(tg))
    await bot.handle_update(callback(ADMIN, "f:src:next"))
    assert any(b.get("callback_data") == "f:src:ashby" for b in buttons(tg))
    await bot.handle_update(callback(ADMIN, "f:channels"))
    assert any(b.get("url") == "https://t.me/artisthh" for b in buttons(tg))
    assert db.get_user(ADMIN).filters.sources == ["hirify", "hh_by"]
    await bot.handle_update(callback(ADMIN, "f:src:hh_by"))
    assert db.get_user(ADMIN).filters.sources == ["hirify", "hh_by"]
    await bot.handle_update(callback(ADMIN, "f:src:ashby"))
    assert db.get_user(ADMIN).filters.sources == ["hh_by", "ashby"]
    assert any(b.get("callback_data") == "f:src:ashby" for b in buttons(tg))


async def test_old_copy_cannot_hide_fresh_match_even_in_reverse_source_order(db, settings):
    from tests.test_pipeline import FakeSource

    stale = older(10, 25)
    fresh = older(11, 1)
    fresh.company = stale.company
    fresh.source = "greenhouse"
    fresh.description = "Detailed requirements: Toon Boom Harmony."
    db.ensure_user(1, allowed=True)
    db.save_filters(1, UserFilters(queries=["2d animator"]))
    notifier = FakeNotifier()
    sources = {v.source: FakeSource(v.source, {"2d animator": [v]}) for v in (stale, fresh)}
    p = Pipeline(db, sources, notifier, settings)
    await p.run_cycle()
    assert notifier.sent == [(1, fresh.uid)]
    assert db.get_vacancy(fresh.uid).description == fresh.description
    db.set_description(fresh.uid, "Updated text")
    assert db.get_vacancy(fresh.uid).description == "Updated text"


async def test_artist_fails_noisily_when_all_sources_unavailable(bot, db, tg):
    onboarded_user(db, ADMIN)
    db.save_filters(ADMIN, UserFilters(queries=["2d animator"], sources=["hirify", "telegram"]))
    await bot.show_search(db.get_user(ADMIN))
    assert "недоступны" in tg.texts(ADMIN)[-1]
    assert any(b.get("callback_data") == "f:src" for b in buttons(tg))


def test_a_filter_batch_rolls_back_if_writing_a_later_row_fails(db):
    import sqlite3

    db.ensure_user(1, allowed=True)
    db.conn.execute("""CREATE TRIGGER reject_bad BEFORE INSERT ON deliveries
                    WHEN NEW.vacancy_uid='workwithindies:2'
                    BEGIN SELECT RAISE(FAIL,'test failure'); END;""")
    with pytest.raises(sqlite3.IntegrityError):
        db.record_filtered(1, [(older(1), "старая", 0), (older(2), "старая", 0)])
    assert db.stats(1) == {} and not db.conn.in_transaction


async def test_manual_card_racing_ai_never_exceeds_free_daily_limit(db):
    from jobspybot.ai.service import Analysis
    from jobspybot.pipeline import CycleStats

    notifier = FakeNotifier()
    p = await make_pipeline(db, GUEST, [older(1)], notifier)
    user = db.get_user(GUEST)
    for n in range(10, 14):
        db.record(GUEST, older(n), "sent")

    class AI:
        def is_ready(self, user):
            return True

        async def evaluate(self, user, vacancy):
            assert await p.send_older(user)
            return Analysis(score=99)

    p.evaluator = AI()
    await p.process_user(user, {("workwithindies", "2d animator"): [older(2, 1)]}, CycleStats())
    assert len(notifier.sent) == 1 and db.sent_today(GUEST) == 5
    assert not db.is_known(GUEST, older(2, 1))


async def test_artist_free_only_shows_active_and_preserves_saved_directions(bot, tg, db):
    onboarded_user(db, GUEST)
    db.conn.execute("UPDATE users SET plan_until=NULL WHERE id=?", (GUEST,))
    db.save_filters(GUEST, UserFilters(queries=["2d animator", "cartoon animator"]))
    await bot.handle_update(callback(GUEST, "f:art"))
    from tests.test_bot import shown

    text = shown(tg)
    assert "2 из 1" not in text and "1 из 1" in text
    assert db.get_user(GUEST).filters.queries == ["2d animator", "cartoon animator"]
