"""Managed GNOME Shell extension lifecycle, ownership ledger and Wayland queue.

Security & reliability invariants:
- Strictly restricted to the 12-item ``MANAGED_EXTENSIONS`` whitelist; any
  outside UUID raises :class:`SafetyViolationError` before touching network
  or disk.
- Online downloads from ``extensions.gnome.org`` reuse ``build_store_opener``
  (HTTPS-only, HTTP proxy support, credential redaction, bounded byte caps).
- Downloaded extension ``.zip`` bundles are inspected in a temporary sandbox
  for Zip Slip, symlinks, special files, zip-bomb bounds and ``metadata.json``
  UUID consistency before invoking ``gnome-extensions install --force``.
- Freshly downloaded extensions not yet visible in
  ``list_installed_extensions()`` enter ``pending_enable`` instead of failing
  with a Wayland cold-load error, and are enabled on subsequent startup via
  :meth:`ExtensionsManager.reconcile_pending_extensions`.
- Cleaning an extension only calls ``gnome-extensions uninstall`` if recorded
  in ``installed_by_tool``; system or user-installed extensions safely degrade
  to ``disable + reset whitelisted dconf keys`` without deleting files.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import ssl
import stat
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import IO

from theme_craft import __version__
from theme_craft.adapters.base import SystemAdapter
from theme_craft.adapters.gnome import GnomeSystemAdapter
from theme_craft.core.backup import enabled_managed_extensions
from theme_craft.core.constants import (
    ALLOW_ISOLATED_EXTENSIONS_ENV_VAR,
    APP_DIR_NAME,
    EXTENSION_SETTING_KEYS,
    EXTENSION_SLOTS_BY_UUID,
    EXTENSIONS_ORG_BASE_URL,
    MANAGED_EXTENSION_UUIDS,
    MANAGED_EXTENSIONS,
    MANAGED_INSTALLS_SCHEMA_VERSION,
    MAX_ARCHIVE_COMPRESSION_RATIO,
    MAX_ARCHIVE_ENTRIES,
    MAX_EXTENSION_INFO_BYTES,
    MAX_EXTENSION_SINGLE_FILE_BYTES,
    MAX_EXTENSION_TOTAL_BYTES,
    MAX_EXTENSION_ZIP_BYTES,
    MAX_MANIFEST_BYTES,
    MAX_STATE_BYTES,
    SHARED_DCONF_EXTENSION_SIBLINGS,
    STORE_STREAM_CHUNK_SIZE,
    STORE_TIMEOUT_SECONDS,
    ensure_managed_extension,
)
from theme_craft.core.fs import atomic_write_json, read_json, utc_timestamp
from theme_craft.core.paths import AppPaths
from theme_craft.core.profile_store import ProfileStore
from theme_craft.core.settings_store import (
    SettingsStore,
    validate_https_url,
    validate_proxy_url,
)
from theme_craft.core.store import build_store_opener
from theme_craft.core.store_api import redact_proxy_url, redact_sensitive_text
from theme_craft.core.validation import require_valid_profile_id
from theme_craft.errors import (
    AdapterError,
    CommandFailedError,
    DownloadError,
    ManifestError,
    PackageError,
    UnsafePackageError,
    ValidationError,
)
from theme_craft.models.enums import (
    ExtensionCleanMode,
    ExtensionOwnership,
)
from theme_craft.models.extension import (
    ExtensionCleanReport,
    ExtensionDeploymentPlan,
    ExtensionInstallLedger,
    ExtensionInstallReport,
    ExtensionReconcileReport,
    ExtensionsOverview,
    ExtensionToggleReport,
    InstalledExtensionItem,
    ManagedExtensionDetail,
    ManagedInstallRecord,
)

_USER_AGENT = f"ThemeCraft/{__version__}"
_UNIX_SYSTEM = 3
_ZIP_ENCRYPTED_FLAG = 0x1
_RATIO_MIN_BYTES = 64 * 1024
_MODERN_GNOME_MAJOR = 40
_SHELL_VER_RE = re.compile(r"^(\d+)(?:\.(\d+))?")
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")


def parse_shell_major_version(raw_version: str | None) -> str:
    """Extract the E.G.O.-compatible GNOME Shell version query token.

    Args:
        raw_version: Raw string from ``gnome-shell --version`` (e.g. ``50.1``).

    Returns:
        Major version token such as ``"50"`` or ``"48"`` (or ``"3.38"``).

    Raises:
        AdapterError: If ``raw_version`` is missing or unrecognisable.
    """
    if not raw_version:
        raise AdapterError("无法检测当前 GNOME Shell 版本，无法查询在线扩展")
    match = _SHELL_VER_RE.match(raw_version.strip())
    if match is None:
        raise AdapterError(f"无法解析 GNOME Shell 版本号：{raw_version!r}")
    major = int(match.group(1))
    if major >= _MODERN_GNOME_MAJOR or match.group(2) is None:
        return str(major)
    return f"{major}.{match.group(2)}"


def _close_http_error(error: BaseException) -> None:
    """Close ``HTTPError`` response streams cleanly on Python 3.10+."""
    if isinstance(error, urllib.error.HTTPError):
        with contextlib.suppress(OSError):
            error.close()


def _check_content_length(headers: object, max_bytes: int) -> None:
    """Reject responses advertising ``Content-Length`` above ``max_bytes``."""
    getter = getattr(headers, "get", None)
    raw = getter("Content-Length") if callable(getter) else None
    if raw is None or not str(raw).strip():
        return
    try:
        length = int(str(raw).strip())
    except ValueError:
        return
    if length > max_bytes:
        raise DownloadError(
            f"扩展响应声明的 Content-Length 超出安全上限"
            f"（{length} > {max_bytes} 字节）"
        )


def _validate_zip_entry_path(filename: str) -> str:
    """Validate one zip member path against Zip Slip and traversal."""
    if not filename or "\x00" in filename or "\\" in filename:
        raise UnsafePackageError(f"扩展包包含非法路径字符：{filename!r}")
    if filename.startswith("/") or _WINDOWS_DRIVE_RE.match(filename):
        raise UnsafePackageError(f"扩展包禁止包含绝对路径：{filename!r}")
    stripped = filename.rstrip("/")
    if not stripped:
        raise UnsafePackageError(f"扩展包包含空目录条目：{filename!r}")
    parts = PurePosixPath(stripped).parts
    if not parts or any(part in {"", ".", ".."} for part in parts):
        raise UnsafePackageError(f"扩展包包含路径穿越条目：{filename!r}")
    return "/".join(parts)


def _validate_zip_entry_mode(info: zipfile.ZipInfo) -> None:
    """Reject symlinks and special device/FIFO/socket entries in zip."""
    if (info.flag_bits & _ZIP_ENCRYPTED_FLAG) != 0:
        raise UnsafePackageError(f"扩展包不支持加密条目：{info.filename!r}")
    if info.create_system != _UNIX_SYSTEM:
        return
    mode = (info.external_attr >> 16) & 0xFFFF
    file_type = stat.S_IFMT(mode)
    if file_type == 0:
        return
    if stat.S_ISLNK(mode):
        raise UnsafePackageError(f"扩展包严禁包含符号链接：{info.filename!r}")
    if not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
        raise UnsafePackageError(
            f"扩展包严禁包含特殊设备或管道文件：{info.filename!r}"
        )


def _exceeds_compression_ratio(uncompressed: int, compressed: int) -> bool:
    """Return ``True`` when compression ratio exceeds the bomb threshold."""
    if uncompressed < _RATIO_MIN_BYTES:
        return False
    if compressed <= 0:
        return True
    return (uncompressed / compressed) > MAX_ARCHIVE_COMPRESSION_RATIO


def _verify_entry_stream(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    *,
    max_single_bytes: int,
    max_total_bytes: int,
    running_total: int,
) -> tuple[int, bytes | None]:
    """Stream-verify uncompressed size of ``info``; capture metadata.json."""
    capture = info.filename == "metadata.json"
    if capture and info.file_size > MAX_MANIFEST_BYTES:
        raise PackageError("扩展包 metadata.json 体积超过上限")
    chunks: list[bytes] = []
    entry_bytes = 0
    with zf.open(info, "r") as stream:
        while chunk := stream.read(STORE_STREAM_CHUNK_SIZE):
            entry_bytes += len(chunk)
            total = running_total + entry_bytes
            if entry_bytes > max_single_bytes or total > max_total_bytes:
                raise UnsafePackageError("扩展包解压体积超出安全上限")
            if _exceeds_compression_ratio(entry_bytes, info.compress_size):
                raise UnsafePackageError(
                    f"扩展包条目压缩比异常：{info.filename!r}"
                )
            if capture:
                if entry_bytes > MAX_MANIFEST_BYTES:
                    raise PackageError("扩展包 metadata.json 体积超过上限")
                chunks.append(chunk)
    return entry_bytes, (b"".join(chunks) if capture else None)


def validate_extension_zip(
    zip_path: Path,
    expected_uuid: str,
    *,
    max_entries: int = MAX_ARCHIVE_ENTRIES,
    max_single_bytes: int = MAX_EXTENSION_SINGLE_FILE_BYTES,
    max_total_bytes: int = MAX_EXTENSION_TOTAL_BYTES,
) -> None:
    """Validate an extension ``.zip`` bundle before running CLI install.

    Permits standard GNOME Shell extension files (``.js``, ``.css``,
    ``.json``, schemas, icons) while strictly blocking Zip Slip, symlinks,
    special files, zip bombs and ``metadata.json`` UUID mismatches.

    Args:
        zip_path: Downloaded temporary ``.zip`` file path.
        expected_uuid: Whitelisted managed extension UUID expected inside
            ``metadata.json``.
        max_entries: Maximum zip member count.
        max_single_bytes: Maximum uncompressed bytes for a single member.
        max_total_bytes: Maximum total uncompressed bytes across archive.

    Raises:
        UnsafePackageError: On path traversal, symlinks, special files or
            zip-bomb thresholds.
        PackageError: On corrupt zip or missing/mismatched ``metadata.json``.
    """
    ensure_managed_extension(expected_uuid)
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            infos = zf.infolist()
            if not infos:
                raise PackageError("下载的扩展包为空归档")
            if len(infos) > max_entries:
                raise UnsafePackageError(
                    f"扩展包条目数超出上限（{len(infos)} > {max_entries}）"
                )
            metadata_raw = _scan_extension_infos(
                zf,
                infos,
                max_single_bytes=max_single_bytes,
                max_total_bytes=max_total_bytes,
            )
    except zipfile.BadZipFile as error:
        raise PackageError(f"下载的扩展包不是有效的 ZIP 文件：{error}") from (
            error
        )
    _verify_extension_metadata(metadata_raw, expected_uuid)


def _scan_extension_infos(
    zf: zipfile.ZipFile,
    infos: Sequence[zipfile.ZipInfo],
    *,
    max_single_bytes: int,
    max_total_bytes: int,
) -> bytes | None:
    """Inspect all zip entries and return ``metadata.json`` bytes if found."""
    total_uncompressed = 0
    total_compressed = 0
    metadata_bytes: bytes | None = None
    for info in infos:
        clean_path = _validate_zip_entry_path(info.filename)
        _validate_zip_entry_mode(info)
        if info.file_size < 0 or info.compress_size < 0:
            raise PackageError(f"扩展包大小字段异常：{info.filename!r}")
        if info.file_size > max_single_bytes:
            raise UnsafePackageError(
                f"扩展包单文件体积超限：{info.filename!r}"
            )
        if info.is_dir():
            continue
        read_len, captured = _verify_entry_stream(
            zf,
            info,
            max_single_bytes=max_single_bytes,
            max_total_bytes=max_total_bytes,
            running_total=total_uncompressed,
        )
        total_uncompressed += read_len
        total_compressed += info.compress_size
        if clean_path == "metadata.json":
            metadata_bytes = captured if captured is not None else b""
    if _exceeds_compression_ratio(total_uncompressed, total_compressed):
        raise UnsafePackageError("扩展包整体压缩比异常，疑似压缩炸弹")
    return metadata_bytes


def _verify_extension_metadata(
    metadata_bytes: bytes | None, expected_uuid: str
) -> None:
    """Verify ``metadata.json`` exists and matches ``expected_uuid``."""
    if metadata_bytes is None:
        raise PackageError("扩展包缺少顶层 metadata.json")
    try:
        decoded = json.loads(metadata_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise PackageError(f"扩展包 metadata.json 解析失败：{error}") from (
            error
        )
    if not isinstance(decoded, dict):
        raise PackageError("扩展包 metadata.json 顶层必须是 JSON 对象")
    actual_uuid = decoded.get("uuid")
    if actual_uuid != expected_uuid:
        raise UnsafePackageError(
            f"扩展包 metadata.json UUID 不一致："
            f"期望 {expected_uuid!r}，实际 {actual_uuid!r}"
        )


def _record_to_dict(record: ManagedInstallRecord) -> dict[str, object]:
    """Serialise one :class:`ManagedInstallRecord`."""
    return {
        "uuid": record.uuid,
        "installed_at": record.installed_at,
        "shell_version": record.shell_version,
        "version_tag": record.version_tag,
        "download_url": record.download_url,
    }


def _record_from_dict(raw: object) -> ManagedInstallRecord | None:
    """Parse one ledger entry, dropping malformed or unmanaged records."""
    if not isinstance(raw, Mapping):
        return None
    uuid = raw.get("uuid")
    if not isinstance(uuid, str) or uuid not in MANAGED_EXTENSION_UUIDS:
        return None
    installed_at = raw.get("installed_at")
    shell_version = raw.get("shell_version", "")
    version_tag = raw.get("version_tag", "")
    download_url = raw.get("download_url", "")
    return ManagedInstallRecord(
        uuid=uuid,
        installed_at=installed_at if isinstance(installed_at, str) else "",
        shell_version=shell_version if isinstance(shell_version, str) else "",
        version_tag=str(version_tag) if version_tag is not None else "",
        download_url=download_url if isinstance(download_url, str) else "",
    )


class ExtensionsManager:
    """Manage ownership ledger, Wayland queue, E.G.O. installs and cleaning."""

    def __init__(
        self,
        *,
        paths: AppPaths,
        adapter: SystemAdapter,
        profiles: ProfileStore,
        settings: SettingsStore | None = None,
        api_base_url: str = EXTENSIONS_ORG_BASE_URL,
        timeout: float = STORE_TIMEOUT_SECONDS,
        max_info_bytes: int = MAX_EXTENSION_INFO_BYTES,
        max_zip_bytes: int = MAX_EXTENSION_ZIP_BYTES,
        opener: urllib.request.OpenerDirector | None = None,
    ) -> None:
        """Wire the extension lifecycle manager.

        Args:
            paths: Application XDG paths.
            adapter: System adapter.
            profiles: Profile store used for profile deployment plans.
            settings: Optional settings store providing HTTP proxy config.
            api_base_url: HTTPS base URL for ``extensions.gnome.org``.
            timeout: Network request timeout in seconds.
            max_info_bytes: Maximum ``extension-info`` JSON response bytes.
            max_zip_bytes: Maximum extension ``.zip`` download bytes.
            opener: Optional custom ``OpenerDirector`` for offline unit tests.
        """
        self._paths = paths
        self._adapter = adapter
        self._profiles = profiles
        self._settings = settings
        self._api_base_url = validate_https_url(
            api_base_url.rstrip("/"), field_label="扩展仓库基础 URL"
        )
        self._timeout = timeout
        self._max_info_bytes = max_info_bytes
        self._max_zip_bytes = max_zip_bytes
        self._custom_opener = opener

    # ------------------------------------------------------------------
    # Ledger persistence (managed_installs.json)
    # ------------------------------------------------------------------

    def load_ledger(self) -> ExtensionInstallLedger:
        """Load ``managed_installs.json``; missing or corrupt reads empty."""
        path = self._paths.managed_installs_file
        if not path.is_file():
            return ExtensionInstallLedger()
        try:
            raw = read_json(path, MAX_STATE_BYTES)
        except ManifestError:
            return ExtensionInstallLedger()
        if not isinstance(raw, Mapping):
            return ExtensionInstallLedger()
        return _parse_ledger_mapping(raw)

    def save_ledger(self, ledger: ExtensionInstallLedger) -> None:
        """Atomically persist ``ledger`` to ``managed_installs.json``."""
        payload: dict[str, object] = {
            "schema_version": MANAGED_INSTALLS_SCHEMA_VERSION,
            "installed_by_tool": [
                _record_to_dict(item) for item in ledger.installed_by_tool
            ],
            "pending_enable": list(ledger.pending_enable),
        }
        atomic_write_json(self._paths.managed_installs_file, payload)

    # ------------------------------------------------------------------
    # Read-only status & pre-deployment plans
    # ------------------------------------------------------------------

    def get_extensions_status(self) -> ExtensionsOverview:
        """Build full ownership, slot and Wayland-queue status of all 12."""
        warnings: list[str] = []
        shell_version = self._adapter.get_shell_version()
        installed, enabled = self._safe_query_extensions(warnings)
        ledger = self.load_ledger()
        tool_uuids = ledger.tool_uuids
        pending_active = tuple(
            u for u in ledger.pending_enable if u not in enabled
        )
        pending_set = frozenset(pending_active)
        details: list[ManagedExtensionDetail] = []
        for ext in MANAGED_EXTENSIONS:
            is_inst = ext.uuid in installed
            is_en = ext.uuid in enabled
            is_pend = ext.uuid in pending_set
            ownership = _resolve_ownership(
                ext.uuid,
                installed=is_inst,
                pending=is_pend,
                tool_uuids=tool_uuids,
            )
            details.append(
                ManagedExtensionDetail(
                    uuid=ext.uuid,
                    display_name=ext.display_name,
                    role=ext.role,
                    slot=ext.slot,
                    installed=is_inst,
                    enabled=is_en,
                    pending_enable=is_pend,
                    ownership=ownership,
                )
            )
        return ExtensionsOverview(
            shell_version=shell_version,
            items=tuple(details),
            pending_enable=pending_active,
            warnings=tuple(warnings),
        )

    def plan_extensions_for_profile(
        self, profile_id: str
    ) -> ExtensionDeploymentPlan:
        """Build the 4-bucket pre-deployment plan for ``profile_id``.

        Args:
            profile_id: Target stored profile identifier.

        Returns:
            :class:`ExtensionDeploymentPlan` detailing ``to_download``,
            ``to_enable``, ``to_disable`` and ``pending_relogin``.
        """
        require_valid_profile_id(profile_id)
        profile = self._profiles.load(profile_id)
        installed = self._adapter.list_installed_extensions()
        enabled = enabled_managed_extensions(self._adapter)
        ledger = self.load_ledger()
        pending_set = frozenset(ledger.pending_enable) - installed

        to_download: list[str] = []
        to_enable: list[str] = []
        pending_relogin: list[str] = []
        already_enabled: list[str] = []
        for uuid in profile.extensions:
            ensure_managed_extension(uuid)
            if uuid in enabled:
                already_enabled.append(uuid)
            elif uuid in installed:
                to_enable.append(uuid)
            elif uuid in pending_set:
                pending_relogin.append(uuid)
            else:
                to_download.append(uuid)
        to_disable = tuple(sorted(enabled - frozenset(profile.extensions)))
        return ExtensionDeploymentPlan(
            target_label=profile_id,
            to_download=tuple(to_download),
            to_enable=tuple(to_enable),
            to_disable=to_disable,
            pending_relogin=tuple(pending_relogin),
            already_enabled=tuple(already_enabled),
            relogin_required=bool(to_download or pending_relogin),
        )

    def plan_install_extensions(
        self, uuids: Sequence[str]
    ) -> ExtensionDeploymentPlan:
        """Build a read-only pre-deployment plan for explicit ``uuids``."""
        unique = _validate_requested_uuids(uuids)
        installed = self._adapter.list_installed_extensions()
        enabled = enabled_managed_extensions(self._adapter)
        pending_set = frozenset(self.load_ledger().pending_enable) - installed
        to_download = tuple(
            u for u in unique if u not in installed and u not in pending_set
        )
        to_enable = tuple(
            u for u in unique if u in installed and u not in enabled
        )
        pending_relogin = tuple(u for u in unique if u in pending_set)
        already_enabled = tuple(u for u in unique if u in enabled)
        return ExtensionDeploymentPlan(
            target_label=",".join(unique),
            to_download=to_download,
            to_enable=to_enable,
            to_disable=(),
            pending_relogin=pending_relogin,
            already_enabled=already_enabled,
            relogin_required=bool(to_download or pending_relogin),
        )

    # ------------------------------------------------------------------
    # Controlled online installation & Wayland cold-load queue
    # ------------------------------------------------------------------

    def install_extensions(
        self,
        uuids: Sequence[str],
        *,
        dry_run: bool = False,
    ) -> ExtensionInstallReport:
        """Download, validate and install whitelisted extensions via E.G.O.

        Args:
            uuids: Non-empty sequence of whitelisted extension UUIDs.
            dry_run: Preview actions without making network or CLI writes.

        Returns:
            Structured :class:`ExtensionInstallReport`.
        """
        unique = _validate_requested_uuids(uuids)
        if not dry_run:
            self._ensure_xdg_consistency_for_mutation()
        shell_version = self._adapter.get_shell_version()
        installed = self._adapter.list_installed_extensions()
        enabled = enabled_managed_extensions(self._adapter)
        ledger = self.load_ledger()
        if dry_run:
            return _build_dry_run_install_report(
                unique,
                shell_version=shell_version,
                installed=installed,
                enabled=enabled,
                ledger=ledger,
            )

        need_download = [u for u in unique if u not in installed]
        major = (
            parse_shell_major_version(shell_version) if need_download else ""
        )
        records_by_uuid = {r.uuid: r for r in ledger.installed_by_tool}
        pending_list = list(ledger.pending_enable)
        items: list[InstalledExtensionItem] = []

        for uuid in unique:
            if uuid in installed:
                items.append(
                    InstalledExtensionItem(
                        uuid=uuid,
                        action="already-installed",
                        enabled=uuid in enabled,
                        pending_relogin=False,
                        message="扩展已在本机安装就绪",
                    )
                )
                continue
            record = self._download_and_install_one(uuid, major)
            records_by_uuid[uuid] = record
            if uuid not in pending_list:
                pending_list.append(uuid)
            items.append(
                InstalledExtensionItem(
                    uuid=uuid,
                    action="installed-pending",
                    enabled=False,
                    pending_relogin=True,
                    version_tag=record.version_tag,
                    message="已下载就绪，注销重登后自动生效",
                )
            )

        updated_ledger = ExtensionInstallLedger(
            installed_by_tool=tuple(records_by_tool_order(records_by_uuid)),
            pending_enable=tuple(pending_list),
        )
        self.save_ledger(updated_ledger)
        return ExtensionInstallReport(
            dry_run=False,
            shell_version=shell_version,
            items=tuple(items),
            pending_enable=updated_ledger.pending_enable,
        )

    def _reconcile_one_pending(
        self,
        uuid: str,
        *,
        installed: frozenset[str],
        active: set[str],
        warnings: list[str],
    ) -> str:
        """Try enabling one pending UUID; return status tag."""
        if uuid not in MANAGED_EXTENSION_UUIDS:
            return "drop"
        if uuid in active:
            return "enabled"
        if uuid not in installed or not self._clear_slot_for_enable(
            uuid, active, warnings
        ):
            return "pending"
        try:
            self._adapter.enable_extension(uuid)
        except (AdapterError, RuntimeError, OSError) as error:
            warnings.append(f"启用待生效扩展 {uuid} 失败：{error}")
            return "pending"
        active.add(uuid)
        return "enabled"

    def reconcile_pending_extensions(self) -> ExtensionReconcileReport:
        """Enable ``pending_enable`` items now recognised by GNOME Shell."""
        ledger = self.load_ledger()
        if not ledger.pending_enable:
            return ExtensionReconcileReport()
        installed = self._adapter.list_installed_extensions()
        active = set(enabled_managed_extensions(self._adapter))
        enabled_now: list[str] = []
        still_pending: list[str] = []
        warnings: list[str] = []

        for uuid in ledger.pending_enable:
            status = self._reconcile_one_pending(
                uuid,
                installed=installed,
                active=active,
                warnings=warnings,
            )
            if status == "enabled":
                enabled_now.append(uuid)
            elif status == "pending":
                still_pending.append(uuid)

        if tuple(still_pending) != ledger.pending_enable:
            self.save_ledger(
                ExtensionInstallLedger(
                    installed_by_tool=ledger.installed_by_tool,
                    pending_enable=tuple(still_pending),
                )
            )
        return ExtensionReconcileReport(
            enabled=tuple(enabled_now),
            still_pending=tuple(still_pending),
            warnings=tuple(warnings),
        )

    # ------------------------------------------------------------------
    # Direct enable / disable & ownership-aware safe clean
    # ------------------------------------------------------------------

    def toggle_extension(
        self,
        uuid: str,
        *,
        enabled: bool,
        dry_run: bool = False,
    ) -> ExtensionToggleReport:
        """Enable or disable a single whitelisted managed extension."""
        ensure_managed_extension(uuid)
        installed = self._adapter.list_installed_extensions()
        active = set(enabled_managed_extensions(self._adapter))
        ledger = self.load_ledger()
        if enabled:
            return self._enable_single(
                uuid,
                installed=installed,
                active=active,
                ledger=ledger,
                dry_run=dry_run,
            )
        return self._disable_single(
            uuid, active=active, ledger=ledger, dry_run=dry_run
        )

    def clean_extension(
        self,
        uuid: str,
        *,
        dry_run: bool = False,
    ) -> ExtensionCleanReport:
        """Safely clean a managed extension respecting tool ownership.

        Extensions in ``installed_by_tool`` are uninstalled via
        ``gnome-extensions uninstall <uuid>`` and removed from the ledger;
        system or user-installed extensions are never deleted on disk and
        automatically degrade to ``disable + reset whitelisted dconf keys``.
        """
        ensure_managed_extension(uuid)
        installed = self._adapter.list_installed_extensions()
        active = set(enabled_managed_extensions(self._adapter))
        ledger = self.load_ledger()
        is_tool_owned = uuid in ledger.tool_uuids
        ownership = _resolve_ownership(
            uuid,
            installed=(uuid in installed),
            pending=(uuid in ledger.pending_enable),
            tool_uuids=ledger.tool_uuids,
        )
        keys_to_reset = _cleanable_keys_for_extension(uuid, active)
        reset_ids = tuple(k.key_id for k in keys_to_reset)

        if is_tool_owned:
            return self._clean_tool_owned(
                uuid,
                ownership=ownership,
                active=active,
                ledger=ledger,
                keys_to_reset=keys_to_reset,
                reset_ids=reset_ids,
                dry_run=dry_run,
            )
        return self._clean_system_or_user(
            uuid,
            ownership=ownership,
            active=active,
            ledger=ledger,
            keys_to_reset=keys_to_reset,
            reset_ids=reset_ids,
            dry_run=dry_run,
        )

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _ensure_xdg_consistency_for_mutation(self) -> None:
        """Prevent real gnome-extensions writes under split XDG sandboxes."""
        if not isinstance(self._adapter, GnomeSystemAdapter):
            return
        if os.environ.get(ALLOW_ISOLATED_EXTENSIONS_ENV_VAR) == "1":
            return
        issues = _collect_xdg_mismatch_reasons(self._paths)
        if issues:
            joined = "；".join(issues)
            raise ValidationError(
                "检测到隔离/沙箱 XDG 环境，已阻止真实扩展安装或卸载"
                f"（{joined}）。这会导致扩展写入 GNOME Shell 无法识别的目录"
                "（如 /tmp 沙箱或 ~/snap/），或与 managed_installs.json "
                "状态账本脱节。请在真实桌面会话环境重试，或设置 "
                f"{ALLOW_ISOLATED_EXTENSIONS_ENV_VAR}=1 显式放行。"
            )

    def _safe_query_extensions(
        self, warnings: list[str]
    ) -> tuple[frozenset[str], frozenset[str]]:
        """Query installed & enabled sets, converting errors to warnings."""
        try:
            installed = self._adapter.list_installed_extensions()
            enabled = self._adapter.list_enabled_extensions()
        except AdapterError as error:
            warnings.append(f"无法读取 GNOME 扩展列表：{error}")
            return frozenset(), frozenset()
        return installed, enabled

    def _active_proxy_url(self) -> str:
        """Return the validated proxy URL from settings, if configured."""
        if self._settings is None:
            return ""
        return validate_proxy_url(self._settings.load().proxy_url)

    def _build_opener(self, proxy_url: str) -> urllib.request.OpenerDirector:
        """Return the injected opener or build an HTTPS-guarded opener."""
        if self._custom_opener is not None:
            return self._custom_opener
        return build_store_opener(proxy_url)

    def _open_https(
        self,
        opener: urllib.request.OpenerDirector,
        url: str,
    ) -> IO[bytes]:
        """Open a validated ``https://`` URL with ``ThemeCraft`` UA."""
        checked = validate_https_url(url, field_label="扩展下载 URL")
        request = urllib.request.Request(  # noqa: S310 - strictly https://
            checked,
            headers={"User-Agent": _USER_AGENT},
            method="GET",
        )
        return opener.open(request, timeout=self._timeout)

    def _fetch_extension_info(
        self,
        opener: urllib.request.OpenerDirector,
        uuid: str,
        major_version: str,
        proxy_url: str,
    ) -> tuple[str, str]:
        """Query E.G.O. ``extension-info`` and return ``(url, ver_tag)``."""
        query = urllib.parse.urlencode(
            {"uuid": uuid, "shell_version": major_version}
        )
        info_url = f"{self._api_base_url}/extension-info/?{query}"
        try:
            with self._open_https(opener, info_url) as response:
                _check_content_length(
                    getattr(response, "headers", None), self._max_info_bytes
                )
                payload = response.read(self._max_info_bytes + 1)
        except DownloadError:
            raise
        except (
            urllib.error.URLError,
            TimeoutError,
            ssl.SSLError,
            OSError,
        ) as error:
            _close_http_error(error)
            safe_err = redact_sensitive_text(str(error), proxy_url, info_url)
            raise DownloadError(
                f"查询扩展 {uuid} 在线信息失败：{safe_err}"
            ) from error

        if len(payload) > self._max_info_bytes:
            raise DownloadError(
                f"扩展 {uuid} 元数据响应超过大小上限"
                f"（>{self._max_info_bytes} 字节）"
            )
        return self._parse_extension_info_payload(payload, uuid)

    def _parse_extension_info_payload(
        self, payload: bytes, expected_uuid: str
    ) -> tuple[str, str]:
        """Decode ``extension-info`` JSON and resolve HTTPS download URL."""
        try:
            decoded = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise DownloadError(
                f"扩展 {expected_uuid} 元数据 JSON 无效：{error}"
            ) from error
        if not isinstance(decoded, dict):
            raise DownloadError(f"扩展 {expected_uuid} 元数据格式无效")
        reported_uuid = decoded.get("uuid")
        if reported_uuid is not None and reported_uuid != expected_uuid:
            raise UnsafePackageError(
                f"在线扩展元数据 UUID 不匹配："
                f"期望 {expected_uuid!r}，返回 {reported_uuid!r}"
            )
        raw_dl = decoded.get("download_url")
        if not isinstance(raw_dl, str) or not raw_dl.strip():
            raise DownloadError(
                f"当前 GNOME Shell 版本暂无匹配的扩展 {expected_uuid} 下载包"
            )
        download_url = self._resolve_download_url(raw_dl.strip())
        ver_raw = decoded.get("version_tag") or decoded.get("version") or ""
        return download_url, str(ver_raw)

    def _resolve_download_url(self, raw_download_url: str) -> str:
        """Resolve root-relative or absolute E.G.O. URL to strict HTTPS."""
        if raw_download_url.startswith("/") and not (
            raw_download_url.startswith("//")
        ):
            joined = urllib.parse.urljoin(
                f"{self._api_base_url}/", raw_download_url.lstrip("/")
            )
            return validate_https_url(joined, field_label="扩展包下载 URL")
        return validate_https_url(
            raw_download_url, field_label="扩展包下载 URL"
        )

    def _stream_extension_zip(
        self,
        opener: urllib.request.OpenerDirector,
        download_url: str,
        dest_zip: Path,
        *,
        uuid: str,
        proxy_url: str,
    ) -> None:
        """Stream ``download_url`` into ``dest_zip`` enforcing byte cap."""
        downloaded = 0
        try:
            with (
                self._open_https(opener, download_url) as response,
                dest_zip.open("wb") as handle,
            ):
                _check_content_length(
                    getattr(response, "headers", None), self._max_zip_bytes
                )
                while chunk := response.read(STORE_STREAM_CHUNK_SIZE):
                    downloaded += len(chunk)
                    if downloaded > self._max_zip_bytes:
                        raise DownloadError(
                            f"扩展 {uuid} 下载体积超出安全上限"
                            f"（>{self._max_zip_bytes} 字节）"
                        )
                    handle.write(chunk)
                handle.flush()
                os.fsync(handle.fileno())
        except DownloadError:
            dest_zip.unlink(missing_ok=True)
            raise
        except (
            urllib.error.URLError,
            TimeoutError,
            ssl.SSLError,
            OSError,
        ) as error:
            _close_http_error(error)
            dest_zip.unlink(missing_ok=True)
            safe_err = redact_sensitive_text(
                str(error), proxy_url, download_url
            )
            raise DownloadError(f"下载扩展 {uuid} 失败：{safe_err}") from error
        if downloaded == 0:
            dest_zip.unlink(missing_ok=True)
            raise DownloadError(f"下载扩展 {uuid} 失败：响应体为空")

    def _download_and_install_one(
        self, uuid: str, major_version: str
    ) -> ManagedInstallRecord:
        """Fetch E.G.O. metadata, verify zip in temp dir, and run CLI."""
        proxy_url = self._active_proxy_url()
        opener = self._build_opener(proxy_url)
        download_url, version_tag = self._fetch_extension_info(
            opener, uuid, major_version, proxy_url
        )
        with tempfile.TemporaryDirectory(prefix="theme-craft-ext-") as tmp:
            zip_path = Path(tmp) / f"{uuid}.shell-extension.zip"
            self._stream_extension_zip(
                opener,
                download_url,
                zip_path,
                uuid=uuid,
                proxy_url=proxy_url,
            )
            validate_extension_zip(zip_path, uuid)
            argv = ["gnome-extensions", "install", "--force", str(zip_path)]
            result = self._adapter.command_runner.run(argv)
            if not result.succeeded:
                raise CommandFailedError(
                    result.argv, result.returncode, result.stderr
                )
        return ManagedInstallRecord(
            uuid=uuid,
            installed_at=utc_timestamp(),
            shell_version=major_version,
            version_tag=version_tag,
            download_url=redact_proxy_url(download_url),
        )

    def _clear_slot_for_enable(
        self, uuid: str, active: set[str], warnings: list[str]
    ) -> bool:
        """Disable active same-slot extensions before enabling ``uuid``."""
        slot = EXTENSION_SLOTS_BY_UUID[uuid]
        conflicts = sorted(
            other
            for other in active
            if other != uuid and EXTENSION_SLOTS_BY_UUID[other] == slot
        )
        for other in conflicts:
            try:
                self._adapter.disable_extension(other)
                active.discard(other)
            except (AdapterError, RuntimeError, OSError) as error:
                with contextlib.suppress(AdapterError, RuntimeError, OSError):
                    self._adapter.suppress_extension_in_dconf(other)
                warnings.append(
                    f"无法先停用同槽位（{slot.value}）扩展 {other}"
                    f"（{error}），已跳过启用 {uuid} 以防双开冲突"
                )
                return False
        return True

    def _enable_single(
        self,
        uuid: str,
        *,
        installed: frozenset[str],
        active: set[str],
        ledger: ExtensionInstallLedger,
        dry_run: bool,
    ) -> ExtensionToggleReport:
        """Enable ``uuid`` after resolving any same-slot active extension."""
        if uuid not in installed:
            if uuid in ledger.pending_enable:
                raise ValidationError(
                    f"扩展 {uuid} 已下载就绪，请先注销重登让 GNOME Shell "
                    "加载后再启用。"
                )
            raise ValidationError(
                f"本机尚未安装托管扩展 {uuid}，请先执行安装。"
            )
        slot = EXTENSION_SLOTS_BY_UUID[uuid]
        conflicts = tuple(
            sorted(
                other
                for other in active
                if other != uuid and EXTENSION_SLOTS_BY_UUID[other] == slot
            )
        )
        if dry_run:
            return ExtensionToggleReport(
                uuid=uuid,
                desired_enabled=True,
                dry_run=True,
                changed=(uuid not in active),
                disabled_conflicts=conflicts,
                message=f"[预演] 将启用托管扩展 {uuid}",
            )
        for other in conflicts:
            try:
                self._adapter.disable_extension(other)
            except (AdapterError, RuntimeError, OSError) as error:
                with contextlib.suppress(AdapterError, RuntimeError, OSError):
                    self._adapter.suppress_extension_in_dconf(other)
                raise AdapterError(
                    f"同槽位（{slot.value}）扩展 {other} 无法停用（{error}），"
                    f"已拒绝强行双开 {uuid}"
                ) from error
        changed = uuid not in active
        if changed:
            self._adapter.enable_extension(uuid)
        self._remove_from_pending(ledger, uuid)
        return ExtensionToggleReport(
            uuid=uuid,
            desired_enabled=True,
            dry_run=False,
            changed=changed,
            disabled_conflicts=conflicts,
            message=f"已启用托管扩展 {uuid}",
        )

    def _disable_single(
        self,
        uuid: str,
        *,
        active: set[str],
        ledger: ExtensionInstallLedger,
        dry_run: bool,
    ) -> ExtensionToggleReport:
        """Disable ``uuid`` with dconf ``disabled-extensions`` fallback."""
        changed = uuid in active or uuid in ledger.pending_enable
        if dry_run:
            return ExtensionToggleReport(
                uuid=uuid,
                desired_enabled=False,
                dry_run=True,
                changed=changed,
                message=f"[预演] 将停用托管扩展 {uuid}",
            )
        suppressed = False
        msg = f"已停用托管扩展 {uuid}"
        if uuid in active:
            try:
                self._adapter.disable_extension(uuid)
            except (AdapterError, RuntimeError, OSError) as error:
                self._adapter.suppress_extension_in_dconf(uuid)
                suppressed = True
                msg = (
                    f"扩展 {uuid} 无法即时停用（{error}），"
                    "已写入 disabled-extensions 底层压制，注销重登后生效"
                )
        self._remove_from_pending(ledger, uuid)
        return ExtensionToggleReport(
            uuid=uuid,
            desired_enabled=False,
            dry_run=False,
            changed=changed,
            suppressed_in_dconf=suppressed,
            message=msg,
        )

    def _clean_tool_owned(
        self,
        uuid: str,
        *,
        ownership: ExtensionOwnership,
        active: set[str],
        ledger: ExtensionInstallLedger,
        keys_to_reset: Sequence[object],
        reset_ids: tuple[str, ...],
        dry_run: bool,
    ) -> ExtensionCleanReport:
        """Uninstall an extension owned by Theme Craft and prune the ledger."""
        was_active = uuid in active
        if dry_run:
            return ExtensionCleanReport(
                uuid=uuid,
                ownership=ownership,
                mode=ExtensionCleanMode.UNINSTALL,
                dry_run=True,
                uninstalled=False,
                disabled=was_active,
                reset_keys=reset_ids,
                message=(
                    f"[预演] 扩展 {uuid} 由 Theme Craft 安装，"
                    "将卸载扩展并重置托管白名单配置"
                ),
            )
        self._ensure_xdg_consistency_for_mutation()
        if was_active:
            with contextlib.suppress(AdapterError, RuntimeError, OSError):
                self._adapter.disable_extension(uuid)
        for key in keys_to_reset:
            self._adapter.reset_setting(key)  # type: ignore[arg-type]
        result = self._adapter.command_runner.run(
            ["gnome-extensions", "uninstall", uuid]
        )
        if not result.succeeded:
            raise CommandFailedError(
                result.argv, result.returncode, result.stderr
            )
        self.save_ledger(
            ExtensionInstallLedger(
                installed_by_tool=tuple(
                    r for r in ledger.installed_by_tool if r.uuid != uuid
                ),
                pending_enable=tuple(
                    u for u in ledger.pending_enable if u != uuid
                ),
            )
        )
        return ExtensionCleanReport(
            uuid=uuid,
            ownership=ownership,
            mode=ExtensionCleanMode.UNINSTALL,
            dry_run=False,
            uninstalled=True,
            disabled=was_active,
            reset_keys=reset_ids,
            message=(
                f"已卸载由 Theme Craft 安装的扩展 {uuid}，并从所有权账本中移除"
            ),
        )

    def _clean_system_or_user(
        self,
        uuid: str,
        *,
        ownership: ExtensionOwnership,
        active: set[str],
        ledger: ExtensionInstallLedger,
        keys_to_reset: Sequence[object],
        reset_ids: tuple[str, ...],
        dry_run: bool,
    ) -> ExtensionCleanReport:
        """Protect non-tool extensions: never uninstall, only disable/reset."""
        was_active = uuid in active
        if dry_run:
            return ExtensionCleanReport(
                uuid=uuid,
                ownership=ownership,
                mode=ExtensionCleanMode.DISABLE_AND_RESET,
                dry_run=True,
                uninstalled=False,
                disabled=was_active,
                reset_keys=reset_ids,
                message=(
                    f"[预演] 扩展 {uuid} 非本工具安装（系统预装或用户自装），"
                    "将安全降级为停用并重置白名单 dconf 键，绝不删除文件"
                ),
            )
        if was_active:
            try:
                self._adapter.disable_extension(uuid)
            except (AdapterError, RuntimeError, OSError):
                self._adapter.suppress_extension_in_dconf(uuid)
        for key in keys_to_reset:
            self._adapter.reset_setting(key)  # type: ignore[arg-type]
        self._remove_from_pending(ledger, uuid)
        return ExtensionCleanReport(
            uuid=uuid,
            ownership=ownership,
            mode=ExtensionCleanMode.DISABLE_AND_RESET,
            dry_run=False,
            uninstalled=False,
            disabled=was_active,
            reset_keys=reset_ids,
            message=(
                f"扩展 {uuid} 为系统预装或用户自行安装，受所有权账本保护"
                "未删除任何文件；已自动降级为停用扩展并重置托管白名单配置"
            ),
        )

    def _remove_from_pending(
        self, ledger: ExtensionInstallLedger, uuid: str
    ) -> None:
        """Remove ``uuid`` from ``pending_enable`` if present."""
        if uuid not in ledger.pending_enable:
            return
        self.save_ledger(
            ExtensionInstallLedger(
                installed_by_tool=ledger.installed_by_tool,
                pending_enable=tuple(
                    u for u in ledger.pending_enable if u != uuid
                ),
            )
        )


