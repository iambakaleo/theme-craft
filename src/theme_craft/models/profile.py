"""Theme profile models."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from theme_craft.models.enums import Gtk4Mode
from theme_craft.models.settings import AppearanceSettings, LayoutSettings

DEFAULT_GTK4_ENTRIES: tuple[str, ...] = ("gtk.css", "gtk-dark.css", "assets")
ExtensionSettingsMap = Mapping[str, Mapping[str, Mapping[str, str]]]


@dataclass(frozen=True, slots=True)
class Gtk4Assets:
    """GTK4 assets that a profile deploys into ``~/.config/gtk-4.0``.

    Attributes:
        mode: Deployment mode (none, symlink or copy).
        source_dir: Directory relative to the profile directory.
        entries: Entry names inside ``source_dir`` to deploy.
    """

    mode: Gtk4Mode = Gtk4Mode.NONE
    source_dir: str = "gtk-4.0"
    entries: tuple[str, ...] = DEFAULT_GTK4_ENTRIES


@dataclass(frozen=True, slots=True)
class ThemeProfile:
    """A declarative, fully typed theme profile (``manifest.json``).

    Attributes:
        profile_id: Unique id, also the directory name.
        name: Display name.
        description: Free-form description.
        author: Author name.
        version: Profile version string.
        schema_version: Manifest schema version.
        locked: Whether the profile may not be modified or deleted.
        strict_restore: Reset whitelisted keys whose value is ``None``.
        created_at: ISO-8601 UTC creation timestamp.
        updated_at: ISO-8601 UTC update timestamp.
        appearance: Themes, colours, wallpaper and fonts.
        layout: Window buttons and dock layout.
        gtk4: GTK4 asset deployment.
        extensions: Managed extensions to enable for this profile.
        extension_settings: Pure-data dconf subtrees for managed extensions
            structured as ``{uuid: {relative_section: {key: gvariant}}}``.
    """

    profile_id: str
    name: str
    description: str = ""
    author: str = ""
    version: str = "1.0.0"
    schema_version: int = 1
    locked: bool = False
    strict_restore: bool = False
    created_at: str = ""
    updated_at: str = ""
    appearance: AppearanceSettings = field(default_factory=AppearanceSettings)
    layout: LayoutSettings = field(default_factory=LayoutSettings)
    gtk4: Gtk4Assets = field(default_factory=Gtk4Assets)
    extensions: tuple[str, ...] = ()
    extension_settings: ExtensionSettingsMap = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ProfileSummary:
    """A lightweight row used by ``list`` and the GUI profile list."""

    profile_id: str
    name: str
    locked: bool
    is_active: bool
    is_valid: bool
    problem: str | None = None
