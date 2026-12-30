"""Unit tests for the TranslucentTB-style VisualTweaker engine."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import pytest

from conftest import make_sample_profile, populate_gtk4_sources
from fakes import FakeSystemAdapter
from theme_craft.adapters.base import CommandResult
from theme_craft.adapters.gnome import GnomeSystemAdapter
from theme_craft.core.backup import NativeBaselineManager
from theme_craft.core.constants import (
    BLUR_DOCK_DCONF_DIR,
    BLUR_PANEL_DCONF_DIR,
    DOCK_DCONF_DIR,
    MANIFEST_FILE_NAME,
    NATIVE_PROFILE_ID,
)
from theme_craft.core.fs import file_sha256, tree_sha256
from theme_craft.core.paths import AppPaths
from theme_craft.core.profile_store import ProfileStore
from theme_craft.core.service import ThemeCraftService
from theme_craft.core.state_store import StateStore
from theme_craft.core.tweaker import (
    VisualTweaker,
    parse_tweak_assignment,
    resolve_tweak_preset,
)
from theme_craft.errors import (
    ProfileExistsError,
    ProfileLockedError,
    ProfileNotFoundError,
    SafetyViolationError,
    ValidationError,
)
from theme_craft.models import (
    DockClickAction,
    DockPosition,
    DockTransparencyMode,
    Gtk4Mode,
    TweakPreset,
)


class _BatchRecordingRunner:
    """Record ``(argv, input_text)`` calls made by GnomeSystemAdapter."""

    def __init__(self) -> None:
        self.calls: list[tuple[tuple[str, ...], str | None]] = []

    def run(
        self, argv: Sequence[str], *, input_text: str | None = None
    ) -> CommandResult:
        """Record call and simulate empty dconf reads + exit code 0."""
        args = tuple(argv)
        self.calls.append((args, input_text))
        if args[:2] == ("gnome-extensions", "list"):
            return CommandResult(
                args, 0, "ubuntu-dock@ubuntu.com\nblur-my-shell@aunetx\n", ""
            )
        return CommandResult(args, 0, "", "")


def test_tweaker_never_pollutes_ubuntu_native_and_blocks_locked_commit(
    app_paths: AppPaths,
    fake_adapter: FakeSystemAdapter,
    service: ThemeCraftService,
) -> None:
    # TW-01: Tweaking while ubuntu-native is active stores overrides in
    # state_dir/tweak_overrides.json without touching ubuntu-native's
    # manifest.json, and commit_tweaks_to_active raises ProfileLockedError.
    service.backup_native()
    service.apply_profile(NATIVE_PROFILE_ID)
    native_manifest = (
        app_paths.profiles_dir / NATIVE_PROFILE_ID / MANIFEST_FILE_NAME
    )
    native_hash_before = file_sha256(native_manifest)

    report = service.apply_tweak_preset(TweakPreset.ACRYLIC)
    assert report.state.is_dirty is True
    assert report.state.base_profile_id == NATIVE_PROFILE_ID
    assert app_paths.tweak_overrides_file.is_file()
    assert file_sha256(native_manifest) == native_hash_before
    assert fake_adapter.settings["dock.background-opacity"] == 0.35
    assert fake_adapter.settings["blur.panel-sigma"] == 32

    state = service.get_tweak_state()
    assert state.is_dirty is True
    assert state.active_profile_locked is True
    assert state.can_commit_to_active is False

    with pytest.raises(ProfileLockedError):
        service.commit_tweaks_to_active()
    assert file_sha256(native_manifest) == native_hash_before
    assert app_paths.tweak_overrides_file.is_file()


def test_save_as_clones_new_profile_and_commit_merges_into_unlocked(
    app_paths: AppPaths,
    fake_adapter: FakeSystemAdapter,
    service: ThemeCraftService,
) -> None:
    # TW-02: save_tweaks_as_profile clones baseline + overrides into a new
    # active profile and clears overrides; further tweaks commit cleanly.
    service.backup_native()
    store = ProfileStore(app_paths)
    store.create(make_sample_profile("mac-base", gtk4_mode=Gtk4Mode.COPY))
    populate_gtk4_sources(store.profile_dir("mac-base"), tag="mac-base")
    service.apply_profile("mac-base")

    service.apply_tweaks(
        {
            "dock.transparency-mode": "DYNAMIC",
            "dock.background-opacity": 0.25,
            "dock.click-action": "minimize-or-previews",
            "blur.panel-blur": True,
            "blur.panel-sigma": 28,
            "blur.panel-brightness": 0.7,
        }
    )
    assert service.get_tweak_state().is_dirty is True

    with pytest.raises(ProfileLockedError):
        service.save_tweaks_as_profile(NATIVE_PROFILE_ID, name="Illegal")
    with pytest.raises(ProfileExistsError):
        service.save_tweaks_as_profile("mac-base", name="Collision")

    cloned = service.save_tweaks_as_profile(
        "mac-dynamic", name="Mac 动态毛玻璃", description="从微调层克隆"
    )
    assert cloned.profile_id == "mac-dynamic"
    assert cloned.locked is False
    assert cloned.layout.dock.transparency_mode is DockTransparencyMode.DYNAMIC
    assert cloned.layout.dock.background_opacity == 0.25
    assert (
        cloned.layout.dock.click_action is DockClickAction.MINIMIZE_OR_PREVIEWS
    )
    assert cloned.appearance.blur.panel_blur is True
    assert cloned.appearance.blur.panel_sigma == 28
    assert (store.profile_dir("mac-dynamic") / "gtk-4.0" / "gtk.css").is_file()
    assert not app_paths.tweak_overrides_file.exists()
    assert service.get_status().active_profile_id == "mac-dynamic"
    assert service.get_tweak_state().is_dirty is False

    # Original mac-base manifest was never mutated!
    orig = store.load("mac-base")
    assert orig.layout.dock.transparency_mode is None
    assert orig.appearance.blur.panel_blur is None

    # Further tweaks on unlocked mac-dynamic can be committed directly.
    service.apply_tweaks({"dock.background-opacity": 0.45})
    assert service.get_tweak_state().can_commit_to_active is True
    committed = service.commit_tweaks_to_active()
    assert committed.layout.dock.background_opacity == 0.45
    assert service.get_tweak_state().is_dirty is False
    assert not app_paths.tweak_overrides_file.exists()
    assert fake_adapter.settings["dock.background-opacity"] == 0.45


def test_discard_restores_base_values_atomically_and_resets_unset_keys(
    app_paths: AppPaths,
    fake_adapter: FakeSystemAdapter,
    service: ThemeCraftService,
) -> None:
    # TW-03: Multiple consecutive drags preserve the initial base_values;
    # discard_tweaks batch-restores set keys and resets originally-None keys.
    assert fake_adapter.settings["dock.dock-position"] == "LEFT"
    assert fake_adapter.settings["dock.extend-height"] is True
    assert fake_adapter.settings["dock.background-opacity"] is None
    assert fake_adapter.settings["blur.panel-sigma"] is None

    service.backup_native()
    service.apply_profile(NATIVE_PROFILE_ID)

    # First tweak followed by second tweak on the same keys.
    service.apply_tweaks(
        {
            "dock.dock-position": "BOTTOM",
            "dock.extend-height": False,
            "dock.background-opacity": 0.5,
            "blur.panel-sigma": 40,
        }
    )
    service.apply_tweaks(
        {
            "dock.dock-position": "RIGHT",
            "dock.background-opacity": 0.15,
            "blur.panel-sigma": 60,
        }
    )
    fake_adapter.clear_logs()

    discard_report = service.discard_tweaks()
    assert discard_report.dry_run is False
    assert len(fake_adapter.batch_calls) == 1
    batch_dir, batch_items = fake_adapter.batch_calls[0]
    assert batch_dir == DOCK_DCONF_DIR
    assert dict(batch_items) == {
        "dock.dock-position": "LEFT",
        "dock.extend-height": True,
    }
    assert set(discard_report.reset_keys) == {
        "dock.background-opacity",
        "blur.panel-sigma",
    }
    assert fake_adapter.settings["dock.dock-position"] == "LEFT"
    assert fake_adapter.settings["dock.extend-height"] is True
    assert fake_adapter.settings["dock.background-opacity"] is None
    assert fake_adapter.settings["blur.panel-sigma"] is None
    assert not app_paths.tweak_overrides_file.exists()


def test_same_directory_tweaks_emit_single_dconf_load_batch(
    app_paths: AppPaths,
) -> None:
    # TW-04: GNOME Shell 50.1 anti-freeze rule: multiple keys in dash-to-dock
    # or blur-my-shell/panel trigger a single 'dconf load <dir>' invocation.
    runner = _BatchRecordingRunner()
    adapter = GnomeSystemAdapter(runner)
    store = ProfileStore(app_paths)
    state = StateStore(app_paths)
    baseline = NativeBaselineManager(app_paths, adapter, store)
    tweaker = VisualTweaker(
        paths=app_paths,
        adapter=adapter,
        profiles=store,
        baseline=baseline,
        state=state,
    )

    runner.calls.clear()
    tweaker.apply_tweaks(
        {
            "dock.dock-position": "BOTTOM",
            "dock.extend-height": False,
            "dock.transparency-mode": "FIXED",
            "dock.background-opacity": 0.3,
            "dock.click-action": "minimize-or-previews",
        }
    )
    dconf_loads = [
        (argv, payload)
        for argv, payload in runner.calls
        if argv[:2] == ("dconf", "load")
    ]
    assert len(dconf_loads) == 1
    argv, payload = dconf_loads[0]
    assert argv == ("dconf", "load", DOCK_DCONF_DIR)
    assert payload is not None
    assert "dock-position='BOTTOM'" in payload
    assert "extend-height=false" in payload
    assert "transparency-mode='FIXED'" in payload
    assert "background-opacity=0.3" in payload
    assert "click-action='minimize-or-previews'" in payload

    # Preset ACRYLIC groups into 3 dir loads (dock, panel, dock-blur).
    runner.calls.clear()
    tweaker.apply_preset(TweakPreset.ACRYLIC)
    preset_loads = [
        argv[2] for argv, _p in runner.calls if argv[:2] == ("dconf", "load")
    ]
    assert preset_loads == [
        DOCK_DCONF_DIR,
        BLUR_PANEL_DCONF_DIR,
        BLUR_DOCK_DCONF_DIR,
    ]


def test_all_presets_dry_run_and_validation_edge_cases(
    tmp_path: Path,
    fake_adapter: FakeSystemAdapter,
    service: ThemeCraftService,
) -> None:
    # TW-05: Dry-run performs zero writes; presets, aliases & errors verified.
    before_hash = tree_sha256(tmp_path) if any(tmp_path.iterdir()) else ""
    fake_adapter.clear_logs()

    dry = service.apply_tweak_preset("frosted", dry_run=True)
    assert dry.dry_run is True
    assert dry.preset == "acrylic"
    assert fake_adapter.write_calls == []
    assert fake_adapter.batch_calls == []
    if before_hash:
        assert tree_sha256(tmp_path) == before_hash

    for name in (
        "native",
        "clear",
        "acrylic",
        "dynamic",
        "dock-minimize",
        "dock-island",
        "dock-autohide",
    ):
        assert resolve_tweak_preset(name).value == name

    assert (
        service.apply_tweak_preset("dock-island").state.overrides[
            "dock.dock-position"
        ]
        == DockPosition.BOTTOM.value
    )

    with pytest.raises(ValidationError):
        resolve_tweak_preset("neon-cyberpunk")
    with pytest.raises(ValidationError):
        parse_tweak_assignment("missing-equals-sign")
    with pytest.raises(ValidationError):
        parse_tweak_assignment("dock.background-opacity=not-a-float")
    with pytest.raises(ValidationError):
        parse_tweak_assignment("blur.panel-blur=maybe")
    with pytest.raises(SafetyViolationError):
        parse_tweak_assignment("interface.cursor-size=48")
    with pytest.raises(ProfileNotFoundError):
        ThemeCraftService(
            AppPaths.under_root(tmp_path / "isolated"), FakeSystemAdapter()
        ).commit_tweaks_to_active()
