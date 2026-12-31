"""Unit and end-to-end tests for managed extension dconf subtree packaging."""

from __future__ import annotations

import json
import re
import zipfile
from pathlib import Path

import pytest

from fakes import (
    DAILY_CLIPBOARD_EXT,
    FakeCommandRunner,
    FakeSystemAdapter,
)
from theme_craft.adapters.dconf_ini import (
    format_dconf_load_payload,
    parse_dconf_ini,
)
from theme_craft.adapters.gnome import GnomeSystemAdapter
from theme_craft.core.backup import baseline_from_dict
from theme_craft.core.constants import (
    BLUR_MY_SHELL_UUID,
    DASH_TO_PANEL_UUID,
    FORBIDDEN_DCONF_PREFIXES,
    MANAGED_EXTENSION_DCONF_DIRS,
    MANAGED_EXTENSIONS,
    MAX_EXTENSION_SETTINGS_KEYS_PER_EXT,
    UBUNTU_DOCK_UUID,
    ensure_extension_dconf_dir,
    extension_dconf_dir,
)
from theme_craft.core.extension_settings import (
    build_atomic_dconf_sections,
    sanitize_extension_settings_for_export,
    validate_extension_settings,
)
from theme_craft.core.manifest import parse_manifest, serialize_profile
from theme_craft.core.paths import AppPaths
from theme_craft.core.service import ThemeCraftService
from theme_craft.core.state_store import snapshot_from_dict
from theme_craft.errors import (
    PackageError,
    SafetyViolationError,
    SwitchFailedError,
    UnsafePackageError,
)
from theme_craft.models import (
    AppearanceSettings,
    BlurSettings,
    DockPosition,
    DockSettings,
    ImportInspectionReport,
    LayoutSettings,
    SwitchOptions,
    ThemeComponent,
    ThemeProfile,
)
from theme_craft.ui.i18n import LANG_EN_US, LANG_ZH_CN, set_ui_language
from theme_craft.ui.presenters import build_import_preflight_view

CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _make_archive_with_manifest(
    archive_path: Path, manifest_data: dict[str, object]
) -> Path:
    """Create a minimal ``.utheme.zip`` containing ``manifest.json``."""
    with zipfile.ZipFile(archive_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "manifest.json",
            json.dumps(manifest_data, ensure_ascii=False, indent=2),
        )
    return archive_path


def _base_manifest(
    profile_id: str = "custom-ext",
    extension_settings: object | None = None,
) -> dict[str, object]:
    """Build a valid v1 manifest dict with optional ``extension_settings``."""
    payload: dict[str, object] = {
        "schema_version": 1,
        "id": profile_id,
        "name": "Custom Ext",
        "description": "Profile with extension settings",
        "author": "Tester",
        "version": "1.2.0",
        "locked": False,
        "strict_restore": False,
        "appearance": {"gtk_theme": "Yaru-dark"},
        "layout": {"button_layout": "close,minimize,maximize:"},
        "gtk4": {"mode": "none", "source_dir": "gtk-4.0", "entries": []},
        "extensions": [BLUR_MY_SHELL_UUID],
    }
    if extension_settings is not None:
        payload["extension_settings"] = extension_settings
    return payload


def test_managed_extension_dconf_dirs_complete_and_safe() -> None:
    # Every managed extension has an official dconf path disjoint from red
    # lines, and the mapping itself is read-only.
    assert len(MANAGED_EXTENSION_DCONF_DIRS) == len(MANAGED_EXTENSIONS) == 12
    for ext in MANAGED_EXTENSIONS:
        dconf_dir = extension_dconf_dir(ext.uuid)
        assert dconf_dir.startswith("/org/gnome/shell/extensions/")
        assert dconf_dir.endswith("/")
        assert not dconf_dir.startswith(FORBIDDEN_DCONF_PREFIXES)
        assert ensure_extension_dconf_dir(dconf_dir) == dconf_dir

    with pytest.raises(TypeError):
        MANAGED_EXTENSION_DCONF_DIRS["x@y"] = "/org/gnome/"  # type: ignore[index]

    with pytest.raises(SafetyViolationError):
        extension_dconf_dir(DAILY_CLIPBOARD_EXT)
    with pytest.raises(SafetyViolationError):
        ensure_extension_dconf_dir("/org/gnome/desktop/interface/")