def _parse_ledger_mapping(raw: Mapping[str, object]) -> ExtensionInstallLedger:
    """Validate and extract records + queue from decoded ledger JSON."""
    raw_records = raw.get("installed_by_tool", [])
    records_map: dict[str, ManagedInstallRecord] = {}
    if isinstance(raw_records, list):
        for entry in raw_records:
            parsed = _record_from_dict(entry)
            if parsed is not None:
                records_map[parsed.uuid] = parsed
    raw_pending = raw.get("pending_enable", [])
    pending: list[str] = []
    if isinstance(raw_pending, list):
        for item in raw_pending:
            if (
                isinstance(item, str)
                and item in MANAGED_EXTENSION_UUIDS
                and item not in pending
            ):
                pending.append(item)
    return ExtensionInstallLedger(
        installed_by_tool=tuple(records_by_tool_order(records_map)),
        pending_enable=tuple(pending),
    )


def _collect_xdg_mismatch_reasons(paths: AppPaths) -> list[str]:
    """Return human-readable reasons if XDG data/state dirs are isolated."""
    home = Path.home()
    expected_data = (home / ".local" / "share").resolve()
    expected_state = (home / ".local" / "state" / APP_DIR_NAME).resolve()
    issues: list[str] = []

    raw_xdg_data = os.environ.get("XDG_DATA_HOME", "").strip()
    if raw_xdg_data:
        env_data = Path(raw_xdg_data).expanduser()
        if not env_data.is_absolute() or env_data.resolve() != expected_data:
            issues.append(
                f"XDG_DATA_HOME={raw_xdg_data!r} 偏离真实目录 {expected_data}"
            )
    elif paths.xdg_data_home.expanduser().resolve() != expected_data:
        issues.append(
            f"应用数据目录 {paths.xdg_data_home} 偏离真实目录 {expected_data}"
        )

    actual_state = paths.state_dir.expanduser().resolve()
    if actual_state != expected_state:
        issues.append(
            f"state_dir={actual_state} 偏离真实目录 {expected_state}"
        )
    return issues


