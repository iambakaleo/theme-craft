"""Declarative ``.utheme.zip`` privacy-sanitized export and safe import.

Archive layout (pure data, zero executable code)::

    manifest.json
    gtk-4.0/...          (optional GTK4 stylesheets and static image assets)
    wallpapers/...       (optional bundled relative wallpapers)

Security invariants enforced by :class:`ThemePackager`:
- Export scrubs ``locked`` to ``False`` and strips host-private ``file://``
  URIs (such as ``/home/<user>/...``) unless ``include_wallpaper=True``
  bundles the image under ``wallpapers/``.
- Export refuses any symlink escaping the source profile directory.
- ``inspect_package`` is strictly read-only: it checks Zip Slip, symlinks,
  special files, zip-bomb entry/byte/ratio limits, forbidden scripts or
  executables (extensions, Unix execute bits, ELF and ``#!`` headers),
  ``manifest.json`` schema, locked profile IDs and extension availability
  without writing anything to disk.
- ``import_package`` always runs ``inspect_package`` first, stream-extracts
  with live byte-count enforcement into an isolated staging directory,
  re-validates ``manifest.json`` and GTK4 assets, and atomically renames the
  verified directory into ``profiles/<id>/``.
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
import shutil
import stat
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlparse

from theme_craft.adapters.base import SystemAdapter
from theme_craft.core.constants import (
    LOCKED_PROFILE_IDS,
    MANIFEST_FILE_NAME,
    MAX_ARCHIVE_COMPRESSION_RATIO,
    MAX_ARCHIVE_ENTRIES,
    MAX_ARCHIVE_SINGLE_FILE_BYTES,
    MAX_ARCHIVE_TOTAL_BYTES,
    MAX_MANIFEST_BYTES,
    WALLPAPERS_DIR_NAME,
)
from theme_craft.core.extension_settings import (
    count_extension_settings,
    sanitize_extension_settings_for_export,
)
from theme_craft.core.fs import (
    atomic_write_json,
    exclusive_lock,
    file_sha256,
    utc_timestamp,
)
from theme_craft.core.gtk4_manager import Gtk4Manager
from theme_craft.core.manifest import (
    load_manifest,
    parse_manifest,
    serialize_profile,
    validate_profile,
)
from theme_craft.core.paths import AppPaths
from theme_craft.core.profile_store import ProfileStore
from theme_craft.core.validation import (
    require_valid_profile_id,
    resolve_inside,
    validate_profile_id,
)
from theme_craft.errors import (
    AdapterError,
    InvalidProfileIdError,
    ManifestError,
    PackageError,
    ProfileExistsError,
    ProfileLockedError,
    SafetyViolationError,
    UnsafePackageError,
    ValidationError,
)
from theme_craft.models.enums import Gtk4Mode
from theme_craft.models.packaging import (
    ExportReport,
    ImportInspectionReport,
    ImportReport,
)
from theme_craft.models.profile import ThemeProfile
from theme_craft.models.results import ValidationIssue
from theme_craft.models.settings import WallpaperSettings

_STREAM_CHUNK_SIZE = 64 * 1024
_RATIO_CHECK_MIN_BYTES = 64 * 1024
_UNIX_SYSTEM = 3
_ZIP_REGULAR_FILE_ATTR = (stat.S_IFREG | 0o644) << 16
_ZIP_ENCRYPTED_FLAG = 0x1
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_PUBLIC_WALLPAPER_PREFIXES: tuple[str, ...] = (
    "/usr/share/",
    "/usr/local/share/",
)

FORBIDDEN_ARCHIVE_SUFFIXES: frozenset[str] = frozenset(
    {
        ".appimage",
        ".bash",
        ".bat",
        ".bin",
        ".cjs",
        ".cmd",
        ".csh",
        ".desktop",
        ".dll",
        ".dylib",
        ".elf",
        ".exe",
        ".fish",
        ".jar",
        ".js",
        ".ksh",
        ".lua",
        ".mjs",
        ".out",
        ".php",
        ".pl",
        ".ps1",
        ".py",
        ".pyc",
        ".pyo",
        ".pyw",
        ".rb",
        ".run",
        ".service",
        ".sh",
        ".so",
        ".socket",
        ".tcl",
        ".timer",
        ".vbs",
        ".zsh",
    }
)

ALLOWED_WALLPAPER_SUFFIXES: frozenset[str] = frozenset(
    {
        ".avif",
        ".bmp",
        ".gif",
        ".jpeg",
        ".jpg",
        ".jxl",
        ".png",
        ".svg",
        ".tif",
        ".tiff",
        ".webp",
    }
)

_UNSAFE_ERROR_CODES: frozenset[str] = frozenset(
    {
        "encrypted-entry",
        "executable-file",
        "extension-settings-limit",
        "forbidden-script",
        "invalid-extension-key",
        "invalid-extension-section",
        "invalid-extension-value",
        "path-traversal",
        "special-file",
        "zip-bomb",
        "zip-symlink",
    }
)


@dataclass(frozen=True, slots=True)
class ArchiveLimits:
    """Safety thresholds protecting against zip bombs.

    Attributes:
        max_entries: Maximum total ZipInfo records allowed.
        max_single_file_bytes: Maximum uncompressed bytes for one file.
        max_total_bytes: Maximum cumulative uncompressed bytes.
        max_compression_ratio: Maximum uncompressed-to-compressed ratio.
        ratio_min_bytes: Minimum uncompressed size before ratio is enforced.
    """

    max_entries: int = MAX_ARCHIVE_ENTRIES
    max_single_file_bytes: int = MAX_ARCHIVE_SINGLE_FILE_BYTES
    max_total_bytes: int = MAX_ARCHIVE_TOTAL_BYTES
    max_compression_ratio: float = MAX_ARCHIVE_COMPRESSION_RATIO
    ratio_min_bytes: int = _RATIO_CHECK_MIN_BYTES


@dataclass(slots=True)
class _ArchiveScanState:
    """Mutable accumulator used only within one ``inspect_package`` call."""

    regular_files: set[str] = field(default_factory=set)
    directories: set[str] = field(default_factory=set)
    seen_paths: set[str] = field(default_factory=set)
    total_uncompressed: int = 0
    total_compressed: int = 0
    errors: list[ValidationIssue] = field(default_factory=list)
    warnings: list[ValidationIssue] = field(default_factory=list)
    bomb_tripped: bool = False


@dataclass(slots=True)
class _ExportPlan:
    """Collected sanitized manifest and source files ready for archiving."""

    profile: ThemeProfile
    files: dict[str, Path] = field(default_factory=dict)
    included_wallpapers: list[str] = field(default_factory=list)
    sanitized_wallpapers: list[str] = field(default_factory=list)
    sanitized_extension_settings_count: int = 0


class ThemePackager:
    """Export, preflight-inspect and atomically import ``.utheme.zip``."""

    def __init__(
        self,
        *,
        paths: AppPaths,
        adapter: SystemAdapter,
        store: ProfileStore,
        gtk4: Gtk4Manager,
        limits: ArchiveLimits | None = None,
    ) -> None:
        """Initialise the packager with core collaborators.

        Args:
            paths: Application XDG paths.
            adapter: System adapter used to query installed extensions.
            store: Profile library store.
            gtk4: GTK4 asset manager used to validate asset trees.
            limits: Optional custom archive safety bounds.
        """
        self._paths = paths
        self._adapter = adapter
        self._store = store
        self._gtk4 = gtk4
        self._limits = limits if limits is not None else ArchiveLimits()

    # ------------------------------------------------------------------
    # Export
    # ------------------------------------------------------------------

    def export_profile(
        self,
        profile_id: str,
        output_path: Path,
        *,
        include_wallpaper: bool = False,
    ) -> ExportReport:
        """Export ``profile_id`` to a privacy-sanitized ``.utheme.zip``.

        Args:
            profile_id: Identifier of the stored profile to export.
            output_path: Destination ``.utheme.zip`` file path.
            include_wallpaper: Copy local ``file://`` wallpapers into
                ``wallpapers/`` and rewrite URIs to relative paths; when
                ``False``, host-private ``file://`` URIs are cleared.

        Returns:
            Summary of the exported archive.

        Raises:
            InvalidProfileIdError: If ``profile_id`` is malformed.
            ProfileNotFoundError: If ``profile_id`` does not exist.
            ManifestError: If the profile or its declared assets are invalid.
            SafetyViolationError: If any asset escapes the profile directory.
            PackageError: If ``output_path`` cannot be written.
        """
        require_valid_profile_id(profile_id)
        if output_path.exists() and output_path.is_dir():
            raise PackageError(f"导出目标路径不能是目录：{output_path}")
        profile = self._store.load(profile_id)
        profile_dir = self._store.profile_dir(profile_id)
        plan = self._build_export_plan(
            profile, profile_dir, include_wallpaper=include_wallpaper
        )
        entry_count = _write_zip_atomically(output_path, plan)
        return ExportReport(
            profile_id=profile_id,
            output_path=output_path,
            archive_bytes=output_path.stat().st_size,
            entry_count=entry_count,
            sha256=file_sha256(output_path),
            included_wallpapers=tuple(plan.included_wallpapers),
            sanitized_wallpapers=tuple(plan.sanitized_wallpapers),
            sanitized_extension_settings_count=(
                plan.sanitized_extension_settings_count
            ),
        )

    def _build_export_plan(
        self,
        profile: ThemeProfile,
        profile_dir: Path,
        *,
        include_wallpaper: bool,
    ) -> _ExportPlan:
        """Collect GTK4 assets and sanitize wallpaper URIs for export."""
        files: dict[str, Path] = {}
        self._collect_gtk4_export_files(profile, profile_dir, files)
        included: list[str] = []
        sanitized: list[str] = []
        wallpaper = profile.appearance.wallpaper
        new_uri = _prepare_wallpaper_for_export(
            field_name="uri",
            value=wallpaper.uri,
            profile_dir=profile_dir,
            include_wallpaper=include_wallpaper,
            files=files,
            included=included,
            sanitized=sanitized,
        )
        new_uri_dark = _prepare_wallpaper_for_export(
            field_name="uri_dark",
            value=wallpaper.uri_dark,
            profile_dir=profile_dir,
            include_wallpaper=include_wallpaper,
            files=files,
            included=included,
            sanitized=sanitized,
        )
        clean_ext_settings, stripped_ext_count = (
            sanitize_extension_settings_for_export(profile.extension_settings)
        )
        clean_profile = dataclasses.replace(
            profile,
            locked=False,
            strict_restore=profile.strict_restore,
            appearance=dataclasses.replace(
                profile.appearance,
                wallpaper=WallpaperSettings(
                    uri=new_uri,
                    uri_dark=new_uri_dark,
                    options=wallpaper.options,
                ),
            ),
            extension_settings=clean_ext_settings,
        )
        validate_profile(clean_profile).raise_if_invalid(ManifestError)
        return _ExportPlan(
            clean_profile,
            files,
            included,
            sanitized,
            stripped_ext_count,
        )

    def _collect_gtk4_export_files(
        self,
        profile: ThemeProfile,
        profile_dir: Path,
        files: dict[str, Path],
    ) -> None:
        """Validate and add every declared GTK4 asset file to ``files``."""
        if profile.gtk4.mode is Gtk4Mode.NONE:
            return
        check = self._gtk4.check_sources(profile.gtk4, profile_dir)
        if any(err.code == "path-traversal" for err in check.errors):
            details = "; ".join(err.message for err in check.errors)
            raise SafetyViolationError(details)
        check.raise_if_invalid(ManifestError)
        source_root = self._gtk4.source_root(profile_dir, profile.gtk4)
        base = profile_dir.resolve()
        prefix = PurePosixPath(profile.gtk4.source_dir).as_posix().strip("/")
        for entry_name in profile.gtk4.entries:
            entry_path = resolve_inside(source_root, entry_name)
            _collect_contained_tree(
                entry_path,
                base=base,
                arc_prefix=f"{prefix}/{entry_name}",
                files=files,
            )

    # ------------------------------------------------------------------
    # Read-only Inspection
    # ------------------------------------------------------------------

    def inspect_package(
        self,
        archive_path: Path,
        *,
        target_id: str | None = None,
    ) -> ImportInspectionReport:
        """Scan ``archive_path`` without extracting anything to disk.

        Args:
            archive_path: Path of the ``.utheme.zip`` file to inspect.
            target_id: Optional override profile id for rename checks.

        Returns:
            Structured :class:`ImportInspectionReport`.
        """
        state = _ArchiveScanState()
        if target_id is not None:
            state.errors.extend(
                validate_profile_id(target_id, "target_id").errors
            )
        archive_bytes = _stat_archive_file(archive_path, state)
        if archive_bytes is None:
            return _empty_failed_report(archive_path, state.errors)

        try:
            with zipfile.ZipFile(archive_path, "r") as zf:
                self._scan_zip_entries(zf, state)
                return self._inspect_manifest_and_deps(
                    zf,
                    archive_path=archive_path,
                    archive_bytes=archive_bytes,
                    target_id=target_id,
                    state=state,
                )
        except (zipfile.BadZipFile, OSError) as error:
            state.errors.append(
                ValidationIssue.error(
                    "invalid-archive", f"无法打开 ZIP 归档：{error}"
                )
            )
            return _empty_failed_report(
                archive_path, state.errors, archive_bytes=archive_bytes
            )

    def _scan_zip_entries(
        self, zf: zipfile.ZipFile, state: _ArchiveScanState
    ) -> None:
        """Inspect every ``ZipInfo`` entry for safety and bomb bounds."""
        infos = zf.infolist()
        if not infos:
            state.errors.append(
                ValidationIssue.error("empty-archive", "归档包为空")
            )
            return
        if len(infos) > self._limits.max_entries:
            state.errors.append(
                ValidationIssue.error(
                    "zip-bomb",
                    f"归档条目数超限（{len(infos)} > "
                    f"{self._limits.max_entries}）",
                )
            )
            state.bomb_tripped = True
            return

        for info in infos:
            self._inspect_single_entry(zf, info, state)

        if (
            not state.bomb_tripped
            and state.total_uncompressed >= self._limits.ratio_min_bytes
            and _exceeds_ratio(
                state.total_uncompressed,
                state.total_compressed,
                self._limits.max_compression_ratio,
            )
        ):
            state.errors.append(
                ValidationIssue.error(
                    "zip-bomb", "归档整体压缩比异常，疑似压缩炸弹"
                )
            )
            state.bomb_tripped = True

    def _inspect_single_entry(
        self,
        zf: zipfile.ZipFile,
        info: zipfile.ZipInfo,
        state: _ArchiveScanState,
    ) -> None:
        """Validate path, mode, size/ratio and header of one zip entry."""
        clean_path = _validate_zip_member_path(info.filename, state)
        if (info.flag_bits & _ZIP_ENCRYPTED_FLAG) != 0:
            state.errors.append(
                ValidationIssue.error(
                    "encrypted-entry",
                    f"不支持加密的归档条目：{info.filename!r}",
                )
            )
            return
        _check_entry_unix_mode(info, state)
        entry_ok = self._accumulate_entry_sizes(info, state)
        if clean_path is None:
            return
        if info.is_dir():
            state.directories.add(clean_path)
            return
        state.regular_files.add(clean_path)
        _check_forbidden_filename(clean_path, state)
        if entry_ok and not state.bomb_tripped and info.file_size > 0:
            _check_entry_magic_bytes(zf, info, clean_path, state)

    def _accumulate_entry_sizes(
        self, info: zipfile.ZipInfo, state: _ArchiveScanState
    ) -> bool:
        """Enforce single-file, total-size and per-entry ratio thresholds."""
        if info.file_size < 0 or info.compress_size < 0:
            state.errors.append(
                ValidationIssue.error(
                    "invalid-archive", f"非法文件大小记录：{info.filename!r}"
                )
            )
            return False
        state.total_uncompressed += info.file_size
        state.total_compressed += info.compress_size
        if info.file_size > self._limits.max_single_file_bytes:
            state.errors.append(
                ValidationIssue.error(
                    "zip-bomb",
                    f"单文件解压体积超限：{info.filename!r} "
                    f"（{info.file_size} 字节）",
                )
            )
            state.bomb_tripped = True
            return False
        if state.total_uncompressed > self._limits.max_total_bytes:
            if not state.bomb_tripped:
                state.errors.append(
                    ValidationIssue.error(
                        "zip-bomb",
                        f"归档总解压体积超限（>{self._limits.max_total_bytes} "
                        "字节）",
                    )
                )
            state.bomb_tripped = True
            return False
        if (
            not info.is_dir()
            and info.file_size >= self._limits.ratio_min_bytes
            and _exceeds_ratio(
                info.file_size,
                info.compress_size,
                self._limits.max_compression_ratio,
            )
        ):
            state.errors.append(
                ValidationIssue.error(
                    "zip-bomb",
                    f"条目压缩比异常，疑似压缩炸弹：{info.filename!r}",
                )
            )
            state.bomb_tripped = True
            return False
        return True

    def _inspect_manifest_and_deps(
        self,
        zf: zipfile.ZipFile,
        *,
        archive_path: Path,
        archive_bytes: int,
        target_id: str | None,
        state: _ArchiveScanState,
    ) -> ImportInspectionReport:
        """Validate ``manifest.json``, target id, assets and extensions."""
        profile, manifest_id = _read_manifest_from_zip(zf, state)
        effective_id = target_id if target_id is not None else manifest_id
        target_exists, target_locked = self._check_target_status(
            effective_id, state
        )
        installed_exts: tuple[str, ...] = ()
        missing_exts: tuple[str, ...] = ()
        ext_settings_exts = 0
        ext_settings_keys = 0
        if profile is not None:
            _check_archive_assets(profile, state)
            installed_exts, missing_exts = self._check_extension_deps(
                profile.extensions, state
            )
            ext_settings_exts, ext_settings_keys = count_extension_settings(
                profile.extension_settings
            )
        return ImportInspectionReport(
            archive_path=archive_path,
            is_safe=not state.errors,
            profile_id=effective_id,
            manifest_id=manifest_id,
            name=profile.name if profile is not None else "",
            author=profile.author if profile is not None else "",
            description=profile.description if profile is not None else "",
            version=profile.version if profile is not None else "",
            file_count=len(state.regular_files),
            total_uncompressed_bytes=state.total_uncompressed,
            archive_bytes=archive_bytes,
            target_exists=target_exists,
            target_locked=target_locked,
            installed_extensions=installed_exts,
            missing_extensions=missing_exts,
            extension_settings_extension_count=ext_settings_exts,
            extension_settings_key_count=ext_settings_keys,
            errors=tuple(state.errors),
            warnings=tuple(state.warnings),
        )

    def _check_target_status(
        self, effective_id: str, state: _ArchiveScanState
    ) -> tuple[bool, bool]:
        """Check whether ``effective_id`` exists or is locked locally."""
        if not effective_id or not validate_profile_id(effective_id).is_valid:
            return False, False
        is_locked = self._is_locked_target(effective_id)
        exists = self._store.exists(effective_id)
        if is_locked:
            state.errors.append(
                ValidationIssue.error(
                    "locked-profile",
                    f"禁止导入或覆盖锁定方案 {effective_id!r}"
                    "（请指定合法的新目标 ID）",
                    "id",
                )
            )
        elif exists:
            state.warnings.append(
                ValidationIssue.warning(
                    "profile-exists",
                    f"本机已存在同名方案 {effective_id!r}，"
                    "导入时需修改目标 ID 或开启覆盖",
                    "id",
                )
            )
        return exists, is_locked

    def _is_locked_target(self, profile_id: str) -> bool:
        """Return whether ``profile_id`` is locked by id or existing store."""
        if profile_id in LOCKED_PROFILE_IDS:
            return True
        if not self._store.exists(profile_id):
            return False
        try:
            return self._store.load(profile_id).locked
        except ManifestError:
            return False

    def _check_extension_deps(
        self,
        declared_extensions: tuple[str, ...],
        state: _ArchiveScanState,
    ) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """Partition declared managed extensions into installed and missing."""
        if not declared_extensions:
            return (), ()
        try:
            installed_pool = self._adapter.list_installed_extensions()
        except AdapterError as error:
            state.warnings.append(
                ValidationIssue.warning(
                    "extension-check-failed",
                    f"无法检测本机已安装扩展：{error}",
                    "extensions",
                )
            )
            return (), ()
        installed = tuple(
            u for u in declared_extensions if u in installed_pool
        )
        missing = tuple(
            u for u in declared_extensions if u not in installed_pool
        )
        for uuid in missing:
            state.warnings.append(
                ValidationIssue.warning(
                    "extension-missing",
                    f"本机未安装托管扩展 {uuid}（应用方案时将自动跳过）",
                    "extensions",
                )
            )
        return installed, missing

    # ------------------------------------------------------------------
    # Atomic Import
    # ------------------------------------------------------------------

    def import_package(
        self,
        archive_path: Path,
        *,
        target_id: str | None = None,
        overwrite: bool = False,
    ) -> ImportReport:
        """Inspect, extract, validate and atomically import a package.

        Args:
            archive_path: Path to the ``.utheme.zip`` package.
            target_id: Optional target profile id overriding ``manifest_id``.
            overwrite: Replace an existing unlocked profile when ``True``.

        Returns:
            Structured :class:`ImportReport` with the stored profile.

        Raises:
            InvalidProfileIdError: If ``target_id`` is malformed.
            ProfileLockedError: If targeting ``ubuntu-native`` or a locked id.
            UnsafePackageError: If any security guardrail is violated.
            PackageError: If the archive or manifest fails validation.
            ProfileExistsError: If target exists and ``overwrite`` is False.
        """
        if target_id is not None:
            require_valid_profile_id(target_id)
        inspection = self.inspect_package(archive_path, target_id=target_id)
        _raise_for_failed_inspection(inspection)

        effective_id = inspection.profile_id
        self._store.ensure_mutable(effective_id)
        if self._store.exists(effective_id) and not overwrite:
            raise ProfileExistsError(
                f"方案 {effective_id!r} 已存在（如需替换请开启覆盖选项）"
            )

        with exclusive_lock(self._paths.lock_file):
            return self._extract_and_commit(
                archive_path,
                effective_id=effective_id,
                overwrite=overwrite,
                inspection=inspection,
            )

    def _extract_and_commit(
        self,
        archive_path: Path,
        *,
        effective_id: str,
        overwrite: bool,
        inspection: ImportInspectionReport,
    ) -> ImportReport:
        """Extract into isolated staging, validate and atomically move."""
        self._store.ensure_mutable(effective_id)
        overwritten = self._store.exists(effective_id)
        if overwritten and not overwrite:
            raise ProfileExistsError(
                f"方案 {effective_id!r} 已存在（如需替换请开启覆盖选项）"
            )
        previous_created_at = self._existing_created_at(
            effective_id, overwritten=overwritten
        )
        staging_base = self._paths.data_dir / ".import-staging"
        staging_base.mkdir(parents=True, exist_ok=True)
        staging_root = Path(
            tempfile.mkdtemp(dir=staging_base, prefix="import-")
        )
        try:
            extracted_dir = staging_root / effective_id
            extracted_dir.mkdir(mode=0o755)
            self._stream_extract_archive(archive_path, extracted_dir)
            profile = self._finalize_extracted_profile(
                extracted_dir,
                effective_id=effective_id,
                previous_created_at=previous_created_at,
            )
            target_dir = self._store.profile_dir(effective_id)
            target_dir.parent.mkdir(parents=True, exist_ok=True)
            _atomic_replace_dir(
                extracted_dir, target_dir, staging_root / "previous"
            )
        finally:
            shutil.rmtree(staging_root, ignore_errors=True)
            _cleanup_empty_dir(staging_base)

        return ImportReport(
            profile=profile,
            inspection=inspection,
            overwritten=overwritten,
            renamed=(effective_id != inspection.manifest_id),
        )

    def _existing_created_at(
        self, profile_id: str, *, overwritten: bool
    ) -> str:
        """Return the ``created_at`` timestamp of an overwritten profile."""
        if not overwritten:
            return ""
        try:
            return self._store.load(profile_id).created_at
        except ManifestError:
            return ""

    def _stream_extract_archive(
        self, archive_path: Path, destination_root: Path
    ) -> None:
        """Stream-extract regular files while enforcing live byte bounds."""
        total_written = 0
        try:
            with zipfile.ZipFile(archive_path, "r") as zf:
                infos = zf.infolist()
                if len(infos) > self._limits.max_entries:
                    raise UnsafePackageError("归档条目数超出安全上限")
                for info in infos:
                    total_written += self._extract_one_member(
                        zf, info, destination_root, total_written
                    )
        except (zipfile.BadZipFile, OSError) as error:
            raise PackageError(f"解压归档失败：{error}") from error

    def _extract_one_member(
        self,
        zf: zipfile.ZipFile,
        info: zipfile.ZipInfo,
        destination_root: Path,
        already_written: int,
    ) -> int:
        """Extract one validated ``ZipInfo`` entry into destination."""
        norm_rel = _require_safe_member_path(info)
        target_path = resolve_inside(destination_root, norm_rel)
        if info.is_dir():
            target_path.mkdir(parents=True, exist_ok=True, mode=0o755)
            return 0
        target_path.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
        written = 0
        first_chunk = True
        with zf.open(info, "r") as src, target_path.open("wb") as dst:
            while chunk := src.read(_STREAM_CHUNK_SIZE):
                if first_chunk:
                    _guard_stream_header(chunk, norm_rel)
                    first_chunk = False
                written += len(chunk)
                self._guard_live_stream_bytes(
                    written,
                    already_written + written,
                    info.compress_size,
                    norm_rel,
                )
                dst.write(chunk)
        target_path.chmod(0o644)
        return written

    def _guard_live_stream_bytes(
        self,
        file_bytes: int,
        total_bytes: int,
        compress_size: int,
        rel_path: str,
    ) -> None:
        """Abort extraction immediately if live byte stream exceeds bounds."""
        if file_bytes > self._limits.max_single_file_bytes:
            raise UnsafePackageError(
                f"解压单文件体积超出安全上限：{rel_path!r}"
            )
        if total_bytes > self._limits.max_total_bytes:
            raise UnsafePackageError("解压总体积超出安全上限")
        if file_bytes >= self._limits.ratio_min_bytes and _exceeds_ratio(
            file_bytes, compress_size, self._limits.max_compression_ratio
        ):
            raise UnsafePackageError(f"解压压缩比超出安全上限：{rel_path!r}")

    def _finalize_extracted_profile(
        self,
        extracted_dir: Path,
        *,
        effective_id: str,
        previous_created_at: str,
    ) -> ThemeProfile:
        """Rewrite canonical manifest identity and run full validations."""
        manifest_path = extracted_dir / MANIFEST_FILE_NAME
        raw_text = manifest_path.read_text(encoding="utf-8")
        raw_data = json.loads(raw_text)
        if not isinstance(raw_data, dict):
            raise PackageError("manifest.json 必须是 JSON 对象")
        raw_data["id"] = effective_id
        raw_data["locked"] = False
        now = utc_timestamp()
        created = previous_created_at or str(raw_data.get("created_at") or now)
        raw_data["created_at"] = created
        raw_data["updated_at"] = now
        atomic_write_json(manifest_path, raw_data)

        profile = load_manifest(manifest_path, effective_id)
        validate_profile(profile).raise_if_invalid(PackageError)
        self._gtk4.check_sources(profile.gtk4, extracted_dir).raise_if_invalid(
            PackageError
        )
        _verify_extracted_wallpapers(profile, extracted_dir)
        return profile


# ---------------------------------------------------------------------------
# Pure Export Helpers
# ---------------------------------------------------------------------------


def _collect_contained_tree(
    entry_path: Path,
    *,
    base: Path,
    arc_prefix: str,
    files: dict[str, Path],
) -> None:
    """Recursively add ``entry_path`` files while verifying containment."""
    if not entry_path.resolve().is_relative_to(base):
        raise SafetyViolationError(f"资产指向方案目录之外：{entry_path}")
    if entry_path.is_file():
        _verify_exportable_file(entry_path, arc_prefix)
        files[arc_prefix] = entry_path.resolve()
        return
    if not entry_path.is_dir():
        raise ManifestError(f"缺少声明的资产条目：{arc_prefix}")
    for child in sorted(entry_path.rglob("*")):
        resolved = child.resolve()
        if not resolved.is_relative_to(base):
            raise SafetyViolationError(
                f"GTK4 资产符号链接指向方案目录之外：{child}"
            )
        if resolved.is_file():
            rel = child.relative_to(entry_path).as_posix()
            arcname = f"{arc_prefix}/{rel}"
            _verify_exportable_file(resolved, arcname)
            files[arcname] = resolved


def _verify_exportable_file(source: Path, arcname: str) -> None:
    """Ensure a file queued for export is neither script nor executable."""
    if _has_forbidden_suffix(arcname):
        raise SafetyViolationError(f"拒绝导出脚本或可执行文件：{arcname}")
    with source.open("rb") as stream:
        header = stream.read(4)
    if header.startswith((b"\x7fELF", b"#!")):
        raise SafetyViolationError(
            f"拒绝导出二进制可执行文件或解释器脚本：{arcname}"
        )


def _is_public_system_wallpaper(path: Path) -> bool:
    """Return ``True`` only for non-private FHS ``/usr/share`` backgrounds."""
    posix = path.as_posix()
    return posix.startswith(_PUBLIC_WALLPAPER_PREFIXES) and ".." not in (
        path.parts
    )


def _prepare_wallpaper_for_export(
    *,
    field_name: str,
    value: str | None,
    profile_dir: Path,
    include_wallpaper: bool,
    files: dict[str, Path],
    included: list[str],
    sanitized: list[str],
) -> str | None:
    """Sanitize or bundle one wallpaper URI for ``export_profile``."""
    if value is None or value == "":
        return value
    parsed = urlparse(value)
    if not parsed.scheme:
        resolved = resolve_inside(profile_dir, value)
        if not resolved.is_file():
            raise ManifestError(f"缺少方案内壁纸文件：{value}")
        arcname = PurePosixPath(value).as_posix()
        _verify_exportable_file(resolved, arcname)
        files[arcname] = resolved
        included.append(arcname)
        return arcname

    local_path = Path(unquote(parsed.path))
    if include_wallpaper:
        bundled = _bundle_local_wallpaper(
            local_path, field_name=field_name, files=files
        )
        if bundled is not None:
            included.append(bundled)
            return bundled
    if _is_public_system_wallpaper(local_path):
        return value
    sanitized.append(field_name)
    return None


def _bundle_local_wallpaper(
    local_path: Path, *, field_name: str, files: dict[str, Path]
) -> str | None:
    """Validate and stage a ``file://`` wallpaper into ``wallpapers/``."""
    if not local_path.exists():
        return None
    if not local_path.is_file():
        raise PackageError(f"壁纸路径不是普通文件：{local_path}")
    suffix = local_path.suffix.lower()
    if suffix not in ALLOWED_WALLPAPER_SUFFIXES:
        raise SafetyViolationError(
            f"拒绝打包非图像类型的壁纸路径：{local_path.name!r}"
        )
    resolved = local_path.resolve()
    _verify_exportable_file(resolved, local_path.name)
    safe_name = _SAFE_FILENAME_RE.sub("-", local_path.name).strip("-")
    safe_name = safe_name or f"wallpaper-{field_name}{suffix}"
    arcname = f"{WALLPAPERS_DIR_NAME}/{safe_name}"
    if arcname in files and files[arcname] != resolved:
        arcname = f"{WALLPAPERS_DIR_NAME}/{field_name}-{safe_name}"
    files[arcname] = resolved
    return arcname


