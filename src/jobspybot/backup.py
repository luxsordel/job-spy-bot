"""Ежедневные бэкапы базы (#20).

Копия делается через SQLite backup API — она согласованна даже при работающем боте
и WAL-журнале, в отличие от простого копирования файла. Копия сжимается gzip (база
в основном текст — сжимается в разы), хранится N последних, свежая уходит админам
в Telegram: так копия есть и вне сервера.

Восстановление — см. docs/backup.md.
"""

from __future__ import annotations

import asyncio
import contextlib
import gzip
import logging
import shutil
import sqlite3
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import BinaryIO

from jobspybot.db import Database
from jobspybot.private_files import private_tmp

log = logging.getLogger(__name__)

PREFIX = "jobspy-"
SUFFIX = ".sqlite3.gz"
#: У Bot API лимит 50 МБ. HTTPX читает файл частями, оставляем запас на границу.
TELEGRAM_MAX_BYTES = 49_000_000

SendFile = Callable[[str, BinaryIO, str], Awaitable[None]]


@dataclass(slots=True)
class BackupInfo:
    path: Path
    size: int
    at: datetime


class Backups:
    def __init__(self, db: Database, directory: Path, keep: int = 7) -> None:
        self.db = db
        self.directory = directory
        self.keep = max(1, keep)
        self.last_error = ""
        self._lock = asyncio.Lock()

    def copies(self) -> list[BackupInfo]:
        """Копии от новых к старым."""
        if not self.directory.is_dir():
            return []
        items = [
            BackupInfo(p, p.stat().st_size, datetime.fromtimestamp(p.stat().st_mtime, UTC))
            for p in self.directory.glob(f"{PREFIX}*{SUFFIX}")
        ]
        return sorted(items, key=lambda b: b.path.name, reverse=True)

    async def make(self, now: datetime | None = None) -> BackupInfo:
        async with self._lock:
            return await self._make(now)

    async def _make(self, now: datetime | None) -> BackupInfo:
        now = now or datetime.now(UTC)
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        base = f"{PREFIX}{now:%Y-%m-%d_%H%M%S}"
        target = self.directory / f"{base}{SUFFIX}"
        number = 0
        while target.exists():
            number += 1
            target = self.directory / f"{base}_{number:03d}{SUFFIX}"
        try:
            # Файловую БД читаем отдельным соединением в рабочем потоке.
            # In-memory база существует только в исходном соединении.
            filename = self.db.conn.execute("PRAGMA database_list").fetchone()[2]
            if filename:
                await asyncio.to_thread(_backup_file, Path(filename), target)
            else:
                _snapshot(self.db.conn, target)
        except Exception as exc:
            self.last_error = f"{now:%d.%m %H:%M}: {exc!r}"
            raise
        self.last_error = ""
        self.rotate()
        size = target.stat().st_size
        log.info("backup %s (%d KB)", target.name, size // 1024)
        return BackupInfo(target, size, now)

    def rotate(self) -> list[Path]:
        removed = [b.path for b in self.copies()[self.keep :]]
        for path in removed:
            path.unlink(missing_ok=True)
        return removed


def _backup_file(source: Path, target: Path) -> None:
    with contextlib.closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as conn:
        _snapshot(conn, target)


def _snapshot(conn: sqlite3.Connection, target: Path) -> None:
    with private_tmp(target.parent, ".tmp") as raw, private_tmp(target.parent, ".part") as tmp:
        with contextlib.closing(sqlite3.connect(raw)) as dest:
            conn.backup(dest, pages=256)
            if dest.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise sqlite3.DatabaseError("Ошибка проверки копии SQLite")
        with raw.open("rb") as fin, gzip.open(tmp, "wb", compresslevel=6) as fout:
            shutil.copyfileobj(fin, fout, 256 * 1024)
        tmp.replace(target)


def seconds_until(hour_utc: int, now: datetime | None = None) -> float:
    """Сколько ждать до ближайших hour_utc:00 по UTC."""
    now = now or datetime.now(UTC)
    target = now.replace(hour=hour_utc % 24, minute=0, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return (target - now).total_seconds()


async def run_and_send(backups: Backups, send: SendFile | None) -> BackupInfo:
    info = await backups.make()
    if send is not None:
        if info.size > TELEGRAM_MAX_BYTES:
            log.warning("backup %s too big for Telegram: %d bytes", info.path.name, info.size)
        else:
            caption = f"💾 Бэкап базы {info.at:%d.%m.%Y %H:%M} UTC, {info.size // 1024} КБ"
            with info.path.open("rb") as stream:
                await send(info.path.name, stream, caption)
    return info


async def backup_loop(
    backups: Backups, send: SendFile | None, hour_utc: int, stop: asyncio.Event
) -> None:
    """Раз в сутки в hour_utc:00. Если свежей копии нет (первый запуск) — сразу."""
    latest = backups.copies()
    if not latest or datetime.now(UTC) - latest[0].at > timedelta(hours=26):
        await _safe(backups, send)
    while not stop.is_set():
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=seconds_until(hour_utc))
            return
        await _safe(backups, send)


async def _safe(backups: Backups, send: SendFile | None) -> None:
    try:
        await run_and_send(backups, send)
    except Exception:
        # ERROR уходит админу через AdminAlerts
        log.exception("database backup failed")
