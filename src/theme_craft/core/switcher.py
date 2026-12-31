"""Transactional theme switching engine.

Order of a switch (each step pushes an undo action on success)::

    preflight -> [capture baseline] -> save rollback snapshot
    -> disable enabled managed extensions -> stage/replace GTK4 assets
    -> write/reset appearance keys -> enable installed target extensions
    -> commit state

Planning (:meth:`ThemeSwitcher.plan`) is read-only and produces the exact
:class:`SwitchPlan` that execution walks through, so ``--dry-run`` shows
precisely what a real run would do. If a non-overlapping old extension
cannot be disabled live, slot-graded conflict fallback suppresses it in
``/org/gnome/shell/disabled-extensions`` and skips only conflicting
same-slot target extensions rather than aborting the whole switch.
"""

from __future__ import annotations

import dataclasses
import functools
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import NoReturn

from theme_craft.adapters.base import SystemAdapter
from theme_craft.core.backup import (
    NativeBaselineManager,
    enabled_managed_extensions,
    read_appearance_settings,
)
from theme_craft.core.constants import (
    APPEARANCE_KEYS,
    APPEARANCE_KEYS_BY_ID,
    EXTENSION_SLOTS_BY_UUID,
    MANAGED_EXTENSION_DCONF_PREFIXES,
    MANAGED_EXTENSION_UUIDS,
    NATIVE_PROFILE_ID,
    extension_dconf_dir,
)
from theme_craft.core.extension_settings import (
    build_atomic_dconf_sections,
    capture_extension_settings,
)
from theme_craft.core.fs import exclusive_lock, utc_timestamp
from theme_craft.core.gtk4_manager import Gtk4Manager
from theme_craft.core.paths import AppPaths
from theme_craft.core.profile_store import ProfileStore
from theme_craft.core.settings_map import desired_settings
from theme_craft.core.state_store import StateStore
from theme_craft.core.validation import require_valid_profile_id
from theme_craft.errors import (
    AdapterError,
    BaselineMissingError,
    Gtk4ConflictError,
    ManifestError,
    RollbackFailedError,
    SafetyViolationError,
    SwitchFailedError,
    ThemeCraftError,
)
from theme_craft.models.enums import (
    ActionKind,
    ExtensionSlot,
    Gtk4Mode,
    ThemeComponent,
)
from theme_craft.models.options import SwitchOptions
from theme_craft.models.profile import (
    ExtensionSettingsMap,
    Gtk4Assets,
    ThemeProfile,
)
from theme_craft.models.results import (
    PlannedAction,
    SwitchPlan,
    SwitchReport,
    SwitchWarning,
    ValidationIssue,
)
from theme_craft.models.settings import SettingKey, SettingValue
from theme_craft.models.state import AppState, Gtk4Entry, RollbackSnapshot

ROLLBACK_LABEL = "rollback"


@dataclass(frozen=True, slots=True)
class Gtk4Install:
    """GTK4 step that deploys a profile's assets."""

    assets: Gtk4Assets
    source_root: Path

    def entry_names(self) -> tuple[str, ...]:
        """Return the names this step will create."""
        if self.assets.mode is Gtk4Mode.NONE:
            return ()
        return self.assets.entries


@dataclass(frozen=True, slots=True)
class Gtk4Restore:
    """GTK4 step that recreates entries recorded in a snapshot."""

    preserved_dir: Path
    entries: tuple[Gtk4Entry, ...]

    def entry_names(self) -> tuple[str, ...]:
        """Return the names this step will create."""
        return tuple(entry.name for entry in self.entries)


@dataclass(frozen=True, slots=True)
class SwitchTarget:
    """Fully resolved description of the desired end state.

    Attributes:
        label: Profile id (or ``rollback``) shown in plans.
        new_active_id: Active profile id to record on commit.
        settings: ``key_id -> value``; ``None`` means reset.
        extensions: Managed extensions to enable; ``None`` skips the
            extension steps entirely.
        gtk4: GTK4 step; ``None`` skips the GTK4 steps entirely.
        extension_settings: Managed-extension dconf subtrees to load;
            ``None`` skips extension-settings steps.
        reset_extension_prefixes: Managed dconf prefixes to reset before
            loading (used to purge dirty keys on rollback/native restore).
        needs_baseline: Capture the native baseline first.
    """

    label: str
    new_active_id: str | None
    settings: Mapping[str, SettingValue | None]
    extensions: tuple[str, ...] | None
    gtk4: Gtk4Install | Gtk4Restore | None
    extension_settings: ExtensionSettingsMap | None = None
    reset_extension_prefixes: tuple[str, ...] = ()
    needs_baseline: bool = False


