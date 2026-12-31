"""Enumerations used across the Theme Craft data model."""

from __future__ import annotations

from enum import Enum


class ThemeComponent(str, Enum):
    """A user-selectable part of a theme profile (``--only`` values)."""

    THEME = "theme"
    ICONS = "icons"
    CURSOR = "cursor"
    WALLPAPER = "wallpaper"
    FONTS = "fonts"
    LAYOUT = "layout"
    EXTENSIONS = "extensions"

    @classmethod
    def parse_list(cls, text: str) -> frozenset[ThemeComponent]:
        """Parse a comma-separated component list such as ``theme,icons``.

        Args:
            text: Comma-separated component names.

        Returns:
            The set of parsed components.

        Raises:
            ValueError: If the list is empty or contains an unknown name.
        """
        names = [part.strip().lower() for part in text.split(",")]
        names = [name for name in names if name]
        if not names:
            raise ValueError("组件列表不能为空")
        valid = {member.value: member for member in cls}
        unknown = [name for name in names if name not in valid]
        if unknown:
            choices = ", ".join(valid)
            raise ValueError(f"未知组件 {unknown}；可选值：{choices}")
        return frozenset(valid[name] for name in names)


class ColorScheme(str, Enum):
    """Values of ``org.gnome.desktop.interface color-scheme``."""

    DEFAULT = "default"
    PREFER_DARK = "prefer-dark"
    PREFER_LIGHT = "prefer-light"


class DockPosition(str, Enum):
    """Values of the dash-to-dock / ubuntu-dock ``dock-position`` key."""

    LEFT = "LEFT"
    RIGHT = "RIGHT"
    BOTTOM = "BOTTOM"
    TOP = "TOP"


class SettingBackend(str, Enum):
    """How a setting is read and written."""

    GSETTINGS = "gsettings"
    DCONF = "dconf"


class ValueType(str, Enum):
    """GVariant value types supported for appearance keys."""

    STRING = "s"
    BOOLEAN = "b"
    INT = "i"
    UINT32 = "u"
    DOUBLE = "d"


class Gtk4Mode(str, Enum):
    """How GTK4 assets of a profile are deployed to ``~/.config``."""

    NONE = "none"
    SYMLINK = "symlink"
    COPY = "copy"


class Gtk4EntryKind(str, Enum):
    """Kind of filesystem entry created in ``~/.config/gtk-4.0``."""

    SYMLINK = "symlink"
    FILE = "file"
    DIRECTORY = "directory"


class ExtensionRole(str, Enum):
    """Purpose of a managed GNOME Shell extension."""

    DOCK = "dock"
    PANEL = "panel"
    SHELL_THEME = "shell-theme"
    BLUR = "blur"
    MENU = "menu"
    EFFECTS = "effects"
    TWEAKS = "tweaks"
    TILING = "tiling"


class ActionKind(str, Enum):
    """Kind of a step inside a switch plan."""

    CAPTURE_BASELINE = "capture-baseline"
    SAVE_SNAPSHOT = "save-snapshot"
    DISABLE_EXTENSION = "disable-extension"
    STAGE_GTK4 = "stage-gtk4"
    INSTALL_GTK4 = "install-gtk4"
    WRITE_SETTING = "write-setting"
    RESET_SETTING = "reset-setting"
    WRITE_EXTENSION_SETTINGS = "write-extension-settings"
    RESET_EXTENSION_SETTINGS = "reset-extension-settings"
    ENABLE_EXTENSION = "enable-extension"
    COMMIT_STATE = "commit-state"


class Severity(str, Enum):
    """Severity of a validation issue."""

    ERROR = "error"
    WARNING = "warning"


class OutputFormat(str, Enum):
    """Output format of the command-line interface."""

    TEXT = "text"
    JSON = "json"


class StoreSource(str, Enum):
    """Catalog source mode for the theme store."""

    BUILTIN = "builtin"
    REMOTE = "remote"


class ExtensionSlot(str, Enum):
    """Mutual-exclusion functional slot of a managed GNOME Shell extension."""

    DOCK = "dock"
    BLUR = "blur"
    CORNERS = "corners"
    MENU = "menu"
    THEME = "theme"
    PANEL = "panel"
    TILING = "tiling"
    EFFECTS = "effects"


class ExtensionOwnership(str, Enum):
    """Provenance of a managed extension on the local system."""

    NOT_INSTALLED = "not-installed"
    TOOL = "tool"
    SYSTEM_OR_USER = "system-or-user"


class ExtensionCleanMode(str, Enum):
    """Outcome mode when cleaning a managed extension."""

    UNINSTALL = "uninstall"
    DISABLE_AND_RESET = "disable-and-reset"
    NOOP = "noop"


class DockTransparencyMode(str, Enum):
    """Values of dash-to-dock ``transparency-mode``."""

    DEFAULT = "DEFAULT"
    FIXED = "FIXED"
    DYNAMIC = "DYNAMIC"
    ADAPTIVE = "ADAPTIVE"


class DockClickAction(str, Enum):
    """Values of ``/org/gnome/shell/extensions/dash-to-dock/click-action``."""

    SKIP = "skip"
    MINIMIZE = "minimize"
    LAUNCH = "launch"
    CYCLE_WINDOWS = "cycle-windows"
    MINIMIZE_OR_OVERVIEW = "minimize-or-overview"
    PREVIEWS = "previews"
    MINIMIZE_OR_PREVIEWS = "minimize-or-previews"
    FOCUS_OR_PREVIEWS = "focus-or-previews"
    FOCUS_MINIMIZE_OR_PREVIEWS = "focus-minimize-or-previews"
    FOCUS_OR_APPSPREAD = "focus-or-appspread"
    FOCUS_MINIMIZE_OR_APPSPREAD = "focus-minimize-or-appspread"
    QUIT = "quit"


class TweakPreset(str, Enum):
    """TranslucentTB-inspired visual and Ubuntu Dock pain-point presets."""

    NATIVE = "native"
    CLEAR = "clear"
    ACRYLIC = "acrylic"
    DYNAMIC = "dynamic"
    DOCK_MINIMIZE = "dock-minimize"
    DOCK_ISLAND = "dock-island"
    DOCK_AUTOHIDE = "dock-autohide"
