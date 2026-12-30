"""Safe management of GTK4 assets in ``~/.config/gtk-4.0``.

Only entries recorded in the tracking manifest (``gtk4-managed.json``)
are ever moved or removed, and only while they are still exactly what
Theme Craft created. Any other file in the directory belongs to the user
and is never touched. The ``GTK_THEME`` environment variable is never
written.
"""

from __future__ import annotations

import shutil
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

from theme_craft.core.constants import MAX_STATE_BYTES
from theme_craft.core.fs import (
    atomic_write_json,
    file_sha256,
    read_json,
    tree_sha256,
)
from theme_craft.core.paths import AppPaths
from theme_craft.core.validation import resolve_inside, validate_entry_name
from theme_craft.errors import (
    Gtk4ConflictError,
    ManifestError,
    SafetyViolationError,
    ValidationError,
)
from theme_craft.models.enums import Gtk4EntryKind, Gtk4Mode
from theme_craft.models.profile import Gtk4Assets
from theme_craft.models.results import ValidationIssue, ValidationResult
from theme_craft.models.state import Gtk4Entry

_TRACKING_SCHEMA_VERSION = 1


def _lexists(path: Path) -> bool:
    """Return ``True`` if ``path`` exists, including dangling symlinks."""
    return path.is_symlink() or path.exists()


def _remove_path(path: Path) -> None:
    """Remove a symlink, file or directory tree at ``path``."""
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def entry_to_dict(entry: Gtk4Entry) -> dict[str, object]:
    """Serialise a tracked GTK4 entry to JSON-compatible data.

    Args:
        entry: The entry to serialise.

    Returns:
        A JSON-serialisable dictionary.
    """
    return {
        "name": entry.name,
        "kind": entry.kind.value,
        "link_target": entry.link_target,
        "sha256": entry.sha256,
    }


def entry_from_dict(data: object) -> Gtk4Entry:
    """Parse a tracked GTK4 entry and validate its name.

    Args:
        data: Decoded JSON object.

    Returns:
        The parsed entry.

    Raises:
        ManifestError: If the data is malformed or the name is unsafe.
    """
    if not isinstance(data, Mapping):
        raise ManifestError("GTK4 追踪条目必须是 JSON 对象")
    name, kind = data.get("name"), data.get("kind")
    link_target, sha256 = data.get("link_target"), data.get("sha256")
    if not isinstance(name, str) or not isinstance(kind, str):
        raise ManifestError("GTK4 追踪条目缺少 name/kind")
    if not all(v is None or isinstance(v, str) for v in (link_target, sha256)):
        raise ManifestError("GTK4 追踪条目的 link_target/sha256 类型错误")
    validate_entry_name(name, "name").raise_if_invalid(ManifestError)
    try:
        entry_kind = Gtk4EntryKind(kind)
    except ValueError as error:
        raise ManifestError(f"未知 GTK4 条目类型：{kind!r}") from error
    return Gtk4Entry(name, entry_kind, link_target, sha256)


