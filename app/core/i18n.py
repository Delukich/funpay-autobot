"""Interface translations.

The source language is Ukrainian: every user-facing string in the code, the
templates and the scripts is written in Ukrainian and acts as the *message id*.
A catalog (``app/i18n/<lang>/*.json``) maps a message id to its translation.

* ``"Зберегти"`` -> ``"Save"``: an exact match.
* ``"Показано {0} із {1}"`` -> ``"Showing {0} of {1}"``: a pattern. Strings built
  at run time (f-strings, template literals) are matched against the pattern
  and their pieces are put back into the translation, so the code that builds
  them does not have to know about translations.

A string without a translation is shown as it is (in Ukrainian), so the
interface never breaks - it just stays partly untranslated.

The same algorithm runs in the browser (``app/static/app.js``).
"""

import json
import re
from functools import lru_cache
from pathlib import Path

SOURCE_LANGUAGE = "uk"
SUPPORTED_LANGUAGES = ("uk", "en")
DEFAULT_LANGUAGE = "uk"
LANGUAGE_NAMES = {"uk": "Українська", "en": "English"}

CATALOG_DIR = Path(__file__).resolve().parent.parent / "i18n"
_PLACEHOLDER = re.compile(r"\{(\d+)\}")
_CYRILLIC = re.compile(r"[А-Яа-яІіЇїЄєҐґ]")
_MAX_DEPTH = 3


def normalize_language(value: str | None) -> str | None:
    """"en-GB" -> "en"; None when the language is not supported."""
    code = (value or "").strip().lower().split("-")[0].split("_")[0]
    return code if code in SUPPORTED_LANGUAGES else None


def language_from_header(accept_language: str | None) -> str:
    """Browser preference: Ukrainian or Russian speakers get Ukrainian, others English.

    Without a header (scripts, tests) the default language is used.
    """
    if not (accept_language or "").strip():
        return DEFAULT_LANGUAGE
    for part in (accept_language or "").split(","):
        code = part.split(";")[0].strip().lower().split("-")[0]
        if code in ("uk", "ru"):
            return "uk"
        if code == "en":
            return "en"
    return "en"


def has_cyrillic(text: str) -> bool:
    return bool(_CYRILLIC.search(text))


class Catalog:
    """Exact messages and patterns of one language."""

    def __init__(self, messages: dict[str, str]):
        self.exact: dict[str, str] = {}
        self.patterns: list[tuple[re.Pattern, str, int]] = []
        for source, target in messages.items():
            if _PLACEHOLDER.search(source):
                self.patterns.append((self._compile(source), target, len(_PLACEHOLDER.sub("", source))))
            else:
                self.exact[source] = target
        # The most specific pattern (most literal text) wins.
        self.patterns.sort(key=lambda item: -item[2])
        self._cache: dict[str, str] = {}

    @staticmethod
    def _compile(source: str) -> re.Pattern:
        parts, last = [], 0
        for match in _PLACEHOLDER.finditer(source):
            parts.append(re.escape(source[last:match.start()]))
            parts.append("(.+?)")
            last = match.end()
        parts.append(re.escape(source[last:]))
        return re.compile("^" + "".join(parts) + "$", re.DOTALL)

    def translate(self, text: str, depth: int = 0) -> str:
        if not text or not has_cyrillic(text):
            return text
        cached = self._cache.get(text)
        if cached is not None:
            return cached
        result = self._translate(text, depth)
        if len(self._cache) < 20000:
            self._cache[text] = result
        return result

    def _translate(self, text: str, depth: int) -> str:
        core = text.strip()
        if core != text:
            start = text.index(core) if core else 0
            return text[:start] + self.translate(core, depth) + text[start + len(core):]
        if text in self.exact:
            return self.exact[text]
        if depth < _MAX_DEPTH:
            for pattern, target, _ in self.patterns:
                match = pattern.match(text)
                if match:
                    args = [self.translate(group, depth + 1) for group in match.groups()]
                    return _PLACEHOLDER.sub(lambda m: args[int(m.group(1))] if int(m.group(1)) < len(args) else m.group(0), target)
            # Several lines or " · "-joined parts translate one by one.
            for separator in ("\n", " · ", ", "):
                if separator in text:
                    return separator.join(self.translate(part, depth + 1) for part in text.split(separator))
        return text


def _read_messages(language: str) -> dict[str, str]:
    messages: dict[str, str] = {}
    folder = CATALOG_DIR / language
    for path in sorted(folder.glob("*.json")):
        messages.update(json.loads(path.read_text(encoding="utf-8")))
    return messages


@lru_cache(maxsize=None)
def get_catalog(language: str) -> Catalog:
    return Catalog(_read_messages(language))


def reload_catalogs() -> None:
    get_catalog.cache_clear()


def translate(text: str, language: str | None = None, *args) -> str:
    """Translate `text`; `args` fill {0}, {1}... of the *translated* text."""
    language = normalize_language(language) or DEFAULT_LANGUAGE
    result = text if language == SOURCE_LANGUAGE else get_catalog(language).translate(text)
    if args:
        result = _PLACEHOLDER.sub(lambda m: str(args[int(m.group(1))]) if int(m.group(1)) < len(args) else m.group(0), result)
    return result


def catalog_for_browser(language: str) -> dict[str, str]:
    """All messages of a language, for the script that translates texts built in the browser."""
    if language == SOURCE_LANGUAGE:
        return {}
    return _read_messages(language)