@dataclass(slots=True)
class _Transaction:
    """Mutable bookkeeping of one running switch."""

    target: SwitchTarget
    staging_dir: Path
    snapshot: RollbackSnapshot | None = None
    staged: tuple[Gtk4Entry, ...] = ()
    warnings: list[str] = field(default_factory=list)
    structured_warnings: list[SwitchWarning] = field(default_factory=list)
    blocked_slots: dict[ExtensionSlot, str] = field(default_factory=dict)
    skipped_actions: int = 0


@dataclass(frozen=True, slots=True)
class _Undo:
    """One compensating action on the undo stack."""

    step: str
    action: Callable[[], None]
    only_if_clean: bool = False


_Handler = Callable[[PlannedAction, _Transaction], _Undo | None]


class ThemeSwitcher:
    """Plan and execute transactional theme switches."""

    def __init__(
        self,
        *,
        paths: AppPaths,
        adapter: SystemAdapter,
        store: ProfileStore,
        baseline: NativeBaselineManager,
        gtk4: Gtk4Manager,
        state: StateStore,
    ) -> None:
        """Wire the switcher to its collaborators.

        Args:
            paths: Application paths.
            adapter: System adapter (all desktop access goes through it).
            store: Profile store.
            baseline: Native baseline manager.
            gtk4: GTK4 asset manager.
            state: State and snapshot store.
        """
        self._paths = paths
        self._adapter = adapter
        self._store = store
        self._baseline = baseline
        self._gtk4 = gtk4
        self._state = state
        self._handlers: dict[ActionKind, _Handler] = {
            ActionKind.CAPTURE_BASELINE: self._do_capture_baseline,
            ActionKind.SAVE_SNAPSHOT: self._do_save_snapshot,
            ActionKind.DISABLE_EXTENSION: self._do_disable_extension,
            ActionKind.STAGE_GTK4: self._do_stage_gtk4,
            ActionKind.INSTALL_GTK4: self._do_install_gtk4,
            ActionKind.RESET_EXTENSION_SETTINGS: (
                self._do_reset_extension_settings
            ),
            ActionKind.WRITE_SETTING: self._do_write_setting,
            ActionKind.RESET_SETTING: self._do_reset_setting,
            ActionKind.ENABLE_EXTENSION: self._do_enable_extension,
            ActionKind.COMMIT_STATE: self._do_commit,
        }

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def plan(self, profile_id: str, options: SwitchOptions) -> SwitchPlan:
        """Return the plan for switching to ``profile_id`` (read-only).

        Args:
            profile_id: Target profile id.
            options: Switch options.

        Returns:
            The ordered plan.
        """
        return self._build_plan(self._profile_target(profile_id, options))

    def apply(self, profile_id: str, options: SwitchOptions) -> SwitchReport:
        """Switch to ``profile_id`` (or only plan it when ``dry_run``).

        Args:
            profile_id: Target profile id.
            options: Switch options.

        Returns:
            The switch report.

        Raises:
            InvalidProfileIdError: For malformed ids, before any effect.
            SwitchFailedError: If a step failed and was rolled back.
            RollbackFailedError: If the rollback failed as well.
        """
        require_valid_profile_id(profile_id)
        previous = self._state.load_state().active_profile_id
        if options.dry_run:
            plan = self.plan(profile_id, options)
            return SwitchReport(plan, True, 0, previous)
        with exclusive_lock(self._paths.lock_file):
            target = self._profile_target(profile_id, options)
            return self._execute(target, self._build_plan(target), previous)

    def plan_rollback(self) -> SwitchPlan:
        """Return the plan that restores the last snapshot (read-only).

        Raises:
            NoSnapshotError: If no snapshot exists.
        """
        snapshot = self._state.load_snapshot()
        return self._build_plan(self._snapshot_target(snapshot))

    def rollback_last(self) -> SwitchReport:
        """Restore the state saved before the last successful switch.

        Returns:
            The switch report.

        Raises:
            NoSnapshotError: If no snapshot exists.
        """
        previous = self._state.load_state().active_profile_id
        with exclusive_lock(self._paths.lock_file):
            target = self._snapshot_target(self._state.load_snapshot())
            return self._execute(target, self._build_plan(target), previous)

    # ------------------------------------------------------------------
    # Target resolution (read-only)
    # ------------------------------------------------------------------

    def _profile_target(
        self, profile_id: str, options: SwitchOptions
    ) -> SwitchTarget:
        """Resolve a profile and options into a :class:`SwitchTarget`."""
        require_valid_profile_id(profile_id)
        is_native = profile_id == NATIVE_PROFILE_ID
        has_baseline = self._baseline.exists()
        if not has_baseline and (is_native or not options.auto_backup):
            raise BaselineMissingError(
                "尚未备份原生桌面基线，请先运行 'theme-craft backup-native'"
            )
        profile = self._store.load(profile_id)
        profile_dir = self._store.profile_dir(profile_id)
        include_exts = options.includes(ThemeComponent.EXTENSIONS)
        if is_native:
            baseline = self._baseline.load()
            settings = self._native_settings(options.components)
            ext_settings: ExtensionSettingsMap | None = (
                baseline.extension_settings if include_exts else None
            )
            reset_prefixes = (
                self._compute_reset_prefixes(ext_settings)
                if ext_settings is not None
                else ()
            )
        else:
            settings = desired_settings(
                profile, options.components, profile_dir
            )
            ext_settings = profile.extension_settings if include_exts else None
            reset_prefixes = ()
        return SwitchTarget(
            label=profile_id,
            new_active_id=profile_id,
            settings=settings,
            extensions=profile.extensions if include_exts else None,
            gtk4=(
                self._gtk4_install(profile, profile_dir)
                if options.includes(ThemeComponent.THEME)
                else None
            ),
            extension_settings=ext_settings,
            reset_extension_prefixes=reset_prefixes,
            needs_baseline=not has_baseline,
        )

    def _native_settings(
        self, components: frozenset[ThemeComponent]
    ) -> dict[str, SettingValue | None]:
        """Return exact baseline values for the selected components."""
        baseline = self._baseline.load()
        return {
            key_id: value
            for key_id, value in baseline.settings.items()
            if APPEARANCE_KEYS_BY_ID[key_id].component in components
        }

    def _gtk4_install(
        self, profile: ThemeProfile, profile_dir: Path
    ) -> Gtk4Install:
        """Validate the profile's GTK4 sources and build the step."""
        self._gtk4.check_sources(profile.gtk4, profile_dir).raise_if_invalid(
            ManifestError
        )
        source_root = profile_dir
        if profile.gtk4.mode is not Gtk4Mode.NONE:
            source_root = self._gtk4.source_root(profile_dir, profile.gtk4)
        return Gtk4Install(profile.gtk4, source_root)

    def _snapshot_target(self, snapshot: RollbackSnapshot) -> SwitchTarget:
        """Build the target that restores ``snapshot``."""
        gtk4: Gtk4Restore | None = None
        if snapshot.gtk4_entries != self._gtk4.managed_entries():
            preserved = self._paths.rollback_gtk4_dir
            entries = self._gtk4.restorable_entries(
                preserved, snapshot.gtk4_entries
            )
            gtk4 = Gtk4Restore(preserved, entries)
        extensions = (
            None
            if snapshot.enabled_managed_extensions is None
            else tuple(sorted(snapshot.enabled_managed_extensions))
        )
        ext_settings = snapshot.extension_settings
        reset_prefixes = (
            self._compute_reset_prefixes(ext_settings)
            if ext_settings is not None
            else ()
        )
        return SwitchTarget(
            label=ROLLBACK_LABEL,
            new_active_id=snapshot.previous_profile_id,
            settings=dict(snapshot.settings),
            extensions=extensions,
            gtk4=gtk4,
            extension_settings=ext_settings,
            reset_extension_prefixes=reset_prefixes,
        )

    def _compute_reset_prefixes(
        self, desired_ext_settings: ExtensionSettingsMap
    ) -> tuple[str, ...]:
        """Return managed dconf prefixes containing keys absent in target."""
        desired_by_prefix = _index_subtrees_by_prefix(desired_ext_settings)
        to_reset: list[str] = []
        for prefix in sorted(MANAGED_EXTENSION_DCONF_PREFIXES):
            current = self._adapter.read_dconf_subtree(prefix)
            if not current:
                continue
            if _has_extra_keys(current, desired_by_prefix.get(prefix, {})):
                to_reset.append(prefix)
        return tuple(to_reset)

    # ------------------------------------------------------------------
    # Planning (read-only)
    # ------------------------------------------------------------------

    def _build_plan(self, target: SwitchTarget) -> SwitchPlan:
        """Compute the ordered list of actions for ``target``."""
        warnings: list[ValidationIssue] = []
        actions: list[PlannedAction] = []
        if target.needs_baseline:
            actions.append(
                PlannedAction(
                    ActionKind.CAPTURE_BASELINE,
                    NATIVE_PROFILE_ID,
                    description="首次切换前自动备份原生桌面基线",
                )
            )
        actions.append(
            PlannedAction(
                ActionKind.SAVE_SNAPSHOT,
                ROLLBACK_LABEL,
                description="保存回滚快照",
            )
        )
        disables, enables = self._plan_extensions(target, warnings)
        actions.extend(disables)
        actions.extend(self._plan_gtk4(target))
        actions.extend(self._plan_extension_settings(target))
        actions.extend(self._plan_settings(target, warnings))
        actions.extend(enables)
        actions.append(
            PlannedAction(
                ActionKind.COMMIT_STATE,
                target.new_active_id or "",
                description="记录当前激活方案",
            )
        )
        return SwitchPlan(target.label, tuple(actions), tuple(warnings))

    def _plan_extensions(
        self, target: SwitchTarget, warnings: list[ValidationIssue]
    ) -> tuple[list[PlannedAction], list[PlannedAction]]:
        """Plan disabling unneeded and enabling newly needed extensions."""
        if target.extensions is None:
            return [], []
        currently_enabled = enabled_managed_extensions(self._adapter)
        to_disable = sorted(currently_enabled - frozenset(target.extensions))
        disables = [
            PlannedAction(
                ActionKind.DISABLE_EXTENSION, uuid, description="禁用托管扩展"
            )
            for uuid in to_disable
        ]
        installed = self._adapter.list_installed_extensions()
        enables: list[PlannedAction] = []
        for uuid in target.extensions:
            if uuid not in MANAGED_EXTENSION_UUIDS:
                warnings.append(_warning("unmanaged-extension", uuid))
            elif uuid not in installed:
                warnings.append(_warning("extension-missing", uuid))
            elif uuid not in currently_enabled:
                enables.append(
                    PlannedAction(
                        ActionKind.ENABLE_EXTENSION,
                        uuid,
                        description="启用目标方案扩展",
                    )
                )
        return disables, enables

    def _plan_gtk4(self, target: SwitchTarget) -> list[PlannedAction]:
        """Plan staging old and deploying new GTK4 entries."""
        if target.gtk4 is None:
            return []
        names = target.gtk4.entry_names()
        conflicts = self._gtk4.check_conflicts(names)
        if not conflicts.is_valid:
            messages = "; ".join(issue.message for issue in conflicts.errors)
            raise Gtk4ConflictError(messages)
        actions: list[PlannedAction] = []
        managed = self._gtk4.managed_entries()
        if managed:
            actions.append(
                PlannedAction(
                    ActionKind.STAGE_GTK4,
                    ",".join(entry.name for entry in managed),
                    description="暂存旧的托管 GTK4 资产",
                )
            )
        if names:
            actions.append(
                PlannedAction(
                    ActionKind.INSTALL_GTK4,
                    ",".join(names),
                    description="部署 GTK4 资产",
                )
            )
        return actions

    @staticmethod
    def _plan_extension_settings(target: SwitchTarget) -> list[PlannedAction]:
        """Plan managed extension subtree resets and loads."""
        actions: list[PlannedAction] = [
            PlannedAction(
                ActionKind.RESET_EXTENSION_SETTINGS,
                prefix,
                description="清理新增的托管扩展配置子树",
            )
            for prefix in target.reset_extension_prefixes
        ]
        if not target.extension_settings:
            return actions
        for uuid in sorted(target.extension_settings):
            if any(target.extension_settings[uuid].values()):
                actions.append(
                    PlannedAction(
                        ActionKind.WRITE_EXTENSION_SETTINGS,
                        uuid,
                        description="写入托管扩展配置子树",
                    )
                )
        return actions

    def _plan_settings(
        self, target: SwitchTarget, warnings: list[ValidationIssue]
    ) -> list[PlannedAction]:
        """Plan writes/resets for keys whose value actually changes."""
        writes: list[PlannedAction] = []
        resets: list[PlannedAction] = []
        for key in APPEARANCE_KEYS:
            if key.key_id not in target.settings:
                continue
            if not self._adapter.is_setting_supported(key):
                warnings.append(_warning("unsupported-key", key.key_id))
                continue
            desired = target.settings[key.key_id]
            current = self._adapter.read_setting(key)
            if current == desired:
                continue
            if desired is None:
                resets.append(
                    PlannedAction(
                        ActionKind.RESET_SETTING,
                        key.key_id,
                        before=current,
                        after=None,
                    )
                )
            else:
                writes.append(
                    PlannedAction(
                        ActionKind.WRITE_SETTING,
                        key.key_id,
                        before=current,
                        after=desired,
                    )
                )
        return writes + resets

    # ------------------------------------------------------------------
    # Execution
    # ------------------------------------------------------------------

    @staticmethod
    def _extension_dconf_dir(action: PlannedAction) -> str | None:
        """Return the extension dconf directory for a write action."""
        if action.kind is not ActionKind.WRITE_SETTING:
            return None
        key = APPEARANCE_KEYS_BY_ID[action.target]
        if not key.dconf_path.startswith("/org/gnome/shell/extensions/"):
            return None
        return key.dconf_path.rsplit("/", 1)[0] + "/"

    @classmethod
    def _partition_actions(
        cls, actions: tuple[PlannedAction, ...]
    ) -> list[tuple[PlannedAction, ...]]:
        """Group consecutive same-extension writes for atomic loading."""
        groups: list[list[PlannedAction]] = []
        prev_dir: str | None = None
        for action in actions:
            ext_dir = cls._extension_dconf_dir(action)
            if ext_dir is not None and ext_dir == prev_dir:
                groups[-1].append(action)
            else:
                groups.append([action])
                prev_dir = ext_dir
        return [tuple(group) for group in groups]

    @classmethod
    def _group_dconf_writes(
        cls, actions: tuple[PlannedAction, ...]
    ) -> list[tuple[PlannedAction, ...]]:
        """Group consecutive extension/setting writes for one atomic load."""
        dconf_kinds = {
            ActionKind.WRITE_EXTENSION_SETTINGS,
            ActionKind.WRITE_SETTING,
        }
        groups: list[list[PlannedAction]] = []
        for action in actions:
            if (
                action.kind in dconf_kinds
                and groups
                and groups[-1][0].kind in dconf_kinds
            ):
                groups[-1].append(action)
            else:
                groups.append([action])
        return [tuple(group) for group in groups]

    def _execute(
        self, target: SwitchTarget, plan: SwitchPlan, previous: str | None
    ) -> SwitchReport:
        """Run every planned action; roll back on the first fatal failure."""
        txn = _Transaction(target, self._state.new_transaction_dir())
        undo_stack: list[_Undo] = []
        step = "preflight"
        dconf_kinds = {
            ActionKind.WRITE_EXTENSION_SETTINGS,
            ActionKind.WRITE_SETTING,
        }
        try:
            for group in self._group_dconf_writes(plan.actions):
                step = group[0].kind.value
                if group[0].kind in dconf_kinds:
                    self._do_atomic_dconf_load(group, txn, undo_stack)
                else:
                    undo = self._handlers[group[0].kind](group[0], txn)
                    if undo is not None:
                        undo_stack.append(undo)
        except Exception as error:  # noqa: BLE001 - converted below
            self._rollback(undo_stack, txn, step, error)
        post_warnings = tuple(
            ValidationIssue.warning("post-switch", message)
            for message in [*txn.warnings, *self._finish(txn)]
        )
        final_plan = dataclasses.replace(
            plan,
            warnings=(
                *plan.warnings,
                *txn.structured_warnings,
                *post_warnings,
            ),
        )
        executed = max(0, len(plan.actions) - txn.skipped_actions)
        return SwitchReport(final_plan, False, executed, previous)

    def _rollback(
        self,
        undo_stack: list[_Undo],
        txn: _Transaction,
        step: str,
        error: Exception,
    ) -> NoReturn:
        """Unwind ``undo_stack`` in reverse and raise the right error."""
        failures: list[Exception] = []
        for undo in reversed(undo_stack):
            if undo.only_if_clean and failures:
                continue
            try:
                undo.action()
            except Exception as undo_error:  # noqa: BLE001 - keep unwinding
                failures.append(undo_error)
        if failures:
            raise RollbackFailedError(step, error, failures) from error
        self._gtk4.discard_staging(txn.staging_dir)
        raise SwitchFailedError(step, str(error)) from error

    def _finish(self, txn: _Transaction) -> list[str]:
        """Keep staged GTK4 entries for ``rollback``; return warnings."""
        try:
            if txn.target.gtk4 is None:
                self._gtk4.discard_staging(txn.staging_dir)
            else:
                self._gtk4.preserve_staging(
                    txn.staging_dir, self._paths.rollback_gtk4_dir
                )
        except (OSError, ThemeCraftError) as error:
            return [f"无法保留回滚用的 GTK4 资产：{error}"]
        return []

    # -- handlers -----------------------------------------------------------

    def _do_capture_baseline(
        self, _action: PlannedAction, _txn: _Transaction
    ) -> _Undo | None:
        """Capture the native baseline (kept even if the switch fails)."""
        self._baseline.capture(force=False)
        return None

    def _do_save_snapshot(
        self, _action: PlannedAction, txn: _Transaction
    ) -> _Undo:
        """Persist a snapshot of the current state before any change."""
        previous_raw = self._state.read_snapshot_raw()
        captured_extensions = (
            None
            if txn.target.extensions is None
            else enabled_managed_extensions(self._adapter)
        )
        captured_ext_settings = (
            None
            if txn.target.extensions is None
            else capture_extension_settings(self._adapter)
        )
        snapshot = RollbackSnapshot(
            snapshot_id=self._state.new_snapshot_id(),
            created_at=utc_timestamp(),
            previous_profile_id=self._state.load_state().active_profile_id,
            settings=read_appearance_settings(self._adapter),
            enabled_managed_extensions=captured_extensions,
            gtk4_entries=self._gtk4.managed_entries(),
            extension_settings=captured_ext_settings,
        )
        self._state.save_snapshot(snapshot)
        txn.snapshot = snapshot
        restore = functools.partial(
            self._state.restore_snapshot_raw, previous_raw
        )
        return _Undo("save-snapshot", restore, only_if_clean=True)

    def _do_disable_extension(
        self, action: PlannedAction, txn: _Transaction
    ) -> _Undo | None:
        """Disable one managed extension with slot-graded conflict fallback."""
        uuid = action.target
        try:
            self._adapter.disable_extension(uuid)
        except SafetyViolationError:
            raise
        except (AdapterError, RuntimeError, OSError) as error:
            self._handle_disable_failure(uuid, error, txn)
            return None
        enable = functools.partial(self._adapter.enable_extension, uuid)
        return _Undo(f"disable {uuid}", enable)

    def _handle_disable_failure(
        self, uuid: str, error: Exception, txn: _Transaction
    ) -> None:
        """Degrade gracefully when an old extension refuses live disable."""
        suppress_note = self._try_suppress_in_dconf(uuid)
        slot = EXTENSION_SLOTS_BY_UUID.get(uuid)
        target_exts = txn.target.extensions or ()
        conflicts = (
            [
                cand
                for cand in target_exts
                if cand != uuid and EXTENSION_SLOTS_BY_UUID.get(cand) == slot
            ]
            if slot is not None
            else []
        )
        if slot is not None and conflicts:
            txn.blocked_slots[slot] = uuid
            skipped = ", ".join(conflicts)
            txn.structured_warnings.append(
                SwitchWarning.warning(
                    "extension-hard-conflict",
                    f"旧扩展 {uuid} 无法即时停用（{error}），"
                    f"已跳过启用同槽位（{slot.value}）目标扩展 {skipped} "
                    f"以防止双开冲突；{suppress_note}",
                    "extensions",
                )
            )
            return
        txn.structured_warnings.append(
            SwitchWarning.warning(
                "extension-soft-conflict",
                f"旧扩展 {uuid} 无法即时停用（{error}），"
                f"与目标方案无互斥槽位冲突，未阻断主切换；{suppress_note}",
                "extensions",
            )
        )

    def _try_suppress_in_dconf(self, uuid: str) -> str:
        """Attempt dconf ``disabled-extensions`` fallback for next login."""
        try:
            self._adapter.suppress_extension_in_dconf(uuid)
        except (AdapterError, RuntimeError, OSError) as suppress_err:
            return (
                f"尝试写入 disabled-extensions 兜底亦失败（{suppress_err}），"
                "请稍后重试或注销后手动检查"
            )
        return "已写入 disabled-extensions 底层压制，最迟下次登录生效"

    def _do_enable_extension(
        self, action: PlannedAction, txn: _Transaction
    ) -> _Undo | None:
        """Enable one installed target extension unless slot-blocked."""
        uuid = action.target
        slot = EXTENSION_SLOTS_BY_UUID.get(uuid)
        if slot is not None and slot in txn.blocked_slots:
            txn.skipped_actions += 1
            return None
        self._adapter.enable_extension(uuid)
        disable = functools.partial(self._adapter.disable_extension, uuid)
        return _Undo(f"enable {uuid}", disable)

    def _do_stage_gtk4(
        self, _action: PlannedAction, txn: _Transaction
    ) -> _Undo:
        """Move managed GTK4 entries into the transaction staging area."""
        previous = self._gtk4.managed_entries()
        staged, warnings = self._gtk4.stage_managed(txn.staging_dir)
        txn.staged = staged
        txn.warnings.extend(warnings)
        restore = functools.partial(
            self._gtk4.restore_staged, txn.staging_dir, staged, previous
        )
        return _Undo("stage-gtk4", restore)

    def _do_install_gtk4(
        self, _action: PlannedAction, txn: _Transaction
    ) -> _Undo:
        """Deploy profile assets or recreate snapshot entries."""
        step = txn.target.gtk4
        if isinstance(step, Gtk4Install):
            created = self._gtk4.install(step.assets, step.source_root)
        elif isinstance(step, Gtk4Restore):
            created = self._gtk4.restore_entries(
                step.preserved_dir, step.entries
            )
        else:
            created = ()
        remove = functools.partial(self._gtk4.remove_installed, created)
        return _Undo("install-gtk4", remove)

    def _do_reset_extension_settings(
        self, action: PlannedAction, _txn: _Transaction
    ) -> _Undo:
        """Reset a managed extension dconf subtree and record its undo."""
        prefix = action.target
        before = self._adapter.read_dconf_subtree(prefix)
        self._adapter.reset_dconf_subtree(prefix)
        restore = functools.partial(self._restore_dconf_prefix, prefix, before)
        return _Undo(f"reset-ext-dconf {prefix}", restore)

    def _restore_dconf_prefix(
        self, prefix: str, before: Mapping[str, Mapping[str, str]]
    ) -> None:
        """Restore a single managed dconf prefix during transactional undo."""
        if not before:
            return
        base = prefix.strip("/")
        sections = {
            (f"{base}/{rel}" if rel else base): dict(entries)
            for rel, entries in before.items()
            if entries
        }
        self._adapter.load_dconf_tree(sections)

    def _do_atomic_dconf_load(
        self,
        actions: tuple[PlannedAction, ...],
        txn: _Transaction,
        undo_stack: list[_Undo],
    ) -> None:
        """Merge extension subtrees and appearance keys into one dconf load."""
        ext_sub: dict[str, Mapping[str, Mapping[str, str]]] = {}
        explicit: dict[str, SettingValue] = {}
        for action in actions:
            if action.kind is ActionKind.WRITE_EXTENSION_SETTINGS:
                if txn.target.extension_settings is not None:
                    ext_sub[action.target] = txn.target.extension_settings[
                        action.target
                    ]
                continue
            key = APPEARANCE_KEYS_BY_ID[action.target]
            if action.after is None:
                raise ValueError(f"写入 {action.target} 缺少目标值")
            explicit[action.target] = action.after
            undo_stack.append(self._setting_undo(key, action, txn))

        if ext_sub:
            self._overlay_explicit_target_settings(txn, explicit)
            undo_stack.append(
                _Undo(
                    "extension-settings",
                    functools.partial(
                        self._restore_extension_settings, txn, tuple(ext_sub)
                    ),
                )
            )
        sections = build_atomic_dconf_sections(ext_sub, explicit)
        self._adapter.load_dconf_tree(sections)

    def _overlay_explicit_target_settings(
        self, txn: _Transaction, explicit: dict[str, SettingValue]
    ) -> None:
        """Ensure explicit target dock/visual keys override extension trees."""
        for key_id, value in txn.target.settings.items():
            if value is None or key_id in explicit:
                continue
            key = APPEARANCE_KEYS_BY_ID[key_id]
            if self._adapter.is_setting_supported(key):
                explicit[key_id] = value

    def _restore_extension_settings(
        self, txn: _Transaction, written_uuids: tuple[str, ...]
    ) -> None:
        """Undo extension-settings writes on mid-transaction failure."""
        prior = (
            txn.snapshot.extension_settings
            if txn.snapshot is not None
            else None
        )
        prior_map: ExtensionSettingsMap = prior if prior is not None else {}
        touched_prefixes = {extension_dconf_dir(u) for u in written_uuids}
        for prefix in sorted(touched_prefixes):
            self._adapter.reset_dconf_subtree(prefix)
        if prior_map:
            self._adapter.load_dconf_tree(
                build_atomic_dconf_sections(prior_map, {})
            )

    def _do_write_setting(
        self, action: PlannedAction, txn: _Transaction
    ) -> _Undo:
        """Write one whitelisted key."""
        key = APPEARANCE_KEYS_BY_ID[action.target]
        if action.after is None:
            raise ValueError(f"写入 {action.target} 缺少目标值")
        self._adapter.write_setting(key, action.after)
        return self._setting_undo(key, action, txn)

    def _do_write_settings_batch(
        self,
        actions: tuple[PlannedAction, ...],
        txn: _Transaction,
        undo_stack: list[_Undo],
    ) -> None:
        """Write a same-extension setting batch atomically."""
        items: list[tuple[SettingKey, SettingValue]] = []
        for action in actions:
            key = APPEARANCE_KEYS_BY_ID[action.target]
            if action.after is None:
                raise ValueError(f"写入 {action.target} 缺少目标值")
            items.append((key, action.after))
            undo_stack.append(self._setting_undo(key, action, txn))
        self._adapter.write_settings_batch(items)

    def _do_reset_setting(
        self, action: PlannedAction, txn: _Transaction
    ) -> _Undo:
        """Reset one whitelisted key to its default."""
        key = APPEARANCE_KEYS_BY_ID[action.target]
        self._adapter.reset_setting(key)
        return self._setting_undo(key, action, txn)

    def _setting_undo(
        self, key: SettingKey, action: PlannedAction, txn: _Transaction
    ) -> _Undo:
        """Build the undo that restores the snapshot value of ``key``."""
        previous = action.before
        if txn.snapshot is not None:
            previous = txn.snapshot.settings.get(key.key_id, previous)
        restore = functools.partial(self._restore_setting, key, previous)
        return _Undo(f"setting {key.key_id}", restore)

    def _restore_setting(
        self, key: SettingKey, value: SettingValue | None
    ) -> None:
        """Write ``value`` back, or reset the key if it was unset."""
        if value is None:
            self._adapter.reset_setting(key)
        else:
            self._adapter.write_setting(key, value)

    def _do_commit(
        self, _action: PlannedAction, txn: _Transaction
    ) -> _Undo | None:
        """Record the new active profile."""
        self._state.save_state(
            AppState(
                active_profile_id=txn.target.new_active_id,
                last_switch_at=utc_timestamp(),
            )
        )
        return None