def test_dconf_ini_parse_and_atomic_load_roundtrip() -> None:
    # Root section ``[/]`` plus nested subsections round-trip cleanly.
    raw_dump = (
        "[/]\n"
        "sigma=32\n"
        "brightness=0.65\n"
        "debug=false\n"
        "\n"
        "[panel]\n"
        "blur=true\n"
        "override-background-dynamically=true\n"
        "\n"
        "[applications/advanced]\n"
        "whitelist=['org.gnome.Nautilus', 'org.gnome.Terminal']\n"
        "offset=(10, 20)\n"
    )
    parsed = parse_dconf_ini(raw_dump)
    assert parsed == {
        "": {
            "sigma": "32",
            "brightness": "0.65",
            "debug": "false",
        },
        "panel": {
            "blur": "true",
            "override-background-dynamically": "true",
        },
        "applications/advanced": {
            "whitelist": "['org.gnome.Nautilus', 'org.gnome.Terminal']",
            "offset": "(10, 20)",
        },
    }
    assert parse_dconf_ini("") == {}
    assert parse_dconf_ini("[/]\n") == {}

    sections = build_atomic_dconf_sections(
        {BLUR_MY_SHELL_UUID: parsed},
        {"interface.gtk-theme": "Yaru-dark"},
    )
    payload = format_dconf_load_payload(sections)
    assert "[org/gnome/desktop/interface]" in payload
    assert "gtk-theme='Yaru-dark'" in payload
    assert "[org/gnome/shell/extensions/blur-my-shell]" in payload
    assert "sigma=32" in payload
    assert "[org/gnome/shell/extensions/blur-my-shell/panel]" in payload
    adv_sec = (
        "[org/gnome/shell/extensions/blur-my-shell/applications/advanced]"
    )
    assert adv_sec in payload


def test_gnome_adapter_reads_resets_and_loads_dconf_tree_atomically() -> None:
    runner = FakeCommandRunner()
    runner.set_response(
        ["dconf", "dump", "/org/gnome/shell/extensions/arcmenu/"],
        stdout="[/]\nmenu-layout='Windows'\n\n[pinned-apps]\ncount=5\n",
    )
    adapter = GnomeSystemAdapter(runner)

    subtree = adapter.read_dconf_subtree(
        "/org/gnome/shell/extensions/arcmenu/"
    )
    assert subtree == {
        "": {"menu-layout": "'Windows'"},
        "pinned-apps": {"count": "5"},
    }

    adapter.reset_dconf_subtree("/org/gnome/shell/extensions/arcmenu/")
    assert runner.calls[-1] == (
        "dconf",
        "reset",
        "-f",
        "/org/gnome/shell/extensions/arcmenu/",
    )

    sections = build_atomic_dconf_sections(
        {"arcmenu@arcmenu.com": subtree},
        {"interface.gtk-theme": "Yaru-dark"},
    )
    runner.calls.clear()
    runner.stdin_calls.clear()
    adapter.load_dconf_tree(sections)
    assert len(runner.calls) == 1
    assert runner.calls[0] == ("dconf", "load", "/")
    assert runner.stdin_calls[0][1] is not None
    assert "[org/gnome/shell/extensions/arcmenu]" in runner.stdin_calls[0][1]
    assert "[org/gnome/desktop/interface]" in runner.stdin_calls[0][1]

    # Adapter-level defence in depth blocks INI injection and forbidden keys.
    with pytest.raises(SafetyViolationError):
        adapter.load_dconf_tree(
            {
                "org/gnome/shell/extensions/arcmenu": {
                    "menu-layout": "'Win'\n[/org/gnome/mutter]\nx=true"
                }
            }
        )
    with pytest.raises(SafetyViolationError):
        adapter.load_dconf_tree(
            {"org/gnome/desktop/interface": {"text-scaling-factor": "2.0"}}
        )


