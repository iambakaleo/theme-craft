"""Unit tests for the transactional ThemeSwitcher, rollback and dry-run."""

from __future__ import annotations

import dataclasses
import fcntl
from pathlib import Path

import pytest

from conftest import make_sample_profile, populate_gtk4_sources
from fakes import (
    DAILY_APPINDICATORS_EXT,
    DAILY_CLIPBOARD_EXT,
    DAILY_DING_EXT,
    FakeSystemAdapter,
)
from theme_craft.core.backup import NativeBaselineManager
from theme_craft.core.constants import NATIVE_PROFILE_ID
from theme_craft.core.fs import tree_sha256
from theme_craft.core.gtk4_manager import Gtk4Manager
from theme_craft.core.paths import AppPaths
from theme_craft.core.profile_store import ProfileStore
from theme_craft.core.state_store import StateStore
from theme_craft.core.switcher import ThemeSwitcher
from theme_craft.errors import (
    InvalidProfileIdError,
    NoSnapshotError,
    RollbackFailedError,
    SwitchFailedError,
    SwitchInProgressError,
)
from theme_craft.models import (
    ActionKind,
    Gtk4Mode,
    SwitchOptions,
    ThemeComponent,
    ThemeProfile,
)


class _Harness:
    """Bundle of switcher collaborators rooted in ``app_paths``."""

    def __init__(
        self, app_paths: AppPaths, adapter: FakeSystemAdapter
    ) -> None:
        """Assemble core components for isolated switcher tests."""
        self.paths = app_paths
        self.adapter = adapter
        self.store = ProfileStore(app_paths)
        self.state = StateStore(app_paths)
        self.gtk4 = Gtk4Manager(app_paths)
        self.baseline = NativeBaselineManager(app_paths, adapter, self.store)
        self.switcher = ThemeSwitcher(
            paths=app_paths,
            adapter=adapter,
            store=self.store,
            baseline=self.baseline,
            gtk4=self.gtk4,
            state=self.state,
        )

    def add_profile(
        self,
        profile_id: str = "mac-light",
        *,
        gtk4_mode: Gtk4Mode = Gtk4Mode.SYMLINK,
        extensions: tuple[str, ...] = (
            "dash-to-dock@micxgx.gmail.com",
            "user-theme@gnome-shell-extensions.gcampax.github.com",
        ),
    ) -> ThemeProfile:
        """Create and persist a sample profile (with GTK4 source files)."""
        stored = self.store.create(
            make_sample_profile(
                profile_id, gtk4_mode=gtk4_mode, extensions=extensions
            )
        )
        if gtk4_mode is not Gtk4Mode.NONE:
            populate_gtk4_sources(
                self.store.profile_dir(profile_id), tag=profile_id
            )
        return stored


def test_normal_switch_execution_order(
    app_paths: AppPaths, fake_adapter: FakeSystemAdapter
) -> None:
    # W-01: Normal execution order: snapshot -> disable -> GTK4 -> keys ->
    # enable -> commit.
    harness = _Harness(app_paths, fake_adapter)
    harness.baseline.capture()
    harness.add_profile("mac-light", gtk4_mode=Gtk4Mode.SYMLINK)
    fake_adapter.clear_logs()

    report = harness.switcher.apply("mac-light", SwitchOptions())
    kinds = [action.kind for action in report.plan.actions]
    assert kinds[0] is ActionKind.SAVE_SNAPSHOT
    assert kinds[-1] is ActionKind.COMMIT_STATE

    first_disable = kinds.index(ActionKind.DISABLE_EXTENSION)
    install_gtk4 = kinds.index(ActionKind.INSTALL_GTK4)
    first_write = kinds.index(ActionKind.WRITE_SETTING)
    first_enable = kinds.index(ActionKind.ENABLE_EXTENSION)
    assert first_disable < install_gtk4 < first_write < first_enable

    write_methods = [call.method for call in fake_adapter.write_calls]
    assert write_methods[0] == "disable_extension"
    assert write_methods[-1] == "enable_extension"
    assert harness.state.load_state().active_profile_id == "mac-light"


