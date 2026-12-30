"""Central constants: path names, key whitelist, managed pool, red lines.

This is a leaf module. It may import only ``theme_craft.models`` and
``theme_craft.errors`` so that every other layer can depend on it.
"""

from __future__ import annotations

import re

from theme_craft.errors import SafetyViolationError
from theme_craft.models.enums import (
    ExtensionRole,
    SettingBackend,
    ThemeComponent,
    ValueType,
)
from theme_craft.models.extension import ManagedExtension
from theme_craft.models.settings import SettingKey

# ---------------------------------------------------------------------------
# Paths and identifiers
# ---------------------------------------------------------------------------

APP_DIR_NAME = "theme-craft"
PROFILES_DIR_NAME = "profiles"
MANIFEST_FILE_NAME = "manifest.json"
STATE_FILE_NAME = "state.json"
BASELINE_DIR_NAME = "baseline"
BASELINE_FILE_NAME = "native.json"
ROLLBACK_DIR_NAME = "rollback"
ROLLBACK_FILE_NAME = "last.json"
GTK4_MANIFEST_FILE_NAME = "gtk4-managed.json"
TXN_DIR_NAME = "txn"
LOCK_FILE_NAME = "lock"
GTK4_CONFIG_DIR_NAME = "gtk-4.0"
GTK4_DIR_ENV_VAR = "THEME_CRAFT_GTK4_DIR"
WALLPAPERS_DIR_NAME = "wallpapers"
PACKAGE_EXTENSION = ".utheme.zip"
SETTINGS_FILE_NAME = "settings.json"
CATALOG_INDEX_FILE_NAME = "index.json"
LOGS_DIR_NAME = "logs"

DESKTOP_APP_ID = "io.github.iambakaleo.ThemeCraft"
DESKTOP_FILE_NAME = f"{DESKTOP_APP_ID}.desktop"
DESKTOP_TEMPLATE_NAME = f"{DESKTOP_APP_ID}.desktop.in"
DESKTOP_ICON_FILE_NAME = f"{DESKTOP_APP_ID}.svg"
MIME_TYPE_NAME = "application/x-theme-craft-package"
MIME_PACKAGE_FILE_NAME = "theme-craft-mime.xml"

NATIVE_PROFILE_ID = "ubuntu-native"
NATIVE_PROFILE_NAME = "Ubuntu 原生"
LOCKED_PROFILE_IDS: frozenset[str] = frozenset({NATIVE_PROFILE_ID})

PROFILE_ID_PATTERN = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?")
EXTENSION_UUID_PATTERN = re.compile(
    r"[A-Za-z0-9][A-Za-z0-9._-]*@[A-Za-z0-9._-]+"
)
SHA256_HEX_PATTERN = re.compile(r"[0-9a-fA-F]{64}")

MANIFEST_SCHEMA_VERSION = 1
SETTINGS_SCHEMA_VERSION = 1
CATALOG_SCHEMA_VERSION = 1
MAX_MANIFEST_BYTES = 256 * 1024
MAX_SETTINGS_BYTES = 64 * 1024
MAX_CATALOG_BYTES = 1024 * 1024
MAX_STATE_BYTES = 1024 * 1024
MAX_ARCHIVE_ENTRIES = 512
MAX_ARCHIVE_SINGLE_FILE_BYTES = 32 * 1024 * 1024
MAX_ARCHIVE_TOTAL_BYTES = 64 * 1024 * 1024
MAX_STORE_DOWNLOAD_BYTES = 64 * 1024 * 1024
STORE_STREAM_CHUNK_SIZE = 64 * 1024
STORE_TIMEOUT_SECONDS = 15.0
MAX_ARCHIVE_COMPRESSION_RATIO = 100.0
COMMAND_TIMEOUT_SECONDS = 10.0
MAX_CRASH_LOG_FILES = 5
MAX_CRASH_LOG_BYTES = 32 * 1024

# ---------------------------------------------------------------------------
# Appearance key whitelist
# ---------------------------------------------------------------------------

_INTERFACE = "org.gnome.desktop.interface"
_BACKGROUND = "org.gnome.desktop.background"
_WM_PREFERENCES = "org.gnome.desktop.wm.preferences"
_SHELL = "org.gnome.shell"
USER_THEME_DCONF_DIR = "/org/gnome/shell/extensions/user-theme/"
DOCK_DCONF_DIR = "/org/gnome/shell/extensions/dash-to-dock/"


def _gsettings_key(
    key_id: str,
    component: ThemeComponent,
    schema: str,
    key: str,
    value_type: ValueType = ValueType.STRING,
) -> SettingKey:
    """Build a gsettings-backed key; the dconf path derives from schema."""
    dconf_path = "/" + schema.replace(".", "/") + "/" + key
    return SettingKey(
        key_id=key_id,
        component=component,
        backend=SettingBackend.GSETTINGS,
        value_type=value_type,
        schema=schema,
        key=key,
        dconf_path=dconf_path,
    )


