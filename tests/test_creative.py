"""Подбор для творческих профессий, включая короткие названия без стека."""

from datetime import UTC, datetime, timedelta

import pytest

from jobspybot.filters import UserFilters, local_score
from jobspybot.models import Vacancy
from jobspybot.pipeline import Pipeline
from jobspybot.relevance import Fit, role_fit, user_families
from jobspybot.sources.base import matches_query
from tests.test_ai import add_resume
from tests.test_bot import ADMIN, buttons, callback, onboarded_user
from tests.test_pipeline import FakeNotifier, FakeSource


@pytest.mark.parametrize(
    ("query", "title"),
    [
        ("2d animator", "Художник-аниматор 2Д"),
        ("2D аниматор", "Cut-out Animator"),
        ("cartoon animator", "2D Character Animator"),
        ("2d animator", "Spine Animator"),
        ("2d animator", "Аниматор мультфильмов"),
        ("2d animator", "2D Motion Designer / Animator"),
        ("2d animator", "Animateur 2D"),
        ("2d artist", "2D-художник по персонажам"),
        ("художник", "2D Game Artist"),
        ("иллюстратор", "Illustrator"),
        ("storyboard artist", "Художник-раскадровщик"),
        ("concept artist", "Концепт-художник"),
        ("motion designer", "Моушн-дизайнер"),
        ("3d animator", "3D-аниматор"),
    ],
)
def test_art_titles_in_feeds_and_role_ranking(query, title):
    assert matches_query(query, title)
    assert role_fit(title, user_families([query])) is Fit.MATCH


@pytest.mark.parametrize(
    "title",
    [
        "Аниматор на детские праздники",
        "Детский аниматор",
        "Аниматор в отель",
        "3D Character Animator",
        "Animation Software Engineer",
        "Animation Programmer",
        "Senior Product Designer",
        "Менеджер по продажам",
        "Тренер по 2D-анимации",
        "UI/UX Designer",
        "3D Environment Artist",
        "2D Animator Teacher",
    ],
)
def test_animator_does_not_match_unrelated_roles(title):
    assert role_fit(title, user_families(["2D Animator"])) is Fit.MISMATCH
    assert not matches_query("2d animator", title)


def test_skills_have_aliases_but_distinct_queries_keep_specialization():
    v = Vacancy("s", "1", "Animator", "u", snippet="Работа в Harmony, Photoshop и After Effects")
    assert local_score(v, ["Toon Boom Harmony", "Adobe Photoshop", "Adobe After Effects"]) >= 50
    assert not matches_query("2D Animator Spine", "2D Animator TVPaint")
    assert not matches_query("illustrator", "Marketing manager Adobe Illustrator")
    assert not matches_query("2d animator", "3D Animator Blender")
    assert role_fit("Concept Artist", user_families(["Python developer"])) is Fit.MISMATCH


async def test_exact_creative_title_without_skills_reaches_ai_but_filters_hold(db, settings):
    from tests.test_ai import FakeLLM, make_ai

    user = db.ensure_user(1, allowed=True)
    db.save_filters(
        user.id,
        UserFilters(
            queries=["2d animator"], levels=["middle"], countries=["BY"], exclude=["casino"]
        ),
    )
    add_resume(
        db, 1, "Animation", {"skills": ["TVPaint Animation", "Toon Boom Harmony", "Compositing"]}
    )

    def vacancy(n, title, country="BY"):
        return Vacancy("hh_by", str(n), title, "https://example.com", country=country)

    src = FakeSource(
        "hh_by",
        {
            "2d animator": [
                vacancy(1, "Senior 2D Animator"),
                vacancy(2, "2D Animator Casino"),
                vacancy(3, "2D Animator", "PL"),
            ],
            "художник-аниматор": [
                vacancy(4, "Художник-аниматор"),
                vacancy(5, "Аниматор детского клуба"),
            ],
        },
    )
    fake = FakeLLM()
    notifier = FakeNotifier()
    p = Pipeline(db, {"hh_by": src}, notifier, settings, evaluator=make_ai(db, fake))
    result = await p.run_cycle()
    assert notifier.sent == [(1, "hh_by:4")] and result.ai_calls == 1
    assert len(src.calls) == 2 and "2d animator" in src.calls
    assert db.get_user(1).filters.queries == ["2d animator"]


async def test_creative_presets_accessible_in_filters_and_signup(bot, tg, db):
    onboarded_user(db, ADMIN)
    await bot.handle_update(callback(ADMIN, "f:dir"))
    assert any(b.get("callback_data") == "f:art" for b in buttons(tg))
    await bot.handle_update(callback(ADMIN, "f:art"))
    assert any(b.get("callback_data") == "f:dir:anim2" for b in buttons(tg))
    await bot.handle_update(callback(ADMIN, "f:dir:anim2"))
    assert db.get_user(ADMIN).filters.queries == ["2d animator"]
    assert any(b["text"].startswith("✓") and "2D" in b["text"] for b in buttons(tg))
    await bot.handle_update(callback(ADMIN, "pq:art"))
    assert any(b.get("callback_data") == "pq:dir:story" for b in buttons(tg))
    await bot.handle_update(callback(ADMIN, "pq:dir:story"))
    assert db.get_user(ADMIN).filters.queries == ["2d animator", "storyboard artist"]


