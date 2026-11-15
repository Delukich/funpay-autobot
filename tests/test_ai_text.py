import json

import httpx
import pytest
from google.genai import errors as genai_errors

from app.services import ai_errors, ai_prompts, ai_text, gemini, openai_compat
from app.services.ai_errors import AITextError

LISTING = {"title": "New title", "description": "New description"}
BILINGUAL = {"ru": {"title": "Т", "description": "О"}, "en": {"title": "T", "description": "D"}}


@pytest.fixture(autouse=True)
def clean_cooldowns():
    ai_errors.reset_cooldowns()
    yield
    ai_errors.reset_cooldowns()


# --- helpers -------------------------------------------------------------

def test_parse_retry_seconds_formats():
    assert ai_errors.parse_retry_seconds("Please retry in 17h27m26.07s.") == pytest.approx(62846.07)
    assert ai_errors.parse_retry_seconds("Please try again in 1m3.5s") == pytest.approx(63.5)
    assert ai_errors.parse_retry_seconds("try again in 250ms") == pytest.approx(0.25)
    assert ai_errors.parse_retry_seconds("no hint here") is None


def test_parse_handles_fences_and_extra_text():
    raw = 'Sure!\n```json\n' + json.dumps(BILINGUAL) + '\n```'
    assert ai_prompts.parse_bilingual(raw)["en"] == {"title": "T", "description": "D"}
    assert ai_prompts.parse_listing('Here: {"title": " A ", "description": "B"} ok') == {
        "title": "A", "description": "B"}
    with pytest.raises(AITextError):
        ai_prompts.parse_bilingual(json.dumps({"ru": LISTING}))


def test_empty_description_and_invalid_json_structure_are_rejected():
    with pytest.raises(AITextError, match="коректні назву й опис"):
        ai_prompts.parse_listing(json.dumps({"title": "Title", "description": "  "}))
    with pytest.raises(AITextError, match="зайвими або відсутніми"):
        ai_prompts.parse_listing(json.dumps({"title": "Title", "description": "Desc", "extra": "x"}))
    with pytest.raises(AITextError, match="ru та en"):
        ai_prompts.parse_bilingual(json.dumps({"ru": LISTING, "en": LISTING, "debug": "x"}))


def test_bilingual_prompt_requires_fluent_english_and_repair_feedback():
    prompt = ai_prompts.bilingual_prompt(
        "Account", "Level 50", {}, refusal_reason="Detailed description: incorrect English.")
    assert "idiomatic English" in prompt
    assert "complete sentences" in prompt
    assert "Detailed description: incorrect English." in prompt
    assert "do not add details to satisfy the rejection" in prompt


def test_funpay_english_description_refusal_is_classified_without_marking_uncertain():
    from app.services.funpay_publisher import (
        UNCERTAIN_PUBLISH_MARKER,
        is_english_description_rejection,
    )

    assert is_english_description_rejection(
        "Заповніть усі поля. Detailed description: некоректний англійський опис.")
    assert not is_english_description_rejection(
        f"{UNCERTAIN_PUBLISH_MARKER} Detailed description: unavailable")


# --- Gemini --------------------------------------------------------------

def api_error(code, status, message="x"):
    return genai_errors.APIError(code, {"error": {"code": code, "message": message, "status": status}})


class FakeModels:
    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    def generate_content(self, *, model, contents, config):
        self.calls.append(model)
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item

        class Response:
            text = item
        return Response()


@pytest.fixture
def fake_gemini(monkeypatch):
    def install(script):
        models = FakeModels(script)

        class Client:
            def __init__(self, api_key):
                self.models = models

        monkeypatch.setattr(gemini.genai, "Client", Client)
        return models

    monkeypatch.setattr(gemini.settings, "GEMINI_API_KEY", "key")
    monkeypatch.setattr(gemini.settings, "GEMINI_MODEL", "main")
    monkeypatch.setattr(gemini.settings, "GEMINI_FALLBACK_MODELS", "backup")
    monkeypatch.setattr(gemini.settings, "GEMINI_MAX_RETRIES", 1)
    monkeypatch.setattr(gemini.time, "sleep", lambda s: None)
    return install


def run_gemini():
    return gemini.generate("p", ai_prompts.LISTING_SCHEMA, None, ai_prompts.parse_listing)


def test_gemini_retries_503_then_succeeds(fake_gemini):
    models = fake_gemini([api_error(503, "UNAVAILABLE"), json.dumps(LISTING)])
    assert run_gemini() == LISTING
    assert models.calls == ["main", "main"]


def test_gemini_429_cools_model_down_for_reported_time(fake_gemini):
    quota = api_error(429, "RESOURCE_EXHAUSTED", "limit: 20 ... Please retry in 17h27m26s.")
    models = fake_gemini([quota, json.dumps(LISTING), json.dumps(LISTING)])
    assert run_gemini() == LISTING
    assert models.calls == ["main", "backup"]
    assert ai_errors.cooling_seconds("gemini:main") > 17 * 3600
    # Next request skips the exhausted model without calling it.
    run_gemini()
    assert models.calls == ["main", "backup", "backup"]


def test_gemini_bad_output_moves_to_next_model(fake_gemini):
    models = fake_gemini(["not json", json.dumps(LISTING)])
    assert run_gemini() == LISTING
    assert models.calls == ["main", "backup"]


def test_gemini_invalid_key_stops(fake_gemini):
    fake_gemini([api_error(403, "PERMISSION_DENIED")])
    with pytest.raises(gemini.GeminiError, match="ключ"):
        run_gemini()


# --- Groq / OpenRouter ---------------------------------------------------