def _dconf_key(
    key_id: str,
    component: ThemeComponent,
    directory: str,
    key: str,
    value_type: ValueType = ValueType.STRING,
) -> SettingKey:
    """Build a schema-less dconf key (used for extension settings)."""
    return SettingKey(
        key_id=key_id,
        component=component,
        backend=SettingBackend.DCONF,
        value_type=value_type,
        schema=None,
        key=key,
        dconf_path=directory + key,
    )


_C = ThemeComponent

APPEARANCE_KEYS: tuple[SettingKey, ...] = (
    _gsettings_key("interface.gtk-theme", _C.THEME, _INTERFACE, "gtk-theme"),
    _gsettings_key(
        "interface.color-scheme", _C.THEME, _INTERFACE, "color-scheme"
    ),
    _gsettings_key(
        "interface.accent-color", _C.THEME, _INTERFACE, "accent-color"
    ),
    _dconf_key("user-theme.name", _C.THEME, USER_THEME_DCONF_DIR, "name"),
    _gsettings_key("interface.icon-theme", _C.ICONS, _INTERFACE, "icon-theme"),
    _gsettings_key(
        "interface.cursor-theme", _C.CURSOR, _INTERFACE, "cursor-theme"
    ),
    _gsettings_key("interface.font-name", _C.FONTS, _INTERFACE, "font-name"),
    _gsettings_key(
        "interface.document-font-name",
        _C.FONTS,
        _INTERFACE,
        "document-font-name",
    ),
    _gsettings_key(
        "interface.monospace-font-name",
        _C.FONTS,
        _INTERFACE,
        "monospace-font-name",
    ),
    _gsettings_key(
        "wm.titlebar-font", _C.FONTS, _WM_PREFERENCES, "titlebar-font"
    ),
    _gsettings_key(
        "background.picture-uri", _C.WALLPAPER, _BACKGROUND, "picture-uri"
    ),
    _gsettings_key(
        "background.picture-uri-dark",
        _C.WALLPAPER,
        _BACKGROUND,
        "picture-uri-dark",
    ),
    _gsettings_key(
        "background.picture-options",
        _C.WALLPAPER,
        _BACKGROUND,
        "picture-options",
    ),
    _gsettings_key(
        "wm.button-layout", _C.LAYOUT, _WM_PREFERENCES, "button-layout"
    ),
    _dconf_key(
        "dock.dock-position", _C.LAYOUT, DOCK_DCONF_DIR, "dock-position"
    ),
    _dconf_key(
        "dock.dash-max-icon-size",
        _C.LAYOUT,
        DOCK_DCONF_DIR,
        "dash-max-icon-size",
        ValueType.INT,
    ),
    _dconf_key(
        "dock.extend-height",
        _C.LAYOUT,
        DOCK_DCONF_DIR,
        "extend-height",
        ValueType.BOOLEAN,
    ),
    _dconf_key(
        "dock.dock-fixed",
        _C.LAYOUT,
        DOCK_DCONF_DIR,
        "dock-fixed",
        ValueType.BOOLEAN,
    ),
    _dconf_key(
        "dock.autohide",
        _C.LAYOUT,
        DOCK_DCONF_DIR,
        "autohide",
        ValueType.BOOLEAN,
    ),
)

APPEARANCE_KEYS_BY_ID: dict[str, SettingKey] = {
    key.key_id: key for key in APPEARANCE_KEYS
}

# Controlled safe-mode emergency fuse key (never allowed in manifest.json).
EMERGENCY_DISABLE_USER_EXTENSIONS_KEY: SettingKey = _gsettings_key(
    "shell.disable-user-extensions",
    _C.EXTENSIONS,
    _SHELL,
    "disable-user-extensions",
    ValueType.BOOLEAN,
)

EMERGENCY_KEYS: tuple[SettingKey, ...] = (
    EMERGENCY_DISABLE_USER_EXTENSIONS_KEY,
)

ALLOWED_KEYS: tuple[SettingKey, ...] = APPEARANCE_KEYS + EMERGENCY_KEYS

ALLOWED_KEYS_BY_ID: dict[str, SettingKey] = {
    key.key_id: key for key in ALLOWED_KEYS
}

# dconf directories that contain only appearance data and may be archived
# with ``dconf dump``. ``/org/gnome/desktop/interface/`` is deliberately
# absent because it mixes appearance with scaling keys.
ARCHIVE_DCONF_PATHS: tuple[str, ...] = (
    USER_THEME_DCONF_DIR,
    "/org/gnome/desktop/background/",
    DOCK_DCONF_DIR,
)

# ---------------------------------------------------------------------------
# Safety red lines
# ---------------------------------------------------------------------------

FORBIDDEN_DCONF_PREFIXES: tuple[str, ...] = (
    "/org/gnome/desktop/input-sources/",
    "/org/gnome/desktop/wm/keybindings/",
    "/org/gnome/shell/keybindings/",
    "/org/gnome/settings-daemon/plugins/media-keys/",
    "/org/gnome/mutter/",
    "/org/gnome/desktop/peripherals/",
    "/system/proxy/",
    "/org/gnome/system/proxy/",
    "/org/gnome/nm-applet/",
    "/org/freedesktop/ibus/",
)

