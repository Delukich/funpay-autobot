"""Local text generation through the Ollama HTTP API."""

import logging
import re
import time

import httpx

from app.core.config import settings
from app.services.ai_errors import AITextError

logger = logging.getLogger(__name__)

class LocalAIError(AITextError):
    """Raised when the local Ollama service cannot generate a valid result."""


def _request_timeout(deadline: float | None) -> httpx.Timeout:
    timeout = settings.OLLAMA_TIMEOUT_SECONDS
    if deadline is not None:
        timeout = min(timeout, deadline - time.monotonic())
    if timeout <= 0:
        raise LocalAIError("Вичерпано загальний час очікування локальної моделі Ollama.")

    connect_timeout = min(settings.OLLAMA_CONNECT_TIMEOUT_SECONDS, timeout)
    return httpx.Timeout(timeout, connect=connect_timeout)


def _ollama_error(response: httpx.Response) -> LocalAIError:
    status_code = response.status_code
    try:
        detail = str(response.json().get("error", ""))
    except (ValueError, AttributeError):
        detail = ""
    normalized_detail = detail.casefold()

    if status_code == 404 and "model" in normalized_detail and "not found" in normalized_detail:
        return LocalAIError(
            f"Модель Ollama «{settings.OLLAMA_MODEL}» не завантажена. "
            f"Завантаж її командою: ollama pull {settings.OLLAMA_MODEL}."
        )
    if status_code == 404:
        return LocalAIError(
            "Endpoint Ollama не знайдено. Перевір OLLAMA_BASE_URL і адресу /api/generate."
        )
    if status_code >= 500 and any(
        marker in normalized_detail
        for marker in ("memory", "out of memory", "failed to allocate", "not enough ram")
    ):
        return LocalAIError(
            f"Недостатньо системної пам'яті для моделі Ollama «{settings.OLLAMA_MODEL}»."
        )
    return LocalAIError(f"Ollama API повернув HTTP {status_code}.")


def _generate_response(
    prompt: str,
    *,
    response_format: dict | None = None,
    deadline: float | None = None,
) -> str:
    if not settings.OLLAMA_BASE_URL.strip():
        raise LocalAIError("Не налаштовано OLLAMA_BASE_URL.")
    if not settings.OLLAMA_MODEL.strip():
        raise LocalAIError("Не налаштовано OLLAMA_MODEL.")

    payload = {
        "model": settings.OLLAMA_MODEL,
        "prompt": prompt,
        "stream": False,
        "think": False,
        "options": {
            "temperature": 0.4,
            "num_ctx": settings.OLLAMA_NUM_CTX,
            "num_predict": settings.OLLAMA_NUM_PREDICT,
        },
    }
    if response_format is not None:
        payload["format"] = response_format

    endpoint = f"{settings.OLLAMA_BASE_URL.rstrip('/')}/api/generate"
    try:
        with httpx.Client(timeout=_request_timeout(deadline)) as client:
            response = client.post(endpoint, json=payload)
    except httpx.TimeoutException as exc:
        logger.warning("Ollama request timed out (model=%s).", settings.OLLAMA_MODEL)
        raise LocalAIError(
            f"Ollama не відповіла за {settings.OLLAMA_TIMEOUT_SECONDS:g} секунд. "
            "Збільш OLLAMA_TIMEOUT_SECONDS або перевір ресурси комп'ютера."
        ) from exc
    except httpx.ConnectError as exc:
        logger.warning("Ollama is unavailable (model=%s).", settings.OLLAMA_MODEL)
        raise LocalAIError(
            "Не вдалося з'єднатися з Ollama. Запусти Ollama та перевір OLLAMA_BASE_URL."
        ) from exc
    except httpx.InvalidURL as exc:
        raise LocalAIError("Некоректна адреса OLLAMA_BASE_URL.") from exc
    except httpx.HTTPError as exc:
        logger.warning("Ollama HTTP transport failed (%s).", type(exc).__name__)
        raise LocalAIError("Не вдалося обмінятися даними з Ollama.") from exc

    if not response.is_success:
        logger.warning(
            "Ollama returned HTTP %s (model=%s).",
            response.status_code,
            settings.OLLAMA_MODEL,
        )
        raise _ollama_error(response)

    try:
        result = response.json()
    except ValueError as exc:
        raise LocalAIError("Ollama повернула некоректну JSON-відповідь API.") from exc

    text = result.get("response") if isinstance(result, dict) else None
    if not isinstance(text, str) or not text.strip():
        raise LocalAIError("Ollama повернула порожню або некоректну відповідь.")
    if result.get("done") is not True:
        raise LocalAIError("Ollama повернула незавершену відповідь.")
    if result.get("done_reason") in {"length", "limit"}:
        raise LocalAIError(
            "Ollama обрізала відповідь через ліміт токенів. "
            "Збільш OLLAMA_NUM_PREDICT або скороти вихідний текст."
        )
    prompt_eval_count = result.get("prompt_eval_count")
    if isinstance(prompt_eval_count, int) and prompt_eval_count >= settings.OLLAMA_NUM_CTX:
        raise LocalAIError(
            "Промпт досяг ліміту контексту Ollama; частина вихідних даних могла бути втрачена."
        )
    text = text.strip()
    if re.search(r"<think\b[^>]*>.*?</think\s*>", text, flags=re.IGNORECASE | re.DOTALL):
        raise LocalAIError("Ollama включила внутрішній блок міркувань у відповідь.")
    return text


def generate_json(prompt: str, schema: dict, *, deadline: float | None = None) -> str:
    """Generate raw JSON text constrained by `schema` (used by the provider chain)."""
    return _generate_response(prompt, response_format=schema, deadline=deadline)


def generate_text(prompt: str, *, deadline: float | None = None) -> str:
    """Generate plain text locally without using a remote provider."""
    if not prompt.strip():
        raise LocalAIError("Промпт для локальної моделі порожній.")
    return _generate_response(prompt, deadline=deadline)
