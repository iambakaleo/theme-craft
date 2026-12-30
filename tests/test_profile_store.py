"""Unit tests for ProfileStore CRUD, lock enforcement and traversal safety."""

from __future__ import annotations

import dataclasses
import json

import pytest

from conftest import make_sample_profile
from theme_craft.core.constants import NATIVE_PROFILE_ID, NATIVE_PROFILE_NAME
from theme_craft.core.paths import AppPaths
from theme_craft.core.profile_store import ProfileStore
from theme_craft.errors import (
    InvalidProfileIdError,
    ProfileExistsError,
    ProfileLockedError,
    ProfileNotFoundError,
)
from theme_craft.models import ThemeProfile


def _seed_native(store: ProfileStore) -> ThemeProfile:
    """Write a locked ``ubuntu-native`` profile via the baseline channel."""
    native = ThemeProfile(
        profile_id=NATIVE_PROFILE_ID,
        name=NATIVE_PROFILE_NAME,
        locked=True,
        strict_restore=True,
    )
    return store.write_native(native)


def test_list_profiles_orders_native_first_and_flags_corrupted(
    app_paths: AppPaths,
) -> None:
    # P-01: ubuntu-native sorts first; broken manifest is listed as invalid.
    store = ProfileStore(app_paths)
    store.create(make_sample_profile("alpha-dark", name="Alpha Dark"))
    _seed_native(store)

    broken_dir = app_paths.profiles_dir / "broken-theme"
    broken_dir.mkdir(parents=True, exist_ok=True)
    (broken_dir / "manifest.json").write_text("{not-json", encoding="utf-8")

    rows = store.list_profiles(active_id="alpha-dark")
    assert [row.profile_id for row in rows] == [
        NATIVE_PROFILE_ID,
        "alpha-dark",
        "broken-theme",
    ]
    assert rows[0].locked is True
    assert rows[1].is_active is True and rows[1].is_valid is True
    assert rows[2].is_valid is False and rows[2].problem is not None


def test_load_existing_and_missing_profile(app_paths: AppPaths) -> None:
    # P-02: load() succeeds for stored profile; missing raises error.
    store = ProfileStore(app_paths)
    created = store.create(make_sample_profile("mac-light"))
    loaded = store.load("mac-light")
    assert loaded == created

    with pytest.raises(ProfileNotFoundError):
        store.load("nonexistent-theme")


def test_create_profile_and_reject_duplicate(app_paths: AppPaths) -> None:
    # P-03: create() stores new profile; duplicate -> ProfileExistsError.
    store = ProfileStore(app_paths)
    stored = store.create(make_sample_profile("nord-dark"))
    assert stored.created_at != ""
    assert stored.updated_at == stored.created_at

    with pytest.raises(ProfileExistsError):
        store.create(make_sample_profile("nord-dark"))