def test_daily_unmanaged_extensions_untouched_with_zero_calls(
    app_paths: AppPaths, fake_adapter: FakeSystemAdapter
) -> None:
    # W-02 (①): Unmanaged daily extensions stay untouched with zero calls.
    harness = _Harness(app_paths, fake_adapter)
    harness.baseline.capture()
    harness.add_profile("mac-light")
    daily = {DAILY_CLIPBOARD_EXT, DAILY_DING_EXT, DAILY_APPINDICATORS_EXT}
    assert daily <= fake_adapter.enabled_extensions
    fake_adapter.clear_logs()

    harness.switcher.apply("mac-light", SwitchOptions())
    assert daily <= fake_adapter.enabled_extensions
    touched_exts = {
        call.target
        for call in fake_adapter.write_calls
        if call.method in {"enable_extension", "disable_extension"}
    }
    assert touched_exts.isdisjoint(daily)


def test_disables_only_currently_enabled_managed_extensions(
    app_paths: AppPaths, fake_adapter: FakeSystemAdapter
) -> None:
    # W-03 (①): Installed-but-disabled managed extensions are not disabled.
    harness = _Harness(app_paths, fake_adapter)
    fake_adapter.installed_extensions.update(
        {"ubuntu-dock@ubuntu.com", "blur-my-shell@aunetx"}
    )
    fake_adapter.enabled_extensions = {
        "ubuntu-dock@ubuntu.com",
        DAILY_CLIPBOARD_EXT,
    }
    harness.baseline.capture()
    harness.add_profile("mac-light", extensions=())
    fake_adapter.clear_logs()

    harness.switcher.apply("mac-light", SwitchOptions())
    disabled = [
        call.target
        for call in fake_adapter.write_calls
        if call.method == "disable_extension"
    ]
    assert disabled == ["ubuntu-dock@ubuntu.com"]


def test_enables_only_installed_target_extensions_and_warns_missing(
    app_paths: AppPaths, fake_adapter: FakeSystemAdapter
) -> None:
    # W-04 (①): Missing target extensions emit warning and are skipped.
    harness = _Harness(app_paths, fake_adapter)
    harness.baseline.capture()
    missing_uuid = "arcmenu@arcmenu.com"
    fake_adapter.installed_extensions.discard(missing_uuid)
    harness.add_profile(
        "mac-light",
        extensions=("dash-to-dock@micxgx.gmail.com", missing_uuid),
    )
    fake_adapter.clear_logs()

    report = harness.switcher.apply("mac-light", SwitchOptions())
    enabled = [
        call.target
        for call in fake_adapter.write_calls
        if call.method == "enable_extension"
    ]
    assert enabled == ["dash-to-dock@micxgx.gmail.com"]
    assert any(
        w.code == "extension-missing" and missing_uuid in w.message
        for w in report.plan.warnings
    )


def test_only_icons_writes_icon_theme_without_gtk4_or_extensions(
    app_paths: AppPaths, fake_adapter: FakeSystemAdapter
) -> None:
    # W-05: --only icons writes only interface.icon-theme; skips GTK4/exts.
    harness = _Harness(app_paths, fake_adapter)
    harness.baseline.capture()
    harness.add_profile("mac-light", gtk4_mode=Gtk4Mode.SYMLINK)
    fake_adapter.clear_logs()

    options = SwitchOptions(components=frozenset({ThemeComponent.ICONS}))
    report = harness.switcher.apply("mac-light", options)
    kinds = {action.kind for action in report.plan.actions}
    assert ActionKind.DISABLE_EXTENSION not in kinds
    assert ActionKind.ENABLE_EXTENSION not in kinds
    assert ActionKind.INSTALL_GTK4 not in kinds
    assert [(c.method, c.target) for c in fake_adapter.write_calls] == [
        ("write_setting", "interface.icon-theme")
    ]
    assert fake_adapter.settings["interface.gtk-theme"] == "Yaru"
    assert fake_adapter.settings["interface.icon-theme"] == "WhiteSur"


