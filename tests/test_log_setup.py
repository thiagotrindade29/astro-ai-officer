import logging
import re

from app.core import log_setup


def _app_handlers():
    return [h for h in logging.getLogger("app").handlers if getattr(h, "_astro_handler", False)]


def _cleanup():
    logger = logging.getLogger("app")
    for handler in _app_handlers():
        logger.removeHandler(handler)
        handler.close()


def test_writes_app_logs_to_rotating_file(monkeypatch, tmp_path):
    monkeypatch.setenv("ASTRO_LOG_DIR", str(tmp_path / "logs"))
    try:
        path = log_setup.configure_logging()
        assert path == tmp_path / "logs" / "astro.log"
        logging.getLogger("app.core.orchestrator").warning("task_cancelled task_id=%s", 7)
        logging.getLogger("other").warning("not ours")
        for handler in _app_handlers():
            handler.flush()
        lines = path.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 1
        assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ WARNING app\.core\.orchestrator "
                            r"task_cancelled task_id=7", lines[0])
        file_handler = [h for h in _app_handlers() if hasattr(h, "maxBytes")][0]
        assert (file_handler.maxBytes, file_handler.backupCount) == (5 * 1024 * 1024, 5)
    finally:
        _cleanup()


def test_configuring_twice_does_not_duplicate_lines(monkeypatch, tmp_path):
    monkeypatch.setenv("ASTRO_LOG_DIR", str(tmp_path))
    try:
        log_setup.configure_logging()
        path = log_setup.configure_logging()
        assert len(_app_handlers()) == 2
        logging.getLogger("app").warning("once")
        for handler in _app_handlers():
            handler.flush()
        assert path.read_text(encoding="utf-8").count("once") == 1
    finally:
        _cleanup()


def test_empty_dir_turns_the_file_off(monkeypatch):
    monkeypatch.setenv("ASTRO_LOG_DIR", "")
    try:
        assert log_setup.configure_logging() is None
        assert len(_app_handlers()) == 1
    finally:
        _cleanup()


def test_unusable_dir_does_not_stop_the_app(monkeypatch, tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setenv("ASTRO_LOG_DIR", str(blocker / "logs"))
    try:
        assert log_setup.configure_logging() is None
    finally:
        _cleanup()
