"""Typed appearance and layout settings carried by a theme profile."""

from __future__ import annotations

from dataclasses import dataclass, field

from theme_craft.models.enums import (
    ColorScheme,
    DockPosition,
    SettingBackend,
    ThemeComponent,
    ValueType,
)

SettingValue = str | bool | int | float
"""A decoded GVariant value of a whitelisted appearance key."""


@dataclass(frozen=True, slots=True)
class SettingKey:
    """One whitelisted appearance key.

    The registry of allowed keys lives in ``theme_craft.core.constants``.

    Attributes:
        key_id: Stable identifier such as ``interface.gtk-theme``.
        component: Component the key belongs to (used by ``--only``).
        backend: Whether the key is accessed via gsettings or dconf.
        value_type: GVariant type of the value.
        schema: The gsettings schema (``None`` for dconf-only keys).
        key: The gsettings key name / last dconf path segment.
        dconf_path: Full dconf path, used for red-line checks.
    """

    key_id: str
    component: ThemeComponent
    backend: SettingBackend
    value_type: ValueType
    schema: str | None
    key: str
    dconf_path: str


@dataclass(frozen=True, slots=True)
class WallpaperSettings:
    """Desktop background settings (``None`` means "leave unchanged")."""

    uri: str | None = None
    uri_dark: str | None = None
    options: str | None = None


@dataclass(frozen=True, slots=True)
class FontSettings:
    """Font settings (``None`` means "leave unchanged")."""

    interface: str | None = None
    document: str | None = None
    monospace: str | None = None
    titlebar: str | None = None


@dataclass(frozen=True, slots=True)
class AppearanceSettings:
    """Themes, colours, wallpaper and fonts of a profile."""

    gtk_theme: str | None = None
    icon_theme: str | None = None
    cursor_theme: str | None = None
    shell_theme: str | None = None
    color_scheme: ColorScheme | None = None
    accent_color: str | None = None
    wallpaper: WallpaperSettings = field(default_factory=WallpaperSettings)
    fonts: FontSettings = field(default_factory=FontSettings)


@dataclass(frozen=True, slots=True)
class DockSettings:
    """Dock (dash-to-dock / ubuntu-dock) layout settings."""

    position: DockPosition | None = None
    icon_size: int | None = None
    extend_height: bool | None = None
    fixed: bool | None = None
    autohide: bool | None = None


@dataclass(frozen=True, slots=True)
class LayoutSettings:
    """Window button layout and dock settings."""

    button_layout: str | None = None
    dock: DockSettings = field(default_factory=DockSettings)
