"""Unit tests for native Ubuntu baseline capture and locking."""

from __future__ import annotations

import json

import pytest

from fakes import (
    DAILY_APPINDICATORS_EXT,
    DAILY_CLIPBOARD_EXT,
    DAILY_DING_EXT,
    FakeSystemAdapter,
)
from theme_craft.core.backup import NativeBaselineManager
from theme_craft.core.constants import (
    APPEARANCE_KEYS_BY_ID,
    ARCHIVE_DCONF_PATHS,
    FORBIDDEN_DCONF_PREFIXES,
    FORBIDDEN_KEYS,
    MANAGED_EXTENSION_UUIDS,
    NATIVE_PROFILE_ID,
)
from theme_craft.core.paths import AppPaths
from theme_craft.core.profile_store import ProfileStore
from theme_craft.errors import BaselineExistsError, BaselineMissingError


def _make_manager(
    app_paths: AppPaths, fake_adapter: FakeSystemAdapter
) -> tuple[NativeBaselineManager, ProfileStore]:
    """Create a baseline manager and profile store wired to test paths."""
    store = ProfileStore(app_paths)
    return NativeBaselineManager(app_paths, fake_adapter, store), store


def test_capture_writes_baseline_and_locked_native_manifest(
    app_paths: AppPaths, fake_adapter: FakeSystemAdapter
) -> None:
    # B-01: capture() persists native.json, archives and locked ubuntu-native.
    manager, store = _make_manager(app_paths, fake_adapter)
    with pytest.raises(BaselineMissingError):
        manager.load()

    captured = manager.capture()
    assert manager.exists() is True
    assert app_paths.baseline_file.is_file()
    loaded = manager.load()
    assert loaded == captured
    assert loaded.shell_version == "48.0"

    native_profile = store.load(NATIVE_PROFILE_ID)
    assert native_profile.locked is True
    assert native_profile.strict_restore is True
    assert native_profile.appearance.gtk_theme == "Yaru"

    dconf_archives = list(app_paths.baseline_dir.glob("native-*.dconf"))
    assert len(dconf_archives) == len(ARCHIVE_DCONF_PATHS)


def test_capture_reads_only_whitelisted_keys_and_archive_paths(
    app_paths: AppPaths, fake_adapter: FakeSystemAdapter
) -> None:
    # B-02: Only APPEARANCE_KEYS are read and only ARCHIVE_DCONF_PATHS dumped.
    manager, _ = _make_manager(app_paths, fake_adapter)
    manager.capture()

    read_keys = {
        call.target
        for call in fake_adapter.read_calls
        if call.method == "read_setting"
    }
    assert read_keys == set(APPEARANCE_KEYS_BY_ID)

    dumped_paths = {
        call.target
        for call in fake_adapter.read_calls
        if call.method == "dump_dconf_path"
    }
    assert dumped_paths == set(ARCHIVE_DCONF_PATHS)
    assert "/org/gnome/desktop/interface/" not in dumped_paths


def test_capture_records_only_managed_enabled_extensions(
    app_paths: AppPaths, fake_adapter: FakeSystemAdapter
) -> None:
    # B-03 (①): Daily unmanaged extensions never enter the native baseline.
    fake_adapter.enabled_extensions = {
        "ubuntu-dock@ubuntu.com",
        "blur-my-shell@aunetx",
        DAILY_DING_EXT,
        DAILY_APPINDICATORS_EXT,
        DAILY_CLIPBOARD_EXT,
    }
    manager, store = _make_manager(app_paths, fake_adapter)
    baseline = manager.capture()

    assert baseline.enabled_managed_extensions <= MANAGED_EXTENSION_UUIDS
    assert baseline.enabled_managed_extensions == frozenset(
        {"ubuntu-dock@ubuntu.com", "blur-my-shell@aunetx"}
    )
    assert DAILY_DING_EXT not in baseline.enabled_managed_extensions
    assert DAILY_CLIPBOARD_EXT not in store.load(NATIVE_PROFILE_ID).extensions


def test_capture_requires_force_when_exists_and_rotates_backup(
    app_paths: AppPaths, fake_adapter: FakeSystemAdapter
) -> None:
    # B-04: Without force -> BaselineExistsError; with force -> rotates .bak.
    manager, _ = _make_manager(app_paths, fake_adapter)
    first = manager.capture()

    with pytest.raises(BaselineExistsError):
        manager.capture(force=False)

    fake_adapter.settings["interface.gtk-theme"] = "Yaru-dark"
    second = manager.capture(force=True)
    assert second.settings["interface.gtk-theme"] == "Yaru-dark"
    assert second.captured_at != first.captured_at

    rotated = list(app_paths.state_dir.glob("baseline.bak.*"))
    assert len(rotated) == 1
    old_data = json.loads(
        (rotated[0] / "native.json").read_text(encoding="utf-8")
    )
    assert old_data["settings"]["interface.gtk-theme"] == "Yaru"


def test_baseline_files_contain_no_blacklisted_keys(
    app_paths: AppPaths, fake_adapter: FakeSystemAdapter
) -> None:
    # B-05: Persisted baseline JSON & native manifest hold zero forbidden keys.
    manager, store = _make_manager(app_paths, fake_adapter)
    manager.capture()

    baseline_text = app_paths.baseline_file.read_text(encoding="utf-8")
    manifest_text = (
        store.profile_dir(NATIVE_PROFILE_ID) / "manifest.json"
    ).read_text(encoding="utf-8")
    for forbidden_key in FORBIDDEN_KEYS:
        assert forbidden_key not in baseline_text
        assert forbidden_key not in manifest_text
    for prefix in FORBIDDEN_DCONF_PREFIXES:
        assert prefix not in baseline_text
        assert prefix not in manifest_text


def test_capture_makes_zero_mutating_system_calls(
    app_paths: AppPaths, fake_adapter: FakeSystemAdapter
) -> None:
    # B-06: Baseline capture is strictly read-only toward the host session.
    manager, _ = _make_manager(app_paths, fake_adapter)
    manager.capture()
    assert fake_adapter.write_calls == []
