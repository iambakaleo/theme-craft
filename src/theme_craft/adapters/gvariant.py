"""Format and parse the GVariant text notation used by gsettings/dconf.

Only the scalar types and string arrays needed for whitelisted keys are
supported. Parsing uses :func:`ast.literal_eval`, which evaluates literals
only and never executes code.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Sequence

from theme_craft.models.enums import ValueType
from theme_craft.models.settings import SettingValue

_TYPE_PREFIX = re.compile(
    r"^(?:@[a-z]+|byte|int16|uint16|int32|uint32|int64|uint64|handle)\s+"
)
_ARRAY_PREFIX = re.compile(r"^@as\s+")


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


def format_gvariant_string_array(items: Sequence[str]) -> str:
    """Encode a sequence of strings as a GVariant ``as`` literal.

    Args:
        items: Strings to encode.

    Returns:
        ``@as []`` when empty, or ``['a', 'b']``.

    Raises:
        ValueError: If any item is not a valid string without NUL bytes.
    """
    if not items:
        return "@as []"
    encoded = [_format_string(item) for item in items]
    return f"[{', '.join(encoded)}]"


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


def parse_gvariant_string_array(text: str) -> tuple[str, ...]:
    """Parse GVariant ``as`` output from ``dconf read`` into a tuple.

    Args:
        text: Raw stdout from ``dconf read`` (may be empty if unset).

    Returns:
        Tuple of decoded strings (empty tuple when unset or ``@as []``).

    Raises:
        ValueError: If ``text`` is not a valid GVariant string array.
    """
    cleaned = _ARRAY_PREFIX.sub("", text.strip())
    if not cleaned:
        return ()
    if not (cleaned.startswith("[") and cleaned.endswith("]")):
        raise ValueError(f"不是 GVariant 字符串数组：{text!r}")
    try:
        decoded = ast.literal_eval(cleaned)
    except (SyntaxError, ValueError) as error:
        raise ValueError(f"不是 GVariant 字符串数组：{text!r}") from error
    if not isinstance(decoded, list) or not all(
        isinstance(item, str) for item in decoded
    ):
        raise ValueError(f"不是 GVariant 字符串数组：{text!r}")
    return tuple(decoded)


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
