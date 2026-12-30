"""Persistent, validated storage of theme profiles.

Layout: ``<data_dir>/profiles/<id>/manifest.json`` plus optional assets.
``ubuntu-native`` is locked: it can only be written through
:meth:`ProfileStore.write_native` (used by the baseline manager) and can
never be deleted or overwritten through the public CRUD methods.
"""

from __future__ import annotations

import dataclasses
import shutil
from pathlib import Path

from theme_craft.core.constants import (
    LOCKED_PROFILE_IDS,
    MANIFEST_FILE_NAME,
    NATIVE_PROFILE_ID,
)
from theme_craft.core.fs import atomic_write_json, utc_timestamp
from theme_craft.core.manifest import (
    load_manifest,
    serialize_profile,
    validate_profile,
)
from theme_craft.core.paths import AppPaths
from theme_craft.core.validation import (
    require_valid_profile_id,
    validate_profile_id,
)
from theme_craft.errors import (
    ManifestError,
    ProfileExistsError,
    ProfileLockedError,
    ProfileNotFoundError,
    SafetyViolationError,
    ThemeCraftError,
)
from theme_craft.models.profile import ProfileSummary, ThemeProfile


class ProfileStore:
    """CRUD operations on the profile library with lock protection."""

    def __init__(self, paths: AppPaths) -> None:
        """Create the store.

        Args:
            paths: Application paths.
        """
        self._paths = paths

    @property
    def root(self) -> Path:
        """Directory holding one sub-directory per profile."""
        return self._paths.profiles_dir

    # -- paths ---------------------------------------------------------------

    def profile_dir(self, profile_id: str) -> Path:
        """Return the directory of ``profile_id`` after strict validation.

        Args:
            profile_id: Candidate profile id.

        Returns:
            ``<profiles_dir>/<profile_id>``.

        Raises:
            InvalidProfileIdError: If the id is malformed (e.g. ``../x``).
            SafetyViolationError: If the directory is a symlink or
                resolves outside the profile library.
        """
        require_valid_profile_id(profile_id)
        path = self.root / profile_id
        if path.is_symlink():
            raise SafetyViolationError(f"方案目录不能是符号链接：{path}")
        if path.exists() and path.resolve().parent != self.root.resolve():
            raise SafetyViolationError(f"方案目录越界：{path}")
        return path

    def _manifest_path(self, profile_id: str) -> Path:
        """Return the manifest path of a validated profile id."""
        return self.profile_dir(profile_id) / MANIFEST_FILE_NAME

    def exists(self, profile_id: str) -> bool:
        """Return whether a manifest exists for ``profile_id``.

        Args:
            profile_id: Candidate profile id.
        """
        return self._manifest_path(profile_id).is_file()

    @staticmethod
    def is_locked_id(profile_id: str) -> bool:
        """Return whether ``profile_id`` is permanently locked."""
        return profile_id in LOCKED_PROFILE_IDS

    # -- read ----------------------------------------------------------------

    def load(self, profile_id: str) -> ThemeProfile:
        """Load and validate a profile.

        Args:
            profile_id: Profile id.

        Returns:
            The parsed profile.

        Raises:
            ProfileNotFoundError: If the profile does not exist.
            ManifestError: If its manifest is invalid.
        """
        path = self._manifest_path(profile_id)
        if not path.is_file():
            raise ProfileNotFoundError(f"方案不存在：{profile_id}")
        return load_manifest(path, profile_id)

    def list_profiles(self, active_id: str | None) -> list[ProfileSummary]:
        """List every profile; invalid ones are reported, not raised.

        Args:
            active_id: Id of the active profile, used to flag it.

        Returns:
            Summaries with ``ubuntu-native`` first, then sorted by id.
        """
        if not self.root.is_dir():
            return []
        candidates = sorted(
            path.name
            for path in self.root.iterdir()
            if path.is_dir() and validate_profile_id(path.name).is_valid
        )
        candidates.sort(key=lambda name: name != NATIVE_PROFILE_ID)
        summaries = [self._summarize(name, active_id) for name in candidates]
        return [summary for summary in summaries if summary is not None]

    def _summarize(
        self, profile_id: str, active_id: str | None
    ) -> ProfileSummary | None:
        """Build a summary row; ``None`` for directories without manifest."""
        try:
            if not self.exists(profile_id):
                return None
            profile = self.load(profile_id)
        except ThemeCraftError as error:
            return ProfileSummary(
                profile_id=profile_id,
                name=profile_id,
                locked=self.is_locked_id(profile_id),
                is_active=profile_id == active_id,
                is_valid=False,
                problem=str(error),
            )
        return ProfileSummary(
            profile_id=profile_id,
            name=profile.name,
            locked=profile.locked,
            is_active=profile_id == active_id,
            is_valid=True,
        )

    # -- write ---------------------------------------------------------------

    def ensure_mutable(self, profile_id: str) -> None:
        """Raise if the profile is locked by id or by its manifest."""
        if self.is_locked_id(profile_id):
            raise ProfileLockedError(
                f"方案 {profile_id!r} 已锁定，禁止删除或覆盖"
            )
        if not self.exists(profile_id):
            return
        try:
            locked = self.load(profile_id).locked
        except ManifestError:
            return  # A corrupted manifest must remain deletable.
        if locked:
            raise ProfileLockedError(f"方案 {profile_id!r} 已锁定")

    def ensure_writable(self, profile_id: str, *, update: bool) -> None:
        """Check that ``create`` (or ``update``) would be allowed.

        Args:
            profile_id: Target profile id.
            update: ``True`` for update, ``False`` for create.

        Raises:
            ProfileLockedError: If the profile is locked.
            ProfileExistsError: If creating an existing profile.
            ProfileNotFoundError: If updating a missing profile.
        """
        self.ensure_mutable(profile_id)
        exists = self.exists(profile_id)
        if exists and not update:
            raise ProfileExistsError(
                f"方案 {profile_id!r} 已存在（如需覆盖请使用更新）"
            )
        if not exists and update:
            raise ProfileNotFoundError(f"方案不存在：{profile_id}")

    def _write(self, profile: ThemeProfile) -> ThemeProfile:
        """Validate and atomically write ``profile``'s manifest."""
        validate_profile(profile).raise_if_invalid(ManifestError)
        atomic_write_json(
            self._manifest_path(profile.profile_id),
            serialize_profile(profile),
        )
        return profile

    def create(self, profile: ThemeProfile) -> ThemeProfile:
        """Create a new profile.

        Args:
            profile: Profile to store; timestamps are set automatically.

        Returns:
            The stored profile.

        Raises:
            ProfileLockedError: For locked ids such as ``ubuntu-native``.
            ProfileExistsError: If the profile already exists.
            ManifestError: If the profile is invalid.
        """
        self.ensure_writable(profile.profile_id, update=False)
        now = utc_timestamp()
        stored = dataclasses.replace(
            profile, locked=False, created_at=now, updated_at=now
        )
        return self._write(stored)

    def update(self, profile: ThemeProfile) -> ThemeProfile:
        """Overwrite an existing, unlocked profile.

        Args:
            profile: New content; ``created_at`` is preserved.

        Returns:
            The stored profile.

        Raises:
            ProfileLockedError: For locked profiles.
            ProfileNotFoundError: If the profile does not exist.
            ManifestError: If the profile is invalid.
        """
        self.ensure_writable(profile.profile_id, update=True)
        try:
            created_at = self.load(profile.profile_id).created_at
        except ManifestError:
            created_at = utc_timestamp()
        stored = dataclasses.replace(
            profile, created_at=created_at, updated_at=utc_timestamp()
        )
        return self._write(stored)

    def delete(self, profile_id: str) -> None:
        """Delete an unlocked profile and all of its assets.

        Args:
            profile_id: Profile id.

        Raises:
            ProfileLockedError: For locked profiles.
            ProfileNotFoundError: If the profile does not exist.
        """
        self.ensure_mutable(profile_id)
        directory = self.profile_dir(profile_id)
        if not directory.is_dir():
            raise ProfileNotFoundError(f"方案不存在：{profile_id}")
        shutil.rmtree(directory)

    def write_native(self, profile: ThemeProfile) -> ThemeProfile:
        """Write the locked native profile (baseline manager only).

        Args:
            profile: Profile built from the native baseline.

        Returns:
            The stored profile, forced to locked + strict restore.

        Raises:
            SafetyViolationError: If the id is not ``ubuntu-native``.
        """
        if profile.profile_id != NATIVE_PROFILE_ID:
            raise SafetyViolationError("write_native 只能写入原生方案")
        now = utc_timestamp()
        stored = dataclasses.replace(
            profile,
            locked=True,
            strict_restore=True,
            created_at=profile.created_at or now,
            updated_at=now,
        )
        return self._write(stored)
