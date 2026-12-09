
import os
from pathlib import Path
from datetime import datetime, timezone

from app.agents.registry import get_agent
from app.providers.anthropic_provider import default_model as anthropic_default_model
from app.providers.factory import get_provider
from app.providers.openrouter_provider import default_model as openrouter_default_model
from app.providers.qwen_provider import default_model as qwen_default_model
from app.memory.storage import create_execution, finish_execution
from app.agents.errors import (
    ConfigurationFailure,
    ExecutionFailure,
    PersistenceFailure,
)


INSTRUCTIONS_DIR = Path(__file__).parent / "instructions"

AGENT_INSTRUCTION_FILES = {
    "software_engineer": "software_engineer.md",
    "ui_ux_designer": "ui_ux_designer.md",
    "qa_engineer": "qa_engineer.md",
}


def get_timestamp():
    return datetime.now(timezone.utc).isoformat()


def run_agent(
    agent_id: str,
    task: str,
    task_id: int | None = None,
    plan_id: int | None = None,
    orchestration: bool = False,
    model: str | None = None,
    limits: dict | None = None,
    provider: str | None = None,
):
    """model: the task's own Ollama model (S6-25); None uses OLLAMA_MODEL.

    limits: {"num_ctx", "max_tokens"} for this call (S7-04, project tasks); None keeps
    the provider's settings. provider: mock/ollama/openai/anthropic/qwen/openrouter for this call (S7-05, project
    tasks with ASTRO_PROJECT_PROVIDER); None uses AI_PROVIDER.
    """
    task_model = model
    try:
        agent = get_agent(agent_id)
    except Exception as error:
        raise ExecutionFailure(
            "Agent registry lookup failed unexpectedly.", stage="agent_resolution",
            code="AGENT_UNEXPECTED_ERROR",
        ) from error

    if not agent:
        raise ConfigurationFailure(
            "Requested agent is not registered.", stage="agent_resolution",
            code="AGENT_NOT_REGISTERED",
        )

    instruction_file = AGENT_INSTRUCTION_FILES.get(agent_id)

    if not instruction_file:
        raise ConfigurationFailure(
            "Agent instructions are not configured.", stage="instruction_resolution",
            code="INSTRUCTION_NOT_CONFIGURED",
        )

    provider_name = (provider or os.getenv("AI_PROVIDER", "mock")).lower()

    instruction_path = INSTRUCTIONS_DIR / instruction_file
    if provider_name == "ollama":
        instruction_path = INSTRUCTIONS_DIR / "ollama" / instruction_file

    try:
        if not instruction_path.exists():
            raise ConfigurationFailure(
                "Agent instruction file is unavailable.", stage="instruction_read",
                code="INSTRUCTION_UNAVAILABLE",
            )
        instructions = instruction_path.read_text(encoding="utf-8")
    except ConfigurationFailure:
        raise
    except OSError as error:
        raise ConfigurationFailure(
            "Agent instruction file is unavailable.", stage="instruction_read",
            code="INSTRUCTION_UNAVAILABLE",
        ) from error

    model = (
        task_model or os.getenv("OPENAI_MODEL", "gpt-5.5")
        if provider_name == "openai"
        else task_model or anthropic_default_model()
        if provider_name == "anthropic"
        else task_model or qwen_default_model()
        if provider_name == "qwen"
        else task_model or openrouter_default_model()
        if provider_name == "openrouter"
        else task_model or os.getenv("OLLAMA_MODEL", "qwen2.5-coder:3b")
        if provider_name == "ollama"
        else "mock-v1"
    )

    try:
        provider = get_provider(provider_name)
    except ExecutionFailure:
        raise
    except Exception as error:
        raise ConfigurationFailure(
            "AI provider configuration is invalid.", stage="provider_resolution",
            code="PROVIDER_CONFIGURATION_INVALID",
        ) from error

    # Create execution history before running the agent
    try:
        execution_id = create_execution(
            task_id=task_id,
            agent_id=agent_id,
            input_data=task,
            started_at=get_timestamp(),
            plan_id=plan_id,
            provider=provider_name,
            model=model,
        )
    except Exception as error:
        raise PersistenceFailure(
            "Execution could not be created.", stage="execution_create",
            code="EXECUTION_CREATE_FAILED",
        ) from error

    try:
        response = provider(
            agent_name=agent["name"],
            instructions=instructions,
            task=task,
            agent_id=agent_id,
            model=model,
            **({"limits": limits} if limits else {}),
        )
    except Exception as error:
        if isinstance(error, ExecutionFailure):
            failure = error
            failure.execution_id = execution_id
        else:
            failure = ExecutionFailure(
                "Agent execution failed unexpectedly.",
                stage="agent_execution", execution_id=execution_id,
                code="AGENT_UNEXPECTED_ERROR",
            )
            failure.__cause__ = error

        if orchestration:
            raise failure from error

        try:
            persisted = finish_execution(
                execution_id=execution_id,
                status="failed",
                output=None,
                error=failure.safe_message,
                finished_at=get_timestamp(),
                failure_category=failure.category,
                failure_code=failure.code,
            )
            if not persisted:
                raise RuntimeError("Execution was not in a finalizable state")
        except Exception as persistence_error:
            persistence_failure = PersistenceFailure(
                "Execution failure could not be persisted.",
                stage="execution_failure_persist", execution_id=execution_id,
                code="EXECUTION_FINISH_FAILED",
            )
            persistence_failure.original_failure = error
            raise persistence_failure from persistence_error
        raise failure from error

    try:
        persisted = finish_execution(
            execution_id=execution_id,
            status="completed",
            output=str(response),
            error=None,
            finished_at=get_timestamp()
        )
    except Exception as error:
        raise PersistenceFailure(
            "Execution completion could not be persisted.",
            stage="execution_finish", execution_id=execution_id,
            code="EXECUTION_FINISH_FAILED",
        ) from error
    if not persisted:
        raise PersistenceFailure(
            "Execution completion could not be confirmed.",
            stage="execution_finish", execution_id=execution_id,
            code="EXECUTION_FINISH_FAILED",
        )

    return {
        "agent_id": agent_id,
        "agent_name": agent["name"],
        "provider": provider_name,
        "model": model,
        "mode": "simulation" if provider_name == "mock" else "live",
        "status": "completed",
        "response": response,
        "execution_id": execution_id,
    }
