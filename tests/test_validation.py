"""Unit tests for profile ID, path traversal and wallpaper URI validation."""

from __future__ import annotations

from pathlib import Path

import pytest

from theme_craft.core.gtk4_manager import Gtk4Manager
from theme_craft.core.paths import AppPaths
from theme_craft.core.profile_store import ProfileStore
from theme_craft.core.validation import (
    require_valid_profile_id,
    resolve_inside,
    resolve_wallpaper_uri,
    validate_entry_name,
    validate_profile_id,
    validate_relative_path,
    validate_wallpaper_uri,
)
from theme_craft.errors import (
    InvalidProfileIdError,
    SafetyViolationError,
    ValidationError,
)
from theme_craft.models import Gtk4Assets, Gtk4Mode


@pytest.mark.parametrize(
    "profile_id",
    [
        "mac-light",
        "a",
        "0",
        "theme2",
        "ubuntu-native",
        "nord-dark-2026",
        "a" * 64,
    ],
)
def test_valid_profile_ids_accepted(profile_id: str) -> None:
    # V-01: Canonical lowercase alphanumeric + hyphen IDs pass validation.
    result = validate_profile_id(profile_id)
    assert result.is_valid is True
    assert require_valid_profile_id(profile_id) == profile_id


@pytest.mark.parametrize(
    "bad_id",
    [
        "../etc",
        "..",
        ".",
        "a/b",
        "a\\b",
        "/abs",
        "",
        "UPPER",
        "Mac-Light",
        "a b",
        "a.b",
        "a_b",
        "-x",
        "x-",
        "a" * 65,
        "a\x00b",
        "~",
        "中文",
    ],
)
def test_invalid_profile_ids_rejected(bad_id: str) -> None:
    # V-02 (④): Malformed or path-traversal IDs are rejected immediately.
    result = validate_profile_id(bad_id)
    assert result.is_valid is False
    assert result.errors[0].code == "invalid-id"
    with pytest.raises(InvalidProfileIdError):
        require_valid_profile_id(bad_id)


def test_profile_dir_symlink_escaping_root_rejected(
    tmp_path: Path, app_paths: AppPaths
) -> None:
    # V-03 (④): Profile directory symlink pointing outside profiles_dir fails.
    outside = tmp_path / "outside-target"
    outside.mkdir()
    app_paths.profiles_dir.mkdir(parents=True, exist_ok=True)
    symlink_dir = app_paths.profiles_dir / "evil-theme"
    symlink_dir.symlink_to(outside)

    store = ProfileStore(app_paths)
    with pytest.raises(SafetyViolationError, match="符号链接"):
        store.profile_dir("evil-theme")
    with pytest.raises(SafetyViolationError, match="越界"):
        resolve_inside(app_paths.profiles_dir, "evil-theme")


@pytest.mark.parametrize(
    "bad_source_dir",
    ["../x", "../../etc", "/etc/gtk-4.0", "", "a/../b", "win\\sub"],
)
def test_gtk4_source_dir_traversal_or_absolute_rejected(
    bad_source_dir: str, tmp_path: Path, app_paths: AppPaths
) -> None:
    # V-04 (④): gtk4.source_dir cannot be absolute or contain '..'.
    rel_check = validate_relative_path(bad_source_dir, "gtk4.source_dir")
    assert rel_check.is_valid is False
    assert rel_check.errors[0].code == "path-traversal"

    profile_dir = tmp_path / "sample-profile"
    profile_dir.mkdir(exist_ok=True)
    manager = Gtk4Manager(app_paths)
    assets = Gtk4Assets(
        mode=Gtk4Mode.SYMLINK,
        source_dir=bad_source_dir,
        entries=("gtk.css",),
    )
    source_check = manager.check_sources(assets, profile_dir)
    assert source_check.is_valid is False
    assert source_check.errors[0].code == "path-traversal"


def test_gtk4_asset_symlink_escaping_profile_rejected(
    tmp_path: Path, app_paths: AppPaths
) -> None:
    # V-05 (④): Symlink inside GTK4 assets escaping profile_dir is rejected.
    outside_secret = tmp_path / "outside-secret.css"
    outside_secret.write_text("/* host secret */", encoding="utf-8")

    profile_dir = tmp_path / "profile-escape"
    assets_dir = profile_dir / "gtk-4.0" / "assets"
    assets_dir.mkdir(parents=True)
    (profile_dir / "gtk-4.0" / "gtk.css").write_text("", encoding="utf-8")
    (assets_dir / "leak.svg").symlink_to(outside_secret)

    manager = Gtk4Manager(app_paths)
    assets = Gtk4Assets(
        mode=Gtk4Mode.COPY,
        source_dir="gtk-4.0",
        entries=("gtk.css", "assets"),
    )
    result = manager.check_sources(assets, profile_dir)
    assert result.is_valid is False
    assert result.errors[0].code == "path-traversal"

    # Also verify dangling symlink escaping profile_dir is caught as traversal.
    (assets_dir / "leak.svg").unlink()
    (assets_dir / "dangling-leak.svg").symlink_to(tmp_path / "missing-host")
    dangling_result = manager.check_sources(assets, profile_dir)
    assert dangling_result.is_valid is False
    assert dangling_result.errors[0].code == "path-traversal"
    assert not validate_entry_name("sub/gtk.css", "entry").is_valid


def test_wallpaper_uri_validation_and_resolution(tmp_path: Path) -> None:
    # V-06 (④): Traversal/remote wallpaper URIs fail; file:// & local pass.
    profile_dir = tmp_path / "wall-profile"
    profile_dir.mkdir()
    local_wall = profile_dir / "wallpapers" / "day.jpg"
    local_wall.parent.mkdir()
    local_wall.write_bytes(b"jpg")

    for bad_uri in (
        "../secret.jpg",
        "/etc/passwd",
        "http://example.com/a.jpg",
        "https://example.com/a.jpg",
        "resource:///org/gnome/bg.jpg",
        "file://evil.host/share/a.jpg",
    ):
        assert validate_wallpaper_uri(bad_uri, "uri").is_valid is False
        with pytest.raises(ValidationError):
            resolve_wallpaper_uri(bad_uri, profile_dir)

    outside_img = tmp_path / "outside.jpg"
    outside_img.write_bytes(b"jpg")
    (profile_dir / "escape.jpg").symlink_to(outside_img)
    with pytest.raises(SafetyViolationError):
        resolve_wallpaper_uri("escape.jpg", profile_dir)

    file_uri = "file:///usr/share/backgrounds/warty-final-ubuntu.png"
    assert validate_wallpaper_uri(file_uri, "uri").is_valid is True
    assert resolve_wallpaper_uri(file_uri, profile_dir) == file_uri
    assert resolve_wallpaper_uri("wallpapers/day.jpg", profile_dir) == (
        local_wall.resolve().as_uri()
    )
    assert resolve_wallpaper_uri("", profile_dir) == ""
