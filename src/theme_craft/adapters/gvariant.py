"""Format and parse the GVariant text notation used by gsettings/dconf.

Only the scalar types needed for appearance keys are supported. Parsing
uses :func:`ast.literal_eval`, which evaluates literals only and never
executes code.
"""

from __future__ import annotations

import ast
import re

from theme_craft.models.enums import ValueType
from theme_craft.models.settings import SettingValue

_TYPE_PREFIX = re.compile(
    r"^(?:@[a-z]+|byte|int16|uint16|int32|uint32|int64|uint64|handle)\s+"
)


def format_gvariant(value: SettingValue, value_type: ValueType) -> str:
    """Convert a Python value to GVariant text for ``gsettings set``.

    Args:
        value: The value to encode.
        value_type: The declared GVariant type of the key.

    Returns:
        The GVariant text, e.g. ``'Yaru'``, ``true`` or ``uint32 48``.

    Raises:
        ValueError: If ``value`` does not match ``value_type``.
    """
    if value_type is ValueType.STRING:
        return _format_string(value)
    if value_type is ValueType.BOOLEAN:
        if not isinstance(value, bool):
            raise ValueError(f"期望布尔值，实际为 {value!r}")
        return "true" if value else "false"
    if value_type is ValueType.DOUBLE:
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ValueError(f"期望浮点数，实际为 {value!r}")
        return repr(float(value))
    return _format_integer(value, value_type)


def _format_string(value: SettingValue) -> str:
    """Quote a string using GVariant single-quote escaping."""
    if not isinstance(value, str):
        raise ValueError(f"期望字符串，实际为 {value!r}")
    if "\x00" in value:
        raise ValueError("字符串中不能包含 NUL 字符")
    escaped = value.replace("\\", "\\\\").replace("'", "\\'")
    return f"'{escaped}'"


def _format_integer(value: SettingValue, value_type: ValueType) -> str:
    """Format signed or unsigned 32-bit integers."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"期望整数，实际为 {value!r}")
    if value_type is ValueType.UINT32:
        if value < 0:
            raise ValueError(f"uint32 不能为负数：{value}")
        return f"uint32 {value}"
    return str(value)


def parse_gvariant(text: str, value_type: ValueType) -> SettingValue | None:
    """Parse GVariant text printed by ``gsettings get`` / ``dconf read``.

    Args:
        text: Raw command output.
        value_type: The declared GVariant type of the key.

    Returns:
        The decoded value, or ``None`` for empty output (unset dconf key).

    Raises:
        ValueError: If the text cannot be parsed as ``value_type``.
    """
    cleaned = _TYPE_PREFIX.sub("", text.strip())
    if not cleaned:
        return None
    if value_type is ValueType.STRING:
        return _parse_string(cleaned)
    if value_type is ValueType.BOOLEAN:
        return _parse_boolean(cleaned)
    if value_type is ValueType.DOUBLE:
        return float(cleaned)
    return int(cleaned)


def _parse_string(text: str) -> str:
    """Decode a single- or double-quoted GVariant string literal."""
    if len(text) < 2 or text[0] not in "'\"" or text[-1] != text[0]:  # noqa: PLR2004
        raise ValueError(f"不是 GVariant 字符串：{text!r}")
    decoded = ast.literal_eval(text)
    if not isinstance(decoded, str):
        raise ValueError(f"不是 GVariant 字符串：{text!r}")
    return decoded


def _parse_boolean(text: str) -> bool:
    """Decode ``true`` / ``false``."""
    if text == "true":
        return True
    if text == "false":
        return False
    raise ValueError(f"不是 GVariant 布尔值：{text!r}")
