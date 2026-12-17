"""Клиент OpenAI-совместимого Chat Completions API (OpenAI, DeepSeek, OpenRouter, Groq…)
и цепочка провайдеров с переключением при сбое.

Официальный SDK не используется — он тяжелее, а нужен один эндпоинт.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

import httpx

from jobspybot.http import retry_delay

log = logging.getLogger(__name__)


class LLMError(Exception):
    def __init__(self, message: str, *, status: int | None = None, retry_after: float = 0) -> None:
        super().__init__(message)
        #: HTTP-код ответа провайдера (None — сеть или разбор ответа)
        self.status = status
        #: сколько секунд провайдер просит подождать (заголовок Retry-After)
        self.retry_after = retry_after


class UnusableReply(LLMError):
    """Провайдер ответил, но результат нельзя использовать. Токены уже израсходованы."""

    def __init__(self, tokens: int, reason: str) -> None:
        super().__init__(reason, status=200)
        self.tokens = tokens


class BudgetExhausted(LLMError):
    """Предыдущая попытка исчерпала бюджет до переключения провайдера."""


@dataclass(slots=True)
class LLMReply:
    text: str
    tokens: int
    #: какой провайдер ответил (заполняет LLMRouter)
    provider: str = ""


class LLMClient:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        *,
        timeout: float = 60.0,
        attempts: int = 3,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.model = model
        self._attempts = attempts
        self._url = f"{base_url.rstrip('/')}/chat/completions"
        self._client = httpx.AsyncClient(
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=timeout,
            transport=transport,
        )
        self._json_mode_supported = True
        # не больше двух одновременных запросов к модели
        self._sem = asyncio.Semaphore(2)

    async def chat(
        self,
        system: str,
        user: str,
        *,
        max_tokens: int,
        json_mode: bool = False,
        temperature: float = 0.2,
        model: str | None = None,
        validate: Callable[[str], bool] | None = None,
        charge: Callable[[int], None] | None = None,
    ) -> LLMReply:
        payload: dict[str, Any] = {
            "model": model or self.model,
            # системная часть идёт первой и не меняется между вакансиями одного
            # пользователя — провайдеры с префиксным кэшем считают её дешевле
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if json_mode and self._json_mode_supported:
            payload["response_format"] = {"type": "json_object"}

        async with self._sem:
            data = await self._post(payload)
            if data is None:  # провайдер не поддерживает response_format
                self._json_mode_supported = False
                payload.pop("response_format", None)
                data = await self._post(payload)
        if data is None:
            raise LLMError("bad request")
        if not isinstance(data, dict):
            raise UnusableReply(0, "некорректный формат ответа")
        usage = data.get("usage")
        usage = usage if isinstance(usage, dict) else {}

        def count(key: str) -> int:
            value = usage.get(key)
            return value if type(value) is int and 0 < value < 2**31 else 0

        tokens = count("total_tokens") or count("prompt_tokens") + count("completion_tokens")
        if charge and tokens:
            charge(tokens)
        try:
            choice = data["choices"][0]
            text = choice["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise UnusableReply(tokens, "нет текста в ответе") from exc
        if not isinstance(text, str) or not text.strip():
            finish = choice.get("finish_reason")
            reason = finish if finish in ("length", "stop", "content_filter", "error") else "other"
            raise UnusableReply(tokens, f"пустой ответ (finish_reason={reason})")
        text = text.strip()
        if json_mode and validate is None:
            try:
                parse_json(text)
            except LLMError as exc:
                raise UnusableReply(tokens, "непригодный JSON") from exc
        if validate is not None and not validate(text):
            raise UnusableReply(tokens, "непригодный формат ответа")
        return LLMReply(text=text, tokens=tokens)

    async def _post(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        delay = 2.0
        last = self._attempts - 1
        for attempt in range(self._attempts):
            try:
                resp = await self._client.post(self._url, json=payload)
            except httpx.HTTPError as exc:
                if attempt == last:
                    # у таймаутов str(exc) пустой — без имени класса в логе «network: »
                    raise LLMError(f"network: {type(exc).__name__} {exc}".rstrip()) from exc
            else:
                if resp.status_code == 200:
                    try:
                        return resp.json()
                    except ValueError as exc:
                        raise UnusableReply(0, "не JSON в ответе провайдера") from exc
                if resp.status_code == 400 and "response_format" in payload:
                    return None
                if (
                    resp.status_code not in (500, 502, 503, 504)
                    or "Retry-After" in resp.headers
                    or attempt == last
                ):
                    raise LLMError(
                        f"HTTP {resp.status_code}"
                        + (
                            " quota"
                            if any(w in resp.text[:300].lower() for w in _LONG_LIMIT)
                            else ""
                        ),
                        status=resp.status_code,
                        retry_after=retry_delay(resp.headers.get("Retry-After", "")),
                    )
            await asyncio.sleep(delay)
            delay *= 2
        raise LLMError("retries exhausted")

    async def aclose(self) -> None:
        await self._client.aclose()


#: признаки того, что кончился дневной лимит или деньги, а не минутный лимит
_LONG_LIMIT = ("per day", "daily", "quota", "exhausted", "insufficient", "credits", "balance")


def cooldown_for(exc: LLMError) -> float:
    """На сколько секунд отложить провайдера после ошибки."""
    text = str(exc).lower()
    if exc.status == 429:
        if any(w in text for w in _LONG_LIMIT):
            return max(exc.retry_after, 30 * 60)
        return max(exc.retry_after, 60)
    if exc.status in (401, 402, 403, 404):
        return max(exc.retry_after, 60 * 60)  # ключ, доступ, модель
    return max(exc.retry_after, 60)  # сеть, 5xx, мусор в ответе


@dataclass(slots=True)
class Route:
    """Провайдер в цепочке и его состояние с момента запуска."""

    name: str
    client: LLMClient
    model: str
    ok: int = 0
    failed: int = 0
    unusable: int = 0
    unusable_tokens: int = 0
    tokens: int = 0
    last_error: str = ""
    resting_until: float = 0.0


class LLMRouter:
    """Цепочка провайдеров: бесплатные по очереди, платный — последним.

    Провайдер, упёршийся в лимит или ошибку, откладывается (`cooldown_for`), и следующие
    запросы идут к следующему. Явный Retry-After и HTTP 429 соблюдаем даже для последнего.
    """

    def __init__(
        self, routes: Sequence[Route], *, clock: Callable[[], float] = time.monotonic
    ) -> None:
        if not routes:
            raise ValueError("empty provider chain")
        self.routes = list(routes)
        self._clock = clock

    @property
    def model(self) -> str:
        return " → ".join(f"{r.name}:{r.model}" for r in self.routes)

    async def chat(
        self,
        system: str,
        user: str,
        *,
        can_spend: Callable[[], bool] | None = None,
        can_pay: Callable[[], bool] | None = None,
        charge_paid: Callable[[int], None] | None = None,
        **kw: Any,
    ) -> LLMReply:
        kw.pop("model", None)
        last_exc: LLMError | None = None
        for i, route in enumerate(self.routes):
            is_last = i == len(self.routes) - 1
            if route.resting_until > self._clock():
                continue
            if can_spend and not can_spend():
                raise BudgetExhausted("лимит ИИ исчерпан")
            paid = route.name in {"paid", "paid-fallback"}
            if paid and can_pay and not can_pay():
                raise BudgetExhausted("лимит платной модели исчерпан")
            try:
                reply = await route.client.chat(system, user, model=route.model, **kw)
            except LLMError as exc:
                route.failed += 1
                if isinstance(exc, UnusableReply):
                    if paid and charge_paid and exc.tokens:
                        charge_paid(exc.tokens)
                    route.unusable += 1
                    route.unusable_tokens += exc.tokens
                    route.tokens += exc.tokens
                route.last_error = str(exc)[:300]
                last_exc = exc
                if not is_last or exc.status == 429 or exc.retry_after:
                    pause = cooldown_for(exc)
                    route.resting_until = self._clock() + pause
                    if exc.status == 429 or exc.retry_after:
                        # Модели одной учётной записи разделяют лимит провайдера.
                        for other in self.routes:
                            if other.client is route.client:
                                other.resting_until = max(other.resting_until, route.resting_until)
                    log.warning(
                        "ИИ %s не ответил (%s) — отложен на %d мин",
                        route.name,
                        str(exc)[:160],
                        max(1, int(pause // 60)),
                    )
                continue
            if paid and charge_paid and reply.tokens:
                charge_paid(reply.tokens)
            route.ok += 1
            route.tokens += reply.tokens
            reply.provider = route.name
            return reply
        if last_exc is None:
            raise LLMError("все провайдеры временно на паузе")
        raise last_exc

    def status(self) -> list[dict[str, Any]]:
        now = self._clock()
        return [
            {
                "name": r.name,
                "model": r.model,
                "ok": r.ok,
                "failed": r.failed,
                "unusable": r.unusable,
                "unusable_tokens": r.unusable_tokens,
                "tokens": r.tokens,
                "resting_s": max(0, int(r.resting_until - now)),
                "last_error": r.last_error,
            }
            for r in self.routes
        ]

    async def aclose(self) -> None:
        closed: set[int] = set()
        for r in self.routes:
            if id(r.client) not in closed:
                closed.add(id(r.client))
                await r.client.aclose()


_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


def parse_json(text: str) -> dict[str, Any]:
    """Достаёт JSON-объект из ответа модели (даже если он обёрнут в ```json)."""
    text = _FENCE.sub("", text.strip())
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise LLMError("no JSON in reply")
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise LLMError(f"bad JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise LLMError("JSON is not an object")
    return data
