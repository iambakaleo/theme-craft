"""Unit tests for pure-Python GTK4 UI presenters and headless import."""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest

from conftest import make_sample_profile
from theme_craft.core.constants import NATIVE_PROFILE_ID
from theme_craft.core.paths import AppPaths
from theme_craft.core.profile_store import ProfileStore
from theme_craft.core.service import ThemeCraftService
from theme_craft.core.store_api import NullStoreProvider, StoreUnavailableError
from theme_craft.ui.presenters import (
    build_import_security_view,
    build_my_profiles_view,
    build_profile_rows,
    build_store_view,
)


def test_build_profile_rows_orders_native_first_with_badges(
    app_paths: AppPaths, service: ThemeCraftService
) -> None:
    # U-01: build_profile_rows orders ubuntu-native first with badges.
    ProfileStore(app_paths).create(
        make_sample_profile("alpha-light", name="Alpha Light")
    )
    service.backup_native()
    service.apply_profile("alpha-light")

    rows = build_profile_rows(service)
    assert [row.profile_id for row in rows] == [
        NATIVE_PROFILE_ID,
        "alpha-light",
    ]
    assert rows[0].is_locked is True
    assert rows[0].badges == ("锁定",)
    assert rows[1].is_active is True
    assert rows[1].badges == ("当前",)

    full_view = build_my_profiles_view(service)
    assert full_view.empty_state is None
    assert full_view.active_profile_id == "alpha-light"


def test_build_my_profiles_view_empty_state_when_no_profiles(
    service: ThemeCraftService,
) -> None:
    # U-02: Empty profile store returns backup-native guidance empty state.
    view = build_my_profiles_view(service)
    assert view.rows == ()
    assert view.active_profile_id is None
    assert view.empty_state is not None
    assert "backup-native" in view.empty_state.description


def test_null_store_provider_and_store_security_views(
    tmp_path: Path, service: ThemeCraftService
) -> None:
    # U-03: NullStoreProvider returns empty items and raises on fetch/download.
    provider = NullStoreProvider()
    assert provider.available is False
    assert tuple(provider.search("nord")) == ()
    with pytest.raises(StoreUnavailableError):
        provider.fetch_details("nord")
    with pytest.raises(StoreUnavailableError):
        provider.download("nord", tmp_path)

    store_view = build_store_view(provider)
    assert store_view.available is False
    assert store_view.items == ()
    assert "即将推出" in store_view.placeholder.title

    security_view = build_import_security_view(service)
    assert len(security_view.red_lines) == 7
    assert len(security_view.managed_extensions) == 12


@pytest.mark.filterwarnings("ignore::DeprecationWarning:gi.*")
def test_ui_window_imports_without_display_connection() -> None:
    # U-04: Auto-skip without gi/GTK4/Adw; import module without window.
    gi = pytest.importorskip("gi")
    try:
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
    except ValueError as exc:
        pytest.skip(f"GTK4/Libadwaita typelibs not installed: {exc}")

    window_module = importlib.import_module("theme_craft.ui.window")
    assert hasattr(window_module, "MainWindow")
