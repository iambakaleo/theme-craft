"""Real adapter that talks to GNOME through gsettings, dconf and friends.

Every command is an argument list executed with ``shell=False`` through a
:class:`~theme_craft.adapters.base.CommandRunner`. Each mutating method
re-checks the safety red lines before running anything (defence in depth).
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from theme_craft.adapters.base import CommandResult, CommandRunner
from theme_craft.adapters.dconf_ini import (
    format_dconf_load_payload,
    parse_dconf_ini,
)
from theme_craft.adapters.gvariant import (
    format_gvariant,
    format_gvariant_string_array,
    parse_gvariant,
    parse_gvariant_string_array,
)
from theme_craft.adapters.runner import SubprocessRunner
from theme_craft.core.constants import (
    SHELL_DISABLED_EXTENSIONS_DCONF_PATH,
    ensure_archive_path_allowed,
    ensure_extension_dconf_dir,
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

    def _run_checked(
        self, argv: Sequence[str], *, input_text: str | None = None
    ) -> CommandResult:
        """Run ``argv`` and raise :class:`CommandFailedError` on failure."""
        result = (
            self._runner.run(argv)
            if input_text is None
            else self._runner.run(argv, input_text=input_text)
        )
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

    def write_settings_batch(
        self, items: Sequence[tuple[SettingKey, SettingValue]]
    ) -> None:
        """Atomically load a same-directory batch via ``dconf load``."""
        if not items:
            return
        if len(items) == 1:
            key, value = items[0]
            self.write_setting(key, value)
            return
        prefix = self._batch_dconf_prefix(items)
        lines = ["[/]"]
        for key, value in items:
            leaf = key.dconf_path.rsplit("/", 1)[1]
            encoded = format_gvariant(value, key.value_type)
            lines.append(f"{leaf}={encoded}")
        payload = "\n".join(lines) + "\n"
        self._run_checked(["dconf", "load", prefix], input_text=payload)

    @staticmethod
    def _batch_dconf_prefix(
        items: Sequence[tuple[SettingKey, SettingValue]],
    ) -> str:
        """Validate ``items`` keys and return their shared dconf dir."""
        prefix: str | None = None
        for key, _value in items:
            ensure_key_allowed(key)
            parent, _leaf = key.dconf_path.rsplit("/", 1)
            current = f"{parent}/"
            if prefix is None:
                prefix = current
            elif current != prefix:
                raise AdapterError(
                    f"批量写入仅支持同目录 dconf 键：{prefix} != {current}"
                )
        if prefix is None or not prefix.startswith("/"):
            raise AdapterError("批量写入缺少有效的 dconf 目录前缀")
        return prefix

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

    def read_dconf_subtree(self, prefix: str) -> dict[str, dict[str, str]]:
        """Read and parse a whitelisted managed-extension dconf subtree."""
        ensure_extension_dconf_dir(prefix)
        raw = self._run_checked(["dconf", "dump", prefix]).stdout
        return parse_dconf_ini(raw)

    def reset_dconf_subtree(self, prefix: str) -> None:
        """Recursively reset a whitelisted managed-extension dconf subtree."""
        ensure_extension_dconf_dir(prefix)
        self._run_checked(["dconf", "reset", "-f", prefix])

    def load_dconf_tree(
        self, sections: Mapping[str, Mapping[str, str]]
    ) -> None:
        """Atomically load a validated tree via ``dconf load /``."""
        payload = format_dconf_load_payload(sections)
        if not payload:
            return
        self._run_checked(["dconf", "load", "/"], input_text=payload)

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

    def suppress_extension_in_dconf(self, uuid: str) -> bool:
        """Safely append ``uuid`` to ``disabled-extensions`` in dconf.

        Preserves every existing user-disabled extension in order and only
        permits whitelisted managed-pool UUIDs.

        Args:
            uuid: Managed extension UUID to suppress for next login.

        Returns:
            ``True`` once ``uuid`` is present in ``disabled-extensions``.
        """
        ensure_managed_extension(ensure_extension_uuid(uuid))
        raw = self._run_checked(
            ["dconf", "read", SHELL_DISABLED_EXTENSIONS_DCONF_PATH]
        ).stdout
        try:
            existing = parse_gvariant_string_array(raw)
        except ValueError as error:
            raise AdapterError(
                f"无法解析 disabled-extensions：{error}"
            ) from error
        if uuid in existing:
            return True
        updated = format_gvariant_string_array((*existing, uuid))
        self._run_checked(
            ["dconf", "write", SHELL_DISABLED_EXTENSIONS_DCONF_PATH, updated]
        )
        return True