class Gtk4Manager:
    """Deploy, stage and remove GTK4 assets owned by Theme Craft."""

    def __init__(self, paths: AppPaths) -> None:
        """Create the manager.

        Args:
            paths: Application paths (target and tracking locations).
        """
        self._paths = paths

    @property
    def target_dir(self) -> Path:
        """The ``gtk-4.0`` configuration directory."""
        return self._paths.gtk4_config_dir

    # -- tracking manifest -------------------------------------------------

    def managed_entries(self) -> tuple[Gtk4Entry, ...]:
        """Return the entries currently recorded as owned by Theme Craft.

        Raises:
            ManifestError: If the tracking manifest is corrupted.
        """
        path = self._paths.gtk4_manifest_file
        if not path.is_file():
            return ()
        data = read_json(path, MAX_STATE_BYTES)
        entries = data.get("entries") if isinstance(data, dict) else None
        if not isinstance(entries, list):
            raise ManifestError(f"GTK4 追踪清单格式错误：{path}")
        return tuple(entry_from_dict(item) for item in entries)

    def set_managed_entries(self, entries: Sequence[Gtk4Entry]) -> None:
        """Replace the tracking manifest with ``entries``.

        Args:
            entries: Entries that Theme Craft owns from now on.
        """
        atomic_write_json(
            self._paths.gtk4_manifest_file,
            {
                "schema_version": _TRACKING_SCHEMA_VERSION,
                "entries": [entry_to_dict(entry) for entry in entries],
            },
        )

    def is_intact(self, entry: Gtk4Entry) -> bool:
        """Return whether ``entry`` is still exactly what we created.

        Args:
            entry: A tracked entry.

        Returns:
            ``False`` if the user changed, replaced or removed it.
        """
        path = self.target_dir / entry.name
        if entry.kind is Gtk4EntryKind.SYMLINK:
            return path.is_symlink() and str(path.readlink()) == (
                entry.link_target
            )
        if path.is_symlink():
            return False
        if entry.kind is Gtk4EntryKind.FILE:
            return path.is_file() and file_sha256(path) == entry.sha256
        return path.is_dir() and tree_sha256(path) == entry.sha256

    # -- preflight ---------------------------------------------------------

    def source_root(self, profile_dir: Path, assets: Gtk4Assets) -> Path:
        """Resolve the asset source directory inside the profile.

        Args:
            profile_dir: Directory of the profile.
            assets: GTK4 asset declaration of the profile.

        Returns:
            The resolved source directory.

        Raises:
            SafetyViolationError: If it escapes the profile directory.
        """
        return resolve_inside(profile_dir, assets.source_dir)

    def check_sources(
        self, assets: Gtk4Assets, profile_dir: Path
    ) -> ValidationResult:
        """Check that every declared asset exists and stays in the profile.

        Args:
            assets: GTK4 asset declaration.
            profile_dir: Directory of the profile.

        Returns:
            Errors for missing assets or symlinks escaping the profile.
        """
        if assets.mode is Gtk4Mode.NONE:
            return ValidationResult()
        try:
            root = self.source_root(profile_dir, assets)
        except (SafetyViolationError, ValidationError) as error:
            return _single_error("path-traversal", str(error), "gtk4")
        result = ValidationResult()
        for name in assets.entries:
            result = result.merge(self._check_source(root / name, profile_dir))
        return result

    @staticmethod
    def _check_source(source: Path, profile_dir: Path) -> ValidationResult:
        """Check one asset and every symlink below it."""
        if not _lexists(source):
            return _single_error(
                "missing-asset", f"缺少 GTK4 资产：{source.name}", "gtk4"
            )
        base = profile_dir.resolve()
        candidates = [source]
        if source.is_dir() and not source.is_symlink():
            candidates.extend(source.rglob("*"))
        for path in candidates:
            if not path.resolve().is_relative_to(base):
                return _single_error(
                    "path-traversal",
                    f"GTK4 资产指向方案目录之外：{path}",
                    "gtk4",
                )
            if not path.exists():
                return _single_error(
                    "missing-asset", f"缺少 GTK4 资产：{path.name}", "gtk4"
                )
        return ValidationResult()

    def check_conflicts(self, names: Iterable[str]) -> ValidationResult:
        """Report entries that would overwrite files not owned by us.

        Args:
            names: Entry names about to be deployed.

        Returns:
            One ``gtk4-conflict`` error per conflicting entry.
        """
        removable = {
            entry.name
            for entry in self.managed_entries()
            if self.is_intact(entry)
        }
        issues = tuple(
            ValidationIssue.error(
                "gtk4-conflict",
                f"{self.target_dir / name} 已存在且不由 Theme Craft 管理；"
                "为保护你的文件已中止，请手动移走后重试",
                "gtk4",
            )
            for name in names
            if _lexists(self.target_dir / name) and name not in removable
        )
        return ValidationResult(issues)

    # -- transaction steps -------------------------------------------------

    def stage_managed(
        self, staging_dir: Path
    ) -> tuple[tuple[Gtk4Entry, ...], tuple[str, ...]]:
        """Move intact managed entries into ``staging_dir``.

        Entries modified by the user are left in place, dropped from the
        tracking manifest and reported as warnings.

        Args:
            staging_dir: Per-transaction staging directory.

        Returns:
            ``(staged_entries, warnings)``.
        """
        staged: list[Gtk4Entry] = []
        warnings: list[str] = []
        staging_dir.mkdir(parents=True, exist_ok=True)
        for entry in self.managed_entries():
            if self.is_intact(entry):
                source = self.target_dir / entry.name
                shutil.move(str(source), str(staging_dir / entry.name))
                staged.append(entry)
            else:
                warnings.append(
                    f"{entry.name} 已被用户修改，保留原样并不再托管"
                )
        self.set_managed_entries(())
        return tuple(staged), tuple(warnings)

    def restore_staged(
        self,
        staging_dir: Path,
        staged: Sequence[Gtk4Entry],
        previous: Sequence[Gtk4Entry],
    ) -> None:
        """Undo :meth:`stage_managed`.

        Args:
            staging_dir: Directory used by :meth:`stage_managed`.
            staged: Entries that were moved into staging.
            previous: Tracking manifest content before staging.
        """
        for entry in staged:
            source = staging_dir / entry.name
            destination = self.target_dir / entry.name
            if _lexists(source) and not _lexists(destination):
                shutil.move(str(source), str(destination))
        self.set_managed_entries(previous)

    def install(
        self, assets: Gtk4Assets, source_root: Path
    ) -> tuple[Gtk4Entry, ...]:
        """Deploy the profile's assets and track them.

        Args:
            assets: GTK4 asset declaration.
            source_root: Resolved source directory (see :meth:`source_root`).

        Returns:
            The entries created by this call.

        Raises:
            Gtk4ConflictError: If a destination already exists.
        """
        if assets.mode is Gtk4Mode.NONE:
            return ()
        self.target_dir.mkdir(parents=True, exist_ok=True)
        created: list[Gtk4Entry] = []
        try:
            for name in assets.entries:
                created.append(
                    self._deploy(
                        source_root / name, self.target_dir / name, assets.mode
                    )
                )
        except BaseException:
            self._remove_paths(created)
            raise
        self.set_managed_entries((*self.managed_entries(), *created))
        return tuple(created)

    @staticmethod
    def _deploy(source: Path, destination: Path, mode: Gtk4Mode) -> Gtk4Entry:
        """Create one entry by symlinking or copying ``source``."""
        if _lexists(destination):
            raise Gtk4ConflictError(f"目标已存在，拒绝覆盖：{destination}")
        if mode is Gtk4Mode.SYMLINK:
            destination.symlink_to(source)
            return Gtk4Entry(
                destination.name, Gtk4EntryKind.SYMLINK, str(source)
            )
        if source.is_dir():
            shutil.copytree(source, destination, symlinks=False)
            digest = tree_sha256(destination)
            return Gtk4Entry(
                destination.name, Gtk4EntryKind.DIRECTORY, sha256=digest
            )
        shutil.copy2(source, destination)
        return Gtk4Entry(
            destination.name, Gtk4EntryKind.FILE, sha256=file_sha256(source)
        )

    def restorable_entries(
        self, preserved_dir: Path, entries: Sequence[Gtk4Entry]
    ) -> tuple[Gtk4Entry, ...]:
        """Return the snapshot entries that can be recreated.

        Args:
            preserved_dir: Directory kept by :meth:`preserve_staging`.
            entries: Entries recorded in a rollback snapshot.

        Returns:
            Symlink entries plus entries whose copy is still preserved.
        """
        return tuple(
            entry
            for entry in entries
            if entry.kind is Gtk4EntryKind.SYMLINK
            or _lexists(preserved_dir / entry.name)
        )

    def restore_entries(
        self, preserved_dir: Path, entries: Sequence[Gtk4Entry]
    ) -> tuple[Gtk4Entry, ...]:
        """Recreate snapshot entries (used by the ``rollback`` command).

        Args:
            preserved_dir: Directory kept by :meth:`preserve_staging`.
            entries: Entries to recreate (see :meth:`restorable_entries`).

        Returns:
            The entries created by this call.
        """
        self.target_dir.mkdir(parents=True, exist_ok=True)
        created: list[Gtk4Entry] = []
        try:
            for entry in entries:
                self._recreate(preserved_dir, entry)
                created.append(entry)
        except BaseException:
            self._remove_paths(created)
            raise
        self.set_managed_entries((*self.managed_entries(), *created))
        return tuple(created)

    def _recreate(self, preserved_dir: Path, entry: Gtk4Entry) -> None:
        """Recreate one entry from its record or its preserved copy."""
        destination = self.target_dir / entry.name
        if _lexists(destination):
            raise Gtk4ConflictError(f"目标已存在，拒绝覆盖：{destination}")
        source = preserved_dir / entry.name
        if entry.kind is Gtk4EntryKind.SYMLINK:
            destination.symlink_to(entry.link_target or "")
        elif entry.kind is Gtk4EntryKind.DIRECTORY:
            shutil.copytree(source, destination, symlinks=True)
        else:
            shutil.copy2(source, destination, follow_symlinks=False)

    def remove_installed(self, entries: Sequence[Gtk4Entry]) -> None:
        """Remove entries created by :meth:`install` / restore.

        Only entries that are still intact are removed; the tracking
        manifest forgets every given entry.

        Args:
            entries: Entries returned by :meth:`install`.
        """
        self._remove_paths(entries)
        names = {entry.name for entry in entries}
        remaining = [e for e in self.managed_entries() if e.name not in names]
        self.set_managed_entries(remaining)

    def _remove_paths(self, entries: Sequence[Gtk4Entry]) -> None:
        """Delete intact entries from the target directory."""
        for entry in entries:
            if self.is_intact(entry):
                _remove_path(self.target_dir / entry.name)

    # -- staging lifecycle -------------------------------------------------

    def _ensure_state_path(self, path: Path) -> None:
        """Refuse to delete anything outside the state directory."""
        base = self._paths.state_dir.resolve()
        if not path.resolve().is_relative_to(base) or path.resolve() == base:
            raise SafetyViolationError(f"拒绝删除状态目录之外的路径：{path}")

    def preserve_staging(self, staging_dir: Path, destination: Path) -> None:
        """Keep a committed transaction's staged entries for ``rollback``.

        Args:
            staging_dir: The transaction's staging directory.
            destination: Where to keep it (replacing older copies).
        """
        self._ensure_state_path(staging_dir)
        self._ensure_state_path(destination)
        if _lexists(destination):
            shutil.rmtree(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        if staging_dir.is_dir():
            shutil.move(str(staging_dir), str(destination))
        else:
            destination.mkdir()

    def discard_staging(self, staging_dir: Path) -> None:
        """Delete a staging directory inside the state directory.

        Args:
            staging_dir: The transaction's staging directory.
        """
        self._ensure_state_path(staging_dir)
        if staging_dir.is_dir():
            shutil.rmtree(staging_dir)

    # -- export ------------------------------------------------------------

    def export_managed(self, destination: Path) -> tuple[str, ...]:
        """Copy intact managed entries (dereferenced) into ``destination``.

        Used when saving the current desktop as a new profile.

        Args:
            destination: Empty or non-existent directory.

        Returns:
            Names of the exported entries.
        """
        names: list[str] = []
        for entry in self.managed_entries():
            if not self.is_intact(entry):
                continue
            source = (self.target_dir / entry.name).resolve()
            destination.mkdir(parents=True, exist_ok=True)
            if source.is_dir():
                shutil.copytree(source, destination / entry.name)
            else:
                shutil.copy2(source, destination / entry.name)
            names.append(entry.name)
        return tuple(names)


def _single_error(code: str, message: str, field: str) -> ValidationResult:
    """Return a result holding exactly one error issue."""
    return ValidationResult((ValidationIssue.error(code, message, field),))
