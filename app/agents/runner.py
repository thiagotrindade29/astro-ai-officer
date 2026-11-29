import os
from pathlib import Path

from app.agents.registry import get_agent
from app.providers.factory import get_provider


INSTRUCTIONS_DIR = Path(__file__).parent / "instructions"

AGENT_INSTRUCTION_FILES = {
    "software_engineer": "software_engineer.md",
    "ui_ux_designer": "ui_ux_designer.md",
    "qa_engineer": "qa_engineer.md",
}


def run_agent(agent_id: str, task: str):
    agent = get_agent(agent_id)

    if not agent:
        raise ValueError("Agent not found")

    instruction_file = AGENT_INSTRUCTION_FILES.get(agent_id)

    if not instruction_file:
        raise ValueError("Instruction file not configured")

    instruction_path = INSTRUCTIONS_DIR / instruction_file

    if not instruction_path.exists():
        raise FileNotFoundError("Agent instructions not found")

    instructions = instruction_path.read_text(
        encoding="utf-8"
    )

    provider_name = os.getenv(
        "AI_PROVIDER",
        "mock"
    ).lower()

    model = (
        os.getenv("OPENAI_MODEL", "gpt-5.5")
        if provider_name == "openai"
        else "mock-v1"
    )

    provider = get_provider()

    response = provider(
        agent_name=agent["name"],
        instructions=instructions,
        task=task,
        agent_id=agent_id,
        model=model
    )

    return {
        "agent_id": agent_id,
        "agent_name": agent["name"],
        "provider": provider_name,
        "model": model,
        "mode": "simulation" if provider_name == "mock" else "live",
        "status": "completed",
        "response": response
    }