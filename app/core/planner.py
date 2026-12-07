"""Deterministic, rule-based Task planning for the orchestration MVP."""

import re


AGENT_DETAILS = {
    "ui_ux_designer": {
        "role": "Senior UI/UX Designer",
        "responsibility": "Define user flows, interface structure, visual behavior, and accessibility guidance.",
    },
    "software_engineer": {
        "role": "Senior Software Engineer",
        "responsibility": "Investigate technical requirements and define implementation or code changes.",
    },
    "qa_engineer": {
        "role": "Senior QA Engineer",
        "responsibility": "Define validation criteria, test coverage, and quality risks.",
    },
}

UI_KEYWORDS = (
    "ui", "ux", "user experience", "layout", "design", "interface",
    "visual", "frontend", "front-end", "front end", "wireframe",
    "prototipo", "prototipagem", "interface visual", "experiencia do usuario",
    "experiencia do usuário", "usabilidade", "acessibilidade visual",
    "tela", "telas", "pagina", "página", "paginas", "páginas",
    "formulario", "formulário", "formularios", "formulários",
)
ENGINEERING_KEYWORDS = (
    "development", "develop", "coding", "code", "implementation",
    "implement", "backend", "back-end", "back end", "api", "database",
    "bug", "bug fixing", "programming", "software", "refactor",
    "desenvolvimento", "desenvolver", "codigo", "código", "implementacao",
    "implementação", "implementar", "backend", "banco de dados", "corrigir", "correcao",
    "correção", "programacao", "programação", "depurar", "debug",
    "investigar erro", "investigacao tecnica", "investigação técnica",
)
ENGINEERING_ACTIONS = (
    "development", "develop", "coding", "code", "implementation", "implement",
    "bug fixing", "fix bug", "fix the bug", "fix bugs", "programming", "refactor",
    "build", "create api", "change api", "modify api", "investigate", "debug",
    "desenvolvimento", "desenvolver", "codigo", "código", "implementacao",
    "implementação", "implementar", "corrigir", "correcao", "correção", "programacao",
    "programação", "depurar", "investigar erro", "investigacao tecnica",
    "investigação técnica", "alterar api", "criar api", "construir",
)
QA_KEYWORDS = (
    "testing", "test", "validation", "validate", "qa", "quality",
    "test plan", "test case", "tests", "testing", "teste", "testes",
    "validacao", "validação", "validar", "testar", "qualidade", "homologacao",
    "homologação", "garantia da qualidade",
)

FALLBACK_SEQUENCE = ("software_engineer", "qa_engineer")


def _normalize(text):
    return re.sub(r"\s+", " ", text.casefold()).strip()


def _contains_any(text, keywords):
    return any(
        re.search(rf"(?<!\w){re.escape(keyword)}(?!\w)", text)
        for keyword in keywords
    )


def _agent_entry(agent_id):
    return {"agent_id": agent_id, **AGENT_DETAILS[agent_id]}


def create_execution_plan(task):
    """Classify a Task and return an ordered, API-ready execution plan."""
    title = str(task.get("title") or "")
    description = str(task.get("description") or "")
    text = _normalize(f"{title} {description}")

    has_ui = _contains_any(text, UI_KEYWORDS)
    has_engineering = _contains_any(text, ENGINEERING_KEYWORDS)
    has_engineering_intent = _contains_any(text, ENGINEERING_ACTIONS)
    has_qa = _contains_any(text, QA_KEYWORDS)

    if has_ui and has_engineering_intent:
        selected = ("ui_ux_designer", "software_engineer", "qa_engineer")
        summary = "Interface and implementation signals were found; the plan includes design, engineering, and quality validation."
    elif has_ui and has_qa and not has_engineering_intent:
        selected = ("ui_ux_designer", "qa_engineer")
        summary = "Interface design and explicit validation signals were found."
    elif has_ui:
        selected = ("ui_ux_designer",)
        summary = "Interface or user experience signals were found; the task is planned as design-focused."
    elif has_qa and has_engineering_intent:
        selected = ("software_engineer", "qa_engineer")
        summary = "Testing plus code change or technical investigation signals were found; engineering precedes validation."
    elif has_qa:
        selected = ("qa_engineer",)
        summary = "Explicit testing or quality signals were found without a need for code changes."
    elif has_engineering:
        selected = ("software_engineer", "qa_engineer")
        summary = "Software implementation or investigation signals were found; quality validation follows engineering."
    else:
        selected = FALLBACK_SEQUENCE
        summary = "No planning rule matched clearly; the safe fallback is engineering analysis followed by quality validation."

    return {
        "task_id": task.get("id"),
        "objective": title or description or "Review the task requirements.",
        "agents": [_agent_entry(agent_id) for agent_id in selected],
        "reasoning_summary": summary,
        "status": "planned",
    }
