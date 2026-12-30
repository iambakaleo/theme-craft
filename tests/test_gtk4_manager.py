"""Unit tests for managed GTK4 asset deployment, staging and conflicts."""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import populate_gtk4_sources
from theme_craft.core.constants import FORBIDDEN_ENV_FILES
from theme_craft.core.fs import file_sha256, tree_sha256
from theme_craft.core.gtk4_manager import Gtk4Manager
from theme_craft.core.paths import AppPaths
from theme_craft.errors import Gtk4ConflictError, SafetyViolationError
from theme_craft.models import Gtk4Assets, Gtk4EntryKind, Gtk4Mode


def test_install_symlink_mode_creates_links_and_tracks_manifest(
    tmp_path: Path, app_paths: AppPaths
) -> None:
    # K-01: symlink mode creates links in gtk-4.0 and writes gtk4-managed.json.
    profile_dir = tmp_path / "sym-profile"
    source_root = populate_gtk4_sources(profile_dir)
    assets = Gtk4Assets(
        mode=Gtk4Mode.SYMLINK,
        source_dir="gtk-4.0",
        entries=("gtk.css", "gtk-dark.css", "assets"),
    )
    manager = Gtk4Manager(app_paths)
    created = manager.install(assets, source_root)

    assert len(created) == 3
    assert manager.managed_entries() == created
    for entry in created:
        dest = app_paths.gtk4_config_dir / entry.name
        assert dest.is_symlink()
        assert entry.kind is Gtk4EntryKind.SYMLINK
        assert entry.link_target == str(source_root / entry.name)
        assert manager.is_intact(entry) is True


def test_install_copy_mode_copies_files_and_dirs_with_sha256(
    tmp_path: Path, app_paths: AppPaths
) -> None:
    # K-02: copy mode copies files/directories and records SHA-256 digests.
    profile_dir = tmp_path / "copy-profile"
    source_root = populate_gtk4_sources(profile_dir)
    assets = Gtk4Assets(
        mode=Gtk4Mode.COPY,
        source_dir="gtk-4.0",
        entries=("gtk.css", "assets"),
    )
    manager = Gtk4Manager(app_paths)
    created = manager.install(assets, source_root)

    by_name = {entry.name: entry for entry in created}
    css_dest = app_paths.gtk4_config_dir / "gtk.css"
    assets_dest = app_paths.gtk4_config_dir / "assets"
    assert css_dest.is_file() and not css_dest.is_symlink()
    assert assets_dest.is_dir() and not assets_dest.is_symlink()
    assert by_name["gtk.css"].kind is Gtk4EntryKind.FILE
    assert by_name["gtk.css"].sha256 == file_sha256(css_dest)
    assert by_name["assets"].kind is Gtk4EntryKind.DIRECTORY
    assert by_name["assets"].sha256 == tree_sha256(assets_dest)


def test_cleanup_only_touches_tracked_entries_preserving_user_files(
    tmp_path: Path, app_paths: AppPaths
) -> None:
    # K-03: Cleanup removes only tracked entries; settings.ini/my.css stay.
    app_paths.gtk4_config_dir.mkdir(parents=True, exist_ok=True)
    settings_ini = app_paths.gtk4_config_dir / "settings.ini"
    custom_css = app_paths.gtk4_config_dir / "my.css"
    settings_ini.write_text(
        "[Settings]\ngtk-application-prefer-dark-theme=1\n"
    )
    custom_css.write_text("/* user css */\n")

    profile_dir = tmp_path / "clean-profile"
    source_root = populate_gtk4_sources(profile_dir, ("gtk.css",))
    assets = Gtk4Assets(Gtk4Mode.COPY, "gtk-4.0", ("gtk.css",))
    manager = Gtk4Manager(app_paths)

    installed = manager.install(assets, source_root)
    assert (app_paths.gtk4_config_dir / "gtk.css").is_file()

    manager.remove_installed(installed)
    assert not (app_paths.gtk4_config_dir / "gtk.css").exists()
    assert manager.managed_entries() == ()
    assert "prefer-dark-theme=1" in settings_ini.read_text(encoding="utf-8")
    assert custom_css.read_text(encoding="utf-8") == "/* user css */\n"


def test_unmanaged_existing_file_raises_conflict_without_changes(
    tmp_path: Path, app_paths: AppPaths
) -> None:
    # K-04: Pre-existing unmanaged gtk.css raises Gtk4ConflictError untouched.
    app_paths.gtk4_config_dir.mkdir(parents=True, exist_ok=True)
    user_css = app_paths.gtk4_config_dir / "gtk.css"
    user_css.write_text("/* hand-crafted user gtk.css */\n", encoding="utf-8")
    before_digest = tree_sha256(app_paths.gtk4_config_dir)

    profile_dir = tmp_path / "conflict-profile"
    source_root = populate_gtk4_sources(
        profile_dir, ("gtk-dark.css", "gtk.css")
    )
    assets = Gtk4Assets(
        Gtk4Mode.SYMLINK, "gtk-4.0", ("gtk-dark.css", "gtk.css")
    )
    manager = Gtk4Manager(app_paths)

    conflicts = manager.check_conflicts(assets.entries)
    assert conflicts.is_valid is False
    assert conflicts.errors[0].code == "gtk4-conflict"

    with pytest.raises(Gtk4ConflictError):
        manager.install(assets, source_root)

    # Partial entry gtk-dark.css must have been rolled back; user_css intact.
    assert tree_sha256(app_paths.gtk4_config_dir) == before_digest
    assert user_css.read_text(encoding="utf-8") == (
        "/* hand-crafted user gtk.css */\n"
    )
    assert manager.managed_entries() == ()