def _write_zip_atomically(output_path: Path, plan: _ExportPlan) -> int:
    """Write ``plan`` to ``output_path`` via temp file + atomic replace."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_bytes = (
        json.dumps(
            serialize_profile(plan.profile), ensure_ascii=False, indent=2
        )
        + "\n"
    ).encode("utf-8")
    handle = tempfile.NamedTemporaryFile(  # noqa: SIM115 - closed below
        mode="wb",
        dir=output_path.parent,
        prefix=f".{output_path.name}.",
        suffix=".tmp",
        delete=False,
    )
    temp_path = Path(handle.name)
    try:
        with handle:
            with zipfile.ZipFile(
                handle, mode="w", compression=zipfile.ZIP_DEFLATED
            ) as zf:
                _write_zip_bytes(zf, MANIFEST_FILE_NAME, manifest_bytes)
                for arcname in sorted(plan.files):
                    _write_zip_file(zf, arcname, plan.files[arcname])
            handle.flush()
            os.fsync(handle.fileno())
        temp_path.replace(output_path)
    except OSError as error:
        temp_path.unlink(missing_ok=True)
        raise PackageError(f"写入导出归档失败：{error}") from error
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise
    return 1 + len(plan.files)


def _make_clean_zip_info(arcname: str) -> zipfile.ZipInfo:
    """Create a deterministic regular-file ``ZipInfo`` without execute bits."""
    info = zipfile.ZipInfo(filename=arcname, date_time=(2026, 1, 1, 0, 0, 0))
    info.create_system = _UNIX_SYSTEM
    info.external_attr = _ZIP_REGULAR_FILE_ATTR
    info.compress_type = zipfile.ZIP_DEFLATED
    return info


def _write_zip_bytes(
    zf: zipfile.ZipFile, arcname: str, payload: bytes
) -> None:
    """Write an in-memory byte payload with clean ``0o644`` permissions."""
    zf.writestr(_make_clean_zip_info(arcname), payload)


def _write_zip_file(zf: zipfile.ZipFile, arcname: str, source: Path) -> None:
    """Stream ``source`` into ``zf`` with clean ``0o644`` permissions."""
    info = _make_clean_zip_info(arcname)
    with source.open("rb") as src, zf.open(info, "w") as dst:
        shutil.copyfileobj(src, dst, length=_STREAM_CHUNK_SIZE)


# ---------------------------------------------------------------------------
# Pure Inspection & Extraction Helpers
# ---------------------------------------------------------------------------


def _stat_archive_file(
    archive_path: Path, state: _ArchiveScanState
) -> int | None:
    """Verify ``archive_path`` is a readable regular file; return byte size."""
    try:
        if not archive_path.exists():
            state.errors.append(
                ValidationIssue.error(
                    "file-not-found", f"归档文件不存在：{archive_path}"
                )
            )
            return None
        if not archive_path.is_file():
            state.errors.append(
                ValidationIssue.error(
                    "invalid-archive", f"路径不是普通文件：{archive_path}"
                )
            )
            return None
        return archive_path.stat().st_size
    except OSError as error:
        state.errors.append(
            ValidationIssue.error(
                "invalid-archive", f"无法读取归档文件：{error}"
            )
        )
        return None


def _empty_failed_report(
    archive_path: Path,
    errors: list[ValidationIssue],
    *,
    archive_bytes: int = 0,
) -> ImportInspectionReport:
    """Build an ``is_safe=False`` inspection report for unreadable archives."""
    return ImportInspectionReport(
        archive_path=archive_path,
        is_safe=False,
        archive_bytes=archive_bytes,
        errors=tuple(errors),
    )


def _is_unsafe_archive_path(raw_name: str, clean: str) -> bool:
    """Return ``True`` if an archive member name attempts path traversal."""
    if not clean or "\x00" in raw_name or "\\" in raw_name:
        return True
    if raw_name.startswith("/") or PurePosixPath(clean).is_absolute():
        return True
    segments = clean.split("/")
    if ":" in segments[0]:
        return True
    return any(segment in {"", ".", ".."} for segment in segments)


def _validate_zip_member_path(
    raw_name: str, state: _ArchiveScanState
) -> str | None:
    """Validate and normalize ``ZipInfo.filename``; flag Zip Slip issues."""
    is_dir = raw_name.endswith("/")
    clean = raw_name[:-1] if is_dir else raw_name
    if _is_unsafe_archive_path(raw_name, clean):
        state.errors.append(
            ValidationIssue.error(
                "path-traversal",
                f"检测到非法或路径穿越归档条目：{raw_name!r}",
            )
        )
        return None
    if clean in state.seen_paths:
        state.errors.append(
            ValidationIssue.error(
                "duplicate-entry", f"归档内存在重复路径条目：{clean!r}"
            )
        )
        return None
    state.seen_paths.add(clean)
    return clean


def _check_entry_unix_mode(
    info: zipfile.ZipInfo, state: _ArchiveScanState
) -> None:
    """Reject symlinks, special device nodes and executable file modes."""
    unix_mode = (info.external_attr >> 16) & 0xFFFF
    file_type = stat.S_IFMT(unix_mode)
    if stat.S_ISLNK(unix_mode):
        state.errors.append(
            ValidationIssue.error(
                "zip-symlink",
                f"归档内禁止包含符号链接条目：{info.filename!r}",
            )
        )
        return
    if file_type not in {0, stat.S_IFREG, stat.S_IFDIR}:
        state.errors.append(
            ValidationIssue.error(
                "special-file",
                f"归档内禁止包含设备或特殊文件：{info.filename!r}",
            )
        )
        return
    if not info.is_dir() and (unix_mode & 0o111) != 0:
        state.errors.append(
            ValidationIssue.error(
                "executable-file",
                f"归档内禁止包含带可执行权限位的文件：{info.filename!r}",
            )
        )


def _has_forbidden_suffix(path_text: str) -> bool:
    """Return ``True`` if ``path_text`` carries a banned script/bin suffix."""
    suffixes = PurePosixPath(path_text).suffixes
    return any(s.lower() in FORBIDDEN_ARCHIVE_SUFFIXES for s in suffixes)


def _check_forbidden_filename(
    clean_path: str, state: _ArchiveScanState
) -> None:
    """Reject script, ``.desktop``, binary and service suffixes."""
    if _has_forbidden_suffix(clean_path):
        state.errors.append(
            ValidationIssue.error(
                "forbidden-script",
                f"归档内禁止夹带脚本或危险文件：{clean_path!r}",
            )
        )


def _check_entry_magic_bytes(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    clean_path: str,
    state: _ArchiveScanState,
) -> None:
    """Read at most 4 bytes to catch ELF binaries and ``#!`` scripts."""
    try:
        with zf.open(info, "r") as stream:
            magic = stream.read(4)
    except (zipfile.BadZipFile, EOFError, OSError, RuntimeError) as error:
        state.errors.append(
            ValidationIssue.error(
                "invalid-archive", f"读取归档条目失败 {clean_path!r}：{error}"
            )
        )
        return
    if magic.startswith(b"\x7fELF"):
        state.errors.append(
            ValidationIssue.error(
                "executable-file",
                f"归档内禁止包含 ELF 可执行文件：{clean_path!r}",
            )
        )
    elif magic.startswith(b"#!"):
        state.errors.append(
            ValidationIssue.error(
                "forbidden-script",
                f"归档内禁止包含 #! 解释器脚本：{clean_path!r}",
            )
        )


