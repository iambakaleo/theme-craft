"""Mapping between typed profile settings and whitelisted key ids."""

from __future__ import annotations

import dataclasses
import math
from collections.abc import Mapping
from enum import Enum
from pathlib import Path
from typing import TypeVar

from theme_craft.core.constants import (
    APPEARANCE_KEYS,
    EMERGENCY_DISABLE_USER_EXTENSIONS_KEY,
    MAX_BLUR_SIGMA,
    MAX_OPACITY,
    MIN_BLUR_SIGMA,
    MIN_OPACITY,
)
from theme_craft.core.validation import (
    resolve_wallpaper_uri,
    validate_wallpaper_uri,
)
from theme_craft.models.enums import (
    ColorScheme,
    DockClickAction,
    DockPosition,
    DockTransparencyMode,
    ThemeComponent,
)
from theme_craft.models.profile import ThemeProfile
from theme_craft.models.settings import (
    AppearanceSettings,
    BlurSettings,
    DockSettings,
    FontSettings,
    LayoutSettings,
    SettingKey,
    SettingValue,
    WallpaperSettings,
)

_WALLPAPER_KEY_IDS = frozenset(
    {"background.picture-uri", "background.picture-uri-dark"}
)

EnumT = TypeVar("EnumT", bound=Enum)


def _enum_value(member: Enum | None) -> str | None:
    """Return the value of an enum member, or ``None``."""
    return None if member is None else str(member.value)


def profile_values(profile: ThemeProfile) -> dict[str, SettingValue | None]:
    """Flatten a profile into ``key_id -> value`` for every whitelisted key.

    Args:
        profile: The profile to flatten.

    Returns:
        A mapping covering every key in ``APPEARANCE_KEYS``; ``None``
        means the profile does not set that key.
    """
    look = profile.appearance
    blur = look.blur
    dock = profile.layout.dock
    return {
        "interface.gtk-theme": look.gtk_theme,
        "interface.color-scheme": _enum_value(look.color_scheme),
        "interface.accent-color": look.accent_color,
        "user-theme.name": look.shell_theme,
        "interface.icon-theme": look.icon_theme,
        "interface.cursor-theme": look.cursor_theme,
        "interface.font-name": look.fonts.interface,
        "interface.document-font-name": look.fonts.document,
        "interface.monospace-font-name": look.fonts.monospace,
        "wm.titlebar-font": look.fonts.titlebar,
        "background.picture-uri": look.wallpaper.uri,
        "background.picture-uri-dark": look.wallpaper.uri_dark,
        "background.picture-options": look.wallpaper.options,
        "wm.button-layout": profile.layout.button_layout,
        "dock.dock-position": _enum_value(dock.position),
        "dock.dash-max-icon-size": dock.icon_size,
        "dock.extend-height": dock.extend_height,
        "dock.dock-fixed": dock.fixed,
        "dock.autohide": dock.autohide,
        "dock.click-action": _enum_value(dock.click_action),
        "dock.transparency-mode": _enum_value(dock.transparency_mode),
        "dock.background-opacity": dock.background_opacity,
        "blur.panel-blur": blur.panel_blur,
        "blur.panel-sigma": blur.panel_sigma,
        "blur.panel-brightness": blur.panel_brightness,
        "blur.dock-blur": blur.dock_blur,
        "blur.dock-sigma": blur.dock_sigma,
    }


def _text(
    values: Mapping[str, SettingValue | None], key_id: str
) -> str | None:
    """Return a string value or ``None``."""
    value = values.get(key_id)
    return value if isinstance(value, str) else None


def _flag(
    values: Mapping[str, SettingValue | None], key_id: str
) -> bool | None:
    """Return a boolean value or ``None``."""
    value = values.get(key_id)
    return value if isinstance(value, bool) else None


