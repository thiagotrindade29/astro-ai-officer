
import os

import openai
from openai import OpenAI

from app.agents.errors import (
    ConfigurationFailure,
    ProviderRequestFailure,
    ProviderTimeoutFailure,
    ProviderUnavailableFailure,
)


def _sdk_error_types(*names):
    return tuple(
        error_type for name in names
        if isinstance((error_type := getattr(openai, name, None)), type)
    )


_TIMEOUT_ERRORS = _sdk_error_types("APITimeoutError")
_CONNECTION_ERRORS = _sdk_error_types("APIConnectionError")
_REQUEST_ERRORS = _sdk_error_types("APIStatusError")


def generate_response(
    agent_name: str,
    instructions: str,
    task: str,
    agent_id: str,
    model: str
):
    api_key = os.getenv("OPENAI_API_KEY")

    if not api_key:
        raise ConfigurationFailure(
            "Provider credentials are not configured.",
            stage="provider_configuration",
            code="PROVIDER_CREDENTIALS_MISSING",
        )

    try:
        client = OpenAI(api_key=api_key)

        response = client.responses.create(
            model=model,
            instructions=instructions,
            input=task,
            max_output_tokens=1000
        )
    except _TIMEOUT_ERRORS as error:
        raise ProviderTimeoutFailure(
            "Provider request timed out.", stage="provider_request"
        ) from error
    except _CONNECTION_ERRORS as error:
        raise ProviderUnavailableFailure(
            "Provider could not be reached.", stage="provider_request"
        ) from error
    except _REQUEST_ERRORS as error:
        raise ProviderRequestFailure(
            "Provider rejected or could not complete the request.",
            stage="provider_request",
        ) from error

    return response.output_text