def records_by_tool_order(
    records_map: Mapping[str, ManagedInstallRecord],
) -> list[ManagedInstallRecord]:
    """Order ``ManagedInstallRecord`` items by ``MANAGED_EXTENSIONS``."""
    return [
        records_map[ext.uuid]
        for ext in MANAGED_EXTENSIONS
        if ext.uuid in records_map
    ]


def _resolve_ownership(
    uuid: str,
    *,
    installed: bool,
    pending: bool,
    tool_uuids: frozenset[str],
) -> ExtensionOwnership:
    """Classify provenance of ``uuid`` from live presence + tool ledger."""
    if uuid in tool_uuids and (installed or pending):
        return ExtensionOwnership.TOOL
    if installed:
        return ExtensionOwnership.SYSTEM_OR_USER
    return ExtensionOwnership.NOT_INSTALLED


def _validate_requested_uuids(uuids: Sequence[str]) -> tuple[str, ...]:
    """Ensure ``uuids`` is non-empty, whitelisted and deduplicated."""
    if not uuids:
        raise ValidationError("请至少指定一个托管扩展 UUID")
    ordered: list[str] = []
    for raw in uuids:
        cleaned = raw.strip()
        ensure_managed_extension(cleaned)
        if cleaned not in ordered:
            ordered.append(cleaned)
    return tuple(ordered)


