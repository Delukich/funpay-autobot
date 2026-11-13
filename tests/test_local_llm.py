import json

import httpx
import pytest

from app.services import local_llm


class FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload or {"response": "hello", "done": True, "done_reason": "stop"}
        self.is_success = 200 <= status_code < 300

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class FakeClient:
    def __init__(self, response=None, error=None):
        self.response = response or FakeResponse()
        self.error = error
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def post(self, url, json):
        self.calls.append((url, json))
        if self.error:
            raise self.error
        return self.response


def install_client(monkeypatch, client):
    monkeypatch.setattr(local_llm.httpx, "Client", lambda **kwargs: client)
    return client


def test_generate_text_sends_ollama_request(monkeypatch):
    monkeypatch.setattr(local_llm.settings, "OLLAMA_BASE_URL", "http://localhost:11434/")
    monkeypatch.setattr(local_llm.settings, "OLLAMA_MODEL", "qwen3.5:4b")
    client = install_client(monkeypatch, FakeClient(FakeResponse(payload={
        "response": " local answer ", "done": True, "done_reason": "stop",
    })))

    assert local_llm.generate_text("prompt") == "local answer"
    assert client.calls == [("http://localhost:11434/api/generate", {
        "model": "qwen3.5:4b", "prompt": "prompt", "stream": False,
        "think": False,
        "options": {"temperature": 0.4, "num_ctx": 4096, "num_predict": 2048},
    })]


def test_generate_json_sends_schema_as_format(monkeypatch):
    schema = {"type": "object"}
    client = install_client(monkeypatch, FakeClient(FakeResponse(payload={
        "response": '{"title": "t"}', "done": True, "done_reason": "stop",
    })))
    assert local_llm.generate_json("prompt", schema) == '{"title": "t"}'
    assert client.calls[0][1]["format"] == schema


def test_ollama_connection_error_is_clear(monkeypatch):
    install_client(monkeypatch, FakeClient(error=httpx.ConnectError("offline")))
    with pytest.raises(local_llm.LocalAIError, match="з'єднатися з Ollama"):
        local_llm.generate_text("prompt")


def test_ollama_timeout_is_bounded_and_reported(monkeypatch):
    install_client(monkeypatch, FakeClient(error=httpx.ReadTimeout("late")))
    with pytest.raises(local_llm.LocalAIError, match="не відповіла"):
        local_llm.generate_text("prompt")


def test_missing_model_and_http_errors(monkeypatch):
    install_client(monkeypatch, FakeClient(FakeResponse(404, {"error": "model 'qwen3.5:4b' not found"})))
    with pytest.raises(local_llm.LocalAIError, match="ollama pull qwen3.5:4b"):
        local_llm.generate_text("prompt")

    install_client(monkeypatch, FakeClient(FakeResponse(500, {"error": "server failure"})))
    with pytest.raises(local_llm.LocalAIError, match="HTTP 500"):
        local_llm.generate_text("prompt")


def test_insufficient_resources_and_total_deadline(monkeypatch):
    install_client(monkeypatch, FakeClient(FakeResponse(500, {"error": "out of memory"})))
    with pytest.raises(local_llm.LocalAIError, match="пам'яті"):
        local_llm.generate_text("prompt")

    with pytest.raises(local_llm.LocalAIError, match="Вичерпано загальний час"):
        local_llm.generate_text("prompt", deadline=local_llm.time.monotonic() - 1)


@pytest.mark.parametrize("metadata", [
    {"done": False, "done_reason": "length"},
    {"done": True, "done_reason": "length"},
])
def test_generate_rejects_truncated_responses(monkeypatch, metadata):
    payload = {"response": '{"title":"partial"}', **metadata}
    install_client(monkeypatch, FakeClient(FakeResponse(payload=payload)))
    with pytest.raises(local_llm.LocalAIError, match="незавершену|обрізала"):
        local_llm.generate_text("prompt")


def test_generate_rejects_prompt_at_context_limit(monkeypatch):
    install_client(monkeypatch, FakeClient(FakeResponse(payload={
        "response": "answer", "done": True, "done_reason": "stop",
        "prompt_eval_count": 4096,
    })))
    with pytest.raises(local_llm.LocalAIError, match="ліміту контексту"):
        local_llm.generate_text("prompt")


def test_generate_rejects_thinking_tags(monkeypatch):
    install_client(monkeypatch, FakeClient(FakeResponse(payload={
        "response": "<think>hidden reasoning</think>final", "done": True,
        "done_reason": "stop",
    })))
    with pytest.raises(local_llm.LocalAIError, match="блок міркувань"):
        local_llm.generate_text("prompt")
