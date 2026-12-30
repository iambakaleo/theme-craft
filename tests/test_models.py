"""Unit tests for data models, enums, options and validation results."""

from __future__ import annotations

import dataclasses

import pytest

from theme_craft.errors import ManifestError, ValidationError
from theme_craft.models import (
    ALL_COMPONENTS,
    AppearanceSettings,
    Severity,
    SwitchOptions,
    ThemeComponent,
    ThemeProfile,
    ValidationIssue,
    ValidationResult,
)


def test_validation_result_warnings_only_is_valid() -> None:
    # M-01: Warnings alone do not invalidate a ValidationResult.
    warn = ValidationIssue.warning("unsupported-key", "不支持该键", "accent")
    result = ValidationResult((warn,))
    assert result.is_valid is True
    assert result.warnings == (warn,)
    assert result.errors == ()
    result.raise_if_invalid()


def test_validation_result_with_error_is_invalid() -> None:
    # M-01: Any error-level issue makes is_valid False.
    warn = ValidationIssue.warning("minor", "提示")
    err = ValidationIssue.error("bad-type", "类型错误", "appearance.gtk_theme")
    result = ValidationResult((warn, err))
    assert result.is_valid is False
    assert result.errors == (err,)
    assert result.warnings == (warn,)
    assert warn.severity is Severity.WARNING
    assert err.severity is Severity.ERROR


def test_validation_result_merge_preserves_order_and_raises() -> None:
    # M-02: merge() preserves order; raise_if_invalid() raises ValidationError.
    first = ValidationIssue.error("e1", "第一个错误", "id")
    second = ValidationIssue.warning("w1", "中间警告")
    third = ValidationIssue.error("e2", "第二个错误")
    merged = ValidationResult((first,)).merge(
        ValidationResult((second, third))
    )
    assert merged.issues == (first, second, third)
    with pytest.raises(ValidationError, match="id: 第一个错误; 第二个错误"):
        merged.raise_if_invalid()
    with pytest.raises(ManifestError, match="第一个错误"):
        merged.raise_if_invalid(ManifestError)


def test_switch_options_defaults() -> None:
    # M-03: Default SwitchOptions selects all components with dry_run=False.
    options = SwitchOptions()
    assert options.components == ALL_COMPONENTS
    assert options.components == frozenset(ThemeComponent)
    assert options.dry_run is False
    assert options.auto_backup is True
    for component in ThemeComponent:
        assert options.includes(component) is True


def test_theme_component_parse_list_valid_and_invalid() -> None:
    # M-04: Comma-separated component parsing and rejection of invalid names.
    parsed = ThemeComponent.parse_list(" theme , ICONS , layout ")
    assert parsed == frozenset(
        {
            ThemeComponent.THEME,
            ThemeComponent.ICONS,
            ThemeComponent.LAYOUT,
        }
    )
    with pytest.raises(ValueError, match="未知组件"):
        ThemeComponent.parse_list("theme,scaling")
    with pytest.raises(ValueError, match="不能为空"):
        ThemeComponent.parse_list(" , ")


def test_models_are_frozen_dataclasses() -> None:
    # M-05: Model instances are immutable frozen dataclasses.
    profile = ThemeProfile(profile_id="nord", name="Nord")
    look = AppearanceSettings(gtk_theme="Nordic")
    with pytest.raises(dataclasses.FrozenInstanceError):
        profile.name = "Mutated"  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        look.gtk_theme = "Adwaita"  # type: ignore[misc]
    assert isinstance(profile.extensions, tuple)
    assert isinstance(profile.gtk4.entries, tuple)
