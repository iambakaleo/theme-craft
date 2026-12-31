"""Strict parsing and serialisation of declarative ``manifest.json`` files.

A manifest is pure data: every field is type-checked, unknown fields are
rejected (so keys such as ``scripts`` or ``post_install`` can never sneak
in) and nothing in it is ever executed.
"""

from __future__ import annotations

import math
from enum import Enum
from pathlib import Path
from typing import TypeVar

from theme_craft.core.constants import (
    EXTENSION_SLOTS_BY_UUID,
    LOCKED_PROFILE_IDS,
    MANAGED_EXTENSION_UUIDS,
    MANIFEST_SCHEMA_VERSION,
    MAX_BLUR_SIGMA,
    MAX_MANIFEST_BYTES,
    MAX_OPACITY,
    MIN_BLUR_SIGMA,
    MIN_OPACITY,
)
from theme_craft.core.extension_settings import (
    serialize_extension_settings,
    validate_extension_settings,
)
from theme_craft.core.fs import read_json
from theme_craft.core.validation import (
    validate_entry_name,
    validate_profile_id,
    validate_relative_path,
    validate_wallpaper_uri,
)
from theme_craft.errors import ManifestError
from theme_craft.models.enums import (
    ColorScheme,
    DockClickAction,
    DockPosition,
    DockTransparencyMode,
    ExtensionSlot,
    Gtk4Mode,
)
from theme_craft.models.profile import (
    DEFAULT_GTK4_ENTRIES,
    Gtk4Assets,
    ThemeProfile,
)
from theme_craft.models.results import ValidationIssue, ValidationResult
from theme_craft.models.settings import (
    AppearanceSettings,
    BlurSettings,
    DockSettings,
    FontSettings,
    LayoutSettings,
    WallpaperSettings,
)

EnumT = TypeVar("EnumT", bound=Enum)

MAX_TEXT_LENGTH = 1024
_MIN_PRINTABLE_CODEPOINT = 32
MIN_DOCK_ICON_SIZE = 8
MAX_DOCK_ICON_SIZE = 256

_TOP_LEVEL_FIELDS = frozenset(
    {
        "schema_version",
        "id",
        "name",
        "description",
        "author",
        "version",
        "locked",
        "strict_restore",
        "created_at",
        "updated_at",
        "appearance",
        "layout",
        "gtk4",
        "extensions",
        "extension_settings",
    }
)
_APPEARANCE_FIELDS = frozenset(
    {
        "gtk_theme",
        "icon_theme",
        "cursor_theme",
        "shell_theme",
        "color_scheme",
        "accent_color",
        "wallpaper",
        "fonts",
        "blur",
    }
)
_WALLPAPER_FIELDS = frozenset({"uri", "uri_dark", "options"})
_FONT_FIELDS = frozenset({"interface", "document", "monospace", "titlebar"})
_BLUR_FIELDS = frozenset(
    {
        "panel_blur",
        "panel_sigma",
        "panel_brightness",
        "dock_blur",
        "dock_sigma",
    }
)
_LAYOUT_FIELDS = frozenset({"button_layout", "dock"})
_DOCK_FIELDS = frozenset(
    {
        "position",
        "icon_size",
        "extend_height",
        "fixed",
        "autohide",
        "click_action",
        "transparency_mode",
        "background_opacity",
    }
)
_GTK4_FIELDS = frozenset({"mode", "source_dir", "entries"})


def _is_clean_text(value: str) -> bool:
    """Return ``True`` for bounded text without control characters."""
    return len(value) <= MAX_TEXT_LENGTH and all(
        ord(char) >= _MIN_PRINTABLE_CODEPOINT for char in value
    )