def _index_subtrees_by_prefix(
    ext_settings: ExtensionSettingsMap,
) -> dict[str, dict[str, dict[str, str]]]:
    """Index ``extension_settings`` by canonical managed dconf prefix."""
    indexed: dict[str, dict[str, dict[str, str]]] = {}
    for uuid, sections in ext_settings.items():
        prefix = extension_dconf_dir(uuid)
        target = indexed.setdefault(prefix, {})
        for rel_section, entries in sections.items():
            if entries:
                target.setdefault(rel_section, {}).update(entries)
    return indexed


def _has_extra_keys(
    current: Mapping[str, Mapping[str, str]],
    desired: Mapping[str, Mapping[str, str]],
) -> bool:
    """Return ``True`` if ``current`` has any section/key absent in target."""
    for rel_section, entries in current.items():
        desired_entries = desired.get(rel_section, {})
        for key in entries:
            if key not in desired_entries:
                return True
    return False


def _warning(code: str, subject: str) -> ValidationIssue:
    """Build a planning warning with a readable message."""
    messages = {
        "unmanaged-extension": "扩展不在托管池中，已跳过",
        "extension-missing": "扩展未安装，已跳过启用",
        "unsupported-key": "当前 GNOME 版本不支持该键，已跳过",
    }
    return ValidationIssue.warning(code, f"{messages[code]}：{subject}")
