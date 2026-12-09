"""Existing projects a task can work on (S7-01).

A project is a folder inside ASTRO_PROJECTS_DIR (default: projects/). Astro only reads
it: the engineer's changes are applied to a copy in workspace/task_<id>/project[_n]/,
with a unified diff next to it. Never executes anything.
"""

import difflib
import logging
import os
import re
import shutil
from pathlib import Path, PurePosixPath


logger = logging.getLogger(__name__)

_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
SKIP_DIRS = {
    ".git", ".hg", ".svn", "__pycache__", ".venv", "venv", "env", "node_modules",
    ".pytest_cache", ".mypy_cache", ".ruff_cache", ".idea", ".vscode", "dist", "build",
    ".tox", ".eggs",
}
TEXT_EXTENSIONS = {
    ".py", ".txt", ".md", ".toml", ".cfg", ".ini", ".json", ".yaml", ".yml",
    ".html", ".css", ".js", ".sql", ".sh",
}
_MAX_FILE_CHARS = 40000
_DEFAULT_CONTEXT_CHARS = 16000
_MAX_CHANGED_FILES = 20
_MAX_COPIES = 99

# "### FILE: app/services.py" followed by a fenced block with the whole file.
_FILE_BLOCK = re.compile(
    r"^[ \t]*#{1,4}[ \t]*(?:FILE|ARQUIVO)[ \t]*:[ \t]*`?(?P<path>[^`\n]+?)`?[ \t]*\n"
    r"(?:[ \t]*\n)*"
    r"[ \t]*(?P<fence>```|~~~)[^\n]*\n(?P<body>.*?)^[ \t]*(?P=fence)[ \t]*$",
    re.MULTILINE | re.DOTALL,
)


def projects_dir():
    return Path(os.getenv("ASTRO_PROJECTS_DIR", "projects"))


_DEFAULT_PROJECT_NUM_CTX = 32768
_DEFAULT_PROJECT_MAX_TOKENS = 4096
_DEFAULT_PROJECT_TIMEOUT = 3600
_PROMPT_RESERVE_TOKENS = 2000  # instructions, task text, format rules
CHARS_PER_TOKEN = 3


def _positive_int(name, default):
    try:
        value = int(os.getenv(name, default))
    except ValueError:
        return default
    return value if value > 0 else default


def project_limits():
    """Ollama/OpenAI limits for the agents of a project task (S7-04).

    The engineer repeats whole files, so it needs a larger answer and context than a
    standalone function: ASTRO_PROJECT_NUM_CTX (32768) and ASTRO_PROJECT_MAX_TOKENS (4096).
    """
    return {
        "num_ctx": _positive_int("ASTRO_PROJECT_NUM_CTX", _DEFAULT_PROJECT_NUM_CTX),
        "max_tokens": _positive_int("ASTRO_PROJECT_MAX_TOKENS", _DEFAULT_PROJECT_MAX_TOKENS),
        # A whole project read on CPU takes many minutes (measured: >10 min for ~8k tokens).
        "timeout": _positive_int("ASTRO_PROJECT_TIMEOUT", _DEFAULT_PROJECT_TIMEOUT),
    }


PROVIDERS = ("mock", "ollama", "openai", "anthropic", "qwen", "openrouter")
# Hosted providers: a task's own model is an Ollama name, meaningless to them.
HOSTED_PROVIDERS = ("openai", "anthropic", "qwen", "openrouter")


def project_provider():
    """ASTRO_PROJECT_PROVIDER when it names a known provider, else None (S7-05)."""
    value = (os.getenv("ASTRO_PROJECT_PROVIDER") or "").strip().lower()
    return value if value in PROVIDERS else None


def provider_override(task):
    """ASTRO_PROJECT_PROVIDER for a project task, else None (AI_PROVIDER applies)."""
    return project_provider() if (task or {}).get("project") else None


def task_provider(task):
    """The provider a task runs with: ASTRO_PROJECT_PROVIDER for a project task, else
    AI_PROVIDER. Lets project tasks go to OpenAI while the others stay on local Ollama."""
    if (task or {}).get("project") and project_provider():
        return project_provider()
    return os.getenv("AI_PROVIDER", "mock").lower()


def effective_model(task):
    """The model a task runs with: its own (an Ollama name, so not on OpenAI or Claude), else
    ASTRO_PROJECT_MODEL for a project task, else None (the provider's default)."""
    task = task or {}
    if task.get("model") and task_provider(task) not in HOSTED_PROVIDERS:
        return task["model"]
    if task.get("project"):
        return (os.getenv("ASTRO_PROJECT_MODEL") or "").strip() or None
    return None