class _Reader:
    """Type-checked accessor for one JSON object, collecting issues."""

    def __init__(
        self, data: object, prefix: str, issues: list[ValidationIssue]
    ) -> None:
        """Wrap ``data``; a missing section (``None``) reads as empty."""
        self._prefix = prefix
        self._issues = issues
        self._data: dict[str, object] = {}
        if isinstance(data, dict):
            self._data = data
        elif data is not None:
            self._error("type", "必须是 JSON 对象", "")

    def _path(self, name: str) -> str:
        """Return the dotted field path of ``name``."""
        if not name:
            return self._prefix
        return f"{self._prefix}.{name}" if self._prefix else name

    def _error(self, code: str, message: str, name: str) -> None:
        """Record an error-level issue for field ``name``."""
        issue = ValidationIssue.error(code, message, self._path(name))
        self._issues.append(issue)

    def check_fields(self, allowed: frozenset[str]) -> None:
        """Reject every field that is not in ``allowed``."""
        for name in self._data:
            if name not in allowed:
                self._error("unknown-field", "不允许的字段", name)

    def _get(self, name: str, *, required: bool) -> object:
        """Return the raw value, recording a missing required field."""
        if name not in self._data and required:
            self._error("missing-field", "缺少必填字段", name)
        return self._data.get(name)

    def optional_text(
        self, name: str, *, required: bool = False
    ) -> str | None:
        """Return a clean string, ``None`` if absent or invalid."""
        value = self._get(name, required=required)
        if value is None:
            return None
        if not isinstance(value, str):
            self._error("type", "必须是字符串", name)
            return None
        if not _is_clean_text(value):
            self._error("text", "文本过长或包含控制字符", name)
            return None
        return value

    def text(self, name: str, default: str = "") -> str:
        """Return a clean string or ``default``."""
        value = self.optional_text(name)
        return default if value is None else value

    def optional_bool(self, name: str) -> bool | None:
        """Return a boolean, ``None`` if absent or invalid."""
        value = self._get(name, required=False)
        if value is None or isinstance(value, bool):
            return value
        self._error("type", "必须是布尔值", name)
        return None

    def boolean(self, name: str, *, default: bool) -> bool:
        """Return a boolean or ``default``."""
        value = self.optional_bool(name)
        return default if value is None else value

    def optional_int(
        self, name: str, minimum: int, maximum: int, *, required: bool = False
    ) -> int | None:
        """Return an integer within ``[minimum, maximum]`` or ``None``."""
        value = self._get(name, required=required)
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int):
            self._error("type", "必须是整数", name)
            return None
        if not minimum <= value <= maximum:
            self._error("range", f"必须在 {minimum}-{maximum} 之间", name)
            return None
        return value

    def optional_float(
        self, name: str, minimum: float, maximum: float
    ) -> float | None:
        """Return a finite float within ``[minimum, maximum]`` or ``None``."""
        value = self._get(name, required=False)
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int | float):
            self._error("type", "必须是浮点数", name)
            return None
        numeric = float(value)
        if not math.isfinite(numeric) or not minimum <= numeric <= maximum:
            self._error("range", f"必须在 {minimum}-{maximum} 之间", name)
            return None
        return numeric

    def optional_enum(self, name: str, enum_type: type[EnumT]) -> EnumT | None:
        """Return an enum member parsed from its value, or ``None``."""
        value = self.optional_text(name)
        if value is None:
            return None
        try:
            return enum_type(value)
        except ValueError:
            choices = ", ".join(str(member.value) for member in enum_type)
            self._error("enum", f"非法取值 {value!r}，可选：{choices}", name)
            return None

    def text_list(self, name: str) -> tuple[str, ...] | None:
        """Return a list of clean strings, ``None`` if absent."""
        value = self._get(name, required=False)
        if value is None:
            return None
        if not isinstance(value, list) or not all(
            isinstance(item, str) and _is_clean_text(item) for item in value
        ):
            self._error("type", "必须是字符串数组", name)
            return ()
        return tuple(value)

    def section(self, name: str) -> _Reader:
        """Return a reader for the nested object ``name``."""
        return _Reader(self._data.get(name), self._path(name), self._issues)

    def add(self, result: ValidationResult) -> None:
        """Append the issues of an external validation result."""
        self._issues.extend(result.issues)


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


def _parse_wallpaper(reader: _Reader) -> WallpaperSettings:
    """Parse ``appearance.wallpaper``."""
    reader.check_fields(_WALLPAPER_FIELDS)
    uri = reader.optional_text("uri")
    uri_dark = reader.optional_text("uri_dark")
    for name, value in (("uri", uri), ("uri_dark", uri_dark)):
        if value is not None:
            field = f"appearance.wallpaper.{name}"
            reader.add(validate_wallpaper_uri(value, field))
    return WallpaperSettings(
        uri=uri, uri_dark=uri_dark, options=reader.optional_text("options")
    )


