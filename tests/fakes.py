"""In-memory fakes and isolation sentinel errors for unit tests."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from theme_craft.adapters.base import CommandResult, CommandRunner
from theme_craft.core.constants import (
    ensure_archive_path_allowed,
    ensure_key_allowed,
    ensure_managed_extension,
)
from theme_craft.errors import AdapterError
from theme_craft.models.settings import SettingKey, SettingValue

DAILY_CLIPBOARD_EXT = "clipboard-indicator@tudmotu.com"
DAILY_DING_EXT = "ding@rastersoft.com"
DAILY_APPINDICATORS_EXT = "ubuntu-appindicators@ubuntu.com"

DEFAULT_STOCK_SETTINGS: dict[str, SettingValue | None] = {
    "interface.gtk-theme": "Yaru",
    "interface.color-scheme": "default",
    "interface.accent-color": "orange",
    "user-theme.name": None,
    "interface.icon-theme": "Yaru",
    "interface.cursor-theme": "Yaru",
    "interface.font-name": "Ubuntu Sans 11",
    "interface.document-font-name": "Sans 11",
    "interface.monospace-font-name": "Ubuntu Sans Mono 13",
    "wm.titlebar-font": "Ubuntu Sans Bold 11",
    "background.picture-uri": (
        "file:///usr/share/backgrounds/warty-final-ubuntu.png"
    ),
    "background.picture-uri-dark": (
        "file:///usr/share/backgrounds/ubuntu-wallpaper-d.png"
    ),
    "background.picture-options": "zoom",
    "wm.button-layout": ":minimize,maximize,close",
    "dock.dock-position": "LEFT",
    "dock.dash-max-icon-size": 48,
    "dock.extend-height": True,
    "dock.dock-fixed": True,
    "dock.autohide": None,
    "dock.click-action": None,
    "dock.transparency-mode": None,
    "dock.background-opacity": None,
    "blur.panel-blur": None,
    "blur.panel-sigma": None,
    "blur.panel-brightness": None,
    "blur.dock-blur": None,
    "blur.dock-sigma": None,
}

DEFAULT_INSTALLED_EXTENSIONS: frozenset[str] = frozenset(
    {
        "ubuntu-dock@ubuntu.com",
        "dash-to-dock@micxgx.gmail.com",
        "user-theme@gnome-shell-extensions.gcampax.github.com",
        "blur-my-shell@aunetx",
        DAILY_DING_EXT,
        DAILY_APPINDICATORS_EXT,
        DAILY_CLIPBOARD_EXT,
    }
)

DEFAULT_ENABLED_EXTENSIONS: frozenset[str] = frozenset(
    {
        "ubuntu-dock@ubuntu.com",
        DAILY_DING_EXT,
        DAILY_APPINDICATORS_EXT,
        DAILY_CLIPBOARD_EXT,
    }
)

DEFAULT_DCONF_DUMPS: dict[str, str] = {
    "/org/gnome/shell/extensions/user-theme/": "[/]\n",
    "/org/gnome/desktop/background/": "[/]\npicture-options='zoom'\n",
    "/org/gnome/shell/extensions/dash-to-dock/": (
        "[/]\ndock-position='LEFT'\n"
    ),
    "/org/gnome/shell/extensions/blur-my-shell/": "[/]\n",
}


class RealSystemAccessError(RuntimeError):
    """Raised if a unit test attempts to spawn a real host subprocess."""


@dataclass(frozen=True, slots=True)
class AdapterCall:
    """One recorded read or write call on :class:`FakeSystemAdapter`."""

    method: str
    target: str
    value: SettingValue | None = None


@dataclass(slots=True)
class _FaultRule:
    """Programmable failure rule matched against adapter calls."""

    method: str
    target: str
    error: Exception
    remaining: int


class FakeCommandRunner:
    """In-memory ``CommandRunner`` recording every ``argv`` vector."""

    def __init__(
        self,
        on_succeeded: Callable[[tuple[str, ...]], None] | None = None,
    ) -> None:
        """Initialise empty call history and programmable responses."""
        self.calls: list[tuple[str, ...]] = []
        self.stdin_calls: list[tuple[tuple[str, ...], str | None]] = []
        self._responses: dict[tuple[str, ...], CommandResult] = {}
        self._errors: dict[tuple[str, ...], Exception] = {}
        self._on_succeeded = on_succeeded

    def set_response(
        self,
        argv: Sequence[str],
        *,
        returncode: int = 0,
        stdout: str = "",
        stderr: str = "",
    ) -> None:
        """Configure a canned :class:`CommandResult` for ``argv``."""
        key = tuple(argv)
        self._responses[key] = CommandResult(
            argv=key,
            returncode=returncode,
            stdout=stdout,
            stderr=stderr,
        )

    def set_error(self, argv: Sequence[str], error: Exception) -> None:
        """Configure ``error`` to be raised when ``argv`` is executed."""
        self._errors[tuple(argv)] = error

    def run(
        self, argv: Sequence[str], *, input_text: str | None = None
    ) -> CommandResult:
        """Record ``argv`` and return the configured result."""
        key = tuple(str(part) for part in argv)
        self.calls.append(key)
        self.stdin_calls.append((key, input_text))
        if key in self._errors:
            raise self._errors[key]
        result = self._responses.get(
            key,
            CommandResult(argv=key, returncode=0, stdout="", stderr=""),
        )
        if result.succeeded and self._on_succeeded is not None:
            self._on_succeeded(key)
        return result


class FakeSystemAdapter:
    """In-memory ``SystemAdapter`` with call logging and fault injection."""

    def __init__(
        self,
        *,
        shell_version: str | None = "48.0",
        settings: dict[str, SettingValue | None] | None = None,
        installed_extensions: set[str] | None = None,
        enabled_extensions: set[str] | None = None,
        unsupported_keys: set[str] | None = None,
    ) -> None:
        """Populate desktop state with realistic Ubuntu defaults."""
        self.shell_version = shell_version
        self.settings: dict[str, SettingValue | None] = (
            dict(DEFAULT_STOCK_SETTINGS)
            if settings is None
            else dict(settings)
        )
        self.installed_extensions: set[str] = (
            set(DEFAULT_INSTALLED_EXTENSIONS)
            if installed_extensions is None
            else set(installed_extensions)
        )
        self.enabled_extensions: set[str] = (
            set(DEFAULT_ENABLED_EXTENSIONS)
            if enabled_extensions is None
            else set(enabled_extensions)
        )
        self.unsupported_keys: set[str] = (
            set() if unsupported_keys is None else set(unsupported_keys)
        )
        self.disabled_extensions_dconf: list[str] = []
        self.dconf_dumps: dict[str, str] = dict(DEFAULT_DCONF_DUMPS)
        self.read_calls: list[AdapterCall] = []
        self.write_calls: list[AdapterCall] = []
        self.all_calls: list[AdapterCall] = []
        self.batch_calls: list[
            tuple[str, tuple[tuple[str, SettingValue], ...]]
        ] = []
        self.runner = FakeCommandRunner(
            on_succeeded=self._on_runner_command_succeeded
        )
        self._faults: list[_FaultRule] = []

    def _on_runner_command_succeeded(self, argv: tuple[str, ...]) -> None:
        """Mirror ``gnome-extensions uninstall <uuid>`` in memory."""
        if len(argv) == 3 and argv[:2] == ("gnome-extensions", "uninstall"):
            uuid = argv[2]
            self.installed_extensions.discard(uuid)
            self.enabled_extensions.discard(uuid)

    @property
    def command_runner(self) -> CommandRunner:
        """Return the in-memory command runner used in isolated tests."""
        return self.runner

    def inject_failure(
        self,
        method: str,
        target: str = "*",
        error: Exception | None = None,
        *,
        times: int = 1,
    ) -> None:
        """Raise ``error`` when ``method`` is called for ``target``."""
        exc = error or RuntimeError(f"injected failure: {method}({target})")
        self._faults.append(_FaultRule(method, target, exc, times))

    def clear_logs(self) -> None:
        """Reset recorded read/write/batch call logs."""
        self.read_calls.clear()
        self.write_calls.clear()
        self.all_calls.clear()
        self.batch_calls.clear()

    def _record_read(self, method: str, target: str = "") -> None:
        """Record a read-only call and check fault rules."""
        call = AdapterCall(method, target)
        self.read_calls.append(call)
        self.all_calls.append(call)
        self._check_fault(method, target)

    def _record_write(
        self,
        method: str,
        target: str,
        value: SettingValue | None = None,
    ) -> None:
        """Record a mutating call and check fault rules."""
        call = AdapterCall(method, target, value)
        self.write_calls.append(call)
        self.all_calls.append(call)
        self._check_fault(method, target)

    def _check_fault(self, method: str, target: str) -> None:
        """Trigger the first matching active fault rule, if any."""
        for rule in self._faults:
            matches_target = rule.target in {"*", target}
            if rule.remaining > 0 and rule.method == method and matches_target:
                rule.remaining -= 1
                raise rule.error

    def get_shell_version(self) -> str | None:
        """Return the simulated GNOME Shell version."""
        self._record_read("get_shell_version")
        return self.shell_version

    def is_setting_supported(self, key: SettingKey) -> bool:
        """Return whether ``key`` is supported in this simulated session."""
        ensure_key_allowed(key)
        self._record_read("is_setting_supported", key.key_id)
        return key.key_id not in self.unsupported_keys

    def read_setting(self, key: SettingKey) -> SettingValue | None:
        """Read ``key`` from the in-memory settings dictionary."""
        ensure_key_allowed(key)
        self._record_read("read_setting", key.key_id)
        return self.settings.get(key.key_id)

    def write_setting(self, key: SettingKey, value: SettingValue) -> None:
        """Write ``value`` into the in-memory settings dictionary."""
        ensure_key_allowed(key)
        self._record_write("write_setting", key.key_id, value)
        self.settings[key.key_id] = value

    def write_settings_batch(
        self, items: Sequence[tuple[SettingKey, SettingValue]]
    ) -> None:
        """Validate shared dconf dir and write a batch of whitelisted keys."""
        if not items:
            return
        prefix: str | None = None
        for key, _value in items:
            ensure_key_allowed(key)
            current = key.dconf_path.rsplit("/", 1)[0] + "/"
            if prefix is None:
                prefix = current
            elif current != prefix:
                raise AdapterError(
                    f"批量写入仅支持同目录 dconf 键：{prefix} != {current}"
                )
        assert prefix is not None
        self._check_fault("write_settings_batch", prefix)
        self.batch_calls.append(
            (prefix, tuple((k.key_id, v) for k, v in items))
        )
        for key, value in items:
            self.write_setting(key, value)

    def reset_setting(self, key: SettingKey) -> None:
        """Reset ``key`` to ``None`` (unset) in memory."""
        ensure_key_allowed(key)
        self._record_write("reset_setting", key.key_id)
        self.settings[key.key_id] = None

    def dump_dconf_path(self, path: str) -> str:
        """Return a canned ``dconf dump`` text for ``path``."""
        ensure_archive_path_allowed(path)
        self._record_read("dump_dconf_path", path)
        return self.dconf_dumps.get(path, "[/]\n")

    def list_installed_extensions(self) -> frozenset[str]:
        """Return installed extension UUIDs."""
        self._record_read("list_installed_extensions")
        return frozenset(self.installed_extensions)

    def list_enabled_extensions(self) -> frozenset[str]:
        """Return currently enabled extension UUIDs."""
        self._record_read("list_enabled_extensions")
        return frozenset(self.enabled_extensions)

    def enable_extension(self, uuid: str) -> None:
        """Enable a managed extension in memory."""
        ensure_managed_extension(uuid)
        self._record_write("enable_extension", uuid)
        self.enabled_extensions.add(uuid)

    def disable_extension(self, uuid: str) -> None:
        """Disable a managed extension in memory."""
        ensure_managed_extension(uuid)
        self._record_write("disable_extension", uuid)
        self.enabled_extensions.discard(uuid)

    def suppress_extension_in_dconf(self, uuid: str) -> bool:
        """Append a managed extension UUID to ``disabled_extensions_dconf``."""
        ensure_managed_extension(uuid)
        self._record_write("suppress_extension_in_dconf", uuid)
        if uuid not in self.disabled_extensions_dconf:
            self.disabled_extensions_dconf.append(uuid)
        return True
