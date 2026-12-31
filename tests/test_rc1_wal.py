"""Concurrent first open must not replay any schema changes or user writes."""
import sqlite3
from contextlib import closing
from unittest.mock import Mock

import pytest

from paper_rag import platform_utils as platform


def fault(code):
    exc = sqlite3.OperationalError("test")
    exc.sqlite_errorcode = code
    return exc


def test_first_open_busy_retry(tmp_path, monkeypatch):
    db = sqlite3.connect(tmp_path / "fresh.db")
    proxy = Mock(wraps=db)
    attempts = 0

    def execute(sql):
        nonlocal attempts
        if "journal_mode" in sql:
            attempts += 1
            if attempts <= 2:
                raise fault(sqlite3.SQLITE_BUSY)
        return db.execute(sql)

    proxy.execute.side_effect = execute
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: proxy)
    with closing(platform.open_wal_database(tmp_path / "fresh.db")):
        assert attempts == 3
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert db.execute("PRAGMA busy_timeout").fetchone()[0] == 10000


@pytest.mark.parametrize("code,when", [
    (sqlite3.SQLITE_READONLY, 0), (sqlite3.SQLITE_IOERR, 0), (sqlite3.SQLITE_BUSY, 16),
])
def test_reject_other_errors_and_persistent_busy(monkeypatch, code, when):
    db = Mock()
    db.execute.side_effect = fault(code)
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: db)
    clock = Mock()
    clock.monotonic.side_effect = [0, when]
    monkeypatch.setattr(platform, "time", clock)
    with pytest.raises(sqlite3.OperationalError):
        platform.open_wal_database("unused.db")
    assert db.execute.call_count == 1
    db.close.assert_called_once()
    clock.sleep.assert_not_called()