def _parse_fonts(reader: _Reader) -> FontSettings:
    """Parse ``appearance.fonts``."""
    reader.check_fields(_FONT_FIELDS)
    return FontSettings(
        interface=reader.optional_text("interface"),
        document=reader.optional_text("document"),
        monospace=reader.optional_text("monospace"),
        titlebar=reader.optional_text("titlebar"),
    )


def _parse_blur(reader: _Reader) -> BlurSettings:
    """Parse ``appearance.blur``."""
    reader.check_fields(_BLUR_FIELDS)
    return BlurSettings(
        panel_blur=reader.optional_bool("panel_blur"),
        panel_sigma=reader.optional_int(
            "panel_sigma", MIN_BLUR_SIGMA, MAX_BLUR_SIGMA
        ),
        panel_brightness=reader.optional_float(
            "panel_brightness", MIN_OPACITY, MAX_OPACITY
        ),
        dock_blur=reader.optional_bool("dock_blur"),
        dock_sigma=reader.optional_int(
            "dock_sigma", MIN_BLUR_SIGMA, MAX_BLUR_SIGMA
        ),
    )


def _parse_appearance(reader: _Reader) -> AppearanceSettings:
    """Parse the ``appearance`` section."""
    reader.check_fields(_APPEARANCE_FIELDS)
    return AppearanceSettings(
        gtk_theme=reader.optional_text("gtk_theme"),
        icon_theme=reader.optional_text("icon_theme"),
        cursor_theme=reader.optional_text("cursor_theme"),
        shell_theme=reader.optional_text("shell_theme"),
        color_scheme=reader.optional_enum("color_scheme", ColorScheme),
        accent_color=reader.optional_text("accent_color"),
        wallpaper=_parse_wallpaper(reader.section("wallpaper")),
        fonts=_parse_fonts(reader.section("fonts")),
        blur=_parse_blur(reader.section("blur")),
    )


def _parse_layout(reader: _Reader) -> LayoutSettings:
    """Parse the ``layout`` section."""
    reader.check_fields(_LAYOUT_FIELDS)
    dock = reader.section("dock")
    dock.check_fields(_DOCK_FIELDS)
    return LayoutSettings(
        button_layout=reader.optional_text("button_layout"),
        dock=DockSettings(
            position=dock.optional_enum("position", DockPosition),
            icon_size=dock.optional_int(
                "icon_size", MIN_DOCK_ICON_SIZE, MAX_DOCK_ICON_SIZE
            ),
            extend_height=dock.optional_bool("extend_height"),
            fixed=dock.optional_bool("fixed"),
            autohide=dock.optional_bool("autohide"),
            click_action=dock.optional_enum("click_action", DockClickAction),
            transparency_mode=dock.optional_enum(
                "transparency_mode", DockTransparencyMode
            ),
            background_opacity=dock.optional_float(
                "background_opacity", MIN_OPACITY, MAX_OPACITY
            ),
        ),
    )


def _check_unique(reader: _Reader, items: tuple[str, ...], field: str) -> None:
    """Record an error if ``items`` contains duplicates."""
    if len(set(items)) != len(items):
        issue = ValidationIssue.error("duplicate", "存在重复条目", field)
        reader.add(ValidationResult((issue,)))


def _parse_gtk4(reader: _Reader) -> Gtk4Assets:
    """Parse the ``gtk4`` section and check every path stays relative."""
    reader.check_fields(_GTK4_FIELDS)
    mode = reader.optional_enum("mode", Gtk4Mode) or Gtk4Mode.NONE
    source_dir = reader.text("source_dir", "gtk-4.0")
    reader.add(validate_relative_path(source_dir, "gtk4.source_dir"))
    entries = reader.text_list("entries")
    if entries is None:
        entries = DEFAULT_GTK4_ENTRIES
    for index, entry in enumerate(entries):
        reader.add(validate_entry_name(entry, f"gtk4.entries[{index}]"))
    _check_unique(reader, entries, "gtk4.entries")
    if mode is not Gtk4Mode.NONE and not entries:
        issue = ValidationIssue.error(
            "empty", "部署模式需要至少一个条目", "gtk4"
        )
        reader.add(ValidationResult((issue,)))
    return Gtk4Assets(mode=mode, source_dir=source_dir, entries=entries)