def test_user_modified_tracked_entry_is_preserved_with_warning(
    tmp_path: Path, app_paths: AppPaths
) -> None:
    # K-05: Modified tracked file or retargeted symlink is kept + warns.
    profile_dir = tmp_path / "mod-profile"
    source_root = populate_gtk4_sources(
        profile_dir, ("gtk.css", "gtk-dark.css")
    )
    manager = Gtk4Manager(app_paths)
    manager.install(
        Gtk4Assets(Gtk4Mode.COPY, "gtk-4.0", ("gtk.css",)), source_root
    )
    manager.install(
        Gtk4Assets(Gtk4Mode.SYMLINK, "gtk-4.0", ("gtk-dark.css",)),
        source_root,
    )

    # User edits copied gtk.css and retargets symlink gtk-dark.css.
    css_file = app_paths.gtk4_config_dir / "gtk.css"
    css_file.write_text("/* edited by user */\n", encoding="utf-8")
    alt_target = tmp_path / "custom-dark.css"
    alt_target.write_text("/* custom dark */\n", encoding="utf-8")
    dark_link = app_paths.gtk4_config_dir / "gtk-dark.css"
    dark_link.unlink()
    dark_link.symlink_to(alt_target)

    staging_dir = app_paths.txn_dir / "t1"
    staged, warnings = manager.stage_managed(staging_dir)
    assert staged == ()
    assert len(warnings) == 2
    assert css_file.read_text(encoding="utf-8") == "/* edited by user */\n"
    assert dark_link.is_symlink() and dark_link.readlink() == alt_target


def test_stage_and_restore_preserves_directory_byte_for_byte(
    tmp_path: Path, app_paths: AppPaths
) -> None:
    # K-06: stage_managed -> restore_staged yields identical directory digest.
    profile_dir = tmp_path / "stage-profile"
    source_root = populate_gtk4_sources(profile_dir)
    assets = Gtk4Assets(
        Gtk4Mode.COPY, "gtk-4.0", ("gtk.css", "gtk-dark.css", "assets")
    )
    manager = Gtk4Manager(app_paths)
    previous = manager.install(assets, source_root)
    app_paths.gtk4_config_dir.joinpath("settings.ini").write_text("[Settings]")
    before_hash = tree_sha256(app_paths.gtk4_config_dir)

    staging_dir = app_paths.txn_dir / "txn-stage"
    staged, warnings = manager.stage_managed(staging_dir)
    assert warnings == ()
    assert not (app_paths.gtk4_config_dir / "gtk.css").exists()

    manager.restore_staged(staging_dir, staged, previous)
    assert tree_sha256(app_paths.gtk4_config_dir) == before_hash
    assert manager.managed_entries() == previous


def test_writes_stay_inside_gtk4_and_state_dirs_no_env_files(
    tmp_path: Path, app_paths: AppPaths
) -> None:
    # K-07: Never writes outside gtk4_config_dir/state_dir; no environment.d.
    profile_dir = tmp_path / "bounded-profile"
    source_root = populate_gtk4_sources(profile_dir, ("gtk.css",))
    manager = Gtk4Manager(app_paths)
    manager.install(
        Gtk4Assets(Gtk4Mode.SYMLINK, "gtk-4.0", ("gtk.css",)), source_root
    )

    config_root = app_paths.gtk4_config_dir.parent
    assert [p.name for p in config_root.iterdir()] == ["gtk-4.0"]
    home_dir = tmp_path / "home"
    for forbidden in FORBIDDEN_ENV_FILES:
        name = Path(forbidden).name
        assert not (config_root / name).exists()
        assert not (home_dir / name).exists()

    with pytest.raises(SafetyViolationError):
        manager.discard_staging(tmp_path / "outside-state")


def test_missing_declared_assets_reported_in_preflight(
    tmp_path: Path, app_paths: AppPaths
) -> None:
    # K-08: Declared GTK4 assets absent on disk fail check_sources preflight.
    profile_dir = tmp_path / "incomplete-profile"
    populate_gtk4_sources(profile_dir, ("gtk.css",))
    assets = Gtk4Assets(Gtk4Mode.COPY, "gtk-4.0", ("gtk.css", "gtk-dark.css"))
    manager = Gtk4Manager(app_paths)
    result = manager.check_sources(assets, profile_dir)
    assert result.is_valid is False
    assert result.errors[0].code == "missing-asset"
    assert "gtk-dark.css" in result.errors[0].message
