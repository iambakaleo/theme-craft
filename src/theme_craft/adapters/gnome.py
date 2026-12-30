"""Real adapter that talks to GNOME through gsettings, dconf and friends.

Every command is an argument list executed with ``shell=False`` through a
:class:`~theme_craft.adapters.base.CommandRunner`. Each mutating method
re-checks the safety red lines before running anything (defence in depth).
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from theme_craft.adapters.base import CommandResult, CommandRunner
from theme_craft.adapters.gvariant import format_gvariant, parse_gvariant
from theme_craft.adapters.runner import SubprocessRunner
from theme_craft.core.constants import (
    ensure_archive_path_allowed,
    ensure_extension_uuid,
    ensure_key_allowed,
    ensure_managed_extension,
)
from theme_craft.errors import AdapterError, CommandFailedError
from theme_craft.models.enums import SettingBackend
from theme_craft.models.settings import SettingKey, SettingValue

_SHELL_VERSION = re.compile(r"GNOME Shell\s+(\S+)")


class GnomeSystemAdapter:
    """``SystemAdapter`` implementation for a running GNOME session."""

    def __init__(self, runner: CommandRunner | None = None) -> None:
        """Create the adapter.

        Args:
            runner: Command runner; defaults to :class:`SubprocessRunner`.
        """
        self._runner: CommandRunner = runner or SubprocessRunner()
        self._supported: dict[str, bool] = {}

    @property
    def command_runner(self) -> CommandRunner:
        """Return the configured argument-list command runner."""
        return self._runner

    # -- helpers -----------------------------------------------------------

    def _run_checked(self, argv: Sequence[str]) -> CommandResult:
        """Run ``argv`` and raise :class:`CommandFailedError` on failure."""
        result = self._runner.run(argv)
        if not result.succeeded:
            raise CommandFailedError(
                result.argv, result.returncode, result.stderr
            )
        return result

    @staticmethod
    def _schema_of(key: SettingKey) -> str:
        """Return the gsettings schema of ``key`` or fail loudly."""
        if key.schema is None:
            raise AdapterError(f"键缺少 gsettings schema：{key.key_id}")
        return key.schema

    # -- shell -------------------------------------------------------------

    def get_shell_version(self) -> str | None:
        """Return the GNOME Shell version, or ``None`` if unavailable."""
        try:
            result = self._runner.run(["gnome-shell", "--version"])
        except AdapterError:
            return None
        match = _SHELL_VERSION.search(result.stdout)
        if not result.succeeded or match is None:
            return None
        return match.group(1)

    # -- settings ----------------------------------------------------------

    def is_setting_supported(self, key: SettingKey) -> bool:
        """Return whether ``key`` exists (dconf keys always do)."""
        ensure_key_allowed(key)
        if key.backend is SettingBackend.DCONF:
            return True
        if key.key_id not in self._supported:
            argv = ["gsettings", "range", self._schema_of(key), key.key]
            self._supported[key.key_id] = self._runner.run(argv).succeeded
        return self._supported[key.key_id]

    def read_setting(self, key: SettingKey) -> SettingValue | None:
        """Read the current value of a whitelisted key."""
        ensure_key_allowed(key)
        if key.backend is SettingBackend.DCONF:
            argv = ["dconf", "read", key.dconf_path]
        else:
            argv = ["gsettings", "get", self._schema_of(key), key.key]
        output = self._run_checked(argv).stdout
        return parse_gvariant(output, key.value_type)

    def write_setting(self, key: SettingKey, value: SettingValue) -> None:
        """Write a whitelisted key after re-checking the red lines."""
        ensure_key_allowed(key)
        text = format_gvariant(value, key.value_type)
        if key.backend is SettingBackend.DCONF:
            argv = ["dconf", "write", key.dconf_path, text]
        else:
            argv = ["gsettings", "set", self._schema_of(key), key.key, text]
        self._run_checked(argv)

    def reset_setting(self, key: SettingKey) -> None:
        """Reset a whitelisted key to its default."""
        ensure_key_allowed(key)
        if key.backend is SettingBackend.DCONF:
            argv = ["dconf", "reset", key.dconf_path]
        else:
            argv = ["gsettings", "reset", self._schema_of(key), key.key]
        self._run_checked(argv)

    def dump_dconf_path(self, path: str) -> str:
        """Dump an archive-whitelisted dconf directory."""
        ensure_archive_path_allowed(path)
        return self._run_checked(["dconf", "dump", path]).stdout

    # -- extensions --------------------------------------------------------

    def _list_extensions(self, *flags: str) -> frozenset[str]:
        """Parse ``gnome-extensions list`` output into a set of UUIDs."""
        output = self._run_checked(["gnome-extensions", "list", *flags])
        uuids = (line.strip() for line in output.stdout.splitlines())
        return frozenset(uuid for uuid in uuids if uuid)

    def list_installed_extensions(self) -> frozenset[str]:
        """Return every installed extension UUID."""
        return self._list_extensions()

    def list_enabled_extensions(self) -> frozenset[str]:
        """Return every enabled extension UUID."""
        return self._list_extensions("--enabled")

    def enable_extension(self, uuid: str) -> None:
        """Enable an extension from the managed pool."""
        ensure_managed_extension(ensure_extension_uuid(uuid))
        self._run_checked(["gnome-extensions", "enable", uuid])

    def disable_extension(self, uuid: str) -> None:
        """Disable an extension from the managed pool."""
        ensure_managed_extension(ensure_extension_uuid(uuid))
        self._run_checked(["gnome-extensions", "disable", uuid])
