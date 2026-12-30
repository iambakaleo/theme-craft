"""Strongly typed data models (dataclasses + enums) for Theme Craft."""

from theme_craft.models.desktop import (
    CrashLogEntry,
    DesktopIntegrationReport,
    DesktopIntegrationStatus,
)
from theme_craft.models.enums import (
    ActionKind,
    ColorScheme,
    DockPosition,
    ExtensionRole,
    Gtk4EntryKind,
    Gtk4Mode,
    OutputFormat,
    SettingBackend,
    Severity,
    StoreSource,
    ThemeComponent,
    ValueType,
)
from theme_craft.models.extension import ExtensionStatus, ManagedExtension
from theme_craft.models.options import ALL_COMPONENTS, SwitchOptions
from theme_craft.models.packaging import (
    ExportReport,
    ImportInspectionReport,
    ImportReport,
)
from theme_craft.models.profile import Gtk4Assets, ProfileSummary, ThemeProfile
from theme_craft.models.results import (
    PlannedAction,
    SwitchPlan,
    SwitchReport,
    ValidationIssue,
    ValidationResult,
)
from theme_craft.models.settings import (
    AppearanceSettings,
    DockSettings,
    FontSettings,
    LayoutSettings,
    SettingKey,
    SettingValue,
    WallpaperSettings,
)
from theme_craft.models.state import (
    AppState,
    DeleteReport,
    Gtk4Entry,
    NativeBaseline,
    RollbackSnapshot,
    StatusReport,
)
from theme_craft.models.store import (
    AppSettings,
    PreparedStoreInstall,
    StoreItem,
)

__all__ = [
    "ALL_COMPONENTS",
    "ActionKind",
    "AppSettings",
    "AppState",
    "AppearanceSettings",
    "ColorScheme",
    "CrashLogEntry",
    "DeleteReport",
    "DesktopIntegrationReport",
    "DesktopIntegrationStatus",
    "DockPosition",
    "DockSettings",
    "ExportReport",
    "ExtensionRole",
    "ExtensionStatus",
    "FontSettings",
    "Gtk4Assets",
    "Gtk4Entry",
    "Gtk4EntryKind",
    "Gtk4Mode",
    "ImportInspectionReport",
    "ImportReport",
    "LayoutSettings",
    "ManagedExtension",
    "NativeBaseline",
    "OutputFormat",
    "PlannedAction",
    "PreparedStoreInstall",
    "ProfileSummary",
    "RollbackSnapshot",
    "SettingBackend",
    "SettingKey",
    "SettingValue",
    "Severity",
    "StatusReport",
    "StoreItem",
    "StoreSource",
    "SwitchOptions",
    "SwitchPlan",
    "SwitchReport",
    "ThemeComponent",
    "ThemeProfile",
    "ValidationIssue",
    "ValidationResult",
    "ValueType",
    "WallpaperSettings",
]
