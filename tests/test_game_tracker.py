"""Вакансии студий, сроки публикации и подсказки для портфолио."""

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from jobspybot.filters import UserFilters, check
from jobspybot.models import Level, Vacancy
from jobspybot.pipeline import CycleStats, Pipeline
from jobspybot.sources import REGISTRY, build_sources
from jobspybot.telegram import render
from tests.conftest import make_http
from tests.test_bot import ADMIN, GUEST, buttons, callback, onboarded_user


def opening(**changes):
    return {
        "id": 72,
        "companyName": "Paper Moon",
        "jobUrl": "https://studio.example/jobs/72",
        "title": "2D Character Animator",
        "isActive": True,
        "isRemote": True,
        "isHybrid": False,
        "locationRaw": "Remote, Canada",
        "locationCountry": "Canada",
        "experienceLevel": "Mid-Level",
        "releasedDate": "2025-11-18T07:30:00Z",
        "firstSeenAt": "2026-12-17T10:43:00Z",
        "description": "<p>Use Toon Boom Harmony.</p>",
        "tagsTools": ["Toon Boom Harmony", "Photoshop", None],
        **changes,
    }


def parsed(settings, *jobs):
    source = REGISTRY["gametracker"](None, settings)
    return source.parse_board("animation", httpx.Response(200, json={"jobs": jobs}))


def test_tracker_keeps_publication_region_tools_and_credit(settings):
    (job,) = parsed(settings, opening())
    assert job.uid == "gametracker:72"
    assert job.company == "Paper Moon" and job.level == Level.MIDDLE
    assert job.regions == ("Canada",) and job.remote and job.work_formats == ("remote",)
    assert job.description == "Use Toon Boom Harmony."
    assert job.skills == ("Toon Boom Harmony", "Photoshop")
    assert job.published_at == datetime(2025, 11, 18, 7, 30, tzinfo=UTC)
    filters = UserFilters(home_country="BY")
    assert check(job, filters, now=job.published_at).startswith("удалёнка")
    assert check(job, filters, now=job.published_at + timedelta(days=8)) == "старая"
    card = render.vacancy_card(job)
    assert 'href="https://jobs.christran.gg"' in card and job.url in card


def test_tracker_skips_missing_dates_closed_rows_and_unsafe_links(settings):
    assert not parsed(
        settings,
        opening(releasedDate=None),
        opening(releasedDate="not a date"),
        opening(releasedDate="2099-01-01T10:00:00Z"),
        opening(isActive="false"),
        opening(closedAt="2026-12-11T00:00:00Z"),
        opening(jobUrl="javascript:alert(1)"),
        opening(jobUrl="https://bad@studio.example/job"),
        opening(id=True),
        opening(title=["bad"]),
        opening(companyName=""),
        None,
    )
    with pytest.raises(ValueError):
        REGISTRY["gametracker"](None, settings).parse_board(
            "art", httpx.Response(200, json={"error": "offline"})
        )


def test_tracker_formats_and_location_are_conservative(settings):
    hybrid, office, remote = parsed(
        settings,
        opening(isRemote=False, isHybrid=True, locationRaw="Warsaw", locationCountry="Poland"),
        opening(isRemote=False, locationRaw="Sydney", locationCountry="Australia"),
        opening(locationRaw="Remote", locationCountry=None, tagsTools=None),
    )
    assert hybrid.country == "PL" and hybrid.work_formats == ("hybrid",)
    assert office.country == "AU" and office.remote is False
    assert remote.remote and not remote.regions and not remote.skills
    assert check(office, UserFilters(countries=["REMOTE"]), now=office.published_at)


@pytest.mark.parametrize(
    ("place", "country", "description"),
    [
        ("Remote", "", "Work remotely from anywhere in the world."),
        ("", "", "<ul><li>Work remotely from anywhere in the world</li></ul>"),
        (
            "Tallinn, EE",
            "Estonia",
            "Work remotely from anywhere in the world on your own schedule;",
        ),
    ],
)
def test_tracker_worldwide_offer_passes_remote_filter(settings, place, country, description):
    (job,) = parsed(
        settings,
        opening(
            isRemote=False, locationRaw=place, locationCountry=country, description=description
        ),
    )
    assert job.remote and job.work_formats == ("remote",) and not job.regions
    assert job.location == place
    filters = UserFilters(remote_only=True, countries=["REMOTE"], home_country="BY")
    assert check(job, filters, now=job.published_at) is None
    assert "удалённо" in render.vacancy_card(job)


@pytest.mark.parametrize(
    "changes",
    [
        {"isHybrid": True},
        {"locationRaw": "Remote, Canada", "locationCountry": "Canada"},
        {"description": "You cannot work remotely from anywhere in the world."},
        {"description": "Remote work possible."},
        {"description": "Work remotely from anywhere in the world.\nRemote within Europe."},
        {"description": "20 days remote working: Work from anywhere in the world."},
        {"description": "Work remotely from anywhere in the world, except Canada."},
        {"description": "Work remotely from anywhere in the world.\nMust be based in Canada."},
    ],
)
def test_tracker_does_not_infer_worldwide_from_conflicting_or_vague_text(settings, changes):
    row = opening(
        isRemote=False,
        locationRaw="",
        locationCountry="",
        description="Work remotely from anywhere in the world.",
    )
    (job,) = parsed(settings, row | changes)
    assert job.remote is False
    assert job.work_formats == (("hybrid",) if changes.get("isHybrid") else ("office",))