async def test_reconsider_only_weak_skill_rejection_and_preserve_dedup(db, settings):
    from tests.test_ai import FakeLLM, make_ai

    user = db.ensure_user(1, allowed=True)
    db.save_filters(1, UserFilters(queries=["2d animator"]))
    add_resume(db, 1, "Art", {"skills": ["TVPaint Animation", "Adobe Photoshop", "Spine"]})

    def listing(n, company):
        return Vacancy("a", str(n), "2D Animator", "https://example.test", company=company)

    retry, denied, sent, copy = [
        listing(i, co) for i, co in enumerate(("Cat", "Dog", "Fox", "Fox"))
    ]
    for v in (retry, copy):
        db.record(1, v, "filtered", "мало совпадений навыков (0)", 0)
    db.record(1, denied, "ai_rejected", "ограничения", 40)
    db.record(1, sent, "sent")
    old = (datetime.now(UTC) - timedelta(days=2)).isoformat()
    db.conn.execute("UPDATE deliveries SET created_at=?", (old,))
    src = FakeSource("a", {"2d animator": [copy, denied, retry]})
    fake = FakeLLM()
    notifier = FakeNotifier()
    p = Pipeline(db, {"a": src}, notifier, settings, evaluator=make_ai(db, fake))
    await p.run_cycle()
    await p.run_cycle()
    assert notifier.sent == [(user.id, retry.uid)] and len(fake.requests) == 1
    assert db.sent_today(1) == 1
    assert (
        db.conn.execute(
            "select score from deliveries where vacancy_uid=?", (retry.uid,)
        ).fetchone()[0]
        == 80
    )


def test_generic_software_names_do_not_replace_explicit_art_roles():
    assert not matches_query("2d animator", "Animator for event team")
    assert matches_query("2d animator", "Frame-by-frame animator")
    assert not matches_query("2d animator", "3D Animator (Spine)")
    assert not matches_query("2d animator", "2D Animation Programmer")
    assert matches_query("художник-аниматор", "Animator / TVPaint")
    assert not matches_query("illustrator", "Adobe Illustrator")
    assert not matches_query("2d animator", "Summer camp animator")
    assert role_fit("Animation Engineer", user_families(["software developer"])) is not Fit.MISMATCH


async def test_artist_stats_explain_rejections_and_offer_next_step(bot, tg, db):
    onboarded_user(db, ADMIN)
    db.save_filters(ADMIN, UserFilters(queries=["2d animator"]))
    for i, reason in enumerate(("уровень senior", "уровень lead", "страна US", "страна US")):
        db.record(ADMIN, Vacancy("a", str(i), "Title", "url"), "filtered", reason)
    await bot.show_stats(db.get_user(ADMIN))
    text = tg.texts(ADMIN)[-1]
    assert "уровень · 2" in text and "страна · 2" in text and "senior" not in text
    assert any(b.get("callback_data") == "f:art" for b in buttons(tg))


async def test_art_prompt_compares_techniques_without_inventing_portfolio(db):
    from tests.test_ai import FakeLLM, make_ai

    user = db.ensure_user(1, allowed=True)
    fake = FakeLLM()
    ai = make_ai(db, fake)
    art = Vacancy("s", "1", "2D Animator (TVPaint)", "https://example.test/a")
    tech = Vacancy("s", "2", "Python Engineer", "https://example.test/b")
    add_resume(db, 1, "Animation", {"skills": ["TVPaint Animation"]})
    await ai.evaluate(user, art)
    await ai.cover_letter(user, art, db.get_resumes(1)[0])
    await ai.evaluate(user, tech)
    artist, letter, engineer = [r["messages"][0]["content"].lower() for r in fake.requests]
    assert "шоурил" in artist and "техник" in artist and "обязательн" in artist
    assert "портфолио" in letter and "ссыл" in letter
    assert "шоурил" not in engineer


async def test_getmatch_creative_search_ignores_off_topic_api_results(settings):
    import httpx

    from jobspybot.sources.getmatch import GetMatch
    from tests.conftest import make_http

    data = {
        "offers": [
            {"id": i, "position": title}
            for i, title in enumerate(
                ("Software Developer", "3D Artist", "2D Animator", "Аниматор мультфильмов")
            )
        ]
    }
    http = make_http(lambda _: httpx.Response(200, json=data))
    source = GetMatch(http, settings)
    assert [v.external_id for v in await source.search("2d animator")] == ["2", "3"]
    assert len(await source.search("developer")) == 4


@pytest.mark.parametrize(
    "title",
    [
        "2D Game Animator",
        "TV Paint Animator",
        "ToonBoom Animator",
        "Художник по покадровой анимации",
        "2D Animator / 3D Animator",
    ],
)
def test_other_animation_titles(title):
    assert matches_query("2d animator", title)


@pytest.mark.parametrize(
    "title",
    [
        "2D Animation Instructor",
        "2D Animation Tools Developer",
        "2D Artist Teacher",
        "2D Animator for kids parties",
        "3D Animator / TV Paint",
    ],
)
def test_dont_match_unrelated_positions(title):
    assert not matches_query("2d animator", title)
