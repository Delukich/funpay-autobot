from types import SimpleNamespace

from app.services import ai_prompts, auto_copy
from app.services.drafts import DESCRIPTION_MAX_LINES, description_lines, fit_description


def test_limit_matches_funpay():
    # Verified against FunPay: 30 lines accepted, 31 rejected ("Занадто багато рядків").
    assert DESCRIPTION_MAX_LINES == 30


def test_short_text_is_untouched():
    text = "Рядок 1\n\nРядок 2"
    assert fit_description(text) == text
    assert fit_description(None) is None


def test_empty_lines_are_dropped_first():
    # The rejected copy: 21 text lines + 11 empty = 32.
    blocks = "\n\n".join(f"Блок {i}" for i in range(16))  # 16 text + 15 empty = 31
    fitted = fit_description(blocks)
    assert description_lines(fitted) == 16
    assert "\n\n" not in fitted and "Блок 15" in fitted


def test_overflow_is_joined_without_losing_text():
    text = "\n".join(f"Пункт {i}" for i in range(40))
    fitted = fit_description(text)
    assert description_lines(fitted) == DESCRIPTION_MAX_LINES
    for i in range(40):
        assert f"Пункт {i}" in fitted
    assert fitted.split("\n")[-1].startswith("Пункт 29 Пункт 30")


def test_windows_line_endings_are_counted():
    text = "\r\n".join(f"L{i}" for i in range(31))
    assert description_lines(text) == 31
    assert description_lines(fit_description(text)) == 30


def test_ai_is_told_about_the_line_limit():
    assert "at most 25 lines" in ai_prompts.bilingual_prompt("Лот", "Опис", None)


def test_field_errors_are_not_mistaken_for_the_category_limit():
    assert auto_copy.is_field_error(
        "Заповніть усі поля. Подробное описание: Занадто багато рядків.; Detailed description: Занадто багато рядків.")
    assert auto_copy.is_field_error("Складання занадто короткого англійського опису є порушенням наших правил.")
    assert not auto_copy.is_field_error("Вы достигли лимита лотов в этой категории")


def test_readiness_reports_too_long_description(client, product):
    from tests.conftest import create_draft

    long_text = "\n".join(f"Рядок {i}" for i in range(31))
    draft = create_draft(client, product, description=long_text, description_en="Short English text")
    errors = client.get(f"/api/drafts/{draft['id']}").json()["readiness_errors"]
    assert any("31 рядків" in error and "30" in error for error in errors)
