"""App logs go to stderr (docker compose logs) and to a rotating file in logs/.

The file survives container rebuilds (./logs is a volume), keeping the audit trail
(task_cancelled, human_review, orchestration_*...) that `docker compose up --build` erases.
"""

import logging
import os
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOG_FILE_NAME = "astro.log"
MAX_BYTES = 5 * 1024 * 1024
BACKUP_COUNT = 5
_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"
_MARK = "_astro_handler"


class _UtcFormatter(logging.Formatter):
    converter = time.gmtime

    def formatTime(self, record, datefmt=None):
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", self.converter(record.created))


def configure_logging():
    """Attach the stderr and file handlers to the "app" logger once. Returns the file path.

    ASTRO_LOG_DIR picks the folder (default: logs); empty turns the file off.
    """
    logger = logging.getLogger("app")
    logger.setLevel(logging.INFO)
    for handler in list(logger.handlers):
        if getattr(handler, _MARK, False):
            logger.removeHandler(handler)
            handler.close()
    formatter = _UtcFormatter(_FORMAT)
    stream = logging.StreamHandler()
    stream.setFormatter(formatter)
    setattr(stream, _MARK, True)
    logger.addHandler(stream)
    directory = os.getenv("ASTRO_LOG_DIR", "logs").strip()
    if not directory:
        return None
    path = Path(directory) / LOG_FILE_NAME
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(path, maxBytes=MAX_BYTES,
                                           backupCount=BACKUP_COUNT, encoding="utf-8")
    except OSError as error:
        logger.warning("log_file_unavailable path=%s error=%s", path, error)
        return None
    file_handler.setFormatter(formatter)
    setattr(file_handler, _MARK, True)
    logger.addHandler(file_handler)
    return path