def _context_budget():
    """ASTRO_PROJECT_CONTEXT_CHARS, or what fits in the project num_ctx after the answer."""
    if os.getenv("ASTRO_PROJECT_CONTEXT_CHARS"):
        return max(1000, _positive_int("ASTRO_PROJECT_CONTEXT_CHARS", _DEFAULT_CONTEXT_CHARS))
    limits = project_limits()
    free_tokens = limits["num_ctx"] - limits["max_tokens"] - _PROMPT_RESERVE_TOKENS
    return max(_DEFAULT_CONTEXT_CHARS // 4, free_tokens * CHARS_PER_TOKEN)


def project_path(name):
    """The project's folder, or None when the name is invalid or the folder is missing."""
    if not isinstance(name, str) or not _NAME.match(name) or name.startswith(".."):
        return None
    path = projects_dir() / name
    return path if path.is_dir() else None


def _walk(root):
    """Relative posix paths of the project's text files, skipping tool folders."""
    found = []
    for directory, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith("."))
        for file_name in sorted(files):
            path = Path(directory) / file_name
            if path.suffix.lower() in TEXT_EXTENSIONS and not path.is_symlink():
                found.append(path.relative_to(root).as_posix())
    return found


def list_projects():
    root = projects_dir()
    if not root.is_dir():
        return []
    projects = []
    for path in sorted(root.iterdir()):
        if not path.is_dir() or not _NAME.match(path.name):
            continue
        files = _walk(path)
        projects.append({
            "name": path.name,
            "files": len(files),
            "size": sum((path / item).stat().st_size for item in files),
            "has_requirements": (path / "requirements.txt").is_file(),
            "has_tests": any(PurePosixPath(item).name.startswith("test_") for item in files),
        })
    return projects


def _read(path):
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    return text if len(text) <= _MAX_FILE_CHARS else None


def _priority(relative, mentioned):
    name = PurePosixPath(relative)
    if relative in mentioned or name.name in mentioned or name.stem in mentioned:
        return 0  # files the task talks about come first
    if name.name.startswith("requirements") or name.name.lower().startswith("readme"):
        return 1
    if name.suffix == ".py" and not name.name.startswith("test_"):
        return 2
    return 3


def project_context(name, hint=""):
    """Text block with the project's files for the engineer, within the context budget.

    Files named in `hint` (the task's title and description) go first.
    Returns (context, included, omitted).
    """
    root = project_path(name)
    if root is None:
        raise ValueError("project not found")
    mentioned = set(re.findall(r"[\w./-]+", hint or ""))
    files = sorted(_walk(root), key=lambda item: (_priority(item, mentioned), item))
    budget = _context_budget()
    parts, included, omitted = [], [], []
    for relative in files:
        text = _read(root / relative)
        if text is None:
            omitted.append(relative)
            continue
        fence = "~~~" if "```" in text else "```"
        language = "python" if relative.endswith(".py") else ""
        block = f"### FILE: {relative}\n{fence}{language}\n{text.rstrip()}\n{fence}"
        if len(block) > budget:
            omitted.append(relative)
            continue
        budget -= len(block)
        parts.append(block)
        included.append(relative)
    header = f"Projeto existente: {name} ({len(included)} de {len(files)} arquivos abaixo)."
    if omitted:
        header += "\nArquivos fora do contexto (limite): " + ", ".join(omitted)
    return header + "\n\n" + "\n\n".join(parts), included, omitted


PROJECT_ANSWER_FORMAT = (
    "Formato da resposta (projeto existente): entregue só os arquivos que mudam ou são "
    "novos. Para cada arquivo escreva uma linha `### FILE: caminho/relativo` e, logo abaixo, "
    "um bloco de código com o conteúdo COMPLETO do arquivo (não só o trecho alterado). "
    "Mantenha o que já funciona. Coloque testes pytest novos em tests/test_<assunto>.py. "
    "Não altere nem apague linhas de testes que já existem: só acrescente testes novos."
)


def is_test_file(relative):
    """tests/..., test_*.py or *_test.py (S7-09)."""
    path = PurePosixPath(relative)
    return (any(part in ("test", "tests") for part in path.parts[:-1])
            or path.name.startswith("test_") or path.name.endswith("_test.py"))


