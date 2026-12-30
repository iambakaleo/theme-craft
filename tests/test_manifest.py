"""Unit tests for strict declarative manifest parsing and serialisation."""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import make_sample_profile
from fakes import DAILY_DING_EXT
from theme_craft.core.constants import MAX_MANIFEST_BYTES
from theme_craft.core.manifest import (
    load_manifest,
    parse_manifest,
    serialize_profile,
)
from theme_craft.core.settings_map import desired_settings
from theme_craft.errors import ManifestError
from theme_craft.models import (
    AppearanceSettings,
    ThemeComponent,
    ThemeProfile,
    WallpaperSettings,
)


def test_manifest_round_trip_serialize_and_parse() -> None:
    # MF-01: serialize_profile <-> parse_manifest round-trip equality.
    original = make_sample_profile("mac-light")
    raw = serialize_profile(original)
    parsed, result = parse_manifest(raw, "mac-light")
    assert result.is_valid is True
    assert parsed == original


@pytest.mark.parametrize(
    "forbidden_field",
    ["scripts", "post_install", "exec", "pre_hook"],
)
def test_manifest_rejects_unknown_declarative_fields(
    forbidden_field: str,
) -> None:
    # MF-02: Unknown fields (scripts, post_install, exec) are rejected.
    raw = serialize_profile(make_sample_profile("mac-light"))
    raw[forbidden_field] = "rm -rf /"
    parsed, result = parse_manifest(raw, "mac-light")
    assert parsed is None
    assert result.is_valid is False
    assert any(
        issue.code == "unknown-field" and issue.field == forbidden_field
        for issue in result.errors
    )

    nested = serialize_profile(make_sample_profile("mac-light"))
    appearance = dict(nested["appearance"])  # type: ignore[arg-type]
    appearance["text_scaling_factor"] = 1.25
    nested["appearance"] = appearance
    _, nested_result = parse_manifest(nested, "mac-light")
    assert nested_result.is_valid is False
    assert any(
        issue.field == "appearance.text_scaling_factor"
        for issue in nested_result.errors
    )


def test_manifest_reports_exact_field_paths_on_type_errors() -> None:
    # MF-03: Type errors pinpoint exact dotted field paths.
    raw = serialize_profile(make_sample_profile("mac-light"))
    appearance = dict(raw["appearance"])  # type: ignore[arg-type]
    appearance["gtk_theme"] = 123
    raw["appearance"] = appearance

    layout = dict(raw["layout"])  # type: ignore[arg-type]
    dock = dict(layout["dock"])  # type: ignore[arg-type]
    dock["icon_size"] = True
    dock["autohide"] = "yes"
    layout["dock"] = dock
    raw["layout"] = layout
    raw["extensions"] = "not-a-list"

    parsed, result = parse_manifest(raw, "mac-light")
    assert parsed is None
    error_fields = {issue.field for issue in result.errors}
    assert "appearance.gtk_theme" in error_fields
    assert "layout.dock.icon_size" in error_fields
    assert "layout.dock.autohide" in error_fields
    assert "extensions" in error_fields


@pytest.mark.parametrize("bad_version", [0, 2, 99])
def test_manifest_rejects_unsupported_schema_version(
    bad_version: int,
) -> None:
    # MF-04: Unsupported schema_version fails validation.
    raw = serialize_profile(make_sample_profile("mac-light"))
    raw["schema_version"] = bad_version
    parsed, result = parse_manifest(raw, "mac-light")
    assert parsed is None
    assert any(
        issue.code == "schema-version" and issue.field == "schema_version"
        for issue in result.errors
    )


def test_manifest_rejects_unmanaged_extension_uuid() -> None:
    # MF-05 (①): Extensions outside MANAGED_EXTENSIONS fail validation.
    raw = serialize_profile(make_sample_profile("mac-light"))
    raw["extensions"] = [
        "dash-to-dock@micxgx.gmail.com",
        DAILY_DING_EXT,
    ]
    parsed, result = parse_manifest(raw, "mac-light")
    assert parsed is None
    assert any(
        issue.code == "unmanaged-extension" and issue.field == "extensions[1]"
        for issue in result.errors
    )


