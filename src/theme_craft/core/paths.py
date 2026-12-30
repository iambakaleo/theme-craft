"""Resolution of every filesystem location used by Theme Craft."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from theme_craft.core.constants import (
    APP_DIR_NAME,
    BASELINE_DIR_NAME,
    BASELINE_FILE_NAME,
    GTK4_CONFIG_DIR_NAME,
    GTK4_DIR_ENV_VAR,
    GTK4_MANIFEST_FILE_NAME,
    LOCK_FILE_NAME,
    LOGS_DIR_NAME,
    MANAGED_INSTALLS_FILE_NAME,
    PROFILES_DIR_NAME,
    ROLLBACK_DIR_NAME,
    ROLLBACK_FILE_NAME,
    SETTINGS_FILE_NAME,
    STATE_FILE_NAME,
    TWEAK_OVERRIDES_FILE_NAME,
    TXN_DIR_NAME,
)


def _xdg_dir(
    env: Mapping[str, str], variable: str, home: Path, fallback: str
) -> Path:
    """Return an XDG base directory, honouring only absolute values."""
    value = env.get(variable, "")
    if value and Path(value).is_absolute():
        return Path(value)
    return home / fallback


def _gtk4_dir(env: Mapping[str, str], config_dir: Path) -> Path:
    """Return the GTK4 directory, preferring ``THEME_CRAFT_GTK4_DIR``."""
    override = env.get(GTK4_DIR_ENV_VAR, "")
    if override and Path(override).is_absolute():
        return Path(override)
    return config_dir / GTK4_CONFIG_DIR_NAME


@dataclass(frozen=True, slots=True)
class AppPaths:
    """All directories Theme Craft reads or writes.

    Attributes:
        data_dir: ``$XDG_DATA_HOME/theme-craft`` (profile library).
        state_dir: ``$XDG_STATE_HOME/theme-craft`` (state, snapshots).
        gtk4_config_dir: ``$THEME_CRAFT_GTK4_DIR`` or
            ``$XDG_CONFIG_HOME/gtk-4.0`` (GTK4 assets).
    """

    data_dir: Path
    state_dir: Path
    gtk4_config_dir: Path

    @classmethod
    def from_environment(
        cls, env: Mapping[str, str] | None = None
    ) -> AppPaths:
        """Resolve paths from XDG environment variables.

        Args:
            env: Environment mapping; defaults to ``os.environ``.

        Returns:
            The resolved paths.
        """
        environment = os.environ if env is None else env
        home = Path(environment.get("HOME") or Path.home())
        data = _xdg_dir(environment, "XDG_DATA_HOME", home, ".local/share")
        state = _xdg_dir(environment, "XDG_STATE_HOME", home, ".local/state")
        config = _xdg_dir(environment, "XDG_CONFIG_HOME", home, ".config")
        return cls(
            data_dir=data / APP_DIR_NAME,
            state_dir=state / APP_DIR_NAME,
            gtk4_config_dir=_gtk4_dir(environment, config),
        )

    @classmethod
    def under_root(cls, root: Path) -> AppPaths:
        """Place every directory below ``root`` (used by tests).

        Args:
            root: An isolated directory such as pytest's ``tmp_path``.

        Returns:
            Paths rooted at ``root``.
        """
        return cls(
            data_dir=root / "data" / APP_DIR_NAME,
            state_dir=root / "state" / APP_DIR_NAME,
            gtk4_config_dir=root / "config" / GTK4_CONFIG_DIR_NAME,
        )

    @property
    def profiles_dir(self) -> Path:
        """Directory holding one sub-directory per profile."""
        return self.data_dir / PROFILES_DIR_NAME

    @property
    def settings_file(self) -> Path:
        """Path of ``settings.json`` stored inside ``data_dir``."""
        return self.data_dir / SETTINGS_FILE_NAME

    @property
    def state_file(self) -> Path:
        """Path of ``state.json``."""
        return self.state_dir / STATE_FILE_NAME

    @property
    def baseline_dir(self) -> Path:
        """Directory holding the native baseline."""
        return self.state_dir / BASELINE_DIR_NAME

    @property
    def baseline_file(self) -> Path:
        """Path of the native baseline JSON file."""
        return self.baseline_dir / BASELINE_FILE_NAME

    @property
    def rollback_dir(self) -> Path:
        """Directory holding the last rollback snapshot."""
        return self.state_dir / ROLLBACK_DIR_NAME

    @property
    def rollback_file(self) -> Path:
        """Path of the last rollback snapshot."""
        return self.rollback_dir / ROLLBACK_FILE_NAME

    @property
    def rollback_gtk4_dir(self) -> Path:
        """GTK4 entries preserved for the ``rollback`` command."""
        return self.rollback_dir / GTK4_CONFIG_DIR_NAME

    @property
    def gtk4_manifest_file(self) -> Path:
        """Tracking manifest of GTK4 entries owned by Theme Craft."""
        return self.state_dir / GTK4_MANIFEST_FILE_NAME

    @property
    def managed_installs_file(self) -> Path:
        """Ledger tracking tool-installed extensions & Wayland queue."""
        return self.state_dir / MANAGED_INSTALLS_FILE_NAME

    @property
    def tweak_overrides_file(self) -> Path:
        """State file storing uncommitted TranslucentTB tweak overrides."""
        return self.state_dir / TWEAK_OVERRIDES_FILE_NAME

    @property
    def txn_dir(self) -> Path:
        """Parent directory of per-transaction staging directories."""
        return self.state_dir / TXN_DIR_NAME

    @property
    def xdg_data_home(self) -> Path:
        """Parent ``$XDG_DATA_HOME`` directory containing ``data_dir``."""
        return self.data_dir.parent

    @property
    def logs_dir(self) -> Path:
        """Directory holding sanitized crash log files."""
        return self.state_dir / LOGS_DIR_NAME

    @property
    def lock_file(self) -> Path:
        """Inter-process lock file."""
        return self.state_dir / LOCK_FILE_NAME
