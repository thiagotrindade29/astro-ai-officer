
import os

from openai import OpenAI


def generate_response(
    agent_name: str,
    instructions: str,
    task: str,
    agent_id: str,
    model: str
):
    api_key = os.getenv("OPENAI_API_KEY")

    if not api_key:
        raise RuntimeError("OpenAI API Key not configured")

    client = OpenAI(api_key=api_key)

    response = client.responses.create(
        model=model,
        instructions=instructions,
        input=task,
        max_output_tokens=1000
    )

    return response.output_text
