"""Словарь творческих направлений для поиска, лент, оценки и кнопок Telegram."""

from __future__ import annotations

import re
from functools import lru_cache

from jobspybot.models import Vacancy

# Ключ храним в коротком callback. Первое название — английский запрос,
# второе — его вариант для площадок с русскоязычным поиском.
SPECIALTIES = {
    "anim2": ("2D-анимация", "2d animator", "художник-аниматор"),
    "art2": ("2D-художник", "2d artist", "2d художник"),
    "story": ("Раскадровка", "storyboard artist", "раскадровщик"),
    "concept": ("Концепт-арт", "concept artist", "концепт-художник"),
    "illustr": ("Иллюстрация", "illustrator", "иллюстратор"),
    "motion": ("Моушн-дизайн", "motion designer", "моушн-дизайнер"),
    "anim3": ("3D-анимация", "3d animator", "3d аниматор"),
    "art3": ("3D-художник", "3d artist", "3d художник"),
}
CREATIVE = frozenset(SPECIALTIES) | {"artist", "animation"}
RUSSIAN_SEARCH = frozenset({"hh_by", "hh_ru", "hh_kz", "praca_by", "superjob", "habr"})


# Не раскрываем произвольные сложные запросы до всей профессии.
def normal(text: str) -> str:
    return " ".join(
        re.sub(r"[^\w]+", " ", text.casefold().replace("ё", "е"))
        .replace("2д", "2d")
        .replace("3д", "3d")
        .split()
    )


_ALIASES = {normal(alias): name for name, items in SPECIALTIES.items() for alias in items}
_ALIASES.update(
    {
        "2d аниматор": "anim2",
        "аниматор 2d": "anim2",
        "cartoon animator": "anim2",
        "2d animation": "anim2",
        "аниматор мультфильмов": "anim2",
        "мультипликатор": "anim2",
        "2d animator artist": "anim2",
        "3d animation": "anim3",
        "художник": "artist",
        "artist": "artist",
        "animator": "animation",
        "художник по раскадровке": "story",
        "раскадровка": "story",
        "иллюстрация": "illustr",
        "motion design": "motion",
        "моушн дизайнер": "motion",
        "концепт художник": "concept",
        "концепт арт": "concept",
    }
)
_EXCLUDE = re.compile(
    r"\b(?:праздник\w*|детск\w* (?:аниматор\w*|клуб\w*|центр\w*|комнат\w*)|"
    r"аниматор\w* (?:в |на )?(?:отел\w*|курорт\w*|мероприяти\w*|день рождения|для детей)|"
    r"педагог\w*|тренер\w*|преподавател\w*|teacher|tutor|instructor|entertainer|"
    r"(?:kids?|children s?|birthday) part(?:y|ies)|summer camp animator|"
    r"animation (?:software |tools )?(?:engineer|programmer|developer)|"
    r"make up artist|makeup artist|tattoo artist|nail artist|визажист\w*)\b"
)
_ANIM = re.compile(
    r"\b(?:animators?|animateur\w*|аниматор\w*|мультипликатор\w*|"
    r"animation (?:artist|designer)|художник по (?:покадровой |перекладной )?анимации|"
    r"художник мультипликации)\b"
)
_ART = re.compile(r"\b(?:artists?|художник\w*)\b")
_FLAT = re.compile(
    r"\b(?:2d|cut out|cutout|hand drawn|frame by frame|traditional|cartoon|"
    r"spine|toon ?boom|tv ?paint|moho|мультфильм\w*|мультипликатор\w*|переклад\w*|"
    r"покадров\w*|художник аниматор|рисованн\w*)\b"
)
_SPECIAL = {
    "story": re.compile(r"\b(?:storyboard\w*|раскадров\w*)\b"),
    "illustr": re.compile(r"(?<!adobe )\b(?:illustrators?|иллюстратор\w*|illustration artist)\b"),
    "concept": re.compile(r"\b(?:concept (?:art|artist)|концепт художник\w*|концепт артист\w*)\b"),
    "motion": re.compile(
        r"\b(?:motion (?:graphics? )?(?:designer|artist)|моуше?н дизайн(?:ер\w*)?)\b"
    ),
}


