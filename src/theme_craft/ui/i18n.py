"""Pure-Python lightweight GUI internationalization (zh_CN / en_US).

This module intentionally avoids importing ``gi`` and has zero external
``gettext`` / ``msgfmt`` dependencies so it works identically across
``.venv``, ``.whl``, ``.deb`` and headless CI environments.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from functools import lru_cache
from importlib import resources

DEFAULT_UI_LANGUAGE = "auto"
LANG_AUTO = "auto"
LANG_ZH_CN = "zh_CN"
LANG_EN_US = "en_US"
SUPPORTED_UI_LANGUAGES: tuple[str, ...] = (
    LANG_AUTO,
    LANG_ZH_CN,
    LANG_EN_US,
)

_LOCALE_ENV_VARS: tuple[str, ...] = ("LC_ALL", "LC_MESSAGES", "LANG")
_POSIX_LOCALES: frozenset[str] = frozenset({"c", "posix"})

_current_setting: str = DEFAULT_UI_LANGUAGE
_effective_language: str = LANG_ZH_CN


def normalize_ui_language(setting: object) -> str:
    """Normalize a raw language setting into ``auto``, ``zh_CN`` or ``en_US``.

    Invalid or unknown values safely fall back to ``"auto"``.

    Args:
        setting: Candidate setting value from config or UI.

    Returns:
        One of ``"auto"``, ``"zh_CN"``, or ``"en_US"``.
    """
    if isinstance(setting, str):
        cleaned = setting.strip()
        if cleaned in SUPPORTED_UI_LANGUAGES:
            return cleaned
    return DEFAULT_UI_LANGUAGE


def resolve_ui_language(
    setting: str,
    env: Mapping[str, str] | None = None,
) -> str:
    """Resolve a persisted language setting to ``"zh_CN"`` or ``"en_US"``.

    When ``setting`` is ``"auto"`` (or invalid), checks ``LC_ALL``,
    ``LC_MESSAGES`` and ``LANG`` in order: values starting with ``zh`` or
    empty / ``C`` / ``POSIX`` resolve to ``"zh_CN"``; all other locales
    resolve to ``"en_US"``.

    Args:
        setting: Persisted preference (``"auto"``, ``"zh_CN"``, ``"en_US"``).
        env: Optional environment mapping overriding ``os.environ``.

    Returns:
        Effective language tag (``"zh_CN"`` or ``"en_US"``).
    """
    normalized = normalize_ui_language(setting)
    if normalized != LANG_AUTO:
        return normalized

    source_env = os.environ if env is None else env
    raw_locale = ""
    for var_name in _LOCALE_ENV_VARS:
        candidate = source_env.get(var_name, "").strip()
        if candidate:
            raw_locale = candidate
            break
    if not raw_locale:
        return LANG_ZH_CN

    locale_head = raw_locale.split(".", 1)[0].split("@", 1)[0].lower()
    if (
        not locale_head
        or locale_head in _POSIX_LOCALES
        or locale_head.startswith("zh")
    ):
        return LANG_ZH_CN
    return LANG_EN_US


def set_ui_language(
    setting: str,
    *,
    env: Mapping[str, str] | None = None,
) -> str:
    """Set the active UI language preference and return the effective tag.

    Args:
        setting: Desired setting (``"auto"``, ``"zh_CN"``, or ``"en_US"``).
        env: Optional environment mapping used when ``setting == "auto"``.

    Returns:
        Effective language tag (``"zh_CN"`` or ``"en_US"``).
    """
    global _current_setting, _effective_language  # noqa: PLW0603
    normalized = normalize_ui_language(setting)
    _current_setting = normalized
    _effective_language = resolve_ui_language(normalized, env=env)
    return _effective_language


def get_ui_language_setting() -> str:
    """Return the configured setting (``auto``, ``zh_CN``, or ``en_US``)."""
    return _current_setting


def get_effective_language() -> str:
    """Return the currently active effective language (``zh_CN``/``en_US``)."""
    return _effective_language


@lru_cache(maxsize=1)
def load_en_us_catalog() -> dict[str, str]:
    """Load and cache the built-in ``en_US.json`` translation dictionary.

    Returns:
        Mapping from canonical Simplified Chinese templates to English text.
        Returns an empty dict if the resource cannot be read or decoded.
    """
    try:
        resource = resources.files("theme_craft").joinpath(
            "data", "i18n", "en_US.json"
        )
        raw = json.loads(resource.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {
        key: value
        for key, value in raw.items()
        if isinstance(key, str) and isinstance(value, str)
    }


def tr(source: str, /, **kwargs: object) -> str:
    """Translate ``source`` into the active UI language and format ``kwargs``.

    Canonical keys are Simplified Chinese templates. Missing English keys
    fall back to ``source``, and formatting errors safely fall back to
    formatting ``source`` (or raw ``source``) so dialogs never crash.

    Args:
        source: Canonical Simplified Chinese text or ``str.format`` template.
        **kwargs: Optional named interpolation arguments.

    Returns:
        Localized and formatted string.
    """
    template = (
        load_en_us_catalog().get(source, source)
        if _effective_language == LANG_EN_US
        else source
    )
    if not kwargs:
        return template
    try:
        return template.format(**kwargs)
    except (KeyError, IndexError, ValueError):
        try:
            return source.format(**kwargs)
        except (KeyError, IndexError, ValueError):
            return source


# Initialize default effective language from the current environment.
_effective_language = resolve_ui_language(DEFAULT_UI_LANGUAGE)
