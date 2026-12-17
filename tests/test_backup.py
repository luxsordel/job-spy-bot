"""Бэкапы базы (#20)."""

from __future__ import annotations

import asyncio
import gzip
import os
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from jobspybot.backup import Backups, backup_loop, run_and_send, seconds_until
from jobspybot.config import ConfigError, Settings
from jobspybot.db import Database


@pytest.fixture
def filedb(tmp_path):
    db = Database(tmp_path / "jobspy.sqlite3")
    db.ensure_user(1, "anna", allowed=True)
    db.add_resume(1, "CV", "Python developer " * 20)
    yield db
    db.close()


async def test_backup_is_consistent_gzip_copy(filedb, tmp_path):
    backups = Backups(filedb, tmp_path / "backups", keep=3)
    info = await backups.make()
    assert info.path.name.endswith(".sqlite3.gz") and info.size > 0
    restored = tmp_path / "restored.sqlite3"
    restored.write_bytes(gzip.decompress(info.path.read_bytes()))
    conn = sqlite3.connect(restored)
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert conn.execute("SELECT username FROM users").fetchone()[0] == "anna"
    assert conn.execute("SELECT COUNT(*) FROM resumes").fetchone()[0] == 1
    conn.close()
    assert not list((tmp_path / "backups").glob("*.tmp"))


async def test_rotation_keeps_newest(filedb, tmp_path):
    backups = Backups(filedb, tmp_path / "b", keep=2)
    start = datetime(2026, 11, 1, 3, tzinfo=UTC)
    for day in range(4):
        await backups.make(start + timedelta(days=day))
    names = [b.path.name for b in backups.copies()]
    assert names == ["jobspy-2026-11-04_030000.sqlite3.gz", "jobspy-2026-11-03_030000.sqlite3.gz"]


async def test_sent_to_admins(filedb, tmp_path):
    sent = []

    async def send(name, data, caption):
        assert hasattr(data, "read")
        assert data.read(2) == b"\x1f\x8b"
        sent.append((name, os.fstat(data.fileno()).st_size, caption))

    info = await run_and_send(Backups(filedb, tmp_path / "b"), send)
    assert sent == [(info.path.name, info.size, sent[0][2])] and "Бэкап базы" in sent[0][2]


async def test_loop_backs_up_on_first_start(filedb, tmp_path):
    backups = Backups(filedb, tmp_path / "b")
    stop = asyncio.Event()
    task = asyncio.create_task(backup_loop(backups, None, 3, stop))
    for _ in range(50):
        if backups.copies():
            break
        await asyncio.sleep(0.02)
    stop.set()
    await asyncio.wait_for(task, 2)
    assert len(backups.copies()) == 1


def test_seconds_until():
    now = datetime(2026, 11, 20, 2, 30, tzinfo=UTC)
    assert seconds_until(3, now) == 1800
    assert seconds_until(2, now) == 23.5 * 3600


def test_settings():
    s = Settings.from_env({"DB_PATH": "/var/lib/x/jobspy.sqlite3"})
    assert s.backup_dir.as_posix() == "/var/lib/x/backups" and s.backup.keep == 7
    assert not Settings.from_env({"BACKUP_TO_TELEGRAM": "0"}).backup.to_telegram
    with pytest.raises(ConfigError):
        Settings.from_env({"BACKUP_HOUR_UTC": "24"})


async def test_failed_second_backup_preserves_existing_copy(filedb, tmp_path, monkeypatch):
    from jobspybot import backup

    backups = Backups(filedb, tmp_path / "b", keep=3)
    now = datetime(2026, 12, 17, 3, tzinfo=UTC)
    first = await backups.make(now)
    snapshot = first.path.read_bytes()

    def fail(*args):
        raise OSError("no space")

    monkeypatch.setattr(backup.shutil, "copyfileobj", fail)
    with pytest.raises(OSError):
        await backups.make(now)
    assert first.path.read_bytes() == snapshot
    assert list(backups.directory.iterdir()) == [first.path]
    assert backups.last_error


async def test_parallel_backups_have_independent_files(filedb, tmp_path):
    backups = Backups(filedb, tmp_path / "b", keep=3)
    now = datetime(2026, 12, 17, 3, tzinfo=UTC)
    first, second = await asyncio.gather(backups.make(now), backups.make(now))
    assert first.path != second.path
    assert gzip.decompress(first.path.read_bytes()) == gzip.decompress(second.path.read_bytes())
    assert len(list(backups.directory.iterdir())) == 2


def test_settings_replace_does_not_touch_predictable_sibling(tmp_path):
    from jobspybot.config import save_overrides

    other = tmp_path / "settings.tmp"
    other.write_text("unrelated", encoding="utf-8")
    path = tmp_path / "settings.env"
    save_overrides(path, {"AI_DAILY_PAID_TOKENS": "1000"})
    assert other.read_text(encoding="utf-8") == "unrelated"
    assert "1000" in path.read_text(encoding="utf-8")


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")
async def test_private_modes_for_new_database_archives_and_overrides(filedb, tmp_path):
    from jobspybot.config import save_overrides

    settings = tmp_path / "settings.env"
    save_overrides(settings, {"AI_DAILY_PAID_TOKENS": "1100"})
    backups = Backups(filedb, tmp_path / "private")
    info = await backups.make()
    for path in (settings, info.path, tmp_path / "jobspy.sqlite3", backups.directory):
        assert path.stat().st_mode & 0o077 == 0


async def test_multipart_upload_streams_same_archive_to_each_admin(tmp_path, filedb):
    import httpx

    from jobspybot.telegram.api import TelegramAPI
    from jobspybot.telegram.bot import Bot

    records = []

    class StreamCheck(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            sizes = []
            async for chunk in request.stream:
                sizes.append(len(chunk))
            records.append(sizes)
            return httpx.Response(200, json={"ok": True, "result": {}})

    filedb.conn.execute("UPDATE resumes SET text=hex(randomblob(400000))")
    api = TelegramAPI("fake", transport=StreamCheck())
    bot = Bot(api, filedb, Settings(admin_ids=frozenset({1, 2})), [])
    try:
        info = await run_and_send(Backups(filedb, tmp_path / "b"), bot.send_backup)
        assert len(records) == 2
        for sizes in records:
            assert sum(sizes) > info.size and max(sizes) < info.size
    finally:
        await api.aclose()
