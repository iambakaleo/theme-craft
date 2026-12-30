"""Unit tests for atomic dconf batch loading and catalog hygiene."""

from __future__ import annotations

import json
import zipfile
from collections.abc import Sequence

import pytest

from theme_craft.adapters.base import CommandResult
from theme_craft.adapters.gnome import GnomeSystemAdapter
from theme_craft.core.builtin_catalog import builtin_catalog_dir
from theme_craft.core.settings_map import APPEARANCE_KEYS
from theme_craft.core.switcher import ThemeSwitcher
from theme_craft.errors import AdapterError
from theme_craft.models import ActionKind, PlannedAction


class _RecordingRunner:
    """Minimal CommandRunner capturing argv and stdin payloads."""

    def __init__(self) -> None:
        self.calls: list[tuple[tuple[str, ...], str | None]] = []

    def run(
        self, argv: Sequence[str], *, input_text: str | None = None
    ) -> CommandResult:
        """Record one invocation and return exit status 0."""
        args = tuple(argv)
        self.calls.append((args, input_text))
        return CommandResult(args, 0, "", "")


def test_gnome_adapter_batches_same_dir_dconf_load_in_one_call() -> None:
    by_path = {key.dconf_path: key for key in APPEARANCE_KEYS}
    pos_key = by_path["/org/gnome/shell/extensions/dash-to-dock/dock-position"]
    ext_key = by_path["/org/gnome/shell/extensions/dash-to-dock/extend-height"]
    other_key = by_path["/org/gnome/desktop/interface/gtk-theme"]

    runner = _RecordingRunner()
    adapter = GnomeSystemAdapter(runner)
    adapter.write_settings_batch([(pos_key, "BOTTOM"), (ext_key, False)])

    assert len(runner.calls) == 1
    argv, payload = runner.calls[0]
    assert argv == (
        "dconf",
        "load",
        "/org/gnome/shell/extensions/dash-to-dock/",
    )
    assert payload == ("[/]\ndock-position='BOTTOM'\nextend-height=false\n")

    with pytest.raises(AdapterError):
        adapter.write_settings_batch(
            [(pos_key, "BOTTOM"), (other_key, "Yaru")]
        )


def test_switcher_partitions_consecutive_extension_writes() -> None:
    by_path = {key.dconf_path: key for key in APPEARANCE_KEYS}
    gtk_key = by_path["/org/gnome/desktop/interface/gtk-theme"]
    pos_key = by_path["/org/gnome/shell/extensions/dash-to-dock/dock-position"]
    ext_key = by_path["/org/gnome/shell/extensions/dash-to-dock/extend-height"]

    actions = (
        PlannedAction(
            ActionKind.WRITE_SETTING, gtk_key.key_id, "Yaru-dark", "Yaru"
        ),
        PlannedAction(
            ActionKind.WRITE_SETTING, pos_key.key_id, "LEFT", "BOTTOM"
        ),
        PlannedAction(ActionKind.WRITE_SETTING, ext_key.key_id, True, False),
    )
    groups = ThemeSwitcher._partition_actions(actions)
    assert len(groups) == 2
    assert groups[0] == (actions[0],)
    assert groups[1] == (actions[1], actions[2])


def test_builtin_macos_glass_uses_standard_yaru_without_user_theme() -> None:
    archive = builtin_catalog_dir() / "macos-glass.utheme.zip"
    with zipfile.ZipFile(archive) as zf:
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
    assert manifest["appearance"]["gtk_theme"] == "Yaru"
    assert manifest["appearance"]["icon_theme"] == "Yaru"
    assert (
        "user-theme@gnome-shell-extensions.gcampax.github.com"
        not in manifest["extensions"]
    )
