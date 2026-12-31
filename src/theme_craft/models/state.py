"""Persistent application state, snapshots and baseline models."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from theme_craft.models.enums import Gtk4EntryKind
from theme_craft.models.extension import ExtensionStatus
from theme_craft.models.profile import ExtensionSettingsMap
from theme_craft.models.settings import SettingValue


@dataclass(frozen=True, slots=True)
class Gtk4Entry:
    """A filesystem entry that Theme Craft created in ``gtk-4.0``.

    Attributes:
        name: Entry name relative to ``~/.config/gtk-4.0``.
        kind: Symlink, copied file or copied directory.
        link_target: Absolute symlink target (symlinks only).
        sha256: Content hash (copied files only).
    """

    name: str
    kind: Gtk4EntryKind
    link_target: str | None = None
    sha256: str | None = None


@dataclass(frozen=True, slots=True)
class RollbackSnapshot:
    """Everything needed to undo one switch.

    Attributes:
        snapshot_id: Unique id of the snapshot.
        created_at: ISO-8601 UTC timestamp.
        previous_profile_id: Active profile before the switch.
        settings: Key id to value; ``None`` means "unset, reset on undo".
        enabled_managed_extensions: Managed extensions enabled before, or
            ``None`` when the switch did not touch extensions.
        gtk4_entries: Managed GTK4 entries present before.
        extension_settings: Captured managed-extension dconf subtrees prior
            to the switch, or ``None`` if extension settings were not touched.
    """

    snapshot_id: str
    created_at: str
    previous_profile_id: str | None
    settings: Mapping[str, SettingValue | None]
    enabled_managed_extensions: frozenset[str] | None = None
    gtk4_entries: tuple[Gtk4Entry, ...] = ()
    extension_settings: ExtensionSettingsMap | None = None


@dataclass(frozen=True, slots=True)
class NativeBaseline:
    """The captured, locked appearance of the stock Ubuntu desktop."""

    captured_at: str
    shell_version: str | None
    settings: Mapping[str, SettingValue | None]
    enabled_managed_extensions: frozenset[str]
    extension_settings: ExtensionSettingsMap = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class AppState:
    """Content of ``state.json``."""

    schema_version: int = 1
    active_profile_id: str | None = None
    last_switch_at: str | None = None


@dataclass(frozen=True, slots=True)
class StatusReport:
    """Aggregated status shown by ``theme-craft status``."""

    active_profile_id: str | None
    last_switch_at: str | None
    shell_version: str | None
    baseline_captured_at: str | None
    snapshot_available: bool
    extensions: tuple[ExtensionStatus, ...] = ()
    gtk4_entries: tuple[Gtk4Entry, ...] = ()
    warnings: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True, slots=True)
class DeleteReport:
    """Outcome of deleting a profile."""

    profile_id: str
    reverted_to_native: bool
