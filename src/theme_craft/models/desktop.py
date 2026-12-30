"""Data models for XDG desktop integration and sanitized crash logs."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class CrashLogEntry:
    """Metadata of one sanitized crash log file stored on disk.

    Attributes:
        name: Log filename inside ``<state_dir>/logs``.
        path: Absolute filesystem path of the log file.
        size_bytes: File byte count.
        created_at: ISO-8601 UTC modification/creation timestamp.
    """

    name: str
    path: Path
    size_bytes: int
    created_at: str


@dataclass(frozen=True, slots=True)
class DesktopIntegrationStatus:
    """Current state of user-level XDG desktop integration assets.

    Attributes:
        xdg_data_home: Target ``$XDG_DATA_HOME`` base directory.
        desktop_file: Path of ``applications/<app_id>.desktop``.
        icon_file: Path of ``icons/hicolor/scalable/apps/<app_id>.svg``.
        mime_file: Path of ``mime/packages/theme-craft-mime.xml``.
        desktop_installed: Whether the ``.desktop`` launcher file exists.
        icon_installed: Whether the scalable SVG icon exists.
        mime_installed: Whether the Shared MIME Info XML file exists.
        exec_path: Configured executable command extracted from ``.desktop``.
    """

    xdg_data_home: Path
    desktop_file: Path
    icon_file: Path
    mime_file: Path
    desktop_installed: bool
    icon_installed: bool
    mime_installed: bool
    exec_path: str | None = None

    @property
    def is_installed(self) -> bool:
        """Return ``True`` when launcher, icon and MIME XML are all present."""
        return (
            self.desktop_installed
            and self.icon_installed
            and self.mime_installed
        )

    @property
    def has_any_file(self) -> bool:
        """Return ``True`` if any desktop integration asset exists."""
        return (
            self.desktop_installed
            or self.icon_installed
            or self.mime_installed
        )


@dataclass(frozen=True, slots=True)
class DesktopIntegrationReport:
    """Outcome of installing or uninstalling user-level desktop integration.

    Attributes:
        action: Executed verb (``install`` or ``uninstall``).
        dry_run: Whether filesystem mutations and DB refreshes were skipped.
        status: Resulting (or current, for dry-run) integration status.
        exec_command: Resolved ``theme-craft`` command for ``install``.
        written_files: Planned or written file paths.
        removed_files: Planned or deleted file paths.
        updated_databases: Refreshed database names (``mime``, ``desktop``).
        warnings: Non-fatal degradation notices (e.g. missing DB tools).
    """

    action: str
    dry_run: bool
    status: DesktopIntegrationStatus
    exec_command: str | None = None
    written_files: tuple[Path, ...] = ()
    removed_files: tuple[Path, ...] = ()
    updated_databases: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
