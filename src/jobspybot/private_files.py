"""Закрытые временные файлы для локальных секретов и резервных копий."""

from __future__ import annotations

import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def private_tmp(directory: Path, suffix: str) -> Iterator[Path]:
    """Уникальное имя на том же диске. mkstemp создаёт файл с правами 0600 на POSIX."""
    fd, name = tempfile.mkstemp(dir=directory, suffix=suffix)
    os.close(fd)
    path = Path(name)
    try:
        yield path
    finally:
        path.unlink(missing_ok=True)
