"""Translation loader for the Arabic, English and Hebrew UI strings.

* Catalogs are JSON files (``ar.json``, ``en.json``, ``he.json``) loaded by
  whitelisted language code only, so a language value can never choose a path.
* Files are strictly validated at load time: unique snake_case keys, plain-text
  values (no ``<``/``>``, no control characters) and ``{name}`` placeholders
  only. Placeholders are substituted with a regex, never ``str.format``, so a
  translation cannot reach object attributes.
* Parameter values are escaped for Markdown, because screens render the result
  with ``st.markdown``.
* ``parity_report`` lets tests enforce that all three languages stay in sync.
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType
from typing import Any, Iterator, Mapping

LANGUAGES = ("ar", "en", "he")
DEFAULT_LANGUAGE = "ar"
FALLBACK_LANGUAGE = "en"
RTL_LANGUAGES = frozenset({"ar", "he"})

_ALIASES = {"iw": "he"}  # legacy ISO code for Hebrew
_DIR = Path(__file__).resolve().parent
_KEY_RE = re.compile(r"[a-z][a-z0-9_]{0,39}")
_PLACEHOLDER_RE = re.compile(r"\{([a-z][a-z0-9_]{0,31})\}")
_CONTROL_RE = re.compile(r"[\x00-\x09\x0b-\x1f\x7f]")  # newline (\x0a) is allowed
_MD_SPECIAL_RE = re.compile(r"([\\`*_\[\]<>|~])")
_MAX_DEPTH, _MAX_TEXT, _MAX_PARAM, _MAX_KEYS, _MAX_FILE_BYTES = 3, 2000, 500, 2000, 1_000_000


class TranslationLoadError(RuntimeError):
    """A catalog file is missing, malformed or violates the format rules."""


class MissingTranslation(KeyError):
    """Raised in strict mode for an unknown key or a missing parameter."""


def normalize_language(value: Any, default: str = DEFAULT_LANGUAGE) -> str:
    """Map any input (query param, session value) to a supported code; never raises."""
    if not isinstance(value, str) or len(value) > 32:
        return default
    code = value.strip().lower().replace("_", "-").split("-")[0]
    code = _ALIASES.get(code, code)
    return code if code in LANGUAGES else default


def direction_of(lang: Any) -> str:
    return "rtl" if normalize_language(lang) in RTL_LANGUAGES else "ltr"


def escape_markdown(value: Any) -> str:
    """Make an untrusted value safe to embed in Markdown text (single line, bounded)."""
    text = " ".join(str(value).split())[:_MAX_PARAM]
    return _MD_SPECIAL_RE.sub(r"\\\1", text)


# --------------------------------------------------------------------------
# Loading and validation
# --------------------------------------------------------------------------
def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    keys = [k for k, _ in pairs]
    if len(set(keys)) != len(keys):
        raise ValueError("duplicate key")
    return dict(pairs)


def _check_text(source: str, key: str, text: str) -> None:
    if not text or len(text) > _MAX_TEXT:
        raise TranslationLoadError(f"{source}: '{key}' must be 1-{_MAX_TEXT} characters")
    if "<" in text or ">" in text or _CONTROL_RE.search(text):
        raise TranslationLoadError(f"{source}: '{key}' contains forbidden characters")
    if re.search(r"[{}]", _PLACEHOLDER_RE.sub("", text)):
        raise TranslationLoadError(f"{source}: '{key}' has a malformed placeholder")


def _flatten(node: Mapping[str, Any], prefix: str, depth: int, source: str) -> Iterator[tuple[str, str]]:
    if depth > _MAX_DEPTH:
        raise TranslationLoadError(f"{source}: nesting too deep at '{prefix}'")
    for key, value in node.items():
        if not _KEY_RE.fullmatch(key):
            raise TranslationLoadError(f"{source}: invalid key '{key}' under '{prefix}'")
        dotted = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            yield from _flatten(value, dotted, depth + 1, source)
        elif isinstance(value, str):
            _check_text(source, dotted, value)
            yield dotted, value
        else:
            raise TranslationLoadError(f"{source}: '{dotted}' must be a string or an object")


def _read_catalog(lang: str, directory: Path) -> Mapping[str, str]:
    source = f"{lang}.json"
    path = directory / source
    try:
        if path.stat().st_size > _MAX_FILE_BYTES:
            raise TranslationLoadError(f"{source}: file too large")
        raw = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_pairs)
    except TranslationLoadError:
        raise
    except (OSError, ValueError) as exc:  # includes JSON errors and duplicate keys
        raise TranslationLoadError(f"{source}: cannot be read as valid JSON ({type(exc).__name__})") from exc
    if not isinstance(raw, dict):
        raise TranslationLoadError(f"{source}: root must be an object")
    flat = dict(_flatten(raw, "", 1, source))
    if len(flat) > _MAX_KEYS:
        raise TranslationLoadError(f"{source}: too many keys")
    return MappingProxyType(flat)


@lru_cache(maxsize=None)
def _default_catalog(lang: str) -> Mapping[str, str]:
    return _read_catalog(lang, _DIR)


def load_catalog(lang: str, directory: str | Path | None = None) -> Mapping[str, str]:
    """Return the flat, read-only ``{"nav.note": "..."}`` catalog for ``lang``."""
    if lang not in LANGUAGES:
        raise ValueError("unsupported language")
    return _default_catalog(lang) if directory is None else _read_catalog(lang, Path(directory))


def parity_report(catalogs: Mapping[str, Mapping[str, str]] | None = None) -> list[str]:
    """List key or placeholder differences between each language and English."""
    cats = catalogs or {lang: load_catalog(lang) for lang in LANGUAGES}
    reference = cats[FALLBACK_LANGUAGE]
    problems: list[str] = []
    for lang in LANGUAGES:
        if lang == FALLBACK_LANGUAGE:
            continue
        current = cats[lang]
        problems += [f"{lang}: missing '{k}'" for k in sorted(set(reference) - set(current))]
        problems += [f"{lang}: extra '{k}'" for k in sorted(set(current) - set(reference))]
        for key in sorted(set(reference) & set(current)):
            if set(_PLACEHOLDER_RE.findall(reference[key])) != set(_PLACEHOLDER_RE.findall(current[key])):
                problems.append(f"{lang}: placeholders differ for '{key}'")
    return problems


# --------------------------------------------------------------------------
# Translator
# --------------------------------------------------------------------------
class Translator:
    """Look up strings for one language, falling back to English, then to the key."""

    def __init__(self, lang: Any = DEFAULT_LANGUAGE, *, strict: bool = False,
                 catalogs: Mapping[str, Mapping[str, str]] | None = None) -> None:
        self.lang = normalize_language(lang)
        self.direction = direction_of(self.lang)
        self._strict = strict
        self._catalogs = catalogs

    def _lookup(self, key: Any) -> str | None:
        if not isinstance(key, str):
            return None
        for lang in dict.fromkeys((self.lang, FALLBACK_LANGUAGE)):
            catalog = self._catalogs.get(lang, {}) if self._catalogs is not None else load_catalog(lang)
            if key in catalog:
                return catalog[key]
        return None

    def has(self, key: Any) -> bool:
        return self._lookup(key) is not None

    def t(self, key: str, **params: Any) -> str:
        """Translate ``key``. Output is Markdown-safe; parameter values are escaped."""
        template = self._lookup(key)
        if template is None:
            if self._strict:
                raise MissingTranslation(str(key))
            return key if isinstance(key, str) else ""
        safe = {name: escape_markdown(value) for name, value in params.items()}

        def substitute(match: re.Match[str]) -> str:
            name = match.group(1)
            if name in safe:
                return safe[name]
            if self._strict:
                raise MissingTranslation(f"missing parameter '{name}' for '{key}'")
            return match.group(0)

        return _PLACEHOLDER_RE.sub(substitute, template)