def test_import_security_blocks_unmanaged_traversal_injection_and_limits(
    service: ThemeCraftService, tmp_path: Path
) -> None:
    # 1. Unmanaged extension UUID
    pkg_unmanaged = _make_archive_with_manifest(
        tmp_path / "unmanaged.utheme.zip",
        _base_manifest(
            "bad-uuid",
            extension_settings={
                DAILY_CLIPBOARD_EXT: {"": {"history-size": "50"}}
            },
        ),
    )
    rep1 = service.inspect_package(pkg_unmanaged)
    assert rep1.is_safe is False
    assert any(e.code == "unmanaged-extension" for e in rep1.errors)
    with pytest.raises(PackageError):
        service.import_package(pkg_unmanaged)

    # 2. Path traversal ``..`` and leading ``/`` in relative_section
    for bad_section in ("../mutter", "/org/gnome/mutter", "a/../b"):
        pkg_trav = _make_archive_with_manifest(
            tmp_path / "trav.utheme.zip",
            _base_manifest(
                "bad-sec",
                extension_settings={
                    BLUR_MY_SHELL_UUID: {bad_section: {"blur": "true"}}
                },
            ),
        )
        rep = service.inspect_package(pkg_trav)
        assert rep.is_safe is False
        assert any(e.code == "invalid-extension-section" for e in rep.errors)
        with pytest.raises(UnsafePackageError):
            service.import_package(pkg_trav)

    # 3. Multiline INI injection in GVariant value
    pkg_inj = _make_archive_with_manifest(
        tmp_path / "inj.utheme.zip",
        _base_manifest(
            "bad-inj",
            extension_settings={
                BLUR_MY_SHELL_UUID: {
                    "": {
                        "sigma": (
                            "30\n[/org/gnome/desktop/interface]\n"
                            "text-scaling-factor=2.0"
                        )
                    }
                }
            },
        ),
    )
    rep_inj = service.inspect_package(pkg_inj)
    assert rep_inj.is_safe is False
    assert any(e.code == "invalid-extension-value" for e in rep_inj.errors)
    with pytest.raises(UnsafePackageError):
        service.import_package(pkg_inj)

    # 4. Per-extension key count limit (> 500)
    too_many = {
        f"key-{idx}": "true"
        for idx in range(MAX_EXTENSION_SETTINGS_KEYS_PER_EXT + 1)
    }
    pkg_limit = _make_archive_with_manifest(
        tmp_path / "limit.utheme.zip",
        _base_manifest(
            "bad-limit",
            extension_settings={BLUR_MY_SHELL_UUID: {"": too_many}},
        ),
    )
    rep_limit = service.inspect_package(pkg_limit)
    assert rep_limit.is_safe is False
    assert any(e.code == "extension-settings-limit" for e in rep_limit.errors)
    with pytest.raises(UnsafePackageError):
        service.import_package(pkg_limit)

    # 5. Serialized total size limit (> 256 KiB)
    huge_val = "'" + ("x" * 3000) + "'"
    huge_ext = {f"k-{i}": huge_val for i in range(100)}
    _, size_res = validate_extension_settings(
        {BLUR_MY_SHELL_UUID: {"": huge_ext}}
    )
    assert not size_res.is_valid
    assert any(e.code == "extension-settings-limit" for e in size_res.errors)