def _build_dry_run_install_report(
    uuids: tuple[str, ...],
    *,
    shell_version: str | None,
    installed: frozenset[str],
    enabled: frozenset[str],
    ledger: ExtensionInstallLedger,
) -> ExtensionInstallReport:
    """Build a zero-side-effect preview report for ``install --dry-run``."""
    items: list[InstalledExtensionItem] = []
    pending = list(ledger.pending_enable)
    for uuid in uuids:
        if uuid in installed:
            items.append(
                InstalledExtensionItem(
                    uuid=uuid,
                    action="already-installed",
                    enabled=uuid in enabled,
                    pending_relogin=False,
                    message="[预演] 扩展已安装，无需重新下载",
                )
            )
        else:
            if uuid not in pending:
                pending.append(uuid)
            items.append(
                InstalledExtensionItem(
                    uuid=uuid,
                    action="planned",
                    enabled=False,
                    pending_relogin=True,
                    message=(
                        "[预演] 将从 extensions.gnome.org 下载并入队待重登启用"
                    ),
                )
            )
    return ExtensionInstallReport(
        dry_run=True,
        shell_version=shell_version,
        items=tuple(items),
        pending_enable=tuple(pending),
    )


def _cleanable_keys_for_extension(
    uuid: str, active_extensions: set[str]
) -> tuple[object, ...]:
    """Return whitelisted keys to reset when cleaning ``uuid``."""
    siblings = SHARED_DCONF_EXTENSION_SIBLINGS.get(uuid, frozenset())
    if siblings & (active_extensions - {uuid}):
        return ()
    return EXTENSION_SETTING_KEYS.get(uuid, ())