def _exceeds_ratio(
    uncompressed: int, compressed: int, max_ratio: float
) -> bool:
    """Return whether ``uncompressed / compressed`` exceeds ``max_ratio``."""
    if compressed <= 0:
        return uncompressed > 0
    return (uncompressed / compressed) > max_ratio


def _read_manifest_from_zip(
    zf: zipfile.ZipFile, state: _ArchiveScanState
) -> tuple[ThemeProfile | None, str]:
    """Read and validate top-level ``manifest.json`` from ``zf`` in memory."""
    if MANIFEST_FILE_NAME not in state.regular_files:
        state.errors.append(
            ValidationIssue.error(
                "missing-manifest",
                "归档顶层缺少 manifest.json",
                MANIFEST_FILE_NAME,
            )
        )
        return None, ""
    if state.bomb_tripped:
        return None, ""
    try:
        with zf.open(MANIFEST_FILE_NAME, "r") as stream:
            payload = stream.read(MAX_MANIFEST_BYTES + 1)
    except (KeyError, zipfile.BadZipFile, EOFError, OSError) as error:
        state.errors.append(
            ValidationIssue.error(
                "invalid-manifest", f"无法读取 manifest.json：{error}"
            )
        )
        return None, ""
    if len(payload) > MAX_MANIFEST_BYTES:
        state.errors.append(
            ValidationIssue.error(
                "manifest-too-large",
                f"manifest.json 超过大小上限（>{MAX_MANIFEST_BYTES} 字节）",
                MANIFEST_FILE_NAME,
            )
        )
        return None, ""
    return _decode_and_parse_manifest(payload, state)


