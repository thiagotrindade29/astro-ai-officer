"""Daily copies of the SQLite database in data/backups (sqlite3 online backup)."""

import logging
import os
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

from app.memory import storage

logger = logging.getLogger(__name__)

BACKUP_EVERY = timedelta(hours=24)
STALE_AFTER = timedelta(hours=36)  # the hourly check should never let it get this old
CHECK_EVERY_SECONDS = 3600
_PREFIX = "office-"


def _keep():
    try:
        return max(0, int(os.getenv("ASTRO_DB_BACKUPS", "7")))
    except ValueError:
        return 7


def backup_dir():
    return storage.DB_PATH.parent / "backups"


def list_backups():
    """Backup files, oldest first."""
    directory = backup_dir()
    if not directory.is_dir():
        return []
    return sorted(directory.glob(f"{_PREFIX}*.db"))


def _taken_at(path):
    try:
        stamp = path.stem[len(_PREFIX):]
        return datetime.strptime(stamp, "%Y%m%d-%H%M%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


_lock = threading.Lock()


def backup_database(now=None, reason="scheduled"):
    """Copy the database now and keep the newest ASTRO_DB_BACKUPS (default 7).

    Returns the new file, or None when disabled or when the copy failed (never raises).
    """
    with _lock:
        return _backup_database(now, reason)


def _backup_database(now, reason):
    keep = _keep()
    if keep == 0 or not storage.DB_PATH.exists():
        return None
    now = now or datetime.now(timezone.utc)
    directory = backup_dir()
    target = directory / f"{_PREFIX}{now.strftime('%Y%m%d-%H%M%S')}.db"
    partial = target.with_suffix(".db.partial")
    try:
        directory.mkdir(parents=True, exist_ok=True)
        source = sqlite3.connect(storage.DB_PATH)
        try:
            copy = sqlite3.connect(partial)
            try:
                source.backup(copy)
            finally:
                copy.close()
        finally:
            source.close()
        os.replace(partial, target)
    except Exception as error:
        partial.unlink(missing_ok=True)
        logger.warning("db_backup_failed error=%s", error)
        return None
    removed = 0
    for old in list_backups()[:-keep]:
        try:
            old.unlink()
            removed += 1
        except OSError:
            pass
    logger.warning("db_backup path=%s size=%s kept=%s removed=%s reason=%s",
                   target.name, target.stat().st_size, len(list_backups()), removed, reason)
    return target


def describe(path, now=None):
    now = now or datetime.now(timezone.utc)
    taken = _taken_at(path)
    try:
        size = path.stat().st_size
    except OSError:
        size = None
    return {"file": path.name, "taken_at": taken.isoformat() if taken else None, "size": size,
            "age_seconds": round((now - taken).total_seconds()) if taken else None}


def backup_status(now=None):
    """S6-30: ok / stale / none / disabled, with the newest copy."""
    now = now or datetime.now(timezone.utc)
    keep = _keep()
    backups = [path for path in list_backups() if _taken_at(path)]
    last = describe(backups[-1], now) if backups else None
    if keep == 0:
        status = "disabled"
    elif last is None:
        status = "none"
    elif last["age_seconds"] > STALE_AFTER.total_seconds():
        status = "stale"
    else:
        status = "ok"
    return {"status": status, "keep": keep, "count": len(backups), "last": last}


def backup_if_due(now=None):
    """Back up when the newest copy is older than 24 h (or there is none)."""
    now = now or datetime.now(timezone.utc)
    taken = [moment for moment in map(_taken_at, list_backups()) if moment]
    if taken and now - max(taken) < BACKUP_EVERY:
        return None
    return backup_database(now)


def start_backup_thread(stop=None):
    """Startup hook: back up if due now, then check every hour. Returns the thread."""
    stop = stop or threading.Event()

    def loop():
        while True:
            try:
                backup_if_due()
            except Exception as error:
                logger.warning("db_backup_failed error=%s", error)
            if stop.wait(CHECK_EVERY_SECONDS):
                return

    thread = threading.Thread(target=loop, name="db-backup", daemon=True)
    thread.start()
    return thread
