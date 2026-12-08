import sqlite3
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from app.memory import backup, storage

NOW = datetime(2026, 12, 8, 12, 0, 0, tzinfo=timezone.utc)


@pytest.fixture
def database(monkeypatch, tmp_path):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "office.db")
    monkeypatch.delenv("ASTRO_DB_BACKUPS", raising=False)
    storage.initialize_database()
    storage.create_task("Funcao soma", "Implementar soma", NOW.isoformat())
    return tmp_path


def _titles(path):
    connection = sqlite3.connect(path)
    try:
        return [row[0] for row in connection.execute("SELECT title FROM tasks")]
    finally:
        connection.close()


def test_backup_is_a_readable_copy_and_is_logged(database):
    with patch.object(backup.logger, "warning") as warning:
        path = backup.backup_database(NOW)
    assert path == database / "backups" / "office-20261208-120000.db"
    assert _titles(path) == ["Funcao soma"]
    assert not list((database / "backups").glob("*.partial"))
    assert warning.call_args.args[0] == "db_backup path=%s size=%s kept=%s removed=%s"
    assert warning.call_args.args[1] == "office-20261208-120000.db"


def test_keeps_only_the_newest(database, monkeypatch):
    monkeypatch.setenv("ASTRO_DB_BACKUPS", "3")
    for day in range(5):
        backup.backup_database(NOW + timedelta(days=day))
    names = [path.name for path in backup.list_backups()]
    assert names == ["office-20261210-120000.db", "office-20261211-120000.db",
                     "office-20261212-120000.db"]


def test_zero_disables(database, monkeypatch):
    monkeypatch.setenv("ASTRO_DB_BACKUPS", "0")
    assert backup.backup_database(NOW) is None
    assert backup.backup_if_due(NOW) is None
    assert backup.list_backups() == []


def test_backup_if_due_only_once_a_day(database):
    assert backup.backup_if_due(NOW) is not None
    assert backup.backup_if_due(NOW + timedelta(hours=23)) is None
    assert backup.backup_if_due(NOW + timedelta(hours=24)) is not None
    assert len(backup.list_backups()) == 2


def test_failure_is_logged_and_never_raises(database):
    with patch.object(backup.sqlite3, "connect", side_effect=sqlite3.OperationalError("disk")), \
         patch.object(backup.logger, "warning") as warning:
        assert backup.backup_database(NOW) is None
    warning.assert_called_once()
    assert warning.call_args.args[0] == "db_backup_failed error=%s"
    assert backup.list_backups() == []


def test_missing_database_is_skipped(monkeypatch, tmp_path):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "nothing.db")
    assert backup.backup_database(NOW) is None


def test_thread_backs_up_at_start_and_stops(database):
    import threading

    stop = threading.Event()
    stop.set()
    backup.start_backup_thread(stop).join(5)
    assert len(backup.list_backups()) == 1
