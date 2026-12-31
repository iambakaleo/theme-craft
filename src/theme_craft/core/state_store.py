"""Persistence of ``state.json`` and the last rollback snapshot."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from pathlib import Path

from theme_craft.core.constants import APPEARANCE_KEYS_BY_ID, MAX_STATE_BYTES
from theme_craft.core.extension_settings import (
    serialize_extension_settings,
    validate_extension_settings,
)
from theme_craft.core.fs import (
    atomic_write_json,
    atomic_write_text,
    read_json,
)
from theme_craft.core.gtk4_manager import entry_from_dict, entry_to_dict
from theme_craft.core.paths import AppPaths
from theme_craft.core.validation import validate_profile_id
from theme_craft.errors import ManifestError, NoSnapshotError
from theme_craft.models.settings import SettingValue
from theme_craft.models.state import AppState, RollbackSnapshot

_STATE_SCHEMA_VERSION = 1


def settings_to_dict(
    settings: Mapping[str, SettingValue | None],
) -> dict[str, SettingValue | None]:
    """Return a plain, sorted copy of a settings mapping.

    Args:
        settings: Mapping of key id to value.

    Returns:
        A JSON-serialisable dictionary.
    """
    return {key: settings[key] for key in sorted(settings)}


def settings_from_dict(data: object) -> dict[str, SettingValue | None]:
    """Parse a settings mapping, dropping keys outside the whitelist.

    Args:
        data: Decoded JSON object.

    Returns:
        Mapping of whitelisted key id to scalar value (or ``None``).

    Raises:
        ManifestError: If the data is not an object of scalars.
    """
    if not isinstance(data, Mapping):
        raise ManifestError("settings 必须是 JSON 对象")
    settings: dict[str, SettingValue | None] = {}
    for key_id, value in data.items():
        if key_id not in APPEARANCE_KEYS_BY_ID:
            continue
        if value is not None and not isinstance(
            value, str | bool | int | float
        ):
            raise ManifestError(f"settings.{key_id} 必须是标量值")
        settings[key_id] = value
    return settings


def _optional_profile_id(value: object) -> str | None:
    """Return a valid profile id or ``None``."""
    if value is None:
        return None
    validate_profile_id(value).raise_if_invalid(ManifestError)
    return str(value)


def _string_set(value: object, field: str) -> frozenset[str]:
    """Parse a JSON array of strings into a frozenset."""
    if not isinstance(value, list) or not all(
        isinstance(item, str) for item in value
    ):
        raise ManifestError(f"{field} 必须是字符串数组")
    return frozenset(value)


def _optional_string_set(value: object, field: str) -> frozenset[str] | None:
    """Parse an optional JSON array of strings into a frozenset or ``None``."""
    if value is None:
        return None
    return _string_set(value, field)


def snapshot_to_dict(snapshot: RollbackSnapshot) -> dict[str, object]:
    """Serialise a rollback snapshot.

    Args:
        snapshot: The snapshot to serialise.

    Returns:
        A JSON-serialisable dictionary.
    """
    extensions = (
        None
        if snapshot.enabled_managed_extensions is None
        else sorted(snapshot.enabled_managed_extensions)
    )
    ext_settings = (
        None
        if snapshot.extension_settings is None
        else serialize_extension_settings(snapshot.extension_settings)
    )
    return {
        "schema_version": _STATE_SCHEMA_VERSION,
        "snapshot_id": snapshot.snapshot_id,
        "created_at": snapshot.created_at,
        "previous_profile_id": snapshot.previous_profile_id,
        "settings": settings_to_dict(snapshot.settings),
        "enabled_managed_extensions": extensions,
        "gtk4_entries": [entry_to_dict(e) for e in snapshot.gtk4_entries],
        "extension_settings": ext_settings,
    }


def snapshot_from_dict(data: object) -> RollbackSnapshot:
    """Parse a rollback snapshot.

    Args:
        data: Decoded JSON object.

    Returns:
        The parsed snapshot.

    Raises:
        ManifestError: If the data is malformed.
    """
    if not isinstance(data, Mapping):
        raise ManifestError("回滚快照必须是 JSON 对象")
    entries = data.get("gtk4_entries", [])
    if not isinstance(entries, list):
        raise ManifestError("gtk4_entries 必须是数组")
    raw_ext = data.get("extension_settings")
    ext_settings = None
    if raw_ext is not None:
        ext_settings, ext_result = validate_extension_settings(raw_ext)
        ext_result.raise_if_invalid(ManifestError)
    return RollbackSnapshot(
        snapshot_id=str(data.get("snapshot_id", "")),
        created_at=str(data.get("created_at", "")),
        previous_profile_id=_optional_profile_id(
            data.get("previous_profile_id")
        ),
        settings=settings_from_dict(data.get("settings", {})),
        enabled_managed_extensions=_optional_string_set(
            data.get("enabled_managed_extensions"),
            "enabled_managed_extensions",
        ),
        gtk4_entries=tuple(entry_from_dict(item) for item in entries),
        extension_settings=ext_settings,
    )


class StateStore:
    """Read and write ``state.json`` and ``rollback/last.json``."""

    def __init__(self, paths: AppPaths) -> None:
        """Create the store.

        Args:
            paths: Application paths.
        """
        self._paths = paths

    # -- state.json ----------------------------------------------------------

    def load_state(self) -> AppState:
        """Return the persisted state; missing or corrupted means empty."""
        path = self._paths.state_file
        if not path.is_file():
            return AppState()
        try:
            data = read_json(path, MAX_STATE_BYTES)
            if not isinstance(data, Mapping):
                return AppState()
            last = data.get("last_switch_at")
            return AppState(
                schema_version=_STATE_SCHEMA_VERSION,
                active_profile_id=_optional_profile_id(
                    data.get("active_profile_id")
                ),
                last_switch_at=last if isinstance(last, str) else None,
            )
        except ManifestError:
            return AppState()

    def save_state(self, state: AppState) -> None:
        """Persist ``state`` atomically.

        Args:
            state: The new application state.
        """
        atomic_write_json(
            self._paths.state_file,
            {
                "schema_version": _STATE_SCHEMA_VERSION,
                "active_profile_id": state.active_profile_id,
                "last_switch_at": state.last_switch_at,
            },
        )

    # -- rollback snapshot ---------------------------------------------------

    def has_snapshot(self) -> bool:
        """Return whether a rollback snapshot exists."""
        return self._paths.rollback_file.is_file()

    def save_snapshot(self, snapshot: RollbackSnapshot) -> None:
        """Persist ``snapshot`` as the last rollback snapshot.

        Args:
            snapshot: Snapshot taken before a switch.
        """
        atomic_write_json(
            self._paths.rollback_file, snapshot_to_dict(snapshot)
        )

    def load_snapshot(self) -> RollbackSnapshot:
        """Return the last rollback snapshot.

        Raises:
            NoSnapshotError: If no snapshot exists.
            ManifestError: If the snapshot is corrupted.
        """
        if not self.has_snapshot():
            raise NoSnapshotError("没有可用的回滚快照")
        return snapshot_from_dict(
            read_json(self._paths.rollback_file, MAX_STATE_BYTES)
        )

    def read_snapshot_raw(self) -> str | None:
        """Return the raw snapshot file content (for transactional undo)."""
        if not self.has_snapshot():
            return None
        return self._paths.rollback_file.read_text(encoding="utf-8")

    def restore_snapshot_raw(self, content: str | None) -> None:
        """Restore content returned by :meth:`read_snapshot_raw`.

        Args:
            content: Previous file content, or ``None`` to remove it.
        """
        path = self._paths.rollback_file
        if content is None:
            path.unlink(missing_ok=True)
            return
        atomic_write_text(path, content)

    # -- transactions -----------------------------------------------------

    def new_transaction_dir(self) -> Path:
        """Create and return a fresh per-transaction staging directory."""
        path = self._paths.txn_dir / uuid.uuid4().hex
        path.mkdir(parents=True)
        return path

    @staticmethod
    def new_snapshot_id() -> str:
        """Return a unique snapshot id."""
        return uuid.uuid4().hex
