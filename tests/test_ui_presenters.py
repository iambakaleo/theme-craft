"""Unit tests for pure-Python GTK4 UI presenters and headless import."""

from __future__ import annotations

import dataclasses
import importlib
import json
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from conftest import make_sample_profile
from fakes import FakeSystemAdapter
from theme_craft.core.constants import NATIVE_PROFILE_ID
from theme_craft.core.paths import AppPaths
from theme_craft.core.profile_store import ProfileStore
from theme_craft.core.service import ThemeCraftService
from theme_craft.core.store_api import NullStoreProvider, StoreUnavailableError
from theme_craft.errors import (
    AdapterError,
    BaselineExistsError,
    BaselineMissingError,
    CatalogError,
    ChecksumMismatchError,
    CommandFailedError,
    CommandNotFoundError,
    CommandTimeoutError,
    DownloadError,
    Gtk4ConflictError,
    InvalidProfileIdError,
    ManifestError,
    NoSnapshotError,
    PackageError,
    ProfileExistsError,
    ProfileLockedError,
    ProfileNotFoundError,
    RollbackFailedError,
    SafetyViolationError,
    StoreError,
    StoreItemNotFoundError,
    SwitchFailedError,
    SwitchInProgressError,
    ThemeCraftError,
    UnsafePackageError,
    ValidationError,
)
from theme_craft.models import (
    ALL_COMPONENTS,
    DockTransparencyMode,
    ExtensionDeploymentPlan,
    ExtensionOwnership,
    ImportInspectionReport,
    StoreSource,
    ThemeComponent,
    ValidationIssue,
)
from theme_craft.models.settings import SettingValue
from theme_craft.ui.presenters import (
    DebouncedBatcher,
    ProfileRowViewModel,
    build_click_minimize_patch,
    build_desktop_integration_view,
    build_diagnostics_view,
    build_extension_clean_confirm_view,
    build_extension_install_confirm_view,
    build_floating_island_patch,
    build_import_preflight_view,
    build_import_security_view,
    build_missing_extensions_prompt_view,
    build_my_profiles_view,
    build_profile_rows,
    build_safe_mode_view,
    build_smart_autohide_patch,
    build_store_settings_view,
    build_store_view,
    build_switch_options,
    build_tweaker_page_view,
    default_export_filename,
    ensure_profile_deletable,
    format_byte_size,
    format_download_progress,
    format_error_feedback,
    inspect_activated_package,
    list_component_choices,
    list_tweak_preset_choices,
    prepare_delete_profile,
    resolve_gui_launch_options,
    should_prompt_missing_extensions,
    summarize_dock_feel,
    summarize_selected_components,
    summarize_visual_controls,
    transparency_mode_from_index,
    validate_gui_archive_argument,
    validate_import_target_form,
    validate_save_profile_form,
    validate_store_settings_form,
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
    assert rows[0].can_delete is False
    assert rows[0].can_apply is True
    assert rows[0].badges == ("锁定",)
    assert rows[1].is_active is True
    assert rows[1].can_delete is True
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
    assert security_view.has_baseline is False
    assert len(security_view.red_lines) == 7
    assert len(security_view.managed_extensions) == 12

    service.backup_native()
    updated_security = build_import_security_view(service)
    assert updated_security.has_baseline is True


def test_component_selection_options_and_empty_rejection() -> None:
    choices = list_component_choices()
    assert {item.component for item in choices} == ALL_COMPONENTS
    assert len(choices) == 7

    all_opts = build_switch_options(item.component for item in choices)
    assert all_opts.components == ALL_COMPONENTS
    assert all_opts.dry_run is False
    assert "全部组件" in summarize_selected_components(ALL_COMPONENTS)

    subset = (ThemeComponent.ICONS, ThemeComponent.WALLPAPER)
    sub_opts = build_switch_options(subset)
    assert sub_opts.components == frozenset(subset)
    sub_text = summarize_selected_components(subset)
    assert "图标主题" in sub_text
    assert "桌面壁纸" in sub_text
    assert "2/7" in sub_text

    with pytest.raises(ValidationError, match="至少勾选一项"):
        build_switch_options(())
    assert "未勾选" in summarize_selected_components(())


def test_validate_save_profile_form_covers_rules_and_collisions(
    app_paths: AppPaths, service: ThemeCraftService
) -> None:
    ProfileStore(app_paths).create(
        make_sample_profile("custom-one", name="Custom One")
    )
    service.backup_native()
    rows = build_profile_rows(service)

    created = validate_save_profile_form(
        "  nord-theme ",
        "  Nord 主题  ",
        " 清爽深色 ",
        update=False,
        existing_profiles=rows,
    )
    assert created.profile_id == "nord-theme"
    assert created.name == "Nord 主题"
    assert created.description == "清爽深色"
    assert created.update is False

    updated = validate_save_profile_form(
        "custom-one",
        "Custom One V2",
        update=True,
        existing_profiles=rows,
    )
    assert updated.profile_id == "custom-one"
    assert updated.update is True

    for bad_id in ("", "   ", "-leading", "trailing-", "Upper", "../escape"):
        with pytest.raises(InvalidProfileIdError):
            validate_save_profile_form(bad_id, "Valid Name")

    # Locked profile cannot be created or updated under any setting.
    with pytest.raises(ProfileLockedError):
        validate_save_profile_form(NATIVE_PROFILE_ID, "Native Copy")
    with pytest.raises(ProfileLockedError):
        validate_save_profile_form(
            NATIVE_PROFILE_ID,
            "Native Overwrite",
            update=True,
            existing_profiles=rows,
        )

    # Collision checks when update flag mismatches existing profiles.
    with pytest.raises(ProfileExistsError):
        validate_save_profile_form(
            "custom-one",
            "Duplicate",
            update=False,
            existing_profiles=rows,
        )
    with pytest.raises(ProfileNotFoundError):
        validate_save_profile_form(
            "missing-id",
            "Missing",
            update=True,
            existing_profiles=rows,
        )

    # Name and description validation.
    with pytest.raises(ValidationError, match="方案名称不能为空"):
        validate_save_profile_form("fresh-id", "   ")
    with pytest.raises(ValidationError, match="控制字符"):
        validate_save_profile_form("fresh-id", "Bad\nName")
    with pytest.raises(ValidationError, match="超过"):
        validate_save_profile_form("fresh-id", "x" * 1025)


def test_delete_protection_forbids_locked_and_warns_for_active(
    app_paths: AppPaths, service: ThemeCraftService
) -> None:
    store = ProfileStore(app_paths)
    store.create(make_sample_profile("active-theme", name="Active Theme"))
    store.create(make_sample_profile("idle-theme", name="Idle Theme"))
    service.backup_native()
    service.apply_profile("active-theme")

    rows = {row.profile_id: row for row in build_profile_rows(service)}

    with pytest.raises(ProfileLockedError):
        ensure_profile_deletable(NATIVE_PROFILE_ID, is_locked=False)
    with pytest.raises(ProfileLockedError):
        prepare_delete_profile(rows[NATIVE_PROFILE_ID])

    forged_locked = ProfileRowViewModel(
        profile_id="locked-custom",
        title="Locked Custom",
        subtitle="ID: locked-custom",
        badges=("锁定",),
        is_active=False,
        is_locked=True,
        is_valid=True,
        can_apply=True,
        can_delete=False,
    )
    with pytest.raises(ProfileLockedError):
        prepare_delete_profile(forged_locked)

    active_confirm = prepare_delete_profile(rows["active-theme"])
    assert active_confirm.will_revert_to_native is True
    assert NATIVE_PROFILE_ID in active_confirm.body

    idle_confirm = prepare_delete_profile(rows["idle-theme"])
    assert idle_confirm.will_revert_to_native is False


@pytest.mark.parametrize(
    ("error", "expected_keyword"),
    [
        (Gtk4ConflictError("gtk.css 已存在"), "GTK4"),
        (SwitchFailedError("install-gtk4", "写入冲突"), "install-gtk4"),
        (
            RollbackFailedError(
                "write-setting",
                RuntimeError("写入失败"),
                [OSError("恢复失败")],
            ),
            "write-setting",
        ),
        (ProfileLockedError("ubuntu-native 已锁定"), "锁定"),
        (BaselineMissingError("未备份"), "原生基线"),
        (BaselineExistsError("已存在"), "原生基线"),
        (SwitchInProgressError("锁占用"), "任务"),
        (NoSnapshotError("无快照"), "快照"),
        (ProfileExistsError("重复"), "已存在"),
        (ProfileNotFoundError("缺失"), "未找到"),
        (InvalidProfileIdError("bad id"), "ID"),
        (ManifestError("bad json"), "清单"),
        (UnsafePackageError("zip slip"), "安全"),
        (PackageError("corrupt zip"), "归档包"),
        (ChecksumMismatchError("bad sha256"), "SHA-256"),
        (DownloadError("timeout"), "下载"),
        (CatalogError("bad index"), "目录"),
        (StoreItemNotFoundError("missing"), "未找到"),
        (StoreUnavailableError("offline"), "不可用"),
        (StoreError("store failure"), "主题商店"),
        (ValidationError("请至少勾选一项组件"), "至少勾选一项"),
        (SafetyViolationError("越界"), "安全"),
        (CommandTimeoutError("超时"), "超时"),
        (CommandNotFoundError("无 gsettings"), "工具"),
        (CommandFailedError(["gsettings", "set"], 1, "error"), "命令"),
        (AdapterError("dbus error"), "桌面环境"),
        (ThemeCraftError("通用错误"), "通用错误"),
        (RuntimeError("unexpected"), "unexpected"),
    ],
)
def test_format_error_feedback_maps_errors_to_friendly_chinese(
    error: BaseException, expected_keyword: str
) -> None:
    feedback = format_error_feedback(error)
    assert feedback.title
    assert feedback.detail
    assert feedback.toast
    combined = f"{feedback.title} {feedback.detail} {feedback.toast}"
    assert expected_keyword in combined


def test_headless_import_succeeds_without_gi(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target_prefixes = (
        "theme_craft.ui",
        "theme_craft.cli",
    )
    for mod_name in [
        name for name in list(sys.modules) if name.startswith(target_prefixes)
    ]:
        monkeypatch.delitem(sys.modules, mod_name, raising=False)

    monkeypatch.setitem(sys.modules, "gi", None)
    monkeypatch.setitem(sys.modules, "gi.repository", None)

    countdown_mod = importlib.import_module("theme_craft.ui.countdown")
    runner_mod = importlib.import_module("theme_craft.ui.async_runner")
    presenters_mod = importlib.import_module("theme_craft.ui.presenters")
    ui_pkg = importlib.import_module("theme_craft.ui")
    cli_mod = importlib.import_module("theme_craft.cli.main")
    store_mod = importlib.import_module("theme_craft.core.store")
    settings_mod = importlib.import_module("theme_craft.core.settings_store")
    catalog_mod = importlib.import_module("theme_craft.core.builtin_catalog")
    crash_mod = importlib.import_module("theme_craft.core.crash_log")
    desktop_mod = importlib.import_module(
        "theme_craft.core.desktop_integration"
    )

    ctrl = countdown_mod.RollbackCountdownController(total_seconds=3)
    assert ctrl.start("demo").remaining_seconds == 3
    assert hasattr(runner_mod, "BackgroundTaskRunner")
    assert len(presenters_mod.list_component_choices()) == 7
    assert hasattr(ui_pkg, "run_gui")
    assert cli_mod.build_parser() is not None
    assert hasattr(store_mod, "HttpStoreProvider")
    assert hasattr(settings_mod, "SettingsStore")
    assert len(catalog_mod.CURATED_SPECS) == 3
    assert hasattr(crash_mod, "CrashLogManager")
    assert hasattr(desktop_mod, "install_desktop_integration")


@pytest.mark.filterwarnings("ignore::DeprecationWarning:gi.*")
def test_ui_window_and_pages_import_without_display_connection() -> None:
    # U-04: Auto-skip without gi/GTK4/Adw; import UI modules without display.
    gi = pytest.importorskip("gi")
    try:
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
    except ValueError as exc:
        pytest.skip(f"GTK4/Libadwaita typelibs not installed: {exc}")

    for mod_path in (
        "theme_craft.ui.context",
        "theme_craft.ui.dialogs",
        "theme_craft.ui.pages.my_profiles",
        "theme_craft.ui.pages.theme_store",
        "theme_craft.ui.pages.import_security",
        "theme_craft.ui.safe_window",
        "theme_craft.ui.window",
    ):
        imported = importlib.import_module(mod_path)
        assert imported is not None


def test_import_preflight_presenter_and_target_validation(
    tmp_path: Path, app_paths: AppPaths, service: ThemeCraftService
) -> None:
    # U-05: Pure-Python preflight view model & target rename/overwrite rules.
    assert default_export_filename("nord") == "nord.utheme.zip"
    assert format_byte_size(512) == "512 B"
    assert "KiB" in format_byte_size(4096)
    assert "MiB" in format_byte_size(2 * 1024 * 1024)

    ProfileStore(app_paths).create(
        make_sample_profile("mac-light", name="Mac Light")
    )
    service.backup_native()
    rows = build_profile_rows(service)
    assert all(row.can_export is True for row in rows)

    safe_report = ImportInspectionReport(
        archive_path=tmp_path / "mac-light.utheme.zip",
        is_safe=True,
        profile_id="mac-light",
        manifest_id="mac-light",
        name="Mac Light V2",
        author="bakaLeo",
        description="精致浅色主题",
        version="2.0.0",
        file_count=4,
        total_uncompressed_bytes=8192,
        archive_bytes=2048,
        target_exists=True,
        missing_extensions=("arcmenu@arcmenu.com",),
    )
    vm = build_import_preflight_view(safe_report, rows)
    assert vm.is_safe is True
    assert vm.has_collision is True
    assert vm.can_confirm is False
    assert "已存在" in vm.collision_notice
    assert any("ArcMenu" in label for label in vm.missing_extensions)

    # Collision without overwrite is rejected; renaming or overwrite passes.
    with pytest.raises(ProfileExistsError):
        validate_import_target_form(
            safe_report, "mac-light", overwrite=False, existing_profiles=rows
        )
    renamed = validate_import_target_form(
        safe_report, "mac-light-v2", overwrite=False, existing_profiles=rows
    )
    assert renamed.target_id == "mac-light-v2"
    assert renamed.overwrite is False

    overwritten = validate_import_target_form(
        safe_report, "mac-light", overwrite=True, existing_profiles=rows
    )
    assert overwritten.target_id == "mac-light"
    assert overwritten.overwrite is True

    # Locked profile ID and malformed IDs are always rejected.
    with pytest.raises(ProfileLockedError):
        validate_import_target_form(
            safe_report,
            NATIVE_PROFILE_ID,
            overwrite=True,
            existing_profiles=rows,
        )
    with pytest.raises(InvalidProfileIdError):
        validate_import_target_form(safe_report, "Bad_ID")

    # Unsafe archive disables confirmation and raises UnsafePackageError.
    unsafe_report = ImportInspectionReport(
        archive_path=tmp_path / "evil.utheme.zip",
        is_safe=False,
        errors=(
            ValidationIssue.error("path-traversal", "检测到 ../evil 穿越"),
        ),
    )
    unsafe_vm = build_import_preflight_view(unsafe_report, rows)
    assert unsafe_vm.is_safe is False
    assert unsafe_vm.can_confirm is False
    assert unsafe_vm.status_badge == "已拦截"
    assert "穿越" in unsafe_vm.blocking_reasons[0]
    with pytest.raises(UnsafePackageError):
        validate_import_target_form(unsafe_report, "safe-id")


def test_store_cards_progress_and_settings_presenters(
    service: ThemeCraftService,
) -> None:
    # U-06: Store card view models, progress percentages and proxy settings UI.
    initial_view = build_store_view(service)
    assert initial_view.available is True
    assert initial_view.has_error is False
    assert [c.item_id for c in initial_view.cards] == [
        "macos-glass",
        "win11-fluent",
        "geek-dark",
    ]
    assert all(c.is_installed is False for c in initial_view.cards)
    assert "内置精选目录" in initial_view.status_summary

    # Install and apply macos-glass, then verify 已安装 & 当前 badges.
    service.install_store_theme("macos-glass")
    service.apply_profile("macos-glass")
    refreshed = build_store_view(service, tag="light")
    assert [c.item_id for c in refreshed.cards] == [
        "macos-glass",
        "win11-fluent",
    ]
    assert refreshed.cards[0].is_installed is True
    assert refreshed.cards[0].is_active is True
    assert refreshed.cards[0].badges == ("当前", "已安装")
    assert refreshed.cards[1].is_installed is False

    empty_search = build_store_view(service, query="no-such-theme-xyz")
    assert empty_search.cards == ()
    assert "未找到" in empty_search.placeholder.title

    # Download progress formatting (bounded & indeterminate).
    half = format_download_progress("macOS 玻璃风", 512, 1024)
    assert half.indeterminate is False
    assert half.fraction == pytest.approx(0.5)
    assert "50%" in half.label

    unknown = format_download_progress("macOS 玻璃风", 512, 0)
    assert unknown.indeterminate is True
    assert unknown.fraction == 0.0

    # Store settings form validation & credential redaction.
    req = validate_store_settings_form(
        StoreSource.REMOTE,
        " https://example.com/index.json ",
        " http://127.0.0.1:7890 ",
    )
    assert req.store_source is StoreSource.REMOTE
    assert req.catalog_url == "https://example.com/index.json"
    assert req.proxy_url == "http://127.0.0.1:7890"

    service.update_settings(
        store_source=req.store_source,
        catalog_url=req.catalog_url,
        proxy_url="http://user:SecretUI88@127.0.0.1:7890",
    )
    settings_vm = build_store_settings_view(service)
    assert settings_vm.is_remote is True
    assert settings_vm.source_index == 1
    assert settings_vm.redacted_proxy_url == "http://***@127.0.0.1:7890"
    assert "SecretUI88" not in settings_vm.status_summary

    with pytest.raises(ValidationError):
        validate_store_settings_form("remote", "http://bad.example.com", "")
    with pytest.raises(ValidationError) as exc_info:
        validate_store_settings_form(
            "builtin", "", "socks5://u:HiddenPass@127.0.0.1:1080"
        )
    assert "HiddenPass" not in str(exc_info.value)


def test_safe_mode_diagnostics_and_desktop_presenters(
    app_paths: AppPaths,
    service: ThemeCraftService,
) -> None:
    # U-07: Safe Mode 4 emergency actions + diagnostics & desktop view models.
    initial_safe = build_safe_mode_view(service)
    action_map = {a.action_id: a for a in initial_safe.actions}
    assert tuple(action_map) == (
        "rollback",
        "restore-native",
        "disable-extensions",
        "continue-normal",
    )
    assert action_map["rollback"].enabled is False
    assert action_map["restore-native"].enabled is False
    assert action_map["disable-extensions"].enabled is True
    assert action_map["disable-extensions"].requires_confirm is True
    assert "disable-user-extensions" in (
        action_map["disable-extensions"].confirm_body
    )
    assert action_map["continue-normal"].enabled is True
    assert initial_safe.diagnostics.crash_logging_enabled is False
    assert initial_safe.diagnostics.can_clear is False

    # Capture baseline & switch profile -> rollback and restore-native enabled.
    store = ProfileStore(app_paths)
    store.create(make_sample_profile("mac-light", name="Mac Light"))
    service.backup_native()
    service.apply_profile("mac-light")

    ready_safe = build_safe_mode_view(service)
    ready_actions = {a.action_id: a for a in ready_safe.actions}
    assert ready_actions["rollback"].enabled is True
    assert ready_actions["restore-native"].enabled is True
    assert ready_safe.active_profile_id == "mac-light"

    # Desktop integration & diagnostics view transitions.
    assert build_desktop_integration_view(None).can_install is False
    assert build_diagnostics_view(None).can_clear is False

    desk_before = build_desktop_integration_view(service)
    assert desk_before.is_installed is False
    assert desk_before.can_uninstall is False

    service.install_desktop_integration(update_databases=False)
    desk_after = build_desktop_integration_view(service)
    assert desk_after.is_installed is True
    assert desk_after.can_uninstall is True
    assert desk_after.status_badge == "已注册"

    service.update_settings(crash_logging_enabled=True)
    service.record_crash(RuntimeError("ui error"))
    diag_after = build_diagnostics_view(service)
    assert diag_after.crash_logging_enabled is True
    assert diag_after.log_count == 1
    assert diag_after.can_clear is True


def test_file_activation_presenter_preflights_without_silent_import(
    tmp_path: Path,
    app_paths: AppPaths,
    service: ThemeCraftService,
) -> None:
    # U-08: Double-clicking / passing archive_path ONLY preflights (no import).
    ProfileStore(app_paths).create(
        make_sample_profile("mac-light", name="Mac Light")
    )
    service.backup_native()
    exported_zip = tmp_path / "exported.utheme.zip"
    service.export_profile("mac-light", exported_zip)
    service.delete_profile("mac-light")

    opts = resolve_gui_launch_options(
        safe_mode=False, archive_path=exported_zip
    )
    assert opts.archive_path == exported_zip.resolve()

    preflight = inspect_activated_package(service, exported_zip)
    assert preflight.is_safe is True
    assert preflight.profile_id == "mac-light"
    assert [p.profile_id for p in service.list_profiles()] == [
        NATIVE_PROFILE_ID
    ]

    with pytest.raises(ValidationError):
        validate_gui_archive_argument(tmp_path / "missing.utheme.zip")
    with pytest.raises(ValidationError):
        validate_gui_archive_argument(tmp_path)
    with pytest.raises(ValidationError):
        resolve_gui_launch_options(safe_mode=True, archive_path=exported_zip)


def test_debounced_batcher_coalesces_updates_and_guards_stale_timers() -> None:
    armed: list[tuple[int, int, Callable[[], None]]] = []
    cancelled: list[int] = []
    flushed: list[dict[str, SettingValue]] = []

    def _arm(delay_ms: int, cb: Callable[[], None]) -> int:
        handle = len(armed) + 1
        armed.append((handle, delay_ms, cb))
        return handle

    def _cancel(handle: int) -> None:
        cancelled.append(handle)

    batcher = DebouncedBatcher(
        flushed.append,
        delay_ms=200,
        arm_timer=_arm,
        cancel_timer=_cancel,
    )
    batcher.schedule("dock.background-opacity", 0.2)
    batcher.schedule("dock.background-opacity", 0.4)
    batcher.schedule("blur.panel-sigma", 18)

    assert batcher.delay_ms == 200
    assert batcher.has_pending is True
    assert cancelled == [1, 2]
    assert batcher.pending_snapshot() == {
        "dock.background-opacity": 0.4,
        "blur.panel-sigma": 18,
    }
    assert flushed == []

    # Stale callback from handle 1 must be ignored.
    armed[0][2]()
    assert flushed == []

    # Active callback fires and delivers single coalesced batch.
    armed[-1][2]()
    assert flushed == [
        {"dock.background-opacity": 0.4, "blur.panel-sigma": 18}
    ]
    assert batcher.has_pending is False
    assert batcher.flush() is False

    batcher.schedule("blur.dock-sigma", 24)
    assert batcher.flush() is True
    assert flushed[-1] == {"blur.dock-sigma": 24}

    batcher.schedule("blur.dock-sigma", 30)
    batcher.cancel()
    assert batcher.has_pending is False
    assert len(flushed) == 2

    with pytest.raises(ValueError):
        DebouncedBatcher(flushed.append, delay_ms=0)
    with pytest.raises(ValueError):
        DebouncedBatcher(flushed.append, arm_timer=_arm)


def test_tweaker_page_and_extension_dialog_presenters(
    fake_adapter: FakeSystemAdapter,
    service: ThemeCraftService,
) -> None:
    fake_adapter.installed_extensions.discard("blur-my-shell@aunetx")
    fake_adapter.enabled_extensions.discard("blur-my-shell@aunetx")
    service.backup_native()
    service.apply_profile("ubuntu-native")

    vm = build_tweaker_page_view(service)
    assert vm.dirty_banner.visible is False
    assert len(vm.presets) == 4
    assert len(list_tweak_preset_choices()) == 4
    assert len(vm.extensions) == 12
    assert vm.controls.show_install_blur_cta is True

    service.apply_tweaks({"dock.background-opacity": 0.45})
    vm_dirty = build_tweaker_page_view(service)
    assert vm_dirty.dirty_banner.visible is True
    assert vm_dirty.dirty_banner.override_count >= 1
    assert vm_dirty.dirty_banner.can_commit is False
    assert vm_dirty.dirty_banner.can_save_as is True
    assert vm_dirty.dirty_banner.can_discard is True

    service.save_tweaks_as_profile("custom-glass", name="Custom Glass")
    service.apply_tweaks({"dock.background-opacity": 0.3})
    vm_custom = build_tweaker_page_view(service)
    assert vm_custom.dirty_banner.visible is True
    assert vm_custom.dirty_banner.can_commit is True

    assert transparency_mode_from_index(2) is DockTransparencyMode.DYNAMIC
    assert build_click_minimize_patch(True)
    assert build_floating_island_patch(True)
    assert build_smart_autohide_patch(True)

    plan = service.plan_install_extensions(["blur-my-shell@aunetx"])
    install_vm = build_extension_install_confirm_view(plan)
    assert install_vm.relogin_required is True
    assert len(install_vm.to_download) == 1
    assert "Wayland" in install_vm.body

    dock_row = next(
        r for r in vm.extensions if r.uuid == "ubuntu-dock@ubuntu.com"
    )
    sys_clean = build_extension_clean_confirm_view(dock_row)
    assert sys_clean.destructive is False
    tool_row = dataclasses.replace(dock_row, ownership=ExtensionOwnership.TOOL)
    tool_clean = build_extension_clean_confirm_view(tool_row)
    assert tool_clean.destructive is True


def test_should_prompt_missing_extensions_three_states(
    fake_adapter: FakeSystemAdapter,
    app_paths: AppPaths,
    service: ThemeCraftService,
) -> None:
    missing_uuid = "blur-my-shell@aunetx"
    installed_uuid = "arcmenu@arcmenu.com"
    pending_uuid = "rounded-window-corners@fxgn"

    fake_adapter.installed_extensions.discard(missing_uuid)
    fake_adapter.enabled_extensions.discard(missing_uuid)
    fake_adapter.installed_extensions.add(installed_uuid)
    fake_adapter.enabled_extensions.discard(installed_uuid)
    fake_adapter.installed_extensions.discard(pending_uuid)
    fake_adapter.enabled_extensions.discard(pending_uuid)

    store = ProfileStore(app_paths)
    store.create(
        make_sample_profile(
            "needs-ext",
            name="Needs Ext",
            extensions=(missing_uuid, installed_uuid),
        )
    )
    store.create(
        make_sample_profile(
            "all-ready",
            name="All Ready",
            extensions=(installed_uuid,),
        )
    )
    store.create(
        make_sample_profile(
            "pending-only",
            name="Pending Only",
            extensions=(pending_uuid,),
        )
    )

    # 1) Missing extension requiring download -> True.
    missing_plan = service.plan_profile_extensions("needs-ext")
    assert missing_plan.to_download == (missing_uuid,)
    assert should_prompt_missing_extensions(missing_plan) is True

    # 2) All required extensions already installed -> False.
    ready_plan = service.plan_profile_extensions("all-ready")
    assert ready_plan.to_download == ()
    assert ready_plan.to_enable == (installed_uuid,)
    assert should_prompt_missing_extensions(ready_plan) is False

    # 3) Extension only in pending_enable queue (already downloaded) -> False.
    app_paths.managed_installs_file.parent.mkdir(parents=True, exist_ok=True)
    app_paths.managed_installs_file.write_text(
        json.dumps(
            {
                "installed_by_tool": [],
                "pending_enable": [pending_uuid],
            }
        ),
        encoding="utf-8",
    )
    pending_plan = service.plan_profile_extensions("pending-only")
    assert pending_plan.to_download == ()
    assert pending_plan.pending_relogin == (pending_uuid,)
    assert pending_plan.relogin_required is True
    assert should_prompt_missing_extensions(pending_plan) is False


def test_build_missing_extensions_prompt_view_copy_and_buckets() -> None:
    plan = ExtensionDeploymentPlan(
        target_label="macos-glass",
        to_download=(
            "blur-my-shell@aunetx",
            "just-perfection-desktop@just-perfection",
        ),
        to_enable=("dash-to-dock@micxgx.gmail.com",),
        to_disable=("ubuntu-dock@ubuntu.com",),
        pending_relogin=("arcmenu@arcmenu.com",),
        already_enabled=(),
        relogin_required=True,
    )
    vm = build_missing_extensions_prompt_view("macOS 玻璃风", plan)

    assert vm.heading == "方案「macOS 玻璃风」缺少 2 项配套扩展"
    assert vm.confirm_label == "立即下载安装"
    assert vm.cancel_label == "暂不安装"
    assert vm.relogin_required is True
    assert len(vm.to_download) == 2
    assert len(vm.to_enable) == 1
    assert len(vm.to_disable) == 1
    assert len(vm.pending_relogin) == 1
    assert "extensions.gnome.org" in vm.body
    assert "需下载安装" in vm.body
    assert "已装将启用" in vm.body
    assert "切换将自动停用" in vm.body
    assert "待重登生效" in vm.body
    assert "Wayland" in vm.body
    assert "注销并重新登录" in vm.body


def test_profile_and_store_rows_report_missing_extensions(
    fake_adapter: FakeSystemAdapter,
    app_paths: AppPaths,
    service: ThemeCraftService,
) -> None:
    missing_uuid = "rounded-window-corners@fxgn"
    fake_adapter.installed_extensions.discard(missing_uuid)
    fake_adapter.enabled_extensions.discard(missing_uuid)

    service.backup_native()
    service.install_store_theme("macos-glass")
    ProfileStore(app_paths).create(
        make_sample_profile(
            "complete-ext",
            name="Complete Ext",
            extensions=("ubuntu-dock@ubuntu.com",),
        )
    )

    rows = {row.profile_id: row for row in build_profile_rows(service)}
    assert rows[NATIVE_PROFILE_ID].missing_extensions == ()
    assert rows["complete-ext"].missing_extensions == ()
    assert rows["macos-glass"].missing_extensions == (missing_uuid,)
    assert "缺 1 项扩展" in rows["macos-glass"].badges

    store_view = build_store_view(service)
    cards = {card.item_id: card for card in store_view.cards}
    assert cards["macos-glass"].is_installed is True
    assert cards["macos-glass"].missing_extensions == (missing_uuid,)
    assert cards["win11-fluent"].is_installed is False
    assert cards["win11-fluent"].missing_extensions == ()


def test_tweaker_controls_summaries_for_collapsed_expanders(
    fake_adapter: FakeSystemAdapter,
    service: ThemeCraftService,
) -> None:
    del fake_adapter
    service.backup_native()
    service.apply_profile("ubuntu-native")
    service.apply_tweaks(
        {
            "dock.transparency-mode": DockTransparencyMode.FIXED.value,
            "dock.background-opacity": 0.35,
            "blur.panel-blur": True,
            "blur.panel-sigma": 32,
            "blur.dock-blur": False,
            "dock.click-action": "minimize-or-previews",
        }
    )

    vm = build_tweaker_page_view(service)
    assert vm.controls.visual_summary == "固定透明 35% · 顶栏模糊 32"
    assert vm.controls.dock_summary == "已开启：点击最小化"

    assert (
        summarize_visual_controls(
            transparency_mode=DockTransparencyMode.DEFAULT,
            background_opacity=0.8,
            panel_blur=False,
            panel_sigma=0,
            dock_blur=True,
            dock_sigma=24,
        )
        == "原生默认透明 · 顶栏未模糊 · Dock 模糊 24"
    )
    assert (
        summarize_dock_feel(
            click_minimize=False,
            floating_island=False,
            smart_autohide=False,
        )
        == "全部为默认行为（点击展开快捷开关）"
    )