FORBIDDEN_KEYS: frozenset[str] = frozenset(
    {"text-scaling-factor", "scaling-factor", "cursor-size"}
)

FORBIDDEN_ENV_FILES: tuple[str, ...] = (
    "environment.d",
    ".profile",
    "/etc/environment",
)

SAFETY_RED_LINES: tuple[str, ...] = (
    "从不使用 sudo，也从不通过 shell 拼接命令（统一 shell=False）。",
    "只读写外观白名单键；分辨率、缩放、输入法、快捷键、网络与代理永不触碰。",
    "只开关托管扩展池内的扩展，池外的日常扩展保持原样。",
    "GTK4 资产只处理追踪清单中登记的文件，绝不删除用户自己的文件。",
    "从不写入 GTK_THEME 环境变量或 environment.d / .profile。",
    "manifest.json 是纯声明式配置，绝不执行其中的任何脚本。",
    "ubuntu-native 原生方案被锁定，不可删除或覆盖。",
)

# ---------------------------------------------------------------------------
# Managed extension pool
# ---------------------------------------------------------------------------

_R = ExtensionRole

MANAGED_EXTENSIONS: tuple[ManagedExtension, ...] = (
    ManagedExtension("ubuntu-dock@ubuntu.com", "Ubuntu Dock", _R.DOCK),
    ManagedExtension("dash-to-dock@micxgx.gmail.com", "Dash to Dock", _R.DOCK),
    ManagedExtension(
        "dash-to-panel@jderose9.github.io", "Dash to Panel", _R.PANEL
    ),
    ManagedExtension(
        "tilingshell@ferrarodomenico.com", "Tiling Shell", _R.TILING
    ),
    ManagedExtension(
        "user-theme@gnome-shell-extensions.gcampax.github.com",
        "User Themes",
        _R.SHELL_THEME,
    ),
    ManagedExtension("blur-my-shell@aunetx", "Blur my Shell", _R.BLUR),
    ManagedExtension("arcmenu@arcmenu.com", "ArcMenu", _R.MENU),
    ManagedExtension(
        "just-perfection-desktop@just-perfection",
        "Just Perfection",
        _R.TWEAKS,
    ),
    ManagedExtension(
        "rounded-window-corners@fxgn",
        "Rounded Window Corners Reborn",
        _R.EFFECTS,
    ),
    ManagedExtension(
        "burn-my-windows@schneegans.github.com",
        "Burn My Windows",
        _R.EFFECTS,
    ),
    ManagedExtension(
        "compiz-windows-effect@hermes83.github.com",
        "Compiz Windows Effect",
        _R.EFFECTS,
    ),
    ManagedExtension("logomenu@aryan_k", "Logo Menu", _R.MENU),
)

MANAGED_EXTENSION_UUIDS: frozenset[str] = frozenset(
    extension.uuid for extension in MANAGED_EXTENSIONS
)


# ---------------------------------------------------------------------------
# Guards
# ---------------------------------------------------------------------------


def ensure_key_allowed(key: SettingKey) -> None:
    """Ensure a key is whitelisted and does not cross a red line.

    Args:
        key: The key that is about to be read or written.

    Raises:
        SafetyViolationError: If the key is not allowed.
    """
    if ALLOWED_KEYS_BY_ID.get(key.key_id) != key:
        raise SafetyViolationError(f"键不在外观白名单中：{key.dconf_path}")
    if key.key in FORBIDDEN_KEYS:
        raise SafetyViolationError(f"禁止触碰的键：{key.dconf_path}")
    if key.dconf_path.startswith(FORBIDDEN_DCONF_PREFIXES):
        raise SafetyViolationError(f"禁止触碰的路径：{key.dconf_path}")


def ensure_archive_path_allowed(path: str) -> None:
    """Ensure ``path`` may be dumped with ``dconf dump``.

    Args:
        path: A dconf directory path.

    Raises:
        SafetyViolationError: If the path is not an archive path.
    """
    if path not in ARCHIVE_DCONF_PATHS:
        raise SafetyViolationError(f"dconf 路径不在归档白名单中：{path}")


def ensure_extension_uuid(uuid: str) -> str:
    """Validate the syntax of an extension UUID.

    Args:
        uuid: The UUID to check.

    Returns:
        The same UUID, for convenient chaining.

    Raises:
        SafetyViolationError: If the UUID is malformed.
    """
    if not EXTENSION_UUID_PATTERN.fullmatch(uuid):
        raise SafetyViolationError(f"非法扩展 UUID：{uuid!r}")
    return uuid


def ensure_managed_extension(uuid: str) -> str:
    """Ensure ``uuid`` belongs to the managed extension pool.

    Args:
        uuid: The UUID to check.

    Returns:
        The same UUID.

    Raises:
        SafetyViolationError: If the extension is outside the pool.
    """
    ensure_extension_uuid(uuid)
    if uuid not in MANAGED_EXTENSION_UUIDS:
        raise SafetyViolationError(f"扩展不在托管池中，拒绝操作：{uuid}")
    return uuid
