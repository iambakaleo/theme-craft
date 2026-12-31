"""Pure-Python ``dconf dump`` INI parser and atomic ``dconf load /`` encoder.

All functions in this module are pure data transformations with strict
whitelist and injection guards (single-line GVariant literals only, no
newlines/carriage returns, no forbidden dconf prefixes or keys).
"""

from __future__ import annotations

from collections.abc import Mapping

from theme_craft.core.constants import (
    ALLOWED_KEYS,
    EXTENSION_SETTINGS_KEY_PATTERN,
    EXTENSION_SETTINGS_SECTION_PATTERN,
    FORBIDDEN_DCONF_PREFIXES,
    FORBIDDEN_KEYS,
    MANAGED_EXTENSION_DCONF_PREFIXES,
)
from theme_craft.errors import SafetyViolationError

_ALLOWED_DCONF_PATHS: frozenset[str] = frozenset(
    key.dconf_path for key in ALLOWED_KEYS
)


def parse_dconf_ini(text: str) -> dict[str, dict[str, str]]:
    """Parse ``dconf dump <prefix>`` INI text into nested dictionaries.

    The root section ``[/]`` maps to ``""``; nested sections such as
    ``[panel]`` or ``[a/b]`` map to ``"panel"`` and ``"a/b"``. Empty
    sections and comments are omitted.

    Args:
        text: Raw stdout returned by ``dconf dump``.

    Returns:
        ``{relative_section: {key: gvariant_literal}}``.
    """
    sections: dict[str, dict[str, str]] = {}
    current_section: str | None = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            header = line[1:-1].strip()
            current_section = "" if header == "/" else header.strip("/")
            continue
        if current_section is None or "=" not in line:
            continue
        key, raw_value = line.split("=", 1)
        clean_key = key.strip()
        clean_value = raw_value.strip()
        if not clean_key or not clean_value:
            continue
        sections.setdefault(current_section, {})[clean_key] = clean_value
    return sections


def is_single_line_gvariant(value: str) -> bool:
    """Return ``True`` if ``value`` is a non-empty single-line literal."""
    return (
        bool(value)
        and "\n" not in value
        and "\r" not in value
        and "\x00" not in value
    )


def validate_dconf_tree_entry(section: str, key: str, value: str) -> None:
    """Enforce whitelist and INI-injection guards on one ``dconf load /`` item.

    Args:
        section: Absolute dconf directory without leading/trailing ``/``,
            e.g. ``org/gnome/shell/extensions/blur-my-shell/panel``.
        key: Leaf key name inside ``section``.
        value: Single-line GVariant literal string.

    Raises:
        SafetyViolationError: If the path crosses a red line, is outside
            the whitelist, or contains newline/control injection characters.
    """
    if not EXTENSION_SETTINGS_SECTION_PATTERN.fullmatch(section):
        raise SafetyViolationError(f"非法 dconf 节路径：{section!r}")
    if not EXTENSION_SETTINGS_KEY_PATTERN.fullmatch(key):
        raise SafetyViolationError(f"非法 dconf 键名：{key!r}")
    if not is_single_line_gvariant(value):
        raise SafetyViolationError(
            f"dconf 键值包含非法换行或控制字符：/{section}/{key}"
        )
    if key in FORBIDDEN_KEYS:
        raise SafetyViolationError(f"禁止触碰的黑名单键：/{section}/{key}")
    full_path = f"/{section}/{key}"
    if full_path.startswith(FORBIDDEN_DCONF_PREFIXES):
        raise SafetyViolationError(f"禁止触碰的黑名单路径：{full_path}")
    in_allowed_keys = full_path in _ALLOWED_DCONF_PATHS
    in_managed_ext = any(
        full_path.startswith(prefix)
        for prefix in MANAGED_EXTENSION_DCONF_PREFIXES
    )
    if not (in_allowed_keys or in_managed_ext):
        raise SafetyViolationError(f"dconf 路径不在安全白名单中：{full_path}")


def format_dconf_load_payload(
    sections: Mapping[str, Mapping[str, str]],
) -> str:
    """Serialise validated sections into an atomic ``dconf load /`` payload.

    Args:
        sections: ``{section_path_without_slashes: {key: gvariant_literal}}``.

    Returns:
        Canonical INI text ready for ``dconf load /`` stdin, or ``""`` if
        no keys are present.

    Raises:
        SafetyViolationError: If any section, key or value fails validation.
    """
    blocks: list[str] = []
    for section in sorted(sections):
        entries = sections[section]
        if not entries:
            continue
        lines = [f"[{section}]"]
        for key in sorted(entries):
            value = entries[key]
            validate_dconf_tree_entry(section, key, value)
            lines.append(f"{key}={value}")
        blocks.append("\n".join(lines))
    if not blocks:
        return ""
    return "\n\n".join(blocks) + "\n"
