"""Unit tests for SubprocessRunner and GnomeSystemAdapter."""

from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest

from fakes import DAILY_DING_EXT, FakeCommandRunner
from theme_craft.adapters.gnome import GnomeSystemAdapter
from theme_craft.adapters.runner import SubprocessRunner
from theme_craft.core.constants import APPEARANCE_KEYS_BY_ID
from theme_craft.errors import (
    CommandFailedError,
    CommandNotFoundError,
    CommandTimeoutError,
    SafetyViolationError,
)
from theme_craft.models import (
    SettingBackend,
    SettingKey,
    ThemeComponent,
    ValueType,
)


def test_subprocess_runner_uses_list_argv_no_shell_and_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A-01: SubprocessRunner calls subprocess.run with list argv & shell=False.
    captured: dict[str, object] = {}

    def _fake_run(args: object, **kwargs: object) -> SimpleNamespace:
        captured["args"] = args
        captured["kwargs"] = kwargs
        return SimpleNamespace(returncode=0, stdout="ok\n", stderr="")

    monkeypatch.setattr(
        "theme_craft.adapters.runner.subprocess.run", _fake_run
    )
    runner = SubprocessRunner(timeout=7.5)
    result = runner.run(
        ("gsettings", "get", "org.gnome.desktop.interface", "gtk-theme")
    )

    assert result.succeeded is True
    assert result.stdout == "ok\n"
    assert captured["args"] == [
        "gsettings",
        "get",
        "org.gnome.desktop.interface",
        "gtk-theme",
    ]
    kwargs = captured["kwargs"]
    assert isinstance(kwargs, dict)
    assert kwargs["shell"] is False
    assert kwargs["check"] is False
    assert kwargs["timeout"] == 7.5
    assert kwargs["env"]["LC_ALL"] == "C"


def test_gsettings_write_and_read_argv() -> None:
    # A-02: gsettings backend generates exact argv vectors.
    runner = FakeCommandRunner()
    key = APPEARANCE_KEYS_BY_ID["interface.gtk-theme"]
    runner.set_response(
        ["gsettings", "get", "org.gnome.desktop.interface", "gtk-theme"],
        stdout="'WhiteSur-Light'\n",
    )
    runner.set_response(
        ["gsettings", "range", "org.gnome.desktop.interface", "gtk-theme"],
        returncode=0,
    )
    adapter = GnomeSystemAdapter(runner)

    assert adapter.is_setting_supported(key) is True
    adapter.write_setting(key, "WhiteSur-Light")
    assert adapter.read_setting(key) == "WhiteSur-Light"
    adapter.reset_setting(key)

    assert (
        "gsettings",
        "set",
        "org.gnome.desktop.interface",
        "gtk-theme",
        "'WhiteSur-Light'",
    ) in runner.calls
    assert (
        "gsettings",
        "reset",
        "org.gnome.desktop.interface",
        "gtk-theme",
    ) in runner.calls


def test_dconf_backend_write_read_and_reset_argv() -> None:
    # A-03: dconf backend keys use dconf write / read / reset.
    runner = FakeCommandRunner()
    icon_size_key = APPEARANCE_KEYS_BY_ID["dock.dash-max-icon-size"]
    autohide_key = APPEARANCE_KEYS_BY_ID["dock.autohide"]
    runner.set_response(
        ["dconf", "read", icon_size_key.dconf_path],
        stdout="44\n",
    )
    adapter = GnomeSystemAdapter(runner)

    assert adapter.is_setting_supported(icon_size_key) is True
    adapter.write_setting(icon_size_key, 44)
    adapter.write_setting(autohide_key, True)
    assert adapter.read_setting(icon_size_key) == 44
    adapter.reset_setting(autohide_key)

    assert ("dconf", "write", icon_size_key.dconf_path, "44") in runner.calls
    assert ("dconf", "write", autohide_key.dconf_path, "true") in runner.calls
    assert ("dconf", "reset", autohide_key.dconf_path) in runner.calls