def test_export_sanitizes_home_paths_and_preserves_safe_values(
    service: ThemeCraftService,
    fake_adapter: FakeSystemAdapter,
    tmp_path: Path,
) -> None:
    fake_adapter.extension_dconf_subtrees[
        "/org/gnome/shell/extensions/arcmenu/"
    ] = {
        "": {
            "custom-menu-button-icon": "'/home/alice/Pictures/logo.png'",
            "backup-uri": "'file:///home/alice/.config/arcmenu.cfg'",
            "menu-layout": "'Windows'",
            "show-activities-button": "true",
            "menu-width": "420",
            "opacity": "0.85",
            "position-tuple": "(1, 2)",
        }
    }
    saved = service.save_profile("my-arc", name="My Arc")
    assert "arcmenu@arcmenu.com" in saved.extension_settings

    archive = tmp_path / "my-arc.utheme.zip"
    export_report = service.export_profile("my-arc", archive)
    assert export_report.sanitized_extension_settings_count == 2

    with zipfile.ZipFile(archive, "r") as zf:
        exported_manifest = json.loads(
            zf.read("manifest.json").decode("utf-8")
        )
    arc_root = exported_manifest["extension_settings"]["arcmenu@arcmenu.com"][
        ""
    ]
    assert "custom-menu-button-icon" not in arc_root
    assert "backup-uri" not in arc_root
    assert arc_root == {
        "menu-layout": "'Windows'",
        "menu-width": "420",
        "opacity": "0.85",
        "position-tuple": "(1, 2)",
        "show-activities-button": "true",
    }

    # Direct sanitizer also strips custom home_dir paths.
    cleaned, count = sanitize_extension_settings_for_export(
        {
            "arcmenu@arcmenu.com": {
                "": {
                    "icon": "'/Users/bob/icon.svg'",
                    "safe": "true",
                }
            }
        },
        home_dir=Path("/Users/bob"),
    )
    assert count == 1
    assert cleaned == {"arcmenu@arcmenu.com": {"": {"safe": "true"}}}


def test_end_to_end_atomic_switch_override_priority_and_clean_rollback(
    service: ThemeCraftService,
    fake_adapter: FakeSystemAdapter,
    tmp_path: Path,
) -> None:
    # Pre-switch desktop has blur-my-shell sigma=10 and NO arcmenu subtree.
    fake_adapter.extension_dconf_subtrees[
        "/org/gnome/shell/extensions/blur-my-shell/"
    ] = {"": {"sigma": "10", "brightness": "0.9"}}
    service.backup_native()

    # Create a profile whose extension_settings has a conflicting blur sigma
    # and an arcmenu subtree (even though arcmenu is NOT installed locally).
    archive = _make_archive_with_manifest(
        tmp_path / "glass.utheme.zip",
        {
            "schema_version": 1,
            "id": "glass-ext",
            "name": "Glass Ext",
            "appearance": {
                "gtk_theme": "Yaru-dark",
                "blur": {"panel_blur": True, "panel_sigma": 40},
            },
            "layout": {"dock": {"position": "BOTTOM", "extend_height": False}},
            "gtk4": {"mode": "none", "source_dir": "gtk-4.0", "entries": []},
            "extensions": [BLUR_MY_SHELL_UUID, "arcmenu@arcmenu.com"],
            "extension_settings": {
                BLUR_MY_SHELL_UUID: {
                    "": {"sigma": "25", "extra-new-key": "true"},
                    "panel": {"blur": "false", "sigma": "5"},
                },
                "arcmenu@arcmenu.com": {
                    "": {"menu-layout": "'Eleven'", "pinned-count": "8"}
                },
                UBUNTU_DOCK_UUID: {
                    "": {"dock-position": "'RIGHT'", "show-trash": "false"}
                },
            },
        },
    )
    inspected = service.inspect_package(archive)
    assert inspected.is_safe is True
    assert inspected.extension_settings_extension_count == 3
    assert inspected.extension_settings_key_count == 8

    service.import_package(archive)
    fake_adapter.clear_logs()

    # Switch applies EVERYTHING in ONE atomic dconf load / call.
    service.apply_profile("glass-ext", SwitchOptions())
    assert len(fake_adapter.dconf_load_calls) == 1
    loaded = fake_adapter.dconf_load_calls[0]

    # Explicit visual/dock fields override extension_settings.
    panel = loaded["org/gnome/shell/extensions/blur-my-shell/panel"]
    assert panel["blur"] == "true"
    assert panel["sigma"] == "40"
    dock = loaded["org/gnome/shell/extensions/dash-to-dock"]
    assert dock["dock-position"] == "'BOTTOM'"
    # Non-conflicting extension keys (uninstalled arcmenu too) are written.
    assert fake_adapter.read_dconf_subtree(
        "/org/gnome/shell/extensions/arcmenu/"
    ) == {"": {"menu-layout": "'Eleven'", "pinned-count": "8"}}
    assert (
        fake_adapter.read_dconf_subtree(
            "/org/gnome/shell/extensions/blur-my-shell/"
        )[""]["extra-new-key"]
        == "true"
    )

    # Rollback restores old blur-my-shell values, removes dirty extra-new-key,
    # and completely clears arcmenu subtree that did not exist before switch.
    fake_adapter.clear_logs()
    service.rollback()
    assert (
        "/org/gnome/shell/extensions/arcmenu/"
        in fake_adapter.dconf_reset_calls
    )
    assert (
        fake_adapter.read_dconf_subtree("/org/gnome/shell/extensions/arcmenu/")
        == {}
    )
    restored_blur = fake_adapter.read_dconf_subtree(
        "/org/gnome/shell/extensions/blur-my-shell/"
    )
    assert restored_blur == {"": {"sigma": "10", "brightness": "0.9"}}


