"""GNOME Shell extension models."""

from __future__ import annotations

from dataclasses import dataclass

from theme_craft.models.enums import ExtensionRole


@dataclass(frozen=True, slots=True)
class ManagedExtension:
    """An extension inside the managed pool that Theme Craft may toggle.

    Attributes:
        uuid: Extension UUID, e.g. ``dash-to-dock@micxgx.gmail.com``.
        display_name: Human-readable name.
        role: What the extension contributes to a theme.
    """

    uuid: str
    display_name: str
    role: ExtensionRole


@dataclass(frozen=True, slots=True)
class ExtensionStatus:
    """Observed state of one extension on the system."""

    uuid: str
    installed: bool
    enabled: bool
    managed: bool