def _parse_extensions(reader: _Reader) -> tuple[str, ...]:
    """Parse ``extensions`` and enforce pool and slot constraints."""
    extensions = reader.text_list("extensions") or ()
    slot_owners: dict[ExtensionSlot, str] = {}
    for index, uuid in enumerate(extensions):
        if uuid not in MANAGED_EXTENSION_UUIDS:
            issue = ValidationIssue.error(
                "unmanaged-extension",
                f"扩展 {uuid!r} 不在托管池中，方案不得开关日常扩展",
                f"extensions[{index}]",
            )
            reader.add(ValidationResult((issue,)))
            continue
        slot = EXTENSION_SLOTS_BY_UUID[uuid]
        previous = slot_owners.get(slot)
        if previous is not None and previous != uuid:
            issue = ValidationIssue.error(
                "extension-slot-conflict",
                f"互斥槽位 {slot.value!r} 冲突：不能同时声明 "
                f"{previous!r} 与 {uuid!r}",
                f"extensions[{index}]",
            )
            reader.add(ValidationResult((issue,)))
        else:
            slot_owners[slot] = uuid
    _check_unique(reader, extensions, "extensions")
    return extensions


def _parse_identity(reader: _Reader, expected_id: str) -> tuple[str, str]:
    """Validate schema version, id and name; return ``(id, name)``."""
    version = reader.optional_int(
        "schema_version", 0, 1_000_000, required=True
    )
    if version is not None and version != MANIFEST_SCHEMA_VERSION:
        issue = ValidationIssue.error(
            "schema-version",
            f"不支持的 schema_version {version}（仅支持 "
            f"{MANIFEST_SCHEMA_VERSION}）",
            "schema_version",
        )
        reader.add(ValidationResult((issue,)))
    profile_id = reader.optional_text("id", required=True) or ""
    reader.add(validate_profile_id(profile_id))
    if profile_id != expected_id:
        issue = ValidationIssue.error(
            "id-mismatch", f"id 必须与目录名 {expected_id!r} 一致", "id"
        )
        reader.add(ValidationResult((issue,)))
    name = reader.optional_text("name", required=True) or ""
    if not name.strip():
        issue = ValidationIssue.error("empty", "名称不能为空", "name")
        reader.add(ValidationResult((issue,)))
    return profile_id, name


def parse_manifest(
    data: object, expected_id: str
) -> tuple[ThemeProfile | None, ValidationResult]:
    """Validate decoded JSON and build a :class:`ThemeProfile`.

    Args:
        data: Decoded JSON value of ``manifest.json``.
        expected_id: The profile directory name the id must match.

    Returns:
        ``(profile, result)``; ``profile`` is ``None`` if invalid.
    """
    issues: list[ValidationIssue] = []
    reader = _Reader(data, "", issues)
    reader.check_fields(_TOP_LEVEL_FIELDS)
    profile_id, name = _parse_identity(reader, expected_id)
    ext_settings, ext_result = validate_extension_settings(
        data.get("extension_settings") if isinstance(data, dict) else None
    )
    reader.add(ext_result)
    profile = ThemeProfile(
        profile_id=profile_id,
        name=name,
        description=reader.text("description"),
        author=reader.text("author"),
        version=reader.text("version", "1.0.0"),
        schema_version=MANIFEST_SCHEMA_VERSION,
        locked=reader.boolean("locked", default=False)
        or profile_id in LOCKED_PROFILE_IDS,
        strict_restore=reader.boolean("strict_restore", default=False),
        created_at=reader.text("created_at"),
        updated_at=reader.text("updated_at"),
        appearance=_parse_appearance(reader.section("appearance")),
        layout=_parse_layout(reader.section("layout")),
        gtk4=_parse_gtk4(reader.section("gtk4")),
        extensions=_parse_extensions(reader),
        extension_settings=ext_settings,
    )
    result = ValidationResult(tuple(issues))
    return (profile if result.is_valid else None), result