def _decode_and_parse_manifest(
    payload: bytes, state: _ArchiveScanState
) -> tuple[ThemeProfile | None, str]:
    """Decode JSON bytes and validate against the strict manifest schema."""
    try:
        data = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        state.errors.append(
            ValidationIssue.error(
                "invalid-manifest", f"manifest.json JSON 格式错误：{error}"
            )
        )
        return None, ""
    raw_id = data.get("id") if isinstance(data, dict) else None
    manifest_id = raw_id if isinstance(raw_id, str) else ""
    profile, result = parse_manifest(data, manifest_id)
    state.errors.extend(result.errors)
    state.warnings.extend(result.warnings)
    return profile, manifest_id


def _check_archive_assets(
    profile: ThemeProfile, state: _ArchiveScanState
) -> None:
    """Verify declared GTK4 entries and relative wallpapers exist in zip."""
    if profile.gtk4.mode is not Gtk4Mode.NONE:
        prefix = PurePosixPath(profile.gtk4.source_dir).as_posix().strip("/")
        for entry_name in profile.gtk4.entries:
            rel = f"{prefix}/{entry_name}"
            child_prefix = f"{rel}/"
            has_entry = (
                rel in state.regular_files
                or rel in state.directories
                or any(f.startswith(child_prefix) for f in state.regular_files)
            )
            if not has_entry:
                state.errors.append(
                    ValidationIssue.error(
                        "missing-asset",
                        f"归档内缺少声明的 GTK4 资产：{rel}",
                        "gtk4",
                    )
                )
    wallpaper = profile.appearance.wallpaper
    for field_name, uri in (
        ("uri", wallpaper.uri),
        ("uri_dark", wallpaper.uri_dark),
    ):
        if not uri or urlparse(uri).scheme:
            continue
        norm = PurePosixPath(uri).as_posix()
        if norm not in state.regular_files:
            state.errors.append(
                ValidationIssue.error(
                    "missing-wallpaper",
                    f"归档内缺少声明的相对路径壁纸：{norm}",
                    f"appearance.wallpaper.{field_name}",
                )
            )


