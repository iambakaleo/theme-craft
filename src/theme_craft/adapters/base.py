"""System adapter interfaces shared by the real and fake implementations."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from theme_craft.models.settings import SettingKey, SettingValue


@dataclass(frozen=True, slots=True)
class CommandResult:
    """Captured result of one external command."""

    argv: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str

    @property
    def succeeded(self) -> bool:
        """Return ``True`` if the command exited with status 0."""
        return self.returncode == 0


class CommandRunner(Protocol):
    """Runs an argument vector without a shell."""

    def run(
        self, argv: Sequence[str], *, input_text: str | None = None
    ) -> CommandResult:
        """Execute ``argv`` and capture its output.

        Args:
            argv: Program name followed by its arguments.
            input_text: Optional standard input text passed to the process.

        Returns:
            The captured result (non-zero exit codes do not raise).
        """
        ...


@runtime_checkable
class SystemAdapter(Protocol):
    """Every interaction Theme Craft has with the desktop session."""

    @property
    def command_runner(self) -> CommandRunner:
        """Return the underlying argument-list command runner."""
        ...

    def get_shell_version(self) -> str | None:
        """Return the GNOME Shell version, or ``None`` if unavailable."""
        ...

    def is_setting_supported(self, key: SettingKey) -> bool:
        """Return whether ``key`` exists on this system."""
        ...

    def read_setting(self, key: SettingKey) -> SettingValue | None:
        """Return the value of ``key`` (``None`` if unset in dconf)."""
        ...

    def write_setting(self, key: SettingKey, value: SettingValue) -> None:
        """Write ``value`` to ``key``."""
        ...

    def write_settings_batch(
        self, items: Sequence[tuple[SettingKey, SettingValue]]
    ) -> None:
        """Write multiple whitelisted keys atomically when possible."""
        ...

    def reset_setting(self, key: SettingKey) -> None:
        """Reset ``key`` to its default / unset state."""
        ...

    def dump_dconf_path(self, path: str) -> str:
        """Return ``dconf dump`` output of an archive directory."""
        ...

    def read_dconf_subtree(self, prefix: str) -> dict[str, dict[str, str]]:
        """Read and parse a whitelisted managed-extension dconf subtree."""
        ...

    def reset_dconf_subtree(self, prefix: str) -> None:
        """Recursively reset a whitelisted managed-extension dconf subtree."""
        ...

    def load_dconf_tree(
        self, sections: Mapping[str, Mapping[str, str]]
    ) -> None:
        """Atomically apply a validated tree via ``dconf load /``."""
        ...

    def list_installed_extensions(self) -> frozenset[str]:
        """Return the UUIDs of every installed extension."""
        ...

    def list_enabled_extensions(self) -> frozenset[str]:
        """Return the UUIDs of every enabled extension."""
        ...

    def enable_extension(self, uuid: str) -> None:
        """Enable a managed extension."""
        ...

    def disable_extension(self, uuid: str) -> None:
        """Disable a managed extension."""
        ...

    def suppress_extension_in_dconf(self, uuid: str) -> bool:
        """Append ``uuid`` to ``/org/gnome/shell/disabled-extensions``."""
        ...
