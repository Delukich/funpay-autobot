import ast
import logging
import re
from pathlib import Path
from types import SimpleNamespace

import pytest


CYRILLIC = re.compile(r"[А-Яа-яІіЇїЄєҐґ]")
LOG_METHODS = {"debug", "info", "warning", "error", "exception", "critical"}
APP_ROOT = Path(__file__).resolve().parents[1] / "app"


def _literal_parts(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        yield node.value
    elif isinstance(node, ast.JoinedStr):
        for value in node.values:
            yield from _literal_parts(value)
    elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        yield from _literal_parts(node.left)
        yield from _literal_parts(node.right)


def test_fixed_application_log_templates_are_english():
    untranslated = []
    for path in APP_ROOT.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            function = node.func
            if not isinstance(function, ast.Attribute) or function.attr not in LOG_METHODS:
                continue
            if isinstance(function.value, ast.Name) and function.value.id not in {"logger", "logging"}:
                continue
            for text in _literal_parts(node.args[0]):
                if CYRILLIC.search(text):
                    untranslated.append(f"{path.relative_to(APP_ROOT)}:{node.lineno}: {text}")

    assert not untranslated, "\n".join(untranslated)


def test_publish_error_keeps_upstream_diagnostic_detail():
    from app.services.funpay_publisher import PermanentPublishError

    error = PermanentPublishError(
        "Localized application message",
        log_detail="External FunPay response detail",
    )

    assert error.message == "Localized application message"
    assert error.diagnostic_detail() == "External FunPay response detail"


def test_ai_provider_logs_translate_fixed_errors_but_keep_model_ids(
    monkeypatch, caplog
):
    from app.services import ai_text, openai_compat
    from app.services.ai_errors import AITextError

    monkeypatch.setattr(
        openai_compat,
        "provider_config",
        lambda name: SimpleNamespace(name=name, models=["qwen-local"]),
    )
    monkeypatch.setattr(openai_compat, "is_configured", lambda name: True)
    monkeypatch.setattr(
        openai_compat,
        "_call",
        lambda *args: (_ for _ in ()).throw(
            AITextError("qwen-local: модель недоступна (404)")
        ),
    )
    with caplog.at_level(logging.WARNING, logger="app.services.openai_compat"):
        with pytest.raises(AITextError):
            openai_compat.generate("groq", "prompt", None, lambda value: value)

    provider_log = next(
        record.getMessage() for record in caplog.records
        if record.name == "app.services.openai_compat"
    )
    assert provider_log == "groq: qwen-local: the model is unavailable (404)"
    assert not CYRILLIC.search(provider_log)

    caplog.clear()
    monkeypatch.setattr(ai_text, "_providers", lambda: ["groq"])
    monkeypatch.setattr(ai_text, "_configured", lambda name: True)
    monkeypatch.setattr(
        ai_text,
        "_call",
        lambda *args: (_ for _ in ()).throw(
            AITextError("модель повернула JSON неочікуваної структури")
        ),
    )
    with caplog.at_level(logging.WARNING, logger="app.services.ai_text"):
        with pytest.raises(AITextError):
            ai_text._generate("prompt", {}, lambda value: value, None)

    ai_log = next(
        record.getMessage() for record in caplog.records
        if record.name == "app.services.ai_text"
    )
    assert ai_log == "AI provider groq failed: the model returned JSON with an unexpected structure"
    assert not CYRILLIC.search(ai_log)
