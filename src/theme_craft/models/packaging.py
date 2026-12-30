"""Data models for ``.utheme.zip`` export, security preflight and import."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from theme_craft.models.profile import ThemeProfile
from theme_craft.models.results import ValidationIssue


@dataclass(frozen=True, slots=True)
class ExportReport:
    """Summary of a sanitized ``.utheme.zip`` export operation.

    Attributes:
        profile_id: Identifier of the exported profile.
        output_path: Destination archive path written on disk.
        archive_bytes: Size of the generated archive in bytes.
        entry_count: Total number of files written into the archive.
        sha256: Hex-encoded SHA-256 digest of the generated archive.
        included_wallpapers: Archive-relative paths of bundled wallpapers.
        sanitized_wallpapers: Wallpaper fields cleared for host privacy.
    """

    profile_id: str
    output_path: Path
    archive_bytes: int
    entry_count: int
    sha256: str
    included_wallpapers: tuple[str, ...] = ()
    sanitized_wallpapers: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ImportInspectionReport:
    """Read-only security and compatibility preflight report for an archive.

    Attributes:
        archive_path: Path of the inspected ``.utheme.zip`` file.
        is_safe: ``True`` when zero blocking security or schema errors exist.
        profile_id: Effective target profile id (manifest id or override).
        manifest_id: Original ``id`` declared inside ``manifest.json``.
        name: Display name from ``manifest.json``.
        author: Author name from ``manifest.json``.
        description: Description text from ``manifest.json``.
        version: Profile version string from ``manifest.json``.
        file_count: Number of regular files inside the archive.
        total_uncompressed_bytes: Sum of uncompressed bytes across entries.
        archive_bytes: Compressed archive size on disk in bytes.
        target_exists: Whether ``profile_id`` already exists in the store.
        target_locked: Whether ``profile_id`` is a locked profile.
        installed_extensions: Declared managed extensions installed locally.
        missing_extensions: Declared managed extensions missing locally.
        errors: Blocking security or schema validation issues.
        warnings: Non-blocking compatibility or collision warnings.
    """

    archive_path: Path
    is_safe: bool
    profile_id: str = ""
    manifest_id: str = ""
    name: str = ""
    author: str = ""
    description: str = ""
    version: str = ""
    file_count: int = 0
    total_uncompressed_bytes: int = 0
    archive_bytes: int = 0
    target_exists: bool = False
    target_locked: bool = False
    installed_extensions: tuple[str, ...] = ()
    missing_extensions: tuple[str, ...] = ()
    errors: tuple[ValidationIssue, ...] = ()
    warnings: tuple[ValidationIssue, ...] = ()


@dataclass(frozen=True, slots=True)
class ImportReport:
    """Outcome of importing a ``.utheme.zip`` archive into the profile store.

    Attributes:
        profile: Newly stored or overwritten :class:`ThemeProfile`.
        inspection: Read-only preflight report produced prior to extraction.
        overwritten: Whether an existing unlocked profile was replaced.
        renamed: Whether ``profile.profile_id`` differs from ``manifest_id``.
    """

    profile: ThemeProfile
    inspection: ImportInspectionReport
    overwritten: bool
    renamed: bool
