"""Unit tests for the ThemeCraftService facade."""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import make_sample_profile, populate_gtk4_sources
from fakes import (
    DAILY_APPINDICATORS_EXT,
    DAILY_CLIPBOARD_EXT,
    DAILY_DING_EXT,
    FakeSystemAdapter,
)
from theme_craft.core.constants import MANAGED_EXTENSIONS, NATIVE_PROFILE_ID
from theme_craft.core.gtk4_manager import Gtk4Manager
from theme_craft.core.paths import AppPaths
from theme_craft.core.profile_store import ProfileStore
from theme_craft.core.service import ThemeCraftService
from theme_craft.core.state_store import StateStore
from theme_craft.errors import BaselineMissingError, ProfileLockedError
from theme_craft.models import AppState, Gtk4Assets, Gtk4Mode


def test_delete_active_profile_reverts_to_native_first(
    app_paths: AppPaths,
    fake_adapter: FakeSystemAdapter,
    service: ThemeCraftService,
) -> None:
    # SV-01: Deleting active profile reverts to ubuntu-native before deletion.
    service.backup_native()
    ProfileStore(app_paths).create(make_sample_profile("mac-light"))
    service.apply_profile("mac-light")
    assert fake_adapter.settings["interface.gtk-theme"] == "WhiteSur-Light"
    fake_adapter.clear_logs()

    report = service.delete_profile("mac-light")
    assert report.reverted_to_native is True
    assert fake_adapter.settings["interface.gtk-theme"] == "Yaru"
    assert service.get_status().active_profile_id == NATIVE_PROFILE_ID
    assert not ProfileStore(app_paths).exists("mac-light")
    assert any(
        c.method == "write_setting" and c.value == "Yaru"
        for c in fake_adapter.write_calls
    )


def test_delete_active_profile_without_baseline_fails_and_keeps_profile(
    app_paths: AppPaths, service: ThemeCraftService
) -> None:
    # SV-02: Active profile deletion without native baseline aborts safely.
    store = ProfileStore(app_paths)
    store.create(make_sample_profile("mac-light"))
    StateStore(app_paths).save_state(
        AppState(
            active_profile_id="mac-light", last_switch_at="2026-12-30T00Z"
        )
    )

    with pytest.raises(BaselineMissingError):
        service.delete_profile("mac-light")
    assert store.exists("mac-light") is True


def test_save_profile_records_only_managed_extensions_and_exports_gtk4(
    tmp_path: Path,
    app_paths: AppPaths,
    fake_adapter: FakeSystemAdapter,
    service: ThemeCraftService,
) -> None:
    # SV-03: save_profile records only managed extensions and managed GTK4.
    fake_adapter.enabled_extensions = {
        "ubuntu-dock@ubuntu.com",
        "blur-my-shell@aunetx",
        DAILY_DING_EXT,
        DAILY_APPINDICATORS_EXT,
        DAILY_CLIPBOARD_EXT,
    }
    src_dir = populate_gtk4_sources(tmp_path / "src-assets", ("gtk.css",))
    Gtk4Manager(app_paths).install(
        Gtk4Assets(Gtk4Mode.SYMLINK, "gtk-4.0", ("gtk.css",)), src_dir
    )

    saved = service.save_profile(
        "my-snapshot", name="我的桌面快照", description="日常外观"
    )
    assert saved.extensions == (
        "blur-my-shell@aunetx",
        "ubuntu-dock@ubuntu.com",
    )
    assert DAILY_DING_EXT not in saved.extensions
    assert saved.gtk4.mode is Gtk4Mode.COPY
    assert saved.gtk4.entries == ("gtk.css",)


def test_save_profile_ubuntu_native_raises_locked(
    service: ThemeCraftService,
) -> None:
    # SV-04 (②): save_profile('ubuntu-native') raises ProfileLockedError.
    with pytest.raises(ProfileLockedError):
        service.save_profile(NATIVE_PROFILE_ID, name="Attempt")

    service.backup_native()
    with pytest.raises(ProfileLockedError):
        service.save_profile(NATIVE_PROFILE_ID, name="Attempt", update=True)


def test_get_status_aggregates_desktop_and_store_fields(
    app_paths: AppPaths,
    service: ThemeCraftService,
) -> None:
    # SV-05: get_status() accurately summarises baseline, active profile, exts.
    initial = service.get_status()
    assert initial.active_profile_id is None
    assert initial.baseline_captured_at is None
    assert initial.snapshot_available is False
    assert initial.shell_version == "48.0"
    assert len(initial.extensions) == len(MANAGED_EXTENSIONS)

    baseline = service.backup_native()
    ProfileStore(app_paths).create(make_sample_profile("mac-light"))
    service.apply_profile("mac-light")

    after = service.get_status()
    assert after.active_profile_id == "mac-light"
    assert after.baseline_captured_at == baseline.captured_at
    assert after.snapshot_available is True
    assert after.warnings == ()