def test_only_non_extensions_component_skips_extension_settings(
    service: ThemeCraftService,
    fake_adapter: FakeSystemAdapter,
    tmp_path: Path,
) -> None:
    service.backup_native()
    archive = _make_archive_with_manifest(
        tmp_path / "ext-scope.utheme.zip",
        _base_manifest(
            "ext-scope",
            extension_settings={
                DASH_TO_PANEL_UUID: {"": {"panel-size": "42"}}
            },
        ),
    )
    service.import_package(archive)
    fake_adapter.clear_logs()

    service.apply_profile(
        "ext-scope",
        SwitchOptions(components=frozenset({ThemeComponent.THEME})),
    )
    assert (
        fake_adapter.read_dconf_subtree(
            "/org/gnome/shell/extensions/dash-to-panel/"
        )
        == {}
    )


def test_mid_switch_failure_rolls_back_extension_settings(
    service: ThemeCraftService,
    fake_adapter: FakeSystemAdapter,
    tmp_path: Path,
) -> None:
    service.backup_native()
    archive = _make_archive_with_manifest(
        tmp_path / "fail-mid.utheme.zip",
        _base_manifest(
            "fail-mid",
            extension_settings={
                "arcmenu@arcmenu.com": {"": {"menu-layout": "'Runner'"}}
            },
        ),
    )
    service.import_package(archive)
    fake_adapter.inject_failure(
        "enable_extension", BLUR_MY_SHELL_UUID, RuntimeError("enable boom")
    )

    with pytest.raises(SwitchFailedError):
        service.apply_profile("fail-mid", SwitchOptions())

    assert (
        fake_adapter.read_dconf_subtree("/org/gnome/shell/extensions/arcmenu/")
        == {}
    )


def test_backward_compatibility_without_extension_settings(
    service: ThemeCraftService, tmp_path: Path
) -> None:
    # Legacy manifest without extension_settings parses to {}.
    legacy_manifest = _base_manifest("legacy-theme")
    assert "extension_settings" not in legacy_manifest
    profile, result = parse_manifest(legacy_manifest, "legacy-theme")
    assert result.is_valid
    assert profile is not None
    assert profile.extension_settings == {}
    assert "extension_settings" not in serialize_profile(profile)

    # Legacy baseline and snapshot JSON without extension_settings load fine.
    baseline = baseline_from_dict(
        {
            "captured_at": "2026-01-01T00:00:00+00:00",
            "shell_version": "48.0",
            "settings": {"interface.gtk-theme": "Yaru"},
            "enabled_managed_extensions": [],
        }
    )
    assert baseline.extension_settings == {}

    snap = snapshot_from_dict(
        {
            "snapshot_id": "old-snap",
            "created_at": "2026-01-01T00:00:00+00:00",
            "previous_profile_id": None,
            "settings": {"interface.gtk-theme": "Yaru"},
            "enabled_managed_extensions": [],
            "gtk4_entries": [],
        }
    )
    assert snap.extension_settings is None

    # Legacy archive imports cleanly with zero extension_settings counts.
    legacy_pkg = _make_archive_with_manifest(
        tmp_path / "legacy.utheme.zip", legacy_manifest
    )
    inspected = service.inspect_package(legacy_pkg)
    assert inspected.is_safe is True
    assert inspected.extension_settings_extension_count == 0
    assert inspected.extension_settings_key_count == 0