def _number(
    values: Mapping[str, SettingValue | None],
    key_id: str,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int | None:
    """Return an in-range integer (but not boolean) value or ``None``."""
    value = values.get(key_id)
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if minimum is not None and value < minimum:
        return None
    if maximum is not None and value > maximum:
        return None
    return value


def _decimal(
    values: Mapping[str, SettingValue | None],
    key_id: str,
    *,
    minimum: float = MIN_OPACITY,
    maximum: float = MAX_OPACITY,
) -> float | None:
    """Return an in-range finite float value or ``None``."""
    value = values.get(key_id)
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    numeric = float(value)
    if not math.isfinite(numeric) or not minimum <= numeric <= maximum:
        return None
    return numeric


def _member(enum_type: type[EnumT], value: str | None) -> EnumT | None:
    """Convert ``value`` to ``enum_type`` or return ``None`` if unknown."""
    try:
        return None if value is None else enum_type(value)
    except ValueError:
        return None


def appearance_from_values(
    values: Mapping[str, SettingValue | None],
) -> AppearanceSettings:
    """Build typed appearance settings from raw key values.

    Args:
        values: Mapping of key id to value, e.g. read from the system.

    Returns:
        The typed appearance settings.
    """
    return AppearanceSettings(
        gtk_theme=_text(values, "interface.gtk-theme"),
        icon_theme=_text(values, "interface.icon-theme"),
        cursor_theme=_text(values, "interface.cursor-theme"),
        shell_theme=_text(values, "user-theme.name"),
        color_scheme=_member(
            ColorScheme, _text(values, "interface.color-scheme")
        ),
        accent_color=_text(values, "interface.accent-color"),
        wallpaper=WallpaperSettings(
            uri=_text(values, "background.picture-uri"),
            uri_dark=_text(values, "background.picture-uri-dark"),
            options=_text(values, "background.picture-options"),
        ),
        fonts=FontSettings(
            interface=_text(values, "interface.font-name"),
            document=_text(values, "interface.document-font-name"),
            monospace=_text(values, "interface.monospace-font-name"),
            titlebar=_text(values, "wm.titlebar-font"),
        ),
        blur=BlurSettings(
            panel_blur=_flag(values, "blur.panel-blur"),
            panel_sigma=_number(
                values,
                "blur.panel-sigma",
                minimum=MIN_BLUR_SIGMA,
                maximum=MAX_BLUR_SIGMA,
            ),
            panel_brightness=_decimal(values, "blur.panel-brightness"),
            dock_blur=_flag(values, "blur.dock-blur"),
            dock_sigma=_number(
                values,
                "blur.dock-sigma",
                minimum=MIN_BLUR_SIGMA,
                maximum=MAX_BLUR_SIGMA,
            ),
        ),
    )


def layout_from_values(
    values: Mapping[str, SettingValue | None],
) -> LayoutSettings:
    """Build typed layout settings from raw key values.

    Args:
        values: Mapping of key id to value.

    Returns:
        The typed layout settings.
    """
    return LayoutSettings(
        button_layout=_text(values, "wm.button-layout"),
        dock=DockSettings(
            position=_member(
                DockPosition, _text(values, "dock.dock-position")
            ),
            icon_size=_number(
                values, "dock.dash-max-icon-size", minimum=8, maximum=256
            ),
            extend_height=_flag(values, "dock.extend-height"),
            fixed=_flag(values, "dock.dock-fixed"),
            autohide=_flag(values, "dock.autohide"),
            click_action=_member(
                DockClickAction, _text(values, "dock.click-action")
            ),
            transparency_mode=_member(
                DockTransparencyMode,
                _text(values, "dock.transparency-mode"),
            ),
            background_opacity=_decimal(values, "dock.background-opacity"),
        ),
    )


def drop_invalid_wallpaper(look: AppearanceSettings) -> AppearanceSettings:
    """Drop wallpaper values that the manifest schema would reject.

    Values read from the live system (e.g. a ``resource://`` URI) are
    not always representable in a manifest; such values become ``None``.

    Args:
        look: Appearance settings built from system values.

    Returns:
        A copy whose wallpaper URIs all pass validation.
    """
    wallpaper = look.wallpaper
    return dataclasses.replace(
        look,
        wallpaper=dataclasses.replace(
            wallpaper,
            uri=_valid_uri_or_none(wallpaper.uri),
            uri_dark=_valid_uri_or_none(wallpaper.uri_dark),
        ),
    )


def _valid_uri_or_none(value: str | None) -> str | None:
    """Return ``value`` if it passes wallpaper validation, else ``None``."""
    if value is None or not validate_wallpaper_uri(value, "uri").is_valid:
        return None
    return value


def desired_settings(
    profile: ThemeProfile,
    components: frozenset[ThemeComponent],
    profile_dir: Path,
) -> dict[str, SettingValue | None]:
    """Compute the keys a switch should write for the chosen components.

    Args:
        profile: Target profile.
        components: Components selected by the user.
        profile_dir: Directory of the profile (for relative wallpapers).

    Returns:
        ``key_id -> value``; a ``None`` value means "reset the key" and
        only occurs when ``profile.strict_restore`` is set.
    """
    values = profile_values(profile)
    desired: dict[str, SettingValue | None] = {}
    for key in APPEARANCE_KEYS:
        if key.component not in components:
            continue
        value = values[key.key_id]
        if value is None and not profile.strict_restore:
            continue
        if isinstance(value, str) and key.key_id in _WALLPAPER_KEY_IDS:
            value = resolve_wallpaper_uri(value, profile_dir)
        desired[key.key_id] = value
    return desired


def emergency_disable_extensions_setting(
    *, disabled: bool = True
) -> tuple[SettingKey, bool]:
    """Return the whitelisted GNOME Shell user-extensions fuse key and value.

    Args:
        disabled: ``True`` to disable all GNOME Shell user extensions.

    Returns:
        Tuple of ``(EMERGENCY_DISABLE_USER_EXTENSIONS_KEY, disabled)``.
    """
    return (EMERGENCY_DISABLE_USER_EXTENSIONS_KEY, bool(disabled))