def test_only_layout_writes_button_layout_and_dock_keys(
    app_paths: AppPaths, fake_adapter: FakeSystemAdapter
) -> None:
    # W-06: --only layout writes button-layout and dock-* keys exclusively.
    harness = _Harness(app_paths, fake_adapter)
    harness.baseline.capture()
    harness.add_profile("mac-light", gtk4_mode=Gtk4Mode.COPY)
    fake_adapter.clear_logs()

    options = SwitchOptions(components=frozenset({ThemeComponent.LAYOUT}))
    harness.switcher.apply("mac-light", options)
    written_keys = {call.target for call in fake_adapter.write_calls}
    assert written_keys == {
        "wm.button-layout",
        "dock.dock-position",
        "dock.dash-max-icon-size",
        "dock.extend-height",
        "dock.dock-fixed",
        "dock.autohide",
    }
    assert not app_paths.gtk4_config_dir.exists()


@pytest.mark.parametrize(
    "fail_step",
    [
        "stage-gtk4",
        "install-gtk4",
        "write-setting",
        "enable-extension",
    ],
)
def test_fault_at_each_step_rolls_back_all_state(
    fail_step: str,
    app_paths: AppPaths,
    fake_adapter: FakeSystemAdapter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # W-07 (③): Fatal fault in GTK4/write/enable rolls everything back.
    harness = _Harness(app_paths, fake_adapter)
    harness.baseline.capture()
    harness.add_profile("base-theme", gtk4_mode=Gtk4Mode.COPY)
    harness.switcher.apply("base-theme", SwitchOptions())

    harness.add_profile(
        "target-theme",
        gtk4_mode=Gtk4Mode.SYMLINK,
        extensions=("blur-my-shell@aunetx",),
    )
    # Give target-theme distinct settings so writes occur.
    updated_target = dataclasses.replace(
        harness.store.load("target-theme"),
        appearance=dataclasses.replace(
            harness.store.load("target-theme").appearance,
            gtk_theme="Nordic",
            icon_theme="Nordzy",
        ),
    )
    harness.store.update(updated_target)

    before_settings = dict(fake_adapter.settings)
    before_exts = set(fake_adapter.enabled_extensions)
    before_gtk4_hash = tree_sha256(app_paths.gtk4_config_dir)
    before_managed = harness.gtk4.managed_entries()
    before_state = harness.state.load_state()
    boom = RuntimeError(f"boom at {fail_step}")

    if fail_step == "stage-gtk4":
        monkeypatch.setattr(
            harness.gtk4,
            "stage_managed",
            lambda *_a, **_kw: (_ for _ in ()).throw(boom),
        )
    elif fail_step == "install-gtk4":
        monkeypatch.setattr(
            harness.gtk4,
            "install",
            lambda *_a, **_kw: (_ for _ in ()).throw(boom),
        )
    elif fail_step == "write-setting":
        fake_adapter.inject_failure(
            "write_setting", "interface.icon-theme", boom
        )
    else:
        fake_adapter.inject_failure("enable_extension", "*", boom)

    with pytest.raises(SwitchFailedError) as exc_info:
        harness.switcher.apply("target-theme", SwitchOptions())

    assert exc_info.value.step == fail_step
    assert exc_info.value.rolled_back is True
    assert exc_info.value.__cause__ is boom
    assert fake_adapter.settings == before_settings
    assert fake_adapter.enabled_extensions == before_exts
    assert tree_sha256(app_paths.gtk4_config_dir) == before_gtk4_hash
    assert harness.gtk4.managed_entries() == before_managed
    assert harness.state.load_state() == before_state


def test_nth_setting_failure_restores_previous_n_minus_1_settings(
    app_paths: AppPaths, fake_adapter: FakeSystemAdapter
) -> None:
    # W-08 (③): Failure on 4th key restores the first 3 already-written keys.
    harness = _Harness(app_paths, fake_adapter)
    harness.baseline.capture()
    harness.add_profile("mac-light", gtk4_mode=Gtk4Mode.NONE)
    before_settings = dict(fake_adapter.settings)

    # APPEARANCE_KEYS order: gtk-theme(1), color-scheme(2), accent-color(3),
    # user-theme.name(4) -> fail on 4th!
    fake_adapter.inject_failure(
        "write_setting", "user-theme.name", RuntimeError("4th key failed")
    )
    with pytest.raises(SwitchFailedError) as exc_info:
        harness.switcher.apply("mac-light", SwitchOptions())

    assert exc_info.value.step == "write-setting"
    assert fake_adapter.settings == before_settings


def test_rollback_failure_raises_rollback_failed_and_keeps_snapshot(
    app_paths: AppPaths, fake_adapter: FakeSystemAdapter
) -> None:
    # W-09 (③): If undo also fails -> RollbackFailedError & snapshot kept.
    harness = _Harness(app_paths, fake_adapter)
    harness.baseline.capture()
    harness.add_profile("mac-light", gtk4_mode=Gtk4Mode.NONE)

    orig_err = RuntimeError("forward write failed")
    undo_err = RuntimeError("undo re-enable failed")
    fake_adapter.inject_failure("write_setting", "*", orig_err)
    fake_adapter.inject_failure(
        "enable_extension", "ubuntu-dock@ubuntu.com", undo_err
    )

    with pytest.raises(RollbackFailedError) as exc_info:
        harness.switcher.apply("mac-light", SwitchOptions())

    err = exc_info.value
    assert err.original_error is orig_err
    assert err.rollback_errors == (undo_err,)
    assert err.rolled_back is False
    assert harness.state.has_snapshot() is True
    saved = harness.state.load_snapshot()
    assert saved.settings["interface.gtk-theme"] == "Yaru"


def test_dry_run_has_zero_side_effects_and_matches_real_plan(
    tmp_path: Path, app_paths: AppPaths, fake_adapter: FakeSystemAdapter
) -> None:
    # W-10 (⑤): dry-run performs 0 writes, leaves tmp_path hash identical,
    # and produces the exact action sequence executed by a real switch.
    harness = _Harness(app_paths, fake_adapter)
    harness.baseline.capture()
    harness.add_profile("mac-light", gtk4_mode=Gtk4Mode.SYMLINK)
    fake_adapter.clear_logs()
    before_tree = tree_sha256(tmp_path)

    dry_report = harness.switcher.apply(
        "mac-light", SwitchOptions(dry_run=True)
    )
    assert dry_report.dry_run is True
    assert dry_report.executed_actions == 0
    assert fake_adapter.write_calls == []
    assert tree_sha256(tmp_path) == before_tree
    assert not app_paths.state_file.exists()

    real_report = harness.switcher.apply(
        "mac-light", SwitchOptions(dry_run=False)
    )
    assert dry_report.plan.actions == real_report.plan.actions


def test_dry_run_without_baseline_plans_capture_without_writing(
    tmp_path: Path, app_paths: AppPaths, fake_adapter: FakeSystemAdapter
) -> None:
    # W-11 (⑤): dry-run without baseline plans CAPTURE_BASELINE, 0 writes.
    harness = _Harness(app_paths, fake_adapter)
    harness.add_profile("mac-light", gtk4_mode=Gtk4Mode.NONE)
    fake_adapter.clear_logs()
    before_tree = tree_sha256(tmp_path)

    report = harness.switcher.apply("mac-light", SwitchOptions(dry_run=True))
    assert report.plan.actions[0].kind is ActionKind.CAPTURE_BASELINE
    assert harness.baseline.exists() is False
    assert fake_adapter.write_calls == []
    assert tree_sha256(tmp_path) == before_tree


def test_first_real_switch_auto_captures_native_baseline(
    app_paths: AppPaths, fake_adapter: FakeSystemAdapter
) -> None:
    # W-12: First real apply automatically captures and locks ubuntu-native.
    harness = _Harness(app_paths, fake_adapter)
    harness.add_profile("mac-light", gtk4_mode=Gtk4Mode.NONE)
    assert harness.baseline.exists() is False

    harness.switcher.apply("mac-light", SwitchOptions())
    assert harness.baseline.exists() is True
    assert harness.store.exists(NATIVE_PROFILE_ID) is True
    assert harness.baseline.load().settings["interface.gtk-theme"] == "Yaru"
    assert fake_adapter.settings["interface.gtk-theme"] == "WhiteSur-Light"


def test_invalid_or_traversal_id_rejected_before_any_side_effect(
    tmp_path: Path, app_paths: AppPaths, fake_adapter: FakeSystemAdapter
) -> None:
    # W-13 (④): Traversal IDs fail before creating lock/state or writes.
    harness = _Harness(app_paths, fake_adapter)
    before_tree = tree_sha256(tmp_path)
    with pytest.raises(InvalidProfileIdError):
        harness.switcher.apply("../etc", SwitchOptions())
    assert fake_adapter.all_calls == []
    assert tree_sha256(tmp_path) == before_tree


def test_rollback_last_restores_snapshot_and_missing_raises(
    app_paths: AppPaths, fake_adapter: FakeSystemAdapter
) -> None:
    # W-14: rollback_last restores previous snapshot; missing raises error.
    harness = _Harness(app_paths, fake_adapter)
    with pytest.raises(NoSnapshotError):
        harness.switcher.rollback_last()

    harness.baseline.capture()
    before_settings = dict(fake_adapter.settings)
    before_exts = set(fake_adapter.enabled_extensions)
    harness.add_profile("mac-light", gtk4_mode=Gtk4Mode.COPY)

    harness.switcher.apply("mac-light", SwitchOptions())
    assert fake_adapter.settings["interface.gtk-theme"] == "WhiteSur-Light"
    assert (app_paths.gtk4_config_dir / "gtk.css").is_file()

    harness.switcher.rollback_last()
    assert fake_adapter.settings == before_settings
    assert fake_adapter.enabled_extensions == before_exts
    assert not (app_paths.gtk4_config_dir / "gtk.css").exists()
    assert harness.state.load_state().active_profile_id is None


def test_concurrent_lock_raises_switch_in_progress(
    app_paths: AppPaths, fake_adapter: FakeSystemAdapter
) -> None:
    # W-15: Held flock on lock_file raises SwitchInProgressError immediately.
    harness = _Harness(app_paths, fake_adapter)
    harness.baseline.capture()
    harness.add_profile("mac-light", gtk4_mode=Gtk4Mode.NONE)

    app_paths.lock_file.parent.mkdir(parents=True, exist_ok=True)
    with app_paths.lock_file.open("a+") as held:
        fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            with pytest.raises(SwitchInProgressError):
                harness.switcher.apply("mac-light", SwitchOptions())
        finally:
            fcntl.flock(held.fileno(), fcntl.LOCK_UN)


def test_unsupported_setting_key_skipped_with_warning(
    app_paths: AppPaths, fake_adapter: FakeSystemAdapter
) -> None:
    # W-16: Unsupported key (e.g. accent-color on older GNOME) is skipped.
    fake_adapter.unsupported_keys.add("interface.accent-color")
    harness = _Harness(app_paths, fake_adapter)
    harness.baseline.capture()
    harness.add_profile("mac-light", gtk4_mode=Gtk4Mode.NONE)
    fake_adapter.clear_logs()

    report = harness.switcher.apply("mac-light", SwitchOptions())
    written = {call.target for call in fake_adapter.write_calls}
    assert "interface.accent-color" not in written
    assert any(
        w.code == "unsupported-key" and "accent-color" in w.message
        for w in report.plan.warnings
    )


def test_switch_to_native_strict_restore_resets_unset_dconf_keys(
    app_paths: AppPaths, fake_adapter: FakeSystemAdapter
) -> None:
    # W-17: Switching back to ubuntu-native resets keys that were unset.
    assert fake_adapter.settings["user-theme.name"] is None
    assert fake_adapter.settings["dock.autohide"] is None
    harness = _Harness(app_paths, fake_adapter)
    harness.baseline.capture()
    harness.add_profile("mac-light", gtk4_mode=Gtk4Mode.NONE)

    harness.switcher.apply("mac-light", SwitchOptions())
    assert fake_adapter.settings["user-theme.name"] == "WhiteSur-Light"
    assert fake_adapter.settings["dock.autohide"] is True
    fake_adapter.clear_logs()

    report = harness.switcher.apply(NATIVE_PROFILE_ID, SwitchOptions())
    resets = {
        action.target
        for action in report.plan.actions
        if action.kind is ActionKind.RESET_SETTING
    }
    assert {"user-theme.name", "dock.autohide"} <= resets
    assert fake_adapter.settings["user-theme.name"] is None
    assert fake_adapter.settings["dock.autohide"] is None


def test_partial_switch_without_extensions_skips_extension_calls(
    app_paths: AppPaths, fake_adapter: FakeSystemAdapter
) -> None:
    # W-18: Partial apply excluding EXTENSIONS makes 0 extension calls during
    # save-snapshot AND rollback, preserving user-enabled managed extensions.
    fake_adapter.enabled_extensions.update(
        {"ubuntu-dock@ubuntu.com", "blur-my-shell@aunetx"}
    )
    harness = _Harness(app_paths, fake_adapter)
    harness.baseline.capture()
    harness.add_profile(
        "mac-light",
        gtk4_mode=Gtk4Mode.COPY,
        extensions=("dash-to-dock@micxgx.gmail.com",),
    )
    before_exts = set(fake_adapter.enabled_extensions)
    fake_adapter.clear_logs()

    options = SwitchOptions(
        components=frozenset({ThemeComponent.THEME, ThemeComponent.ICONS})
    )
    harness.switcher.apply("mac-light", options)

    ext_methods = {
        "list_enabled_extensions",
        "list_installed_extensions",
        "enable_extension",
        "disable_extension",
    }
    assert [c for c in fake_adapter.all_calls if c.method in ext_methods] == []
    snapshot = harness.state.load_snapshot()
    assert snapshot.enabled_managed_extensions is None
    assert fake_adapter.enabled_extensions == before_exts
    assert fake_adapter.settings["interface.gtk-theme"] == "WhiteSur-Light"

    # Rollback of that partial switch must also make 0 extension calls and
    # never disable the user's existing managed extensions.
    fake_adapter.clear_logs()
    harness.switcher.rollback_last()
    assert [c for c in fake_adapter.all_calls if c.method in ext_methods] == []
    assert fake_adapter.enabled_extensions == before_exts
    assert fake_adapter.settings["interface.gtk-theme"] == "Yaru"


def test_legacy_snapshot_json_with_extension_list_still_rolls_back(
    app_paths: AppPaths, fake_adapter: FakeSystemAdapter
) -> None:
    # W-19: Legacy snapshot JSON storing enabled_managed_extensions as a list
    # remains backwards-compatible and restores extensions on rollback.
    harness = _Harness(app_paths, fake_adapter)
    harness.baseline.capture()
    harness.add_profile("mac-light", gtk4_mode=Gtk4Mode.NONE)
    harness.switcher.apply("mac-light", SwitchOptions())

    raw_text = app_paths.rollback_file.read_text(encoding="utf-8")
    assert '"enabled_managed_extensions": [' in raw_text
    loaded = harness.state.load_snapshot()
    assert loaded.enabled_managed_extensions == frozenset(
        {"ubuntu-dock@ubuntu.com"}
    )

    harness.switcher.rollback_last()
    assert "ubuntu-dock@ubuntu.com" in fake_adapter.enabled_extensions


def test_shared_managed_extensions_not_restarted_preventing_dock_flicker(
    app_paths: AppPaths, fake_adapter: FakeSystemAdapter
) -> None:
    # W-20: Shared managed extensions (e.g. ubuntu-dock@ubuntu.com) stay
    # untouched across switches; only symmetric differences are toggled.
    shared_dock = "ubuntu-dock@ubuntu.com"
    old_only = "user-theme@gnome-shell-extensions.gcampax.github.com"
    new_only = "blur-my-shell@aunetx"
    fake_adapter.installed_extensions.update({shared_dock, old_only, new_only})
    fake_adapter.enabled_extensions = {
        shared_dock,
        old_only,
        DAILY_DING_EXT,
        DAILY_APPINDICATORS_EXT,
    }

    harness = _Harness(app_paths, fake_adapter)
    harness.baseline.capture()
    harness.add_profile(
        "macos-glass",
        gtk4_mode=Gtk4Mode.NONE,
        extensions=(shared_dock, new_only),
    )
    fake_adapter.clear_logs()

    plan = harness.switcher.plan("macos-glass", SwitchOptions())
    disabled_in_plan = [
        a.target
        for a in plan.actions
        if a.kind is ActionKind.DISABLE_EXTENSION
    ]
    enabled_in_plan = [
        a.target for a in plan.actions if a.kind is ActionKind.ENABLE_EXTENSION
    ]
    assert disabled_in_plan == [old_only]
    assert enabled_in_plan == [new_only]
    assert shared_dock not in disabled_in_plan
    assert shared_dock not in enabled_in_plan

    report = harness.switcher.apply("macos-glass", SwitchOptions())
    assert report.plan.actions == plan.actions
    ext_calls = [
        (c.method, c.target)
        for c in fake_adapter.write_calls
        if c.method in {"disable_extension", "enable_extension"}
    ]
    assert ext_calls == [
        ("disable_extension", old_only),
        ("enable_extension", new_only),
    ]
    assert fake_adapter.enabled_extensions == {
        shared_dock,
        new_only,
        DAILY_DING_EXT,
        DAILY_APPINDICATORS_EXT,
    }

    # Switching to another profile with the exact same extensions produces
    # zero extension disable/enable actions at all.
    harness.add_profile(
        "macos-glass-v2",
        gtk4_mode=Gtk4Mode.NONE,
        extensions=(shared_dock, new_only),
    )
    fake_adapter.clear_logs()
    second = harness.switcher.apply("macos-glass-v2", SwitchOptions())
    second_ext_actions = [
        a
        for a in second.plan.actions
        if a.kind
        in {ActionKind.DISABLE_EXTENSION, ActionKind.ENABLE_EXTENSION}
    ]
    assert second_ext_actions == []


def test_differential_extension_switch_failure_rolls_back_accurately(
    app_paths: AppPaths, fake_adapter: FakeSystemAdapter
) -> None:
    # W-21: If a switch with shared + differential extensions fails midway,
    # undo restores the exact initial enabled set without flickering shared.
    shared_dock = "ubuntu-dock@ubuntu.com"
    old_only = "user-theme@gnome-shell-extensions.gcampax.github.com"
    new_first = "blur-my-shell@aunetx"
    new_second = "rounded-window-corners@fxgn"
    fake_adapter.installed_extensions.update(
        {shared_dock, old_only, new_first, new_second}
    )
    fake_adapter.enabled_extensions = {
        shared_dock,
        old_only,
        DAILY_CLIPBOARD_EXT,
    }
    before_exts = set(fake_adapter.enabled_extensions)

    harness = _Harness(app_paths, fake_adapter)
    harness.baseline.capture()
    harness.add_profile(
        "glass-target",
        gtk4_mode=Gtk4Mode.NONE,
        extensions=(shared_dock, new_first, new_second),
    )
    fake_adapter.clear_logs()
    fake_adapter.inject_failure(
        "enable_extension", new_second, RuntimeError("second enable failed")
    )

    with pytest.raises(SwitchFailedError) as exc_info:
        harness.switcher.apply("glass-target", SwitchOptions())

    assert exc_info.value.step == "enable-extension"
    assert exc_info.value.rolled_back is True
    assert fake_adapter.enabled_extensions == before_exts
    touched_dock = [
        c for c in fake_adapter.write_calls if c.target == shared_dock
    ]
    assert touched_dock == []


def test_disable_failure_hard_slot_conflict_skips_target_and_suppresses(
    app_paths: AppPaths, fake_adapter: FakeSystemAdapter
) -> None:
    # W-22: Hard slot conflict (old ubuntu-dock fails to disable while target
    # wants dash-to-panel + blur-my-shell) -> skips enabling dash-to-panel,
    # enables blur-my-shell, writes disabled-extensions fallback, and commits.
    from theme_craft.errors import CommandFailedError

    old_dock = "ubuntu-dock@ubuntu.com"
    new_panel = "dash-to-panel@jderose9.github.io"
    new_blur = "blur-my-shell@aunetx"
    fake_adapter.installed_extensions.update({old_dock, new_panel, new_blur})
    fake_adapter.enabled_extensions = {old_dock, DAILY_DING_EXT}

    harness = _Harness(app_paths, fake_adapter)
    harness.baseline.capture()
    harness.add_profile(
        "win-panel",
        gtk4_mode=Gtk4Mode.COPY,
        extensions=(new_panel, new_blur),
    )
    fake_adapter.clear_logs()
    fake_adapter.inject_failure(
        "disable_extension",
        old_dock,
        CommandFailedError(
            ["gnome-extensions", "disable", old_dock], 1, "locked"
        ),
    )

    report = harness.switcher.apply("win-panel", SwitchOptions())
    assert harness.state.load_state().active_profile_id == "win-panel"
    assert fake_adapter.settings["interface.gtk-theme"] == "WhiteSur-Light"
    assert new_blur in fake_adapter.enabled_extensions
    assert new_panel not in fake_adapter.enabled_extensions
    assert old_dock in fake_adapter.disabled_extensions_dconf
    assert any(
        w.code == "extension-hard-conflict"
        and old_dock in w.message
        and new_panel in w.message
        for w in report.plan.warnings
    )


def test_disable_failure_soft_conflict_continues_and_suppresses_in_dconf(
    app_paths: AppPaths, fake_adapter: FakeSystemAdapter
) -> None:
    # W-23: Soft conflict (old user-theme fails to disable while target only
    # enables blur-my-shell in a different slot) -> switch completes cleanly
    # and suppresses old extension in disabled-extensions for next login.
    old_theme = "user-theme@gnome-shell-extensions.gcampax.github.com"
    new_blur = "blur-my-shell@aunetx"
    fake_adapter.installed_extensions.update({old_theme, new_blur})
    fake_adapter.enabled_extensions = {old_theme, DAILY_CLIPBOARD_EXT}

    harness = _Harness(app_paths, fake_adapter)
    harness.baseline.capture()
    harness.add_profile(
        "blur-only",
        gtk4_mode=Gtk4Mode.NONE,
        extensions=(new_blur,),
    )
    fake_adapter.clear_logs()
    fake_adapter.inject_failure(
        "disable_extension", old_theme, RuntimeError("D-Bus timeout")
    )

    report = harness.switcher.apply("blur-only", SwitchOptions())
    assert harness.state.load_state().active_profile_id == "blur-only"
    assert new_blur in fake_adapter.enabled_extensions
    assert old_theme in fake_adapter.disabled_extensions_dconf
    assert any(
        w.code == "extension-soft-conflict" and old_theme in w.message
        for w in report.plan.warnings
    )


def test_gnome_adapter_suppress_extension_preserves_user_entries() -> None:
    # W-24: GnomeSystemAdapter.suppress_extension_in_dconf appends without
    # dropping unmanaged user-disabled extensions and blocks unmanaged UUIDs.
    from fakes import FakeCommandRunner
    from theme_craft.adapters.gnome import GnomeSystemAdapter
    from theme_craft.core.constants import SHELL_DISABLED_EXTENSIONS_DCONF_PATH
    from theme_craft.errors import SafetyViolationError

    runner = FakeCommandRunner()
    runner.set_response(
        ["dconf", "read", SHELL_DISABLED_EXTENSIONS_DCONF_PATH],
        stdout="['ding@rastersoft.com']\n",
    )
    adapter = GnomeSystemAdapter(runner)

    with pytest.raises(SafetyViolationError):
        adapter.suppress_extension_in_dconf(DAILY_DING_EXT)

    assert (
        adapter.suppress_extension_in_dconf("ubuntu-dock@ubuntu.com") is True
    )
    assert (
        "dconf",
        "write",
        SHELL_DISABLED_EXTENSIONS_DCONF_PATH,
        "['ding@rastersoft.com', 'ubuntu-dock@ubuntu.com']",
    ) in runner.calls

    # Idempotent when already present in disabled-extensions.
    runner.calls.clear()
    runner.set_response(
        ["dconf", "read", SHELL_DISABLED_EXTENSIONS_DCONF_PATH],
        stdout="['ding@rastersoft.com', 'ubuntu-dock@ubuntu.com']\n",
    )
    assert (
        adapter.suppress_extension_in_dconf("ubuntu-dock@ubuntu.com") is True
    )
    assert len(runner.calls) == 1