def _raise_for_failed_inspection(report: ImportInspectionReport) -> None:
    """Convert blocking inspection issues into specific domain exceptions."""
    if report.is_safe:
        return
    summary = "; ".join(_format_issue(issue) for issue in report.errors)
    codes = {issue.code for issue in report.errors}
    if any(
        i.code == "invalid-id" and i.field == "target_id"
        for i in report.errors
    ):
        raise InvalidProfileIdError(summary)
    if codes & _UNSAFE_ERROR_CODES:
        raise UnsafePackageError(summary)
    if "locked-profile" in codes:
        raise ProfileLockedError(summary)
    raise PackageError(summary)


def _format_issue(issue: ValidationIssue) -> str:
    """Render one :class:`ValidationIssue` into compact diagnostic text."""
    if issue.field:
        return f"{issue.field}: {issue.message}"
    return issue.message


def _require_safe_member_path(info: zipfile.ZipInfo) -> str:
    """Re-verify path, mode and filename of ``info`` before extraction."""
    temp_state = _ArchiveScanState()
    clean = _validate_zip_member_path(info.filename, temp_state)
    _check_entry_unix_mode(info, temp_state)
    if clean is not None and not info.is_dir():
        _check_forbidden_filename(clean, temp_state)
    if temp_state.errors or clean is None:
        detail = "; ".join(e.message for e in temp_state.errors)
        raise UnsafePackageError(detail or f"非法归档条目：{info.filename!r}")
    return clean