def test_save_tweaks_as_profile_captures_extension_settings(
    service: ThemeCraftService, fake_adapter: FakeSystemAdapter
) -> None:
    service.backup_native()
    fake_adapter.extension_dconf_subtrees[
        "/org/gnome/shell/extensions/tilingshell/"
    ] = {"": {"inner-gaps": "uint32 8"}}
    service.apply_tweaks({"dock.background-opacity": 0.4})
    saved = service.save_tweaks_as_profile("tweaked-tile", name="Tweaked Tile")
    assert saved.extension_settings["tilingshell@ferrarodomenico.com"] == {
        "": {"inner-gaps": "uint32 8"}
    }
    assert saved.extension_settings[UBUNTU_DOCK_UUID] == {
        "": {"dock-position": "'LEFT'"}
    }


def test_preflight_summary_bilingual_and_english_cjk_free(
    tmp_path: Path,
) -> None:
    report = ImportInspectionReport(
        archive_path=tmp_path / "demo.utheme.zip",
        is_safe=True,
        profile_id="demo",
        manifest_id="demo",
        name="Demo",
        author="Tester",
        description="Desc",
        version="1.0.0",
        file_count=2,
        total_uncompressed_bytes=1024,
        archive_bytes=512,
        extension_settings_extension_count=2,
        extension_settings_key_count=17,
    )
    set_ui_language(LANG_ZH_CN)
    zh_vm = build_import_preflight_view(report)
    assert zh_vm.extension_settings_summary == (
        "内含扩展配置：共 2 项托管扩展（17 个参数）"
    )

    set_ui_language(LANG_EN_US)
    en_vm = build_import_preflight_view(report)
    assert "2" in en_vm.extension_settings_summary
    assert "17" in en_vm.extension_settings_summary
    assert not CJK_RE.search(en_vm.extension_settings_summary)

    empty_report = ImportInspectionReport(
        archive_path=tmp_path / "empty.utheme.zip",
        is_safe=True,
        profile_id="empty",
        manifest_id="empty",
        name="Empty",
    )
    en_empty_vm = build_import_preflight_view(empty_report)
    assert not CJK_RE.search(en_empty_vm.extension_settings_summary)
    set_ui_language(LANG_ZH_CN)


def test_explicit_dock_overrides_extension_settings_even_when_unchanged(
    app_paths: AppPaths,
    fake_adapter: FakeSystemAdapter,
) -> None:
    # Desktop already has dock.dock-position == 'BOTTOM'. Profile sets
    # layout.dock.position=BOTTOM AND has conflicting extension_settings
    # dock-position='LEFT'. Explicit dock field must still win!
    fake_adapter.settings["dock.dock-position"] = "BOTTOM"
    svc = ThemeCraftService(app_paths, fake_adapter)
    svc.backup_native()

    profile = ThemeProfile(
        profile_id="prio-test",
        name="Priority Test",
        appearance=AppearanceSettings(
            gtk_theme="Yaru-dark",
            blur=BlurSettings(panel_blur=True, panel_sigma=30),
        ),
        layout=LayoutSettings(dock=DockSettings(position=DockPosition.BOTTOM)),
        extensions=(UBUNTU_DOCK_UUID,),
        extension_settings={
            UBUNTU_DOCK_UUID: {
                "": {"dock-position": "'LEFT'", "show-mounts": "false"}
            }
        },
    )
    svc._profiles.create(profile)
    fake_adapter.clear_logs()

    svc.apply_profile("prio-test", SwitchOptions())
    assert len(fake_adapter.dconf_load_calls) == 1
    dock_sec = fake_adapter.dconf_load_calls[0][
        "org/gnome/shell/extensions/dash-to-dock"
    ]
    assert dock_sec["dock-position"] == "'BOTTOM'"
    assert dock_sec["show-mounts"] == "false"