def test_manifest_rejects_id_mismatch_with_directory() -> None:
    # MF-06: Manifest id must match the enclosing profile directory name.
    raw = serialize_profile(make_sample_profile("mac-light"))
    parsed, result = parse_manifest(raw, "different-dir")
    assert parsed is None
    assert any(
        issue.code == "id-mismatch" and issue.field == "id"
        for issue in result.errors
    )


def test_load_manifest_rejects_oversized_or_malformed_json(
    tmp_path: Path,
) -> None:
    # MF-07: Files exceeding MAX_MANIFEST_BYTES or malformed JSON raise.
    oversized = tmp_path / "oversized.json"
    oversized.write_bytes(b" " * (MAX_MANIFEST_BYTES + 1))
    with pytest.raises(ManifestError, match="文件过大"):
        load_manifest(oversized, "mac-light")

    malformed = tmp_path / "malformed.json"
    malformed.write_text("{broken json", encoding="utf-8")
    with pytest.raises(ManifestError, match="JSON 格式错误"):
        load_manifest(malformed, "mac-light")


def test_manifest_rejects_invalid_enum_values() -> None:
    # MF-08: Invalid enum values for color_scheme, dock.position, gtk4.mode.
    raw = serialize_profile(make_sample_profile("mac-light"))
    appearance = dict(raw["appearance"])  # type: ignore[arg-type]
    appearance["color_scheme"] = "solarized"
    raw["appearance"] = appearance

    layout = dict(raw["layout"])  # type: ignore[arg-type]
    dock = dict(layout["dock"])  # type: ignore[arg-type]
    dock["position"] = "CENTER"
    layout["dock"] = dock
    raw["layout"] = layout

    gtk4 = dict(raw["gtk4"])  # type: ignore[arg-type]
    gtk4["mode"] = "hardlink"
    raw["gtk4"] = gtk4

    parsed, result = parse_manifest(raw, "mac-light")
    assert parsed is None
    enum_fields = {
        issue.field for issue in result.errors if issue.code == "enum"
    }
    assert enum_fields == {
        "appearance.color_scheme",
        "layout.dock.position",
        "gtk4.mode",
    }


def test_desired_settings_filters_components_and_handles_strict_restore(
    tmp_path: Path,
) -> None:
    # MF-09: desired_settings scopes to chosen components & strict_restore.
    profile_dir = tmp_path / "custom"
    profile_dir.mkdir()
    (profile_dir / "bg.png").write_bytes(b"png")

    partial = ThemeProfile(
        profile_id="custom",
        name="Custom",
        strict_restore=False,
        appearance=AppearanceSettings(
            gtk_theme="Adwaita-dark",
            icon_theme="Papirus",
            shell_theme=None,
            wallpaper=WallpaperSettings(uri="bg.png"),
        ),
    )
    icons_only = desired_settings(
        partial,
        frozenset({ThemeComponent.ICONS, ThemeComponent.WALLPAPER}),
        profile_dir,
    )
    assert set(icons_only) == {
        "interface.icon-theme",
        "background.picture-uri",
    }
    assert icons_only["interface.icon-theme"] == "Papirus"
    assert icons_only["background.picture-uri"] == (
        (profile_dir / "bg.png").resolve().as_uri()
    )

    strict = ThemeProfile(
        profile_id="strict-demo",
        name="Strict",
        strict_restore=True,
        appearance=AppearanceSettings(gtk_theme="Yaru", shell_theme=None),
    )
    strict_theme = desired_settings(
        strict, frozenset({ThemeComponent.THEME}), profile_dir
    )
    assert strict_theme["interface.gtk-theme"] == "Yaru"
    assert "user-theme.name" in strict_theme
    assert strict_theme["user-theme.name"] is None