def _guard_stream_header(first_chunk: bytes, rel_path: str) -> None:
    """Abort stream extraction if the file begins with ELF or ``#!`` magic."""
    if first_chunk.startswith(b"\x7fELF"):
        raise UnsafePackageError(f"拒绝解压 ELF 可执行文件：{rel_path!r}")
    if first_chunk.startswith(b"#!"):
        raise UnsafePackageError(f"拒绝解压 #! 解释器脚本：{rel_path!r}")


def _verify_extracted_wallpapers(
    profile: ThemeProfile, extracted_dir: Path
) -> None:
    """Ensure every relative wallpaper resolves inside ``extracted_dir``."""
    wallpaper = profile.appearance.wallpaper
    for uri in (wallpaper.uri, wallpaper.uri_dark):
        if not uri or urlparse(uri).scheme:
            continue
        try:
            resolved = resolve_inside(extracted_dir, uri)
        except (SafetyViolationError, ValidationError) as error:
            raise UnsafePackageError(str(error)) from error
        if not resolved.is_file():
            raise PackageError(f"解压后缺少壁纸文件：{uri}")


def _atomic_replace_dir(
    new_dir: Path, target_dir: Path, backup_dir: Path
) -> None:
    """Atomically swap ``new_dir`` into ``target_dir`` with backup rollback."""
    if not target_dir.exists():
        new_dir.rename(target_dir)
        return
    target_dir.rename(backup_dir)
    try:
        new_dir.rename(target_dir)
    except BaseException:
        if not target_dir.exists() and backup_dir.exists():
            backup_dir.rename(target_dir)
        raise


def _cleanup_empty_dir(directory: Path) -> None:
    """Remove ``directory`` quietly if it exists and holds no entries."""
    try:
        if directory.is_dir() and not any(directory.iterdir()):
            directory.rmdir()
    except OSError:
        return
