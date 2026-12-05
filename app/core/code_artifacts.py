"""Save the software engineer's code block to disk. Never executes anything."""

import logging
import os
import re
from pathlib import Path


logger = logging.getLogger(__name__)

_FENCE = re.compile(r"(?P<fence>```|~~~)[ \t]*(?P<lang>[\w+#.-]*)[^\n]*\n(?P<body>.*?)(?P=fence)", re.DOTALL)
_BASE_NAME = "engenheiro"
_EXTENSIONS = {
    "html": ".html", "css": ".css", "javascript": ".js", "js": ".js",
    "typescript": ".ts", "ts": ".ts", "jsx": ".jsx", "tsx": ".tsx",
    "python": ".py", "py": ".py", "json": ".json", "sql": ".sql",
    "bash": ".sh", "sh": ".sh", "yaml": ".yaml", "yml": ".yaml",
}
_MAX_COPIES = 99


def _workspace_dir():
    return Path(os.getenv("ASTRO_WORKSPACE_DIR", "workspace"))


def extract_code_block(response):
    """Return (extension, code) for the first fenced block, or None."""
    match = _FENCE.search(str(response or ""))
    if not match or not match.group("body").strip():
        return None
    extension = _EXTENSIONS.get(match.group("lang").strip().lower(), ".txt")
    return extension, match.group("body")


def save_engineer_code(task_id, response):
    """Write the first code block to workspace/task_<id>/ without overwriting.

    Returns the saved Path, or None when there is nothing to save.
    """
    if isinstance(task_id, bool) or not isinstance(task_id, int) or task_id < 1:
        raise ValueError("task_id must be a positive integer")
    block = extract_code_block(response)
    if block is None:
        return None
    extension, code = block

    directory = _workspace_dir() / f"task_{task_id}"
    directory.mkdir(parents=True, exist_ok=True)
    for copy in range(1, _MAX_COPIES + 1):
        suffix = "" if copy == 1 else f"_{copy}"
        path = directory / f"{_BASE_NAME}{suffix}{extension}"
        try:
            with open(path, "x", encoding="utf-8", newline="\n") as handle:
                handle.write(code if code.endswith("\n") else code + "\n")
        except FileExistsError:
            continue
        logger.info("code_saved task_id=%s file=%s", task_id, path.name)
        return path
    return None