async def test_tracker_shares_bounded_requests_without_personal_queries(settings):
    calls = []

    def handler(req):
        calls.append(req.url)
        return httpx.Response(200, json={"jobs": [opening()]})

    src = build_sources(make_http(handler), settings)["gametracker"]
    first = await src.search("2d animator")
    assert len(first) == 1 and not await src.search("private test phrase")
    assert len(calls) == len(src.boards) <= 4
    for url in calls:
        assert url.host == "jobs.christran.gg" and url.path == "/api/jobs"
        assert "private" not in str(url)
        assert url.params["per_page"] == "100"
    assert src.cached_jobs() == first


async def test_generic_animator_can_be_identified_by_technique_without_rewriting_title(
    settings, db
):
    rows = [
        opening(id=1, title="Character Animator", description="Work in TVPaint.", tagsTools=[]),
        opening(id=2, title="Animator", description="", tagsTools=["Toon Boom Harmony"]),
        opening(id=3, title="3D Animator", description="Also collaborate with our TVPaint team."),
        opening(id=4, title="Animator", description="3D rigging in Maya. TVPaint is a plus."),
        opening(
            id=5, title="Animator", description="Use Photoshop or After Effects.", tagsTools=[]
        ),
        opening(id=6, title="Birthday party animator", description="TVPaint"),
        opening(id=7, title="Animator", description="No TVPaint experience needed.", tagsTools=[]),
        opening(id=8, title="Technical Animator", description="Toon Boom Harmony"),
    ]
    for row in rows:
        row.update(
            releasedDate=(datetime.now(UTC) - timedelta(hours=2)).isoformat(),
            companyName=f"Studio {row['id']}",
            locationRaw="Remote",
            locationCountry=None,
        )
    src = REGISTRY["gametracker"](
        make_http(lambda _: httpx.Response(200, json={"jobs": rows})), settings
    )
    src.boards = {"animation": src.boards["animation"]}
    jobs = await src.search("2d animator")
    assert {v.external_id for v in jobs} == {"1", "2"}
    assert {v.title for v in jobs} == {"Character Animator", "Animator"}
    assert not await src.search("3d animator freelance in Lodz")
    assert not await src.search("2d animator mobile UI in Berlin")
    onboarded_user(db, GUEST, queries=["2d animator"])
    p = Pipeline(db, {src.name: src}, None, settings)
    passed = p.candidates(db.get_user(GUEST), {(src.name, "2d animator"): jobs}, CycleStats())
    assert {v.external_id for _, v, _ in passed} == {"1", "2"}
    assert all(fit.value == "match" for _, _, fit in passed)


async def test_portfolio_guide_is_private_local_and_does_not_spend_quota(bot, db, tg):
    onboarded_user(db, GUEST, queries=["2d animator"])
    onboarded_user(db, ADMIN)
    (job,) = parsed(
        bot.settings,
        opening(description="Show a walk cycle. No AI-generated art. <b>Reel</b>"),
    )
    db.save_vacancies([job])
    db.record(GUEST, job, "sent")
    delivery = db.delivery_id(GUEST, job.uid)
    await bot.send_vacancy(db.get_user(GUEST), job, delivery)
    action = next(b["callback_data"] for b in buttons(tg) if b["text"] == "Что приложить")
    await bot.handle_update(callback(GUEST, action))
    guide = tg.texts(GUEST)[-1].lower()
    assert "шоурил" in guide and "ходьб" in guide and "ии" in guide
    assert db.sent_today(GUEST) == 1 and db.tokens_today(GUEST) == 0
    await bot.handle_update(callback(ADMIN, action))
    await bot.handle_update(callback(ADMIN, "portfolio:" + "9" * 50))
    assert not tg.texts(ADMIN)
    db.set_status(GUEST, delivery, "filtered")
    before = len(tg.texts(GUEST))
    await bot.handle_update(callback(GUEST, action))
    assert len(tg.texts(GUEST)) == before


async def test_non_art_cards_and_manual_links_follow_the_role(bot, db, tg):
    onboarded_user(db, ADMIN, queries=["python developer"])
    dev = db.get_user(ADMIN)
    await bot.send_vacancy(dev, Vacancy("habr", "x", "Python developer", "https://x.test"), 1)
    assert all(b["text"] != "Что приложить" for b in buttons(tg))
    await bot.handle_update(callback(ADMIN, "f:channels"))
    assert not any("animatedjobs.com" in b.get("url", "") for b in buttons(tg))
    onboarded_user(db, GUEST, queries=["2d animator"])
    await bot.handle_update(callback(GUEST, "f:channels"))
    urls = {b.get("url") for b in buttons(tg)}
    assert "https://animatedjobs.com/category/2d-animator" in urls
    assert "https://animationclub.school/jobs/" in urls
    assert "https://www.connectvfx.app/jobs/animator-jobs-worldwide" in urls
    assert "https://t.me/artisthh" in urls


def test_guide_distinguishes_roles_and_does_not_echo_untrusted_ads():
    job = Vacancy("x", "1", "Storyboard Artist <script>", "https://example.test")
    job.description = "No experience required. <script>alert('hello')</script>"
    text = render.portfolio_guide(job)
    assert "раскадровк" in text.lower() and "шоурил" not in text.lower()
    assert "<script>" not in text and "alert(" not in text
    assert "запре" not in text.lower()
    job.title = "Python developer"
    assert not render.portfolio_guide(job)