def load_manifest(path: Path, expected_id: str) -> ThemeProfile:
    """Read, validate and parse a manifest file.

    Args:
        path: Path of ``manifest.json``.
        expected_id: The profile directory name.

    Returns:
        The parsed profile.

    Raises:
        ManifestError: If the file is unreadable or invalid.
    """
    profile, result = parse_manifest(
        read_json(path, MAX_MANIFEST_BYTES), expected_id
    )
    result.raise_if_invalid(ManifestError)
    if profile is None:  # pragma: no cover - guarded by raise_if_invalid
        raise ManifestError(f"无法解析 {path}")
    return profile


# ---------------------------------------------------------------------------
# Serialisation
# ---------------------------------------------------------------------------


def _enum_or_none(member: Enum | None) -> str | None:
    """Return the JSON value of an optional enum member."""
    return None if member is None else str(member.value)


def _serialize_appearance(look: AppearanceSettings) -> dict[str, object]:
    """Serialise the ``appearance`` section."""
    payload: dict[str, object] = {
        "gtk_theme": look.gtk_theme,
        "icon_theme": look.icon_theme,
        "cursor_theme": look.cursor_theme,
        "shell_theme": look.shell_theme,
        "color_scheme": _enum_or_none(look.color_scheme),
        "accent_color": look.accent_color,
        "wallpaper": {
            "uri": look.wallpaper.uri,
            "uri_dark": look.wallpaper.uri_dark,
            "options": look.wallpaper.options,
        },
        "fonts": {
            "interface": look.fonts.interface,
            "document": look.fonts.document,
            "monospace": look.fonts.monospace,
            "titlebar": look.fonts.titlebar,
        },
    }
    if look.blur.has_any():
        payload["blur"] = {
            "panel_blur": look.blur.panel_blur,
            "panel_sigma": look.blur.panel_sigma,
            "panel_brightness": look.blur.panel_brightness,
            "dock_blur": look.blur.dock_blur,
            "dock_sigma": look.blur.dock_sigma,
        }
    return payload


def _serialize_layout(layout: LayoutSettings) -> dict[str, object]:
    """Serialise the ``layout`` section."""
    dock = layout.dock
    dock_payload: dict[str, object] = {
        "position": _enum_or_none(dock.position),
        "icon_size": dock.icon_size,
        "extend_height": dock.extend_height,
        "fixed": dock.fixed,
        "autohide": dock.autohide,
    }
    if dock.click_action is not None:
        dock_payload["click_action"] = _enum_or_none(dock.click_action)
    if dock.transparency_mode is not None:
        dock_payload["transparency_mode"] = _enum_or_none(
            dock.transparency_mode
        )
    if dock.background_opacity is not None:
        dock_payload["background_opacity"] = dock.background_opacity
    return {
        "button_layout": layout.button_layout,
        "dock": dock_payload,
    }


def serialize_profile(profile: ThemeProfile) -> dict[str, object]:
    """Convert a profile into the JSON structure of ``manifest.json``.

    Args:
        profile: The profile to serialise.

    Returns:
        A JSON-serialisable dictionary in canonical field order.
    """
    payload: dict[str, object] = {
        "schema_version": profile.schema_version,
        "id": profile.profile_id,
        "name": profile.name,
        "description": profile.description,
        "author": profile.author,
        "version": profile.version,
        "locked": profile.locked,
        "strict_restore": profile.strict_restore,
        "created_at": profile.created_at,
        "updated_at": profile.updated_at,
        "appearance": _serialize_appearance(profile.appearance),
        "layout": _serialize_layout(profile.layout),
        "gtk4": {
            "mode": profile.gtk4.mode.value,
            "source_dir": profile.gtk4.source_dir,
            "entries": list(profile.gtk4.entries),
        },
        "extensions": list(profile.extensions),
    }
    serialized_ext = serialize_extension_settings(profile.extension_settings)
    if serialized_ext:
        payload["extension_settings"] = serialized_ext
    return payload


def validate_profile(profile: ThemeProfile) -> ValidationResult:
    """Validate an in-memory profile by round-tripping it through JSON.

    Args:
        profile: The profile to check.

    Returns:
        The validation result of its serialised form.
    """
    _, result = parse_manifest(serialize_profile(profile), profile.profile_id)
    return result