def test_update_refreshes_updated_at_and_preserves_created_at(
    app_paths: AppPaths,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # P-04: update() keeps original created_at and advances updated_at.
    timestamps = iter(
        [
            "2026-12-30T01:00:00.000000+00:00",
            "2026-12-30T02:30:00.000000+00:00",
        ]
    )
    monkeypatch.setattr(
        "theme_craft.core.profile_store.utc_timestamp",
        lambda: next(timestamps),
    )
    store = ProfileStore(app_paths)
    first = store.create(make_sample_profile("mac-light", name="V1"))
    updated = store.update(
        dataclasses.replace(first, name="V2", description="Updated")
    )
    assert updated.name == "V2"
    assert updated.created_at == "2026-12-30T01:00:00.000000+00:00"
    assert updated.updated_at == "2026-12-30T02:30:00.000000+00:00"


def test_delete_removes_entire_profile_directory(app_paths: AppPaths) -> None:
    # P-05: delete() removes the profile directory and bundled assets.
    store = ProfileStore(app_paths)
    store.create(make_sample_profile("temp-theme"))
    extra = store.profile_dir("temp-theme") / "wallpaper.jpg"
    extra.write_bytes(b"img")

    store.delete("temp-theme")
    assert not store.profile_dir("temp-theme").exists()
    assert store.exists("temp-theme") is False


def test_delete_ubuntu_native_raises_locked_and_keeps_files(
    app_paths: AppPaths,
) -> None:
    # P-06 (②): Deleting ubuntu-native raises ProfileLockedError; files intact.
    store = ProfileStore(app_paths)
    _seed_native(store)
    manifest_path = store.profile_dir(NATIVE_PROFILE_ID) / "manifest.json"
    before = manifest_path.read_text(encoding="utf-8")

    with pytest.raises(ProfileLockedError):
        store.delete(NATIVE_PROFILE_ID)
    assert manifest_path.is_file()
    assert manifest_path.read_text(encoding="utf-8") == before


def test_create_or_update_ubuntu_native_raises_locked(
    app_paths: AppPaths,
) -> None:
    # P-07 (②): create() and update() both refuse ubuntu-native.
    store = ProfileStore(app_paths)
    attempt = make_sample_profile(NATIVE_PROFILE_ID, name="Fake Native")
    with pytest.raises(ProfileLockedError):
        store.create(attempt)

    _seed_native(store)
    with pytest.raises(ProfileLockedError):
        store.update(attempt)


def test_tampered_native_manifest_locked_false_still_locked(
    app_paths: AppPaths,
) -> None:
    # P-08 (②): Hand-editing ubuntu-native locked:false cannot unlock it.
    store = ProfileStore(app_paths)
    _seed_native(store)
    manifest_path = store.profile_dir(NATIVE_PROFILE_ID) / "manifest.json"
    tampered = json.loads(manifest_path.read_text(encoding="utf-8"))
    tampered["locked"] = False
    manifest_path.write_text(json.dumps(tampered), encoding="utf-8")

    loaded = store.load(NATIVE_PROFILE_ID)
    assert loaded.locked is True
    with pytest.raises(ProfileLockedError):
        store.delete(NATIVE_PROFILE_ID)
    with pytest.raises(ProfileLockedError):
        store.update(loaded)


@pytest.mark.parametrize(
    "traversal_id",
    ["../decoy", "../../decoy", "..", "/tmp/decoy", "decoy/sub"],
)
def test_traversal_ids_rejected_and_outside_decoy_untouched(
    traversal_id: str, app_paths: AppPaths
) -> None:
    # P-09 (④): Path-traversal IDs fail; decoy directory outside store stays.
    store = ProfileStore(app_paths)
    decoy_dir = app_paths.data_dir / "decoy"
    decoy_dir.mkdir(parents=True, exist_ok=True)
    decoy_file = decoy_dir / "manifest.json"
    decoy_file.write_text('{"keep": true}\n', encoding="utf-8")

    with pytest.raises(InvalidProfileIdError):
        store.load(traversal_id)
    with pytest.raises(InvalidProfileIdError):
        store.delete(traversal_id)
    bad_profile = dataclasses.replace(
        make_sample_profile("mac-light"), profile_id=traversal_id
    )
    with pytest.raises(InvalidProfileIdError):
        store.create(bad_profile)

    assert decoy_file.read_text(encoding="utf-8") == '{"keep": true}\n'


def test_atomic_write_failure_leaves_previous_manifest_intact(
    app_paths: AppPaths,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # P-10: Mid-write failure preserves previous manifest and cleans up .tmp.
    store = ProfileStore(app_paths)
    original = store.create(make_sample_profile("mac-light", name="Original"))
    profile_dir = store.profile_dir("mac-light")

    def _boom_fsync(_fd: int) -> None:
        raise OSError("simulated disk write failure")

    monkeypatch.setattr("theme_craft.core.fs.os.fsync", _boom_fsync)
    with pytest.raises(OSError, match="simulated disk write failure"):
        store.update(dataclasses.replace(original, name="Corrupted"))

    assert store.load("mac-light").name == "Original"
    assert list(profile_dir.glob("*.tmp")) == []