@lru_cache(maxsize=2048)
def creative_roles(text: str) -> frozenset[str]:
    t = normal(text)
    if _EXCLUDE.search(t):
        return frozenset()
    if key := _ALIASES.get(t):
        return frozenset({key})
    found = {name for name, rx in _SPECIAL.items() if rx.search(t)}
    is3 = bool(re.search(r"\b3d\b", t))
    if _ANIM.search(t):
        if _FLAT.search(t) and (not is3 or "2d" in t):
            found.add("anim2")
        if is3:
            found.add("anim3")
        if not found or found == {"motion"}:
            found.add("animation")
    elif _ART.search(t) and not found:
        if re.search(r"\b2d\b", t):
            found.add("art2")
        if is3:
            found.add("art3")
        if not found:
            found.add("artist")
    return frozenset(found)


def creative_match(wanted: frozenset[str], found: frozenset[str]) -> bool:
    if wanted & found:
        return True
    if "artist" in wanted and found & {"art2", "art3", "concept", "illustr", "story"}:
        return True
    return bool("animation" in wanted and found & {"anim2", "anim3"})


_DRAWN = re.compile(
    r"\b(?:tv\s*paint|toon\s*boom(?: harmony)?|spine\s*2d|2d animation|"
    r"hand[- ]drawn animation|покадров\w* анимаци\w*|рисованн\w* анимаци\w*)\b",
    re.I,
)
_AMBIGUOUS = re.compile(
    r"\b(?:3[dд]|maya|mocap|motion capture|technical animator|техническ\w* аниматор\w*|"
    r"no (?:experience (?:in|with) )?(?:tv\s*paint|toon\s*boom|2d animation)|"
    r"(?:tv\s*paint|toon\s*boom(?: harmony)?) (?:is )?not (?:used|required))\b",
    re.I,
)


def matching_title(vacancy: Vacancy) -> str:
    """Уточняет общую должность по технике только для сопоставления, сохраняя оригинал."""
    title = vacancy.title
    if creative_roles(title) != {"animation"}:
        return title
    detail = " ".join((*vacancy.skills, vacancy.description or vacancy.snippet))[:4000]
    if _DRAWN.search(detail) and not _AMBIGUOUS.search(f"{title} {detail}"):
        return f"2D {title}"
    return title


def excluded_title(title: str) -> bool:
    return bool(_EXCLUDE.search(normal(title)))


@lru_cache(maxsize=256)
def preset_roles(query: str) -> frozenset[str]:
    """Лишь готовые направления расширяем до синонимов. Уточнения сохраняем."""
    key = _ALIASES.get(normal(query))
    return frozenset({key}) if key else frozenset()


@lru_cache(maxsize=512)
def search_terms(query: str, source: str) -> tuple[str, ...]:
    """Максимум один перевод для поисковой площадки. Лентам он не нужен."""
    key = _ALIASES.get(normal(query))
    if key not in SPECIALTIES:
        return (query,)
    _, en, ru = SPECIALTIES[key]
    if source in RUSSIAN_SEARCH:
        return tuple(dict.fromkeys((en, ru)))
    return (query,)


_SKILLS = (
    ("adobe photoshop", "photoshop", "фотошоп"),
    ("adobe after effects", "after effects", "aftereffects"),
    ("adobe illustrator", "illustrator"),
    ("tvpaint animation", "tvpaint", "tv paint"),
    ("toon boom harmony", "toon boom", "toonboom", "harmony"),
    ("adobe animate", "animate cc"),
    ("cut-out animation", "cutout animation", "перекладка"),
    ("storyboarding", "storyboard", "раскадровка"),
    ("classical 2d animation", "традиционная анимация", "покадровая анимация"),
)
SKILL_ALIASES = {alias: group for group in _SKILLS for alias in group}
