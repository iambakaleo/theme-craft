"""Central constants: path names, key whitelist, managed pool, red lines.

This is a leaf module. It may import only ``theme_craft.models`` and
``theme_craft.errors`` so that every other layer can depend on it.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from types import MappingProxyType

from theme_craft.errors import SafetyViolationError
from theme_craft.models.enums import (
    ExtensionRole,
    ExtensionSlot,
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
MANAGED_INSTALLS_FILE_NAME = "managed_installs.json"
TWEAK_OVERRIDES_FILE_NAME = "tweak_overrides.json"
TXN_DIR_NAME = "txn"
LOCK_FILE_NAME = "lock"
GTK4_CONFIG_DIR_NAME = "gtk-4.0"
GTK4_DIR_ENV_VAR = "THEME_CRAFT_GTK4_DIR"
ALLOW_ISOLATED_EXTENSIONS_ENV_VAR = "THEME_CRAFT_ALLOW_ISOLATED_EXTENSIONS"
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
EXTENSION_SETTINGS_SECTION_PATTERN = re.compile(
    r"[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*"
)
EXTENSION_SETTINGS_KEY_PATTERN = re.compile(r"[A-Za-z0-9_-]+")

MANIFEST_SCHEMA_VERSION = 1
SETTINGS_SCHEMA_VERSION = 1
CATALOG_SCHEMA_VERSION = 1
MANAGED_INSTALLS_SCHEMA_VERSION = 1
TWEAK_OVERRIDES_SCHEMA_VERSION = 1
MAX_MANIFEST_BYTES = 256 * 1024
MAX_EXTENSION_SETTINGS_KEYS_PER_EXT = 500
MAX_EXTENSION_SETTINGS_BYTES = 256 * 1024
MAX_SETTINGS_BYTES = 64 * 1024
MAX_CATALOG_BYTES = 1024 * 1024
MAX_STATE_BYTES = 1024 * 1024
MAX_ARCHIVE_ENTRIES = 512
MAX_ARCHIVE_SINGLE_FILE_BYTES = 32 * 1024 * 1024
MAX_ARCHIVE_TOTAL_BYTES = 64 * 1024 * 1024
MAX_STORE_DOWNLOAD_BYTES = 64 * 1024 * 1024
MAX_EXTENSION_INFO_BYTES = 256 * 1024
MAX_EXTENSION_ZIP_BYTES = 16 * 1024 * 1024
MAX_EXTENSION_SINGLE_FILE_BYTES = 16 * 1024 * 1024
MAX_EXTENSION_TOTAL_BYTES = 32 * 1024 * 1024
EXTENSIONS_ORG_BASE_URL = "https://extensions.gnome.org"
STORE_STREAM_CHUNK_SIZE = 64 * 1024
STORE_TIMEOUT_SECONDS = 15.0
MAX_ARCHIVE_COMPRESSION_RATIO = 100.0
COMMAND_TIMEOUT_SECONDS = 10.0
MAX_CRASH_LOG_FILES = 5
MAX_CRASH_LOG_BYTES = 32 * 1024

MIN_OPACITY = 0.0
MAX_OPACITY = 1.0
MIN_BLUR_SIGMA = 0
MAX_BLUR_SIGMA = 100

# ---------------------------------------------------------------------------
# Appearance key whitelist
# ---------------------------------------------------------------------------

_INTERFACE = "org.gnome.desktop.interface"
_BACKGROUND = "org.gnome.desktop.background"
_WM_PREFERENCES = "org.gnome.desktop.wm.preferences"
_SHELL = "org.gnome.shell"
SHELL_DISABLED_EXTENSIONS_DCONF_PATH = "/org/gnome/shell/disabled-extensions"
USER_THEME_DCONF_DIR = "/org/gnome/shell/extensions/user-theme/"
DOCK_DCONF_DIR = "/org/gnome/shell/extensions/dash-to-dock/"
BLUR_MY_SHELL_DCONF_DIR = "/org/gnome/shell/extensions/blur-my-shell/"
BLUR_PANEL_DCONF_DIR = f"{BLUR_MY_SHELL_DCONF_DIR}panel/"
BLUR_DOCK_DCONF_DIR = f"{BLUR_MY_SHELL_DCONF_DIR}dash-to-dock/"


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
    _dconf_key("dock.click-action", _C.LAYOUT, DOCK_DCONF_DIR, "click-action"),
    _dconf_key(
        "dock.transparency-mode",
        _C.LAYOUT,
        DOCK_DCONF_DIR,
        "transparency-mode",
    ),
    _dconf_key(
        "dock.background-opacity",
        _C.LAYOUT,
        DOCK_DCONF_DIR,
        "background-opacity",
        ValueType.DOUBLE,
    ),
    _dconf_key(
        "blur.panel-blur",
        _C.THEME,
        BLUR_PANEL_DCONF_DIR,
        "blur",
        ValueType.BOOLEAN,
    ),
    _dconf_key(
        "blur.panel-sigma",
        _C.THEME,
        BLUR_PANEL_DCONF_DIR,
        "sigma",
        ValueType.INT,
    ),
    _dconf_key(
        "blur.panel-brightness",
        _C.THEME,
        BLUR_PANEL_DCONF_DIR,
        "brightness",
        ValueType.DOUBLE,
    ),
    _dconf_key(
        "blur.dock-blur",
        _C.THEME,
        BLUR_DOCK_DCONF_DIR,
        "blur",
        ValueType.BOOLEAN,
    ),
    _dconf_key(
        "blur.dock-sigma",
        _C.THEME,
        BLUR_DOCK_DCONF_DIR,
        "sigma",
        ValueType.INT,
    ),
)

APPEARANCE_KEYS_BY_ID: dict[str, SettingKey] = {
    key.key_id: key for key in APPEARANCE_KEYS
}

TWEAK_KEY_IDS: tuple[str, ...] = (
    "dock.dock-position",
    "dock.dash-max-icon-size",
    "dock.extend-height",
    "dock.dock-fixed",
    "dock.autohide",
    "dock.click-action",
    "dock.transparency-mode",
    "dock.background-opacity",
    "blur.panel-blur",
    "blur.panel-sigma",
    "blur.panel-brightness",
    "blur.dock-blur",
    "blur.dock-sigma",
)

TWEAK_KEYS: tuple[SettingKey, ...] = tuple(
    APPEARANCE_KEYS_BY_ID[key_id] for key_id in TWEAK_KEY_IDS
)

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
    BLUR_MY_SHELL_DCONF_DIR,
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
# Managed extension pool & mutual-exclusion slots
# ---------------------------------------------------------------------------

_R = ExtensionRole
_S = ExtensionSlot

BLUR_MY_SHELL_UUID = "blur-my-shell@aunetx"
UBUNTU_DOCK_UUID = "ubuntu-dock@ubuntu.com"
DASH_TO_DOCK_UUID = "dash-to-dock@micxgx.gmail.com"
DASH_TO_PANEL_UUID = "dash-to-panel@jderose9.github.io"
USER_THEME_UUID = "user-theme@gnome-shell-extensions.gcampax.github.com"

MANAGED_EXTENSIONS: tuple[ManagedExtension, ...] = (
    ManagedExtension(UBUNTU_DOCK_UUID, "Ubuntu Dock", _R.DOCK, _S.DOCK),
    ManagedExtension(DASH_TO_DOCK_UUID, "Dash to Dock", _R.DOCK, _S.DOCK),
    ManagedExtension(DASH_TO_PANEL_UUID, "Dash to Panel", _R.PANEL, _S.DOCK),
    ManagedExtension(
        "tilingshell@ferrarodomenico.com", "Tiling Shell", _R.TILING, _S.TILING
    ),
    ManagedExtension(USER_THEME_UUID, "User Themes", _R.SHELL_THEME, _S.THEME),
    ManagedExtension(BLUR_MY_SHELL_UUID, "Blur my Shell", _R.BLUR, _S.BLUR),
    ManagedExtension("arcmenu@arcmenu.com", "ArcMenu", _R.MENU, _S.MENU),
    ManagedExtension(
        "just-perfection-desktop@just-perfection",
        "Just Perfection",
        _R.TWEAKS,
        _S.PANEL,
    ),
    ManagedExtension(
        "rounded-window-corners@fxgn",
        "Rounded Window Corners Reborn",
        _R.EFFECTS,
        _S.CORNERS,
    ),
    ManagedExtension(
        "burn-my-windows@schneegans.github.com",
        "Burn My Windows",
        _R.EFFECTS,
        _S.EFFECTS,
    ),
    ManagedExtension(
        "compiz-windows-effect@hermes83.github.com",
        "Compiz Windows Effect",
        _R.EFFECTS,
        _S.EFFECTS,
    ),
    ManagedExtension("logomenu@aryan_k", "Logo Menu", _R.MENU, _S.MENU),
)

MANAGED_EXTENSION_UUIDS: frozenset[str] = frozenset(
    extension.uuid for extension in MANAGED_EXTENSIONS
)

MANAGED_EXTENSIONS_BY_UUID: dict[str, ManagedExtension] = {
    extension.uuid: extension for extension in MANAGED_EXTENSIONS
}

EXTENSION_SLOTS_BY_UUID: dict[str, ExtensionSlot] = {
    extension.uuid: extension.slot for extension in MANAGED_EXTENSIONS
}

_DOCK_KEY_TUPLE: tuple[SettingKey, ...] = tuple(
    key for key in APPEARANCE_KEYS if key.dconf_path.startswith(DOCK_DCONF_DIR)
)
_BLUR_KEY_TUPLE: tuple[SettingKey, ...] = tuple(
    key
    for key in APPEARANCE_KEYS
    if key.dconf_path.startswith(BLUR_MY_SHELL_DCONF_DIR)
)
_USER_THEME_KEY_TUPLE: tuple[SettingKey, ...] = (
    APPEARANCE_KEYS_BY_ID["user-theme.name"],
)

EXTENSION_SETTING_KEYS: dict[str, tuple[SettingKey, ...]] = {
    UBUNTU_DOCK_UUID: _DOCK_KEY_TUPLE,
    DASH_TO_DOCK_UUID: _DOCK_KEY_TUPLE,
    BLUR_MY_SHELL_UUID: _BLUR_KEY_TUPLE,
    USER_THEME_UUID: _USER_THEME_KEY_TUPLE,
}

# Shared dconf sibling map (ubuntu-dock and dash-to-dock read/write the same
# /org/gnome/shell/extensions/dash-to-dock/ directory).
SHARED_DCONF_EXTENSION_SIBLINGS: dict[str, frozenset[str]] = {
    UBUNTU_DOCK_UUID: frozenset({DASH_TO_DOCK_UUID}),
    DASH_TO_DOCK_UUID: frozenset({UBUNTU_DOCK_UUID}),
}

# Read-only whitelist mapping each managed extension UUID to its official
# GSettings/dconf subtree prefix.
MANAGED_EXTENSION_DCONF_DIRS: Mapping[str, str] = MappingProxyType(
    {
        UBUNTU_DOCK_UUID: DOCK_DCONF_DIR,
        DASH_TO_DOCK_UUID: DOCK_DCONF_DIR,
        DASH_TO_PANEL_UUID: "/org/gnome/shell/extensions/dash-to-panel/",
        "tilingshell@ferrarodomenico.com": (
            "/org/gnome/shell/extensions/tilingshell/"
        ),
        USER_THEME_UUID: USER_THEME_DCONF_DIR,
        BLUR_MY_SHELL_UUID: BLUR_MY_SHELL_DCONF_DIR,
        "arcmenu@arcmenu.com": "/org/gnome/shell/extensions/arcmenu/",
        "just-perfection-desktop@just-perfection": (
            "/org/gnome/shell/extensions/just-perfection/"
        ),
        "rounded-window-corners@fxgn": (
            "/org/gnome/shell/extensions/rounded-window-corners-reborn/"
        ),
        "burn-my-windows@schneegans.github.com": (
            "/org/gnome/shell/extensions/burn-my-windows/"
        ),
        "compiz-windows-effect@hermes83.github.com": (
            "/org/gnome/shell/extensions/compiz-windows-effect/"
        ),
        "logomenu@aryan_k": "/org/gnome/shell/extensions/logo-menu/",
    }
)

MANAGED_EXTENSION_DCONF_PREFIXES: frozenset[str] = frozenset(
    MANAGED_EXTENSION_DCONF_DIRS.values()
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


def extension_dconf_dir(uuid: str) -> str:
    """Return the whitelisted dconf subtree prefix for managed ``uuid``.

    Args:
        uuid: Managed extension UUID.

    Returns:
        Canonical dconf directory ending with ``/``.

    Raises:
        SafetyViolationError: If ``uuid`` is outside the managed pool or
            has no registered dconf prefix.
    """
    ensure_managed_extension(uuid)
    dconf_dir = MANAGED_EXTENSION_DCONF_DIRS.get(uuid)
    if dconf_dir is None:
        raise SafetyViolationError(f"扩展未注册 dconf 子树白名单：{uuid}")
    return ensure_extension_dconf_dir(dconf_dir)


def ensure_extension_dconf_dir(path: str) -> str:
    """Ensure ``path`` is a whitelisted managed-extension dconf prefix.

    Args:
        path: Candidate dconf directory path.

    Returns:
        The validated dconf directory path.

    Raises:
        SafetyViolationError: If ``path`` is not in the managed extension
            dconf whitelist or overlaps any forbidden prefix.
    """
    if path not in MANAGED_EXTENSION_DCONF_PREFIXES or path.startswith(
        FORBIDDEN_DCONF_PREFIXES
    ):
        raise SafetyViolationError(f"托管扩展 dconf 路径不在白名单中：{path}")
    return path


def deduplicate_extensions_by_slot(uuids: Iterable[str]) -> tuple[str, ...]:
    """Keep at most one managed extension per slot in canonical pool order.

    Used when snapshotting a live desktop so that capturing ``ubuntu-native``
    never fails even if the host session had two same-slot extensions active.

    Args:
        uuids: Candidate extension UUIDs observed on the desktop.

    Returns:
        Sorted tuple of managed extension UUIDs with unique slots.
    """
    present = frozenset(u for u in uuids if u in MANAGED_EXTENSION_UUIDS)
    chosen: list[str] = []
    used_slots: set[ExtensionSlot] = set()
    for ext in MANAGED_EXTENSIONS:
        if ext.uuid in present and ext.slot not in used_slots:
            used_slots.add(ext.slot)
            chosen.append(ext.uuid)
    return tuple(sorted(chosen))
