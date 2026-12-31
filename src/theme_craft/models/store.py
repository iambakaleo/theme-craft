"""Data models for theme store catalog items, installs and user settings."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from theme_craft.models.enums import StoreSource
from theme_craft.models.packaging import ImportInspectionReport


@dataclass(frozen=True, slots=True)
class AppSettings:
    """Persisted user settings for the theme store, proxy and diagnostics.

    Attributes:
        schema_version: Settings JSON schema version (currently 1).
        store_source: ``builtin`` offline catalog or ``remote`` HTTPS URL.
        catalog_url: Custom remote ``index.json`` HTTPS URL (or ``""``).
        proxy_url: Optional ``http://`` or ``https://`` proxy URL (or ``""``).
        crash_logging_enabled: Whether local sanitized crash logs are saved.
        ui_language: GUI language preference (``auto``, ``zh_CN``, ``en_US``).
    """

    schema_version: int = 1
    store_source: StoreSource = StoreSource.BUILTIN
    catalog_url: str = ""
    proxy_url: str = ""
    crash_logging_enabled: bool = False
    ui_language: str = "auto"


@dataclass(frozen=True, slots=True)
class StoreItem:
    """One theme package entry declared in a store ``index.json`` catalog.

    Attributes:
        item_id: Store-wide unique id (also a valid profile id).
        name: Display name.
        author: Author name.
        description: Short description of the theme profile.
        version: Package version string.
        tags: Style/category filter tags.
        size_bytes: Expected ``.utheme.zip`` archive byte count.
        sha256: Expected 64-char lowercase hex SHA-256 checksum.
        download_url: Archive relative filename (builtin) or HTTPS URL.
        preview_url: Optional HTTPS URL of a preview image.
    """

    item_id: str
    name: str
    author: str = ""
    description: str = ""
    version: str = "1.0.0"
    tags: tuple[str, ...] = ()
    size_bytes: int = 0
    sha256: str = ""
    download_url: str = ""
    preview_url: str = ""

    @property
    def summary(self) -> str:
        """Alias of ``description`` kept for phase-one compatibility."""
        return self.description


@dataclass(frozen=True, slots=True)
class PreparedStoreInstall:
    """Downloaded, SHA-256-verified and preflight-inspected store package.

    Attributes:
        item: Store catalog item metadata.
        archive_path: Verified temporary ``.utheme.zip`` archive path.
        inspection: Read-only security and dependency preflight report.
    """

    item: StoreItem
    archive_path: Path
    inspection: ImportInspectionReport

    def __iter__(self) -> Iterator[Path | ImportInspectionReport]:
        """Support ``archive_path, report = prepared`` tuple unpacking."""
        yield self.archive_path
        yield self.inspection