class FakeHttp:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def post(self, url, headers, json, timeout):
        self.calls.append((url, json["model"]))
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def chat(content, finish="stop"):
    return httpx.Response(200, json={"choices": [{"message": {"content": content},
                                                  "finish_reason": finish}]})


@pytest.fixture
def fake_groq(monkeypatch):
    def install(responses):
        http = FakeHttp(responses)
        monkeypatch.setattr(openai_compat.httpx, "Client", lambda: http)
        return http

    monkeypatch.setattr(openai_compat.settings, "GROQ_API_KEY", "gsk")
    monkeypatch.setattr(openai_compat.settings, "GROQ_MODELS", "big,small")
    monkeypatch.setattr(openai_compat.time, "sleep", lambda s: None)
    return install


def run_groq():
    return openai_compat.generate("groq", "p", None, ai_prompts.parse_bilingual)


def test_groq_returns_bilingual_result(fake_groq):
    http = fake_groq([chat(json.dumps(BILINGUAL))])
    assert run_groq() == BILINGUAL
    assert http.calls == [("https://api.groq.com/openai/v1/chat/completions", "big")]


def test_groq_429_uses_retry_after_and_next_model(fake_groq):
    limited = httpx.Response(429, headers={"retry-after": "120"}, text="rate limit")
    http = fake_groq([limited, chat(json.dumps(BILINGUAL))])
    assert run_groq() == BILINGUAL
    assert [m for _, m in http.calls] == ["big", "small"]
    assert 100 < ai_errors.cooling_seconds("groq:big") <= 120


def test_groq_truncated_and_invalid_key(fake_groq):
    fake_groq([chat("{", finish="length"), httpx.Response(401, text="bad key")])
    with pytest.raises(AITextError, match="ключ API недійсний"):
        run_groq()


def test_groq_retries_network_error_once(fake_groq):
    http = fake_groq([httpx.ConnectError("boom"), chat(json.dumps(BILINGUAL))])
    assert run_groq() == BILINGUAL
    assert [m for _, m in http.calls] == ["big", "big"]


# --- provider chain ------------------------------------------------------

@pytest.fixture
def chain(monkeypatch):
    calls = []

    def install(order, behaviour, configured=("groq", "gemini", "openrouter", "ollama")):
        monkeypatch.setattr(ai_text.settings, "AI_PROVIDERS", order)
        monkeypatch.setattr(ai_text, "_configured", lambda name: name in configured)

        def call(name, prompt, schema, deadline, validate):
            calls.append(name)
            outcome = behaviour[name]
            if isinstance(outcome, Exception):
                raise outcome
            return validate(outcome)

        monkeypatch.setattr(ai_text, "_call", call)
        return calls

    return install


def test_chain_falls_through_to_next_provider(chain):
    calls = chain("groq,gemini,ollama", {
        "groq": AITextError("ліміт"), "gemini": json.dumps(BILINGUAL), "ollama": "unused"})
    assert ai_text.rewrite_listing_bilingual("t", "d") == BILINGUAL
    assert calls == ["groq", "gemini"]


def test_chain_skips_unconfigured_and_reports_all_errors(chain):
    calls = chain("groq,gemini,ollama",
                  {"gemini": AITextError("Gemini busy"), "ollama": AITextError("Ollama down")},
                  configured=("gemini", "ollama"))
    with pytest.raises(AITextError, match="gemini — Gemini busy.*ollama — Ollama down"):
        ai_text.rewrite_listing_text("t", "d", "en")
    assert calls == ["gemini", "ollama"]


def test_chain_invalid_output_tries_next_provider(chain):
    calls = chain("groq,gemini", {"groq": "garbage", "gemini": json.dumps(LISTING)})
    assert ai_text.rewrite_listing_text("t", "d", "ru") == LISTING
    assert calls == ["groq", "gemini"]


def test_chain_without_any_key_explains_what_to_set(chain):
    chain("groq,gemini", {}, configured=())
    with pytest.raises(AITextError, match="GROQ_API_KEY"):
        ai_text.rewrite_listing_text("t", "d", "ru")


def test_unknown_provider_name_is_rejected(chain):
    chain("groq,chatgpt", {})
    with pytest.raises(AITextError, match="chatgpt"):
        ai_text.rewrite_listing_text("t", "d", "ru")


def test_emoji_rules_follow_source_and_mode(monkeypatch):
    monkeypatch.setattr(ai_prompts.settings, "AI_EMOJI_MODE", "match")
    assert ai_prompts.count_emojis("🤩ЭМОДЗИ🤩 1️⃣ шаг ✅") == 4
    with_emoji = ai_prompts.bilingual_prompt("🤩Эмодзи🤩", "1️⃣ Оплата 2️⃣ Код", None)
    assert "CHOOSE THEM YOURSELF" in with_emoji and "2 in the title" in with_emoji
    plain = ai_prompts.bilingual_prompt("Эмодзи", "Оплата", None)
    assert "do not add any" in plain
    monkeypatch.setattr(ai_prompts.settings, "AI_EMOJI_MODE", "always")
    assert "CHOOSE THEM YOURSELF" in ai_prompts.listing_prompt("Эмодзи", "Оплата", "ru", None)
    monkeypatch.setattr(ai_prompts.settings, "AI_EMOJI_MODE", "off")
    assert "Do not use emojis" in ai_prompts.listing_prompt("🤩", "✅", "en", None)


def test_copies_are_told_photos_are_transferred_not_described():
    # Copies carry the original's photos: the AI must not invent what they show.
    prompt = ai_prompts.bilingual_prompt("Лот", "смотри скриншот", None)
    assert "photos will be copied" in prompt and "Do not describe what any" in prompt
    # Draft rewrites keep whatever images the draft has: no such rule there.
    assert "photos will be copied" not in ai_prompts.listing_prompt("Лот", "опис", "ru", None)