def test_blacklisted_key_rejected_before_any_command_runs() -> None:
    # A-04: Blacklisted keys and paths fail BEFORE any subprocess command runs.
    runner = FakeCommandRunner()
    adapter = GnomeSystemAdapter(runner)
    scaling_key = SettingKey(
        key_id="interface.text-scaling-factor",
        component=ThemeComponent.FONTS,
        backend=SettingBackend.GSETTINGS,
        value_type=ValueType.DOUBLE,
        schema="org.gnome.desktop.interface",
        key="text-scaling-factor",
        dconf_path="/org/gnome/desktop/interface/text-scaling-factor",
    )
    with pytest.raises(SafetyViolationError):
        adapter.write_setting(scaling_key, 1.25)
    with pytest.raises(SafetyViolationError):
        adapter.read_setting(scaling_key)
    with pytest.raises(SafetyViolationError):
        adapter.reset_setting(scaling_key)
    with pytest.raises(SafetyViolationError):
        adapter.dump_dconf_path("/org/gnome/desktop/interface/")

    assert runner.calls == []


@pytest.mark.parametrize(
    "bad_uuid",
    [
        "--help",
        "-f",
        "a;rm -rf /",
        "x@y z",
        "",
        DAILY_DING_EXT,
        "clipboard-indicator@tudmotu.com",
    ],
)
def test_invalid_or_unmanaged_extension_uuid_rejected_without_running(
    bad_uuid: str,
) -> None:
    # A-05: Malformed or unmanaged extension UUIDs never execute a command.
    runner = FakeCommandRunner()
    adapter = GnomeSystemAdapter(runner)
    with pytest.raises(SafetyViolationError):
        adapter.enable_extension(bad_uuid)
    with pytest.raises(SafetyViolationError):
        adapter.disable_extension(bad_uuid)
    assert runner.calls == []


def test_command_failures_not_found_and_timeout_mapped_to_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A-06: Non-zero exit -> CommandFailedError; ENOENT/timeout mapped cleanly.
    runner = FakeCommandRunner()
    key = APPEARANCE_KEYS_BY_ID["interface.gtk-theme"]
    runner.set_response(
        ["gsettings", "get", "org.gnome.desktop.interface", "gtk-theme"],
        returncode=1,
        stderr="No such schema\n",
    )
    adapter = GnomeSystemAdapter(runner)
    with pytest.raises(CommandFailedError) as failed_info:
        adapter.read_setting(key)
    assert failed_info.value.returncode == 1
    assert "No such schema" in failed_info.value.stderr

    def _raise_missing(*_args: object, **_kwargs: object) -> None:
        raise FileNotFoundError("gsettings")

    monkeypatch.setattr(
        "theme_craft.adapters.runner.subprocess.run", _raise_missing
    )
    with pytest.raises(CommandNotFoundError):
        SubprocessRunner().run(["gsettings", "--version"])

    def _raise_timeout(*_args: object, **_kwargs: object) -> None:
        raise subprocess.TimeoutExpired(cmd=["dconf"], timeout=1.0)

    monkeypatch.setattr(
        "theme_craft.adapters.runner.subprocess.run", _raise_timeout
    )
    with pytest.raises(CommandTimeoutError):
        SubprocessRunner(timeout=1.0).run(["dconf", "read", "/"])


def test_get_shell_version_parses_output_or_returns_none() -> None:
    # A-07: 'GNOME Shell 50.1' -> '50.1'; failed command or error -> None.
    runner = FakeCommandRunner()
    runner.set_response(
        ["gnome-shell", "--version"], stdout="GNOME Shell 50.1\n"
    )
    adapter = GnomeSystemAdapter(runner)
    assert adapter.get_shell_version() == "50.1"

    runner.set_response(["gnome-shell", "--version"], returncode=1, stdout="")
    assert adapter.get_shell_version() is None

    runner.set_error(
        ["gnome-shell", "--version"], CommandNotFoundError("missing")
    )
    assert adapter.get_shell_version() is None


def test_list_extensions_parses_multiline_output() -> None:
    # A-08: Multi-line gnome-extensions output is parsed into a frozenset.
    runner = FakeCommandRunner()
    runner.set_response(
        ["gnome-extensions", "list", "--enabled"],
        stdout=(
            "ubuntu-dock@ubuntu.com\n"
            "\n"
            "  ding@rastersoft.com  \n"
            "blur-my-shell@aunetx\n"
        ),
    )
    adapter = GnomeSystemAdapter(runner)
    assert adapter.list_enabled_extensions() == frozenset(
        {
            "ubuntu-dock@ubuntu.com",
            "ding@rastersoft.com",
            "blur-my-shell@aunetx",
        }
    )
