"""Capture and lock the native Ubuntu desktop appearance baseline.

Only whitelisted appearance keys are read (one by one) and only the
appearance-only dconf directories in ``ARCHIVE_DCONF_PATHS`` are dumped.
Resolution, scaling, input methods, shortcuts and network settings are
never read or written.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from theme_craft.adapters.base import SystemAdapter
from theme_craft.core.constants import (
    APPEARANCE_KEYS,
    ARCHIVE_DCONF_PATHS,
    MANAGED_EXTENSION_UUIDS,
    MAX_STATE_BYTES,
    NATIVE_PROFILE_ID,
    NATIVE_PROFILE_NAME,
    deduplicate_extensions_by_slot,
)
from theme_craft.core.extension_settings import (
    capture_extension_settings,
    serialize_extension_settings,
    validate_extension_settings,
)
from theme_craft.core.fs import (
    atomic_write_json,
    atomic_write_text,
    read_json,
    utc_timestamp,
)
from theme_craft.core.manifest import validate_profile
from theme_craft.core.paths import AppPaths
from theme_craft.core.profile_store import ProfileStore
from theme_craft.core.settings_map import (
    appearance_from_values,
    drop_invalid_wallpaper,
    layout_from_values,
)
from theme_craft.core.state_store import settings_from_dict, settings_to_dict
from theme_craft.errors import (
    BaselineExistsError,
    BaselineMissingError,
    ManifestError,
)
from theme_craft.models.profile import ThemeProfile
from theme_craft.models.settings import SettingValue
from theme_craft.models.state import NativeBaseline

_BASELINE_SCHEMA_VERSION = 1


def read_appearance_settings(
    adapter: SystemAdapter,
) -> dict[str, SettingValue | None]:
    """Read every supported whitelisted appearance key.

    Args:
        adapter: System adapter.

    Returns:
        ``key_id -> value``; unsupported keys are omitted and ``None``
        means "unset in dconf".
    """
    return {
        key.key_id: adapter.read_setting(key)
        for key in APPEARANCE_KEYS
        if adapter.is_setting_supported(key)
    }


def enabled_managed_extensions(adapter: SystemAdapter) -> frozenset[str]:
    """Return enabled extensions restricted to the managed pool.

    Args:
        adapter: System adapter.

    Returns:
        UUIDs of enabled managed extensions (daily extensions excluded).
    """
    return adapter.list_enabled_extensions() & MANAGED_EXTENSION_UUIDS


def build_native_profile(baseline: NativeBaseline) -> ThemeProfile:
    """Build the locked ``ubuntu-native`` profile from a baseline.

    Args:
        baseline: The captured baseline.

    Returns:
        A locked profile with ``strict_restore`` enabled.
    """
    return ThemeProfile(
        profile_id=NATIVE_PROFILE_ID,
        name=NATIVE_PROFILE_NAME,
        description=f"捕获于 {baseline.captured_at} 的原生桌面外观（锁定）",
        author="Theme Craft",
        locked=True,
        strict_restore=True,
        created_at=baseline.captured_at,
        appearance=drop_invalid_wallpaper(
            appearance_from_values(baseline.settings)
        ),
        layout=layout_from_values(baseline.settings),
        extensions=deduplicate_extensions_by_slot(
            baseline.enabled_managed_extensions
        ),
        extension_settings=baseline.extension_settings,
    )


def _archive_file_name(dconf_path: str) -> str:
    """Map ``/org/gnome/desktop/background/`` to a safe file name."""
    slug = dconf_path.strip("/").replace("/", "-")
    return f"native-{slug}.dconf"


def baseline_to_dict(baseline: NativeBaseline) -> dict[str, object]:
    """Serialise a baseline.

    Args:
        baseline: The baseline to serialise.

    Returns:
        A JSON-serialisable dictionary.
    """
    payload: dict[str, object] = {
        "schema_version": _BASELINE_SCHEMA_VERSION,
        "captured_at": baseline.captured_at,
        "shell_version": baseline.shell_version,
        "settings": settings_to_dict(baseline.settings),
        "enabled_managed_extensions": sorted(
            baseline.enabled_managed_extensions
        ),
    }
    ext_settings = serialize_extension_settings(baseline.extension_settings)
    if ext_settings:
        payload["extension_settings"] = ext_settings
    return payload


def baseline_from_dict(data: object) -> NativeBaseline:
    """Parse a baseline.

    Args:
        data: Decoded JSON object.

    Returns:
        The parsed baseline.

    Raises:
        ManifestError: If the data is malformed.
    """
    if not isinstance(data, Mapping):
        raise ManifestError("原生基线必须是 JSON 对象")
    extensions = data.get("enabled_managed_extensions", [])
    if not isinstance(extensions, list):
        raise ManifestError("enabled_managed_extensions 必须是数组")
    shell_version = data.get("shell_version")
    ext_settings, ext_result = validate_extension_settings(
        data.get("extension_settings")
    )
    ext_result.raise_if_invalid(ManifestError)
    return NativeBaseline(
        captured_at=str(data.get("captured_at", "")),
        shell_version=shell_version
        if isinstance(shell_version, str)
        else None,
        settings=settings_from_dict(data.get("settings", {})),
        enabled_managed_extensions=frozenset(
            uuid
            for uuid in extensions
            if isinstance(uuid, str) and uuid in MANAGED_EXTENSION_UUIDS
        ),
        extension_settings=ext_settings,
    )


class NativeBaselineManager:
    """Capture, persist and load the locked native baseline."""

    def __init__(
        self, paths: AppPaths, adapter: SystemAdapter, store: ProfileStore
    ) -> None:
        """Create the manager.

        Args:
            paths: Application paths.
            adapter: System adapter (read-only use).
            store: Profile store used to write ``ubuntu-native``.
        """
        self._paths = paths
        self._adapter = adapter
        self._store = store

    def exists(self) -> bool:
        """Return whether a baseline has been captured."""
        return self._paths.baseline_file.is_file()

    def load(self) -> NativeBaseline:
        """Load the captured baseline.

        Raises:
            BaselineMissingError: If no baseline exists.
            ManifestError: If the baseline file is corrupted.
        """
        if not self.exists():
            raise BaselineMissingError(
                "尚未备份原生桌面基线，请先运行 'theme-craft backup-native'"
            )
        return baseline_from_dict(
            read_json(self._paths.baseline_file, MAX_STATE_BYTES)
        )

    def capture(self, *, force: bool = False) -> NativeBaseline:
        """Read the current appearance and store it as the native baseline.

        Args:
            force: Replace an existing baseline (the old one is rotated
                to ``baseline.bak.<timestamp>``).

        Returns:
            The captured baseline.

        Raises:
            BaselineExistsError: If a baseline exists and ``force`` is off.
        """
        if self.exists() and not force:
            raise BaselineExistsError(
                "原生基线已存在并被锁定；如确需重新捕获请使用 --force"
            )
        baseline = NativeBaseline(
            captured_at=utc_timestamp(),
            shell_version=self._adapter.get_shell_version(),
            settings=read_appearance_settings(self._adapter),
            enabled_managed_extensions=enabled_managed_extensions(
                self._adapter
            ),
            extension_settings=capture_extension_settings(self._adapter),
        )
        archives = {
            path: self._adapter.dump_dconf_path(path)
            for path in ARCHIVE_DCONF_PATHS
        }
        profile = build_native_profile(baseline)
        validate_profile(profile).raise_if_invalid(ManifestError)
        self._rotate_existing()
        self._write(baseline, archives, profile)
        return baseline

    def _rotate_existing(self) -> None:
        """Rename an existing baseline directory out of the way."""
        directory = self._paths.baseline_dir
        if not directory.is_dir():
            return
        stamp = utc_timestamp().replace(":", "").replace("+", "_")
        backup = directory.with_name(f"{directory.name}.bak.{stamp}")
        directory.rename(backup)

    def _write(
        self,
        baseline: NativeBaseline,
        archives: Mapping[str, str],
        profile: ThemeProfile,
    ) -> None:
        """Write archives, the baseline file and the native profile."""
        directory: Path = self._paths.baseline_dir
        for dconf_path, dump in archives.items():
            atomic_write_text(directory / _archive_file_name(dconf_path), dump)
        atomic_write_json(
            self._paths.baseline_file, baseline_to_dict(baseline)
        )
        self._store.write_native(profile)
