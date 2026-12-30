"""Models for the TranslucentTB-style layered visual tweaker."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from theme_craft.models.settings import SettingValue


@dataclass(frozen=True, slots=True)
class TweakBatchWrite:
    """One atomic ``dconf load`` batch grouped by shared directory prefix.

    Attributes:
        dconf_dir: Shared trailing-slash dconf directory prefix.
        entries: Ordered ``(key_id, value)`` pairs written in this batch.
    """

    dconf_dir: str
    entries: tuple[tuple[str, SettingValue], ...]


@dataclass(frozen=True, slots=True)
class TweakOverrideState:
    """Persisted content of ``tweak_overrides.json``.

    Attributes:
        base_profile_id: Active profile ID when tweaking started (if any).
        base_values: Pre-tweak values (``None`` means unset in dconf).
        overrides: Active uncommitted ``key_id -> value`` tweak overrides.
        updated_at: ISO-8601 UTC timestamp of the last tweak update.
    """

    base_profile_id: str | None = None
    base_values: Mapping[str, SettingValue | None] = field(
        default_factory=dict
    )
    overrides: Mapping[str, SettingValue] = field(default_factory=dict)
    updated_at: str = ""

    @property
    def is_dirty(self) -> bool:
        """Return ``True`` when uncommitted tweak overrides are active."""
        return bool(self.overrides)


@dataclass(frozen=True, slots=True)
class TweakStateReport:
    """Read-only snapshot of live tweakable values and dirty override state.

    Attributes:
        active_profile_id: Currently active profile ID, if any.
        active_profile_locked: Whether the active profile is locked.
        can_commit_to_active: Whether ``commit_tweaks_to_active`` is allowed.
        is_dirty: Whether uncommitted overrides exist in the override layer.
        base_profile_id: Baseline profile ID recorded in the override layer.
        current_values: Effective live ``key_id -> value`` for tweak keys.
        base_values: Recorded pre-tweak ``key_id -> value`` mapping.
        overrides: Active uncommitted ``key_id -> value`` overrides.
        blur_installed: Whether ``blur-my-shell@aunetx`` is installed.
        blur_enabled: Whether ``blur-my-shell@aunetx`` is currently enabled.
        blur_pending: Whether ``blur-my-shell@aunetx`` is pending re-login.
        dock_installed: Whether ``ubuntu-dock`` or ``dash-to-dock`` exists.
        warnings: Non-fatal diagnostic hints.
    """

    active_profile_id: str | None
    active_profile_locked: bool
    can_commit_to_active: bool
    is_dirty: bool
    base_profile_id: str | None
    current_values: Mapping[str, SettingValue | None]
    base_values: Mapping[str, SettingValue | None]
    overrides: Mapping[str, SettingValue]
    blur_installed: bool
    blur_enabled: bool
    blur_pending: bool = False
    dock_installed: bool = False
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class TweakApplyReport:
    """Outcome of applying tweak key updates or a TranslucentTB preset.

    Attributes:
        dry_run: Whether executed in zero-side-effect preview mode.
        preset: Preset identifier when triggered by a preset, else ``None``.
        batches: Atomic same-directory ``dconf`` batches planned/executed.
        state: Resulting override layer state.
        warnings: Compatibility hints (for example missing ``blur-my-shell``).
    """

    dry_run: bool
    preset: str | None
    batches: tuple[TweakBatchWrite, ...]
    state: TweakOverrideState
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class TweakDiscardReport:
    """Outcome of discarding uncommitted tweaks and restoring base values.

    Attributes:
        dry_run: Whether executed in preview mode.
        restored_batches: Atomic ``dconf`` batches restoring prior values.
        reset_keys: Key IDs reset to unset/default state.
    """

    dry_run: bool
    restored_batches: tuple[TweakBatchWrite, ...] = ()
    reset_keys: tuple[str, ...] = ()
