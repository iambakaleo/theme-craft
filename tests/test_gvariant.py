"""Unit tests for GVariant text formatting and parsing."""

from __future__ import annotations

import pytest

from theme_craft.adapters.gvariant import format_gvariant, parse_gvariant
from theme_craft.models import SettingValue, ValueType


def test_format_gvariant_escapes_quotes_and_backslashes_and_rejects_nul() -> (
    None
):
    # G-01: Single quotes and backslashes are escaped; NUL bytes are rejected.
    raw = 'Yaru\'s \\ "Special" Theme'
    formatted = format_gvariant(raw, ValueType.STRING)
    assert formatted == "'Yaru\\'s \\\\ \"Special\" Theme'"
    assert parse_gvariant(formatted, ValueType.STRING) == raw

    with pytest.raises(ValueError, match="NUL"):
        format_gvariant("bad\x00value", ValueType.STRING)


def test_parse_gvariant_scalars_and_empty_dconf_output() -> None:
    # G-02: Parse quoted strings, uint32 prefix, booleans, floats, empty text.
    assert parse_gvariant("'Yaru'\n", ValueType.STRING) == "Yaru"
    assert parse_gvariant('"Adwaita"', ValueType.STRING) == "Adwaita"
    assert parse_gvariant("uint32 48\n", ValueType.UINT32) == 48
    assert parse_gvariant("int32 -4", ValueType.INT) == -4
    assert parse_gvariant("true\n", ValueType.BOOLEAN) is True
    assert parse_gvariant("false", ValueType.BOOLEAN) is False
    assert parse_gvariant("0.5", ValueType.DOUBLE) == pytest.approx(0.5)
    assert parse_gvariant("", ValueType.STRING) is None
    assert parse_gvariant("   \n", ValueType.INT) is None


@pytest.mark.parametrize(
    ("value", "value_type"),
    [
        ("WhiteSur-Light", ValueType.STRING),
        ("", ValueType.STRING),
        ("quote'and\\slash", ValueType.STRING),
        (True, ValueType.BOOLEAN),
        (False, ValueType.BOOLEAN),
        (0, ValueType.INT),
        (-16, ValueType.INT),
        (48, ValueType.UINT32),
        (0, ValueType.UINT32),
        (1.25, ValueType.DOUBLE),
    ],
)
def test_gvariant_round_trip_all_value_types(
    value: SettingValue, value_type: ValueType
) -> None:
    # G-03: Every supported scalar type round-trips identically.
    encoded = format_gvariant(value, value_type)
    decoded = parse_gvariant(encoded, value_type)
    assert decoded == value
    assert type(decoded) is type(value)


def test_gvariant_rejects_type_mismatches() -> None:
    # Reject Python bool posing as int/float, negative uint32, bad literals.
    with pytest.raises(ValueError, match="期望字符串"):
        format_gvariant(42, ValueType.STRING)
    with pytest.raises(ValueError, match="期望布尔值"):
        format_gvariant("true", ValueType.BOOLEAN)
    with pytest.raises(ValueError, match="期望整数"):
        format_gvariant(True, ValueType.INT)
    with pytest.raises(ValueError, match="不能为负数"):
        format_gvariant(-1, ValueType.UINT32)
    with pytest.raises(ValueError, match="期望浮点数"):
        format_gvariant(False, ValueType.DOUBLE)
    with pytest.raises(ValueError, match="不是 GVariant 字符串"):
        parse_gvariant("unquoted", ValueType.STRING)
    with pytest.raises(ValueError, match="不是 GVariant 布尔值"):
        parse_gvariant("yes", ValueType.BOOLEAN)
