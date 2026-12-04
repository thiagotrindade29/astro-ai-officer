import io
import http.client
import json
import unittest
from urllib.error import HTTPError, URLError
from unittest.mock import patch

from app.agents.errors import (
    ProviderConfigurationFailure,
    ProviderRequestFailure,
    ProviderTimeoutFailure,
    ProviderUnavailableFailure,
)
from app.providers import factory, ollama_provider


class OllamaProviderTests(unittest.TestCase):
    def response(self, payload=None, read_error=None):
        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            def read(self):
                if read_error:
                    raise read_error
                return json.dumps(payload).encode()

        return FakeResponse()

    def test_sends_chat_request_and_returns_content(self):
        with patch.dict("os.environ", {
            "OLLAMA_URL": "http://ollama.test:11434/",
            "OLLAMA_TIMEOUT": "12",
            "OLLAMA_MAX_TOKENS": "345",
            "OLLAMA_NUM_CTX": "4096",
        }), patch.object(ollama_provider, "urlopen", return_value=self.response(
            {"message": {"content": "answer"}}
        )) as urlopen:
            result = ollama_provider.generate_response("QA", "rules", "task", "qa", "my-model")

        request = urlopen.call_args.args[0]
        body = json.loads(request.data)
        self.assertEqual(result, "answer")
        self.assertEqual(request.full_url, "http://ollama.test:11434/api/chat")
        self.assertEqual(urlopen.call_args.kwargs["timeout"], 12)
        self.assertEqual(body["model"], "my-model")
        self.assertEqual(body["options"]["num_predict"], 345)
        self.assertEqual(body["options"]["num_ctx"], 4096)
        self.assertFalse(body["stream"])

    def test_uses_configured_model_by_default_and_selects_ollama(self):
        with patch.dict("os.environ", {"AI_PROVIDER": "ollama", "OLLAMA_MODEL": "coder"}):
            self.assertIs(factory.get_provider(), ollama_provider.generate_response)
            with patch.object(ollama_provider, "urlopen", return_value=self.response(
                {"message": {"content": "answer"}}
            )) as urlopen:
                ollama_provider.generate_response("QA", "rules", "task", "qa", "coder")
        self.assertEqual(json.loads(urlopen.call_args.args[0].data)["model"], "coder")

    def test_maps_timeout_connection_and_http_errors(self):
        cases = (
            (TimeoutError("timed out"), ProviderTimeoutFailure),
            (URLError(ConnectionError("offline")), ProviderUnavailableFailure),
            (HTTPError("http://ollama.test", 500, "failure", {}, io.BytesIO()), ProviderRequestFailure),
        )
        for error, expected in cases:
            with self.subTest(expected=expected.__name__), \
                 patch.object(ollama_provider, "urlopen", side_effect=error):
                with self.assertRaises(expected):
                    ollama_provider.generate_response("QA", "rules", "task", "qa", "model")

    def test_maps_invalid_response_to_existing_request_failure(self):
        with patch.object(ollama_provider, "urlopen", return_value=self.response({"bad": True})):
            with self.assertRaises(ProviderRequestFailure):
                ollama_provider.generate_response("QA", "rules", "task", "qa", "model")

    def test_empty_content_and_length_finish_are_request_failures(self):
        responses = (
            {"message": {"content": ""}, "done_reason": "stop"},
            {"message": {"content": "  \n"}, "done_reason": "stop"},
            {"message": {"content": "partial result"}, "done_reason": "length"},
        )
        for payload in responses:
            with self.subTest(payload=payload), patch.object(
                ollama_provider, "urlopen", return_value=self.response(payload)
            ), self.assertRaises(ProviderRequestFailure):
                ollama_provider.generate_response("QA", "rules", "task", "qa", "model")

    def test_done_reason_stop_with_content_succeeds(self):
        with patch.object(ollama_provider, "urlopen", return_value=self.response(
            {"message": {"content": "completed"}, "done_reason": "stop"}
        )):
            result = ollama_provider.generate_response("QA", "rules", "task", "qa", "model")
        self.assertEqual(result, "completed")

    def test_invalid_num_ctx_configuration_is_typed(self):
        for value in ("invalid", "0", "-2"):
            with self.subTest(value=value), patch.dict("os.environ", {"OLLAMA_NUM_CTX": value}):
                with self.assertRaises(ProviderConfigurationFailure):
                    ollama_provider.generate_response("QA", "rules", "task", "qa", "model")

    def test_connection_and_http_protocol_errors_during_call_or_read_are_unavailable(self):
        errors = (ConnectionError("offline"), http.client.HTTPException("protocol error"))
        for error in errors:
            for phase in ("call", "read"):
                with self.subTest(error=type(error).__name__, phase=phase):
                    if phase == "call":
                        urlopen_context = patch.object(
                            ollama_provider, "urlopen", side_effect=error
                        )
                    else:
                        urlopen_context = patch.object(
                            ollama_provider, "urlopen",
                            return_value=self.response(read_error=error),
                        )
                    with urlopen_context, self.assertRaises(ProviderUnavailableFailure):
                        ollama_provider.generate_response("QA", "rules", "task", "qa", "model")


if __name__ == "__main__":
    unittest.main()