def _safe_relative(raw):
    raw = raw.strip().replace("\\", "/")
    if not raw or raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        return None
    path = PurePosixPath(raw)
    parts = [part for part in path.parts if part not in ("", ".")]
    if not parts or any(part == ".." or part in SKIP_DIRS for part in parts):
        return None
    return "/".join(parts)


def parse_file_changes(response):
    """{relative_path: full_content} from `### FILE:` blocks; unsafe paths are dropped."""
    changes = {}
    for match in _FILE_BLOCK.finditer(str(response or "")):
        relative = _safe_relative(match.group("path"))
        if relative is None or len(changes) >= _MAX_CHANGED_FILES:
            continue
        body = match.group("body")
        changes[relative] = body if body.endswith("\n") else body + "\n"
    return changes


def _ignore(directory, names):
    return [name for name in names if name in SKIP_DIRS]


def runnable_test_file(relative):
    """test_*.py or *_test.py: a file pytest collects on its own (S7-10)."""
    file_name = PurePosixPath(relative).name
    return file_name.endswith(".py") and (
        file_name.startswith("test_") or file_name.endswith("_test.py"))


def build_baseline(task_id, name, applied_dir, test_files):
    """workspace/task_<id>/baseline/: the ORIGINAL project plus the task's new or changed test
    files (S7-10). If those tests also pass here, they do not cover the change."""
    root = project_path(name)
    if root is None:
        raise ValueError("project not found")
    target = Path(os.getenv("ASTRO_WORKSPACE_DIR", "workspace")) / f"task_{task_id}" / "baseline"
    shutil.rmtree(target, ignore_errors=True)
    shutil.copytree(root, target, ignore=_ignore, symlinks=False)
    for relative in test_files:
        destination = target / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(Path(applied_dir) / relative, destination)
    return target


def apply_project_changes(task_id, name, response):
    """Copy the project to workspace/task_<id>/project[_n]/ and write the changed files.

    Returns {"dir", "diff", "created", "modified", "tests_changed", "tests_touched"}, or None
    when the response has no `### FILE:` blocks. The original project is never touched.
    """
    if isinstance(task_id, bool) or not isinstance(task_id, int) or task_id < 1:
        raise ValueError("task_id must be a positive integer")
    root = project_path(name)
    if root is None:
        raise ValueError("project not found")
    changes = parse_file_changes(response)
    if not changes:
        return None

    task_dir = Path(os.getenv("ASTRO_WORKSPACE_DIR", "workspace")) / f"task_{task_id}"
    task_dir.mkdir(parents=True, exist_ok=True)
    for copy in range(1, _MAX_COPIES + 1):
        target = task_dir / ("project" if copy == 1 else f"project_{copy}")
        try:
            shutil.copytree(root, target, ignore=_ignore, symlinks=False)
        except FileExistsError:
            continue
        break
    else:
        return None

    created, modified, diff_parts, tests_changed = [], [], [], {}
    for relative, content in changes.items():
        original_path = root / relative
        before = original_path.read_text(encoding="utf-8") if original_path.is_file() else ""
        if before == content:
            continue
        (modified if original_path.is_file() else created).append(relative)
        destination = target / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(content, encoding="utf-8", newline="\n")
        file_diff = list(difflib.unified_diff(
            before.splitlines(keepends=True), content.splitlines(keepends=True),
            fromfile="/dev/null" if not original_path.is_file() else f"a/{relative}",
            tofile=f"b/{relative}",
        ))
        diff_parts.extend(file_diff)
        if original_path.is_file() and is_test_file(relative):
            # S7-09: lines of an existing test that were changed or removed
            removed = sum(1 for line in file_diff
                          if line.startswith("-") and not line.startswith("---"))
            if removed:
                tests_changed[relative] = removed
    diff_path = target.with_name(target.name + ".diff")
    diff_path.write_text("".join(diff_parts), encoding="utf-8", newline="\n")
    logger.warning(
        "project_changes task_id=%s project=%s dir=%s created=%s modified=%s",
        task_id, name, target.name, ",".join(created) or "-", ",".join(modified) or "-",
    )
    if tests_changed:
        logger.warning("project_tests_changed task_id=%s project=%s files=%s", task_id, name,
                       ",".join(f"{path}:{count}" for path, count in tests_changed.items()))
    return {"dir": target, "diff": diff_path, "created": created, "modified": modified,
            "tests_changed": tests_changed,
            "tests_touched": [path for path in created + modified if is_test_file(path)]}
