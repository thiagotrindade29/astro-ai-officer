"""Deterministic, dependency-free quality checks for agent responses."""

import re
from difflib import SequenceMatcher
from html.parser import HTMLParser

from app.core.code_artifacts import extract_code_block


_ECHO_BLOCK_MIN = 80
_ECHO_NEW_CONTENT_RATIO = 1.15


def _normalized_text(value):
    return re.sub(r"\W+", "", str(value or "").casefold())


def _echoed_input(input_text, response):
    source = _normalized_text(input_text)
    output = _normalized_text(response)
    if not source or not output:
        return False

    if source in output and len(output) <= len(source) * _ECHO_NEW_CONTENT_RATIO:
        return True

    match = SequenceMatcher(None, source, output, autojunk=True).find_longest_match()
    return (
        match.size >= _ECHO_BLOCK_MIN
        and len(output) <= match.size * _ECHO_NEW_CONTENT_RATIO
    )


class _FormInputParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.form_depth = 0
        self.inputs = []
        self.labels = []
        self.active_labels = []

    def handle_starttag(self, tag, attrs):
        attributes = {key.lower(): value or "" for key, value in attrs}
        if tag.lower() == "form":
            self.form_depth += 1
        elif tag.lower() == "label":
            label = {"for": attributes.get("for", ""), "text": ""}
            self.labels.append(label)
            self.active_labels.append(label)
        elif tag.lower() == "input":
            item = {
                "attrs": attributes,
                "in_form": self.form_depth > 0,
                "parent_labels": list(self.active_labels),
            }
            self.inputs.append(item)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag):
        lowered = tag.lower()
        if lowered == "form" and self.form_depth:
            self.form_depth -= 1
        elif lowered == "label" and self.active_labels:
            self.active_labels.pop()

    def handle_data(self, data):
        for label in self.active_labels:
            label["text"] += data


def _visible_input(item):
    attrs = item["attrs"]
    if "hidden" in attrs or attrs.get("type", "").strip().lower() == "hidden":
        return False
    if attrs.get("aria-hidden", "").strip().lower() == "true":
        return False
    style = re.sub(r"\s+", "", attrs.get("style", "").casefold())
    return "display:none" not in style and "visibility:hidden" not in style


def _has_associated_label(item, labels):
    attrs = item["attrs"]
    input_type = attrs.get("type", "").strip().lower()
    if input_type in {"submit", "reset"}:
        return True
    if input_type == "button":
        return bool(attrs.get("value", "").strip() or attrs.get("aria-label", "").strip())
    if input_type == "image" and attrs.get("alt", "").strip():
        return True
    if attrs.get("aria-label", "").strip():
        return True
    input_id = attrs.get("id", "")
    if input_id and any(
        label["for"] == input_id and label["text"].strip()
        for label in labels
    ):
        return True
    return any(
        label["text"].strip()
        for label in item["parent_labels"]
    )


def _html_warnings(response):
    parser = _FormInputParser()
    parser.feed(str(response or ""))
    parser.close()
    warnings = []
    has_input_without_form = False
    has_input_without_label = False

    for item in parser.inputs:
        attrs = item["attrs"]
        input_type = attrs.get("type", "").strip().lower()
        is_fillable = input_type in {"email", "password", "text", ""}
        if is_fillable and not item["in_form"]:
            has_input_without_form = True
        if _visible_input(item) and not _has_associated_label(item, parser.labels):
            has_input_without_label = True

    if has_input_without_form:
        warnings.append("HTML_INPUT_WITHOUT_FORM")
    if has_input_without_label:
        warnings.append("HTML_INPUT_WITHOUT_LABEL")
    return warnings


_HARDCODED_SECRET = re.compile(
    r"(?i)(secret|passw(?:or)?d|senha|token|api_?key)\w*['\"]?\]?\s*[:=]\s*['\"][^'\"\s]{3,}['\"]"
)
_DEBUG_ENABLED = re.compile(r"(?i)\bdebug\s*=\s*true\b")
_DANGEROUS_CALL = re.compile(
    r"(?<![\w.])(?:eval|exec)\s*\(|\bos\.system\s*\(|\bshell\s*=\s*True\b|\bpickle\.loads?\s*\("
)


def _security_warnings(response):
    """Static checks only: the code is read as text and never executed."""
    text = str(response or "")
    warnings = []
    if _HARDCODED_SECRET.search(text):
        warnings.append("HARDCODED_SECRET")
    if _DEBUG_ENABLED.search(text):
        warnings.append("DEBUG_ENABLED")
    if _DANGEROUS_CALL.search(text):
        warnings.append("DANGEROUS_CALL")
    return warnings


_SECRET_LITERAL = re.compile(
    r"(?i)(?P<name>(?:\w*(?:secret|passw(?:or)?d|senha|token|api_?key)\w*))"
    r"(?P<sep>['\"]?\]?\s*[:=]\s*)(?P<literal>['\"][^'\"\s]{3,}['\"])"
)
_DEBUG_TRUE = re.compile(r"(?i)\b(debug\s*=\s*)true\b")


def _fixed_line(code, line):
    """Return the corrected line for a static issue, or None when there is no safe rewrite."""
    if code == "DEBUG_ENABLED":
        return _DEBUG_TRUE.sub(lambda m: f"{m.group(1)}False", line)
    if code == "HARDCODED_SECRET":
        return _SECRET_LITERAL.sub(
            lambda m: f'{m.group("name")}{m.group("sep")}os.environ.get("{m.group("name").upper()}")',
            line,
        )
    return None


_LINE_PATTERNS = {
    "HARDCODED_SECRET": _HARDCODED_SECRET,
    "DEBUG_ENABLED": _DEBUG_ENABLED,
    "DANGEROUS_CALL": _DANGEROUS_CALL,
}


def issue_lines(response, codes, limit=5):
    """List (code, line, fixed_line) for the lines that triggered security warnings.

    fixed_line is None when the line must be rewritten by hand (DANGEROUS_CALL).
    """
    found = []
    for line in str(response or "").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        for code in codes:
            pattern = _LINE_PATTERNS.get(code)
            if pattern and pattern.search(stripped):
                found.append((code, stripped, _fixed_line(code, stripped)))
                break
        if len(found) >= limit:
            break
    return found


def _python_syntax_warnings(response):
    """compile() only parses the code; it does not run it."""
    block = extract_code_block(response)
    if block is None or block[0] != ".py":
        return []
    try:
        compile(block[1], "engenheiro.py", "exec", dont_inherit=True)
    except (SyntaxError, ValueError):
        return ["PYTHON_SYNTAX_ERROR"]
    return []


# "não executado", "Nao executada", "não executados"... (with or without accent).
_QA_NOT_EXECUTED = re.compile(r"(?i)\bn[aã]o\s+executad[oa]s?\b")


def check_quality(agent_id, input_text, response):
    """Return warning codes for deterministic quality issues in an agent response."""
    warnings = []
    if _echoed_input(input_text, response):
        warnings.append("ECHOED_INPUT")

    if agent_id == "software_engineer" and not re.search(
        r"```|~~~", str(response or "")
    ):
        warnings.append("MISSING_CODE_BLOCK")

    if agent_id == "software_engineer":
        warnings.extend(_python_syntax_warnings(response))
        warnings.extend(_security_warnings(response))

    warnings.extend(_html_warnings(response))

    if agent_id == "qa_engineer" and not _QA_NOT_EXECUTED.search(str(response or "")):
        warnings.append("QA_NOT_MARKED")

    return warnings
