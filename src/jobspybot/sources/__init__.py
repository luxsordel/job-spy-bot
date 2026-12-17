"""Площадки вакансий. Импорт модуля регистрирует площадку в `REGISTRY`.

Порядок в списке у пользователя задаётся `SOURCE_ORDER`.
"""

from jobspybot.sources import (  # noqa: F401
    creative_rss,
    gametracker,
    getmatch,
    habr,
    hh,
    himalayas,
    hirify,
    jobicy,
    jobsge,
    justjoin,
    nofluffjobs,
    praca,
    remoteok,
    studios,
    superjob,
    telegram_channels,
    weworkremotely,
    workingnomads,
)
from jobspybot.sources.base import REGISTRY, Source, SourceUnavailable, build_sources

#: Порядок показа площадок пользователю: сначала Беларусь, затем RU, KZ, GE, PL, удалёнка
SOURCE_ORDER = (
    "hh_by",
    "praca_by",
    "hh_ru",
    "habr",
    "getmatch",
    "superjob",
    "hh_kz",
    "jobs_ge",
    "justjoin",
    "nofluffjobs",
    "hirify",
    "telegram",
    "himalayas",
    "remoteok",
    "weworkremotely",
    "workingnomads",
    "jobicy",
    "realworkfromanywhere",
    "findgamejobs",
    "workwithindies",
    "gamescareer",
    "gametracker",
    "greenhouse",
    "lever",
    "ashby",
)
assert set(SOURCE_ORDER) == set(REGISTRY), "SOURCE_ORDER не совпадает с REGISTRY"

__all__ = ["REGISTRY", "SOURCE_ORDER", "Source", "SourceUnavailable", "build_sources"]
