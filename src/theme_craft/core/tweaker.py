"""TranslucentTB-inspired layered real-time visual & Dock tweaker.

Architecture:
- Live slider/switch adjustments never mutate any stored ``manifest.json``
  (especially the locked ``ubuntu-native`` baseline).
- Uncommitted tweaks live in ``<state_dir>/tweak_overrides.json`` recording
  ``base_profile_id``, pre-tweak ``base_values``, and active ``overrides``.
- Every write groups keys by shared ``dconf`` directory prefix and dispatches
  through :meth:`SystemAdapter.write_settings_batch` (single ``dconf load``
  per directory) to prevent GNOME Shell 50.1 Clutter relayout freezes.
- Three deterministic dirty-state exits are provided:
  ``commit_overrides_to_active`` (refuses locked profiles),
  ``save_overrides_as_profile`` (clones base + tweaks into a new profile),
  and ``discard_overrides`` (atomically restores ``base_values``).
"""

from __future__ import annotations

import dataclasses
import math
import shutil
from collections.abc import Mapping
from pathlib import Path

from theme_craft.adapters.base import SystemAdapter
from theme_craft.core.backup import (
    NativeBaselineManager,
    enabled_managed_extensions,
    read_appearance_settings,
)
from theme_craft.core.constants import (
    APPEARANCE_KEYS_BY_ID,
    BLUR_MY_SHELL_UUID,
    DASH_TO_DOCK_UUID,
    FORBIDDEN_DCONF_PREFIXES,
    FORBIDDEN_KEYS,
    LOCKED_PROFILE_IDS,
    MANIFEST_FILE_NAME,
    MAX_BLUR_SIGMA,
    MAX_OPACITY,
    MAX_STATE_BYTES,
    MIN_BLUR_SIGMA,
    MIN_OPACITY,
    NATIVE_PROFILE_ID,
    TWEAK_KEY_IDS,
    TWEAK_KEYS,
    TWEAK_OVERRIDES_SCHEMA_VERSION,
    UBUNTU_DOCK_UUID,
    deduplicate_extensions_by_slot,
    ensure_key_allowed,
)
from theme_craft.core.extension_settings import capture_extension_settings
from theme_craft.core.fs import atomic_write_json, read_json, utc_timestamp
from theme_craft.core.manifest import MAX_DOCK_ICON_SIZE, MIN_DOCK_ICON_SIZE
from theme_craft.core.paths import AppPaths
from theme_craft.core.profile_store import ProfileStore
from theme_craft.core.settings_map import (
    appearance_from_values,
    drop_invalid_wallpaper,
    layout_from_values,
    profile_values,
)
from theme_craft.core.state_store import StateStore
from theme_craft.core.validation import (
    require_valid_profile_id,
    validate_profile_id,
)
from theme_craft.errors import (
    AdapterError,
    ManifestError,
    ProfileLockedError,
    ProfileNotFoundError,
    SafetyViolationError,
    ValidationError,
)
from theme_craft.models.enums import (
    DockClickAction,
    DockPosition,
    DockTransparencyMode,
    TweakPreset,
)
from theme_craft.models.profile import Gtk4Assets, ThemeProfile
from theme_craft.models.settings import SettingKey, SettingValue
from theme_craft.models.state import AppState
from theme_craft.models.tweaker import (
    TweakApplyReport,
    TweakBatchWrite,
    TweakDiscardReport,
    TweakOverrideState,
    TweakStateReport,
)

_TWEAK_KEY_SET: frozenset[str] = frozenset(TWEAK_KEY_IDS)

_PRESET_ALIASES: dict[str, TweakPreset] = {
    "default": TweakPreset.NATIVE,
    "transparent": TweakPreset.CLEAR,
    "frosted": TweakPreset.ACRYLIC,
    "glass": TweakPreset.ACRYLIC,
    "adaptive": TweakPreset.DYNAMIC,
}

PRESET_VALUES: dict[TweakPreset, dict[str, SettingValue]] = {
    TweakPreset.NATIVE: {
        "dock.transparency-mode": DockTransparencyMode.DEFAULT.value,
        "dock.background-opacity": 0.8,
        "blur.panel-blur": False,
        "blur.panel-sigma": 0,
        "blur.panel-brightness": 1.0,
        "blur.dock-blur": False,
        "blur.dock-sigma": 0,
    },
    TweakPreset.CLEAR: {
        "dock.transparency-mode": DockTransparencyMode.FIXED.value,
        "dock.background-opacity": 0.0,
        "blur.panel-blur": True,
        "blur.panel-sigma": 0,
        "blur.panel-brightness": 1.0,
        "blur.dock-blur": False,
        "blur.dock-sigma": 0,
    },
    TweakPreset.ACRYLIC: {
        "dock.transparency-mode": DockTransparencyMode.FIXED.value,
        "dock.background-opacity": 0.35,
        "blur.panel-blur": True,
        "blur.panel-sigma": 32,
        "blur.panel-brightness": 0.65,
        "blur.dock-blur": True,
        "blur.dock-sigma": 32,
    },
    TweakPreset.DYNAMIC: {
        "dock.transparency-mode": DockTransparencyMode.DYNAMIC.value,
        "dock.background-opacity": 0.25,
        "blur.panel-blur": True,
        "blur.panel-sigma": 24,
        "blur.panel-brightness": 0.75,
        "blur.dock-blur": True,
        "blur.dock-sigma": 20,
    },
    TweakPreset.DOCK_MINIMIZE: {
        "dock.click-action": DockClickAction.MINIMIZE_OR_PREVIEWS.value,
    },
    TweakPreset.DOCK_ISLAND: {
        "dock.extend-height": False,
        "dock.dock-position": DockPosition.BOTTOM.value,
    },
    TweakPreset.DOCK_AUTOHIDE: {
        "dock.dock-fixed": False,
        "dock.autohide": True,
    },
}


def resolve_tweak_preset(raw: TweakPreset | str) -> TweakPreset:
    """Normalise ``raw`` preset name or alias into :class:`TweakPreset`.

    Args:
        raw: :class:`TweakPreset` or CLI/UI string identifier.

    Returns:
        Matching :class:`TweakPreset`.

    Raises:
        ValidationError: If ``raw`` is unknown.
    """
    if isinstance(raw, TweakPreset):
        return raw
    cleaned = raw.strip().lower()
    if cleaned in _PRESET_ALIASES:
        return _PRESET_ALIASES[cleaned]
    try:
        return TweakPreset(cleaned)
    except ValueError as error:
        choices = ", ".join(member.value for member in TweakPreset)
        raise ValidationError(
            f"未知微调预设 {raw!r}；可选预设：{choices}"
        ) from error


def _validate_float_range(
    key_id: str, value: object, minimum: float, maximum: float
) -> float:
    """Validate a finite floating-point tweak value within bounds."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValidationError(f"微调键 {key_id} 必须是浮点数")
    numeric = float(value)
    if not math.isfinite(numeric) or not minimum <= numeric <= maximum:
        raise ValidationError(
            f"微调键 {key_id} 取值超出范围 [{minimum}, {maximum}]：{value!r}"
        )
    return round(numeric, 4)


def _validate_int_range(
    key_id: str, value: object, minimum: int, maximum: int
) -> int:
    """Validate an integer tweak value within bounds."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"微调键 {key_id} 必须是整数")
    if not minimum <= value <= maximum:
        raise ValidationError(
            f"微调键 {key_id} 取值超出范围 [{minimum}, {maximum}]：{value!r}"
        )
    return value


def _validate_enum_str(
    key_id: str,
    value: object,
    allowed: tuple[str, ...],
    *,
    upper: bool = False,
) -> str:
    """Validate an enum-backed string tweak value."""
    if not isinstance(value, str):
        raise ValidationError(f"微调键 {key_id} 必须是字符串")
    candidate = value.strip().upper() if upper else value.strip()
    if candidate not in allowed:
        joined = ", ".join(allowed)
        raise ValidationError(
            f"微调键 {key_id} 取值非法 {value!r}；可选：{joined}"
        )
    return candidate


def validate_tweak_value(key_id: str, value: object) -> SettingValue:
    """Validate ``key_id`` and ``value`` against red lines and numeric bounds.

    Args:
        key_id: Candidate setting key identifier.
        value: Candidate scalar value.

    Returns:
        Normalised scalar :data:`SettingValue`.

    Raises:
        SafetyViolationError: If ``key_id`` touches a blacklisted key or path.
        ValidationError: If ``key_id`` is not tweakable or ``value`` is
            malformed / out of bounds.
    """
    cleaned_id = key_id.strip()
    leaf = cleaned_id.rsplit(".", 1)[-1]
    if leaf in FORBIDDEN_KEYS or cleaned_id.startswith(
        FORBIDDEN_DCONF_PREFIXES
    ):
        raise SafetyViolationError(f"禁止微调安全黑名单键：{cleaned_id}")
    if cleaned_id not in _TWEAK_KEY_SET:
        choices = ", ".join(TWEAK_KEY_IDS)
        raise ValidationError(
            f"不支持的微调键 {cleaned_id!r}；允许的微调键：{choices}"
        )
    key = APPEARANCE_KEYS_BY_ID[cleaned_id]
    ensure_key_allowed(key)
    return _check_typed_tweak_value(cleaned_id, value)


def _check_typed_tweak_value(key_id: str, value: object) -> SettingValue:
    """Dispatch per-key type and range validation."""
    if key_id in {
        "dock.extend-height",
        "dock.dock-fixed",
        "dock.autohide",
        "blur.panel-blur",
        "blur.dock-blur",
    }:
        if not isinstance(value, bool):
            raise ValidationError(f"微调键 {key_id} 必须是布尔值")
        return value
    if key_id in {"dock.background-opacity", "blur.panel-brightness"}:
        return _validate_float_range(key_id, value, MIN_OPACITY, MAX_OPACITY)
    int_bounds: dict[str, tuple[int, int]] = {
        "blur.panel-sigma": (MIN_BLUR_SIGMA, MAX_BLUR_SIGMA),
        "blur.dock-sigma": (MIN_BLUR_SIGMA, MAX_BLUR_SIGMA),
        "dock.dash-max-icon-size": (MIN_DOCK_ICON_SIZE, MAX_DOCK_ICON_SIZE),
    }
    if key_id in int_bounds:
        low, high = int_bounds[key_id]
        return _validate_int_range(key_id, value, low, high)
    enum_specs: dict[str, tuple[tuple[str, ...], bool]] = {
        "dock.dock-position": (tuple(m.value for m in DockPosition), True),
        "dock.transparency-mode": (
            tuple(m.value for m in DockTransparencyMode),
            True,
        ),
        "dock.click-action": (tuple(m.value for m in DockClickAction), False),
    }
    allowed, upper = enum_specs[key_id]
    return _validate_enum_str(key_id, value, allowed, upper=upper)


def parse_tweak_assignment(raw_token: str) -> tuple[str, SettingValue]:
    """Parse a CLI ``<key>=<val>`` token and validate its typed value.

    Args:
        raw_token: String token such as ``dock.background-opacity=0.35``.

    Returns:
        ``(key_id, validated_value)``.

    Raises:
        SafetyViolationError: If ``<key>`` hits a blacklist red line.
        ValidationError: If syntax, key name, type or numeric range is invalid.
    """
    if "=" not in raw_token:
        raise ValidationError(
            f"微调参数格式错误 {raw_token!r}，请使用 <key>=<value>"
        )
    raw_key, raw_val = raw_token.split("=", 1)
    key_id = raw_key.strip()
    if not key_id:
        raise ValidationError(f"微调键名不能为空：{raw_token!r}")
    # Check blacklist / key validity before coercing value text.
    leaf = key_id.rsplit(".", 1)[-1]
    if leaf in FORBIDDEN_KEYS or key_id.startswith(FORBIDDEN_DCONF_PREFIXES):
        raise SafetyViolationError(f"禁止微调安全黑名单键：{key_id}")
    if key_id not in _TWEAK_KEY_SET:
        choices = ", ".join(TWEAK_KEY_IDS)
        raise ValidationError(
            f"不支持的微调键 {key_id!r}；允许的微调键：{choices}"
        )
    coerced = _coerce_cli_scalar(key_id, raw_val.strip())
    return key_id, validate_tweak_value(key_id, coerced)


def _coerce_cli_scalar(key_id: str, text: str) -> object:
    """Convert raw CLI string ``text`` according to ``key_id``'s type."""
    if key_id in {
        "dock.extend-height",
        "dock.dock-fixed",
        "dock.autohide",
        "blur.panel-blur",
        "blur.dock-blur",
    }:
        lowered = text.lower()
        if lowered in {"true", "1", "yes", "on"}:
            return True
        if lowered in {"false", "0", "no", "off"}:
            return False
        raise ValidationError(
            f"微调键 {key_id} 期望布尔值（true/false），实际为 {text!r}"
        )
    if key_id in {"dock.background-opacity", "blur.panel-brightness"}:
        try:
            return float(text)
        except ValueError as error:
            raise ValidationError(
                f"微调键 {key_id} 期望浮点数（0.0–1.0），实际为 {text!r}"
            ) from error
    if key_id in {
        "blur.panel-sigma",
        "blur.dock-sigma",
        "dock.dash-max-icon-size",
    }:
        try:
            return int(text)
        except ValueError as error:
            raise ValidationError(
                f"微调键 {key_id} 期望整数，实际为 {text!r}"
            ) from error
    return text


def group_tweaks_by_dconf_dir(
    updates: Mapping[str, SettingValue],
) -> tuple[tuple[str, tuple[tuple[SettingKey, SettingValue], ...]], ...]:
    """Partition ``updates`` into shared-directory ``dconf`` batches.

    Preserves canonical ``TWEAK_KEYS`` ordering so every batch is deterministic
    and maps 1-to-1 to a single ``dconf load <dir>`` call.
    """
    buckets: dict[str, list[tuple[SettingKey, SettingValue]]] = {}
    for key in TWEAK_KEYS:
        if key.key_id not in updates:
            continue
        dconf_dir = key.dconf_path.rsplit("/", 1)[0] + "/"
        buckets.setdefault(dconf_dir, []).append((key, updates[key.key_id]))
    return tuple(
        (dconf_dir, tuple(items)) for dconf_dir, items in buckets.items()
    )


class VisualTweaker:
    """Base Profile + Override Layer engine for visual & Dock tweaking."""

    def __init__(
        self,
        *,
        paths: AppPaths,
        adapter: SystemAdapter,
        profiles: ProfileStore,
        baseline: NativeBaselineManager,
        state: StateStore,
    ) -> None:
        """Wire the visual tweaker to core stores and the system adapter."""
        self._paths = paths
        self._adapter = adapter
        self._profiles = profiles
        self._baseline = baseline
        self._state = state

    # ------------------------------------------------------------------
    # Override state persistence (tweak_overrides.json)
    # ------------------------------------------------------------------

    def load_override_state(self) -> TweakOverrideState:
        """Read ``tweak_overrides.json``; missing or corrupt reads clean."""
        path = self._paths.tweak_overrides_file
        if not path.is_file():
            return TweakOverrideState(
                base_profile_id=self._state.load_state().active_profile_id
            )
        try:
            raw = read_json(path, MAX_STATE_BYTES)
        except ManifestError:
            return TweakOverrideState(
                base_profile_id=self._state.load_state().active_profile_id
            )
        if not isinstance(raw, Mapping):
            return TweakOverrideState()
        return _parse_override_state(raw)

    def clear_override_state(self) -> None:
        """Remove ``tweak_overrides.json`` after commit/discard/switch."""
        self._paths.tweak_overrides_file.unlink(missing_ok=True)

    def _save_override_state(self, state: TweakOverrideState) -> None:
        """Persist ``state`` atomically, or delete file when clean."""
        if not state.overrides:
            self.clear_override_state()
            return
        payload: dict[str, object] = {
            "schema_version": TWEAK_OVERRIDES_SCHEMA_VERSION,
            "base_profile_id": state.base_profile_id,
            "base_values": {
                k: state.base_values[k] for k in sorted(state.base_values)
            },
            "overrides": {
                k: state.overrides[k] for k in sorted(state.overrides)
            },
            "updated_at": state.updated_at,
        }
        atomic_write_json(self._paths.tweak_overrides_file, payload)

    # ------------------------------------------------------------------
    # Read-only status query
    # ------------------------------------------------------------------

    def get_state(
        self, *, pending_extensions: frozenset[str] = frozenset()
    ) -> TweakStateReport:
        """Return live tweak values, lock flags and dirty override state."""
        active_id = self._state.load_state().active_profile_id
        is_locked = self._is_profile_locked(active_id)
        override_state = self.load_override_state()
        current_values = {
            key.key_id: self._adapter.read_setting(key) for key in TWEAK_KEYS
        }
        warnings: list[str] = []
        installed, enabled = self._safe_extension_sets(warnings)
        blur_inst = BLUR_MY_SHELL_UUID in installed
        blur_en = BLUR_MY_SHELL_UUID in enabled
        blur_pend = BLUR_MY_SHELL_UUID in pending_extensions and not blur_inst
        dock_inst = bool({UBUNTU_DOCK_UUID, DASH_TO_DOCK_UUID} & installed)
        if not blur_inst:
            warnings.append(
                "尚未安装 Blur my Shell 扩展，顶栏与 Dock 毛玻璃模糊需安装"
                "启用该扩展后方可见效"
            )
        can_commit = (
            override_state.is_dirty
            and active_id is not None
            and not is_locked
            and self._profiles.exists(active_id)
        )
        return TweakStateReport(
            active_profile_id=active_id,
            active_profile_locked=is_locked,
            can_commit_to_active=can_commit,
            is_dirty=override_state.is_dirty,
            base_profile_id=override_state.base_profile_id,
            current_values=current_values,
            base_values=dict(override_state.base_values),
            overrides=dict(override_state.overrides),
            blur_installed=blur_inst,
            blur_enabled=blur_en,
            blur_pending=blur_pend,
            dock_installed=dock_inst,
            warnings=tuple(warnings),
        )

    # ------------------------------------------------------------------
    # Live batched tweaking & presets
    # ------------------------------------------------------------------

    def apply_tweaks(
        self,
        updates: Mapping[str, object],
        *,
        dry_run: bool = False,
        preset_label: str | None = None,
    ) -> TweakApplyReport:
        """Validate ``updates``, batch-write by dconf dir and update layer.

        Never touches any stored ``manifest.json`` file.

        Args:
            updates: ``key_id -> value`` tweak mapping.
            dry_run: Compute batches without mutating dconf or state files.
            preset_label: Optional preset identifier recorded in the report.

        Returns:
            :class:`TweakApplyReport` detailing executed batches and state.
        """
        if not updates:
            raise ValidationError("至少需要提供一项微调参数")
        validated: dict[str, SettingValue] = {
            key_id.strip(): validate_tweak_value(key_id, val)
            for key_id, val in updates.items()
        }
        active_id = self._state.load_state().active_profile_id
        prior = self._aligned_override_state(active_id)
        base_values = dict(prior.base_values)
        overrides = dict(prior.overrides)

        for key_id, new_val in validated.items():
            key = APPEARANCE_KEYS_BY_ID[key_id]
            if key_id not in base_values:
                base_values[key_id] = self._adapter.read_setting(key)
            if base_values[key_id] == new_val:
                overrides.pop(key_id, None)
                base_values.pop(key_id, None)
            else:
                overrides[key_id] = new_val

        grouped = group_tweaks_by_dconf_dir(validated)
        batches = tuple(
            TweakBatchWrite(
                dconf_dir=dconf_dir,
                entries=tuple((k.key_id, v) for k, v in items),
            )
            for dconf_dir, items in grouped
        )
        next_state = TweakOverrideState(
            base_profile_id=active_id,
            base_values=base_values,
            overrides=overrides,
            updated_at=utc_timestamp() if overrides else "",
        )
        warnings = self._blur_warning_for_updates(validated)
        if dry_run:
            return TweakApplyReport(
                dry_run=True,
                preset=preset_label,
                batches=batches,
                state=next_state,
                warnings=warnings,
            )
        for _dconf_dir, items in grouped:
            self._adapter.write_settings_batch(items)
        self._save_override_state(next_state)
        return TweakApplyReport(
            dry_run=False,
            preset=preset_label,
            batches=batches,
            state=next_state,
            warnings=warnings,
        )

    def apply_preset(
        self,
        preset: TweakPreset | str,
        *,
        dry_run: bool = False,
    ) -> TweakApplyReport:
        """Apply a TranslucentTB visual or Ubuntu Dock pain-point preset."""
        resolved = resolve_tweak_preset(preset)
        return self.apply_tweaks(
            PRESET_VALUES[resolved],
            dry_run=dry_run,
            preset_label=resolved.value,
        )

    # ------------------------------------------------------------------
    # Deterministic dirty-state exits
    # ------------------------------------------------------------------

    def commit_overrides_to_active(self) -> ThemeProfile:
        """Merge active tweak overrides into the current unlocked profile.

        Raises:
            ProfileNotFoundError: If no profile is currently active.
            ProfileLockedError: If the active profile is ``ubuntu-native``
                or marked locked.
            ValidationError: If there are no uncommitted tweak overrides.
        """
        active_id = self._state.load_state().active_profile_id
        if active_id is None:
            raise ProfileNotFoundError(
                "当前未激活任何主题方案，无法更新到当前方案；请使用“另存为新方案”。"
            )
        self._profiles.ensure_mutable(active_id)
        profile = self._profiles.load(active_id)
        override_state = self.load_override_state()
        if not override_state.is_dirty:
            raise ValidationError("当前没有未保存的微调更改。")

        merged = profile_values(profile)
        merged.update(override_state.overrides)
        new_look = dataclasses.replace(
            appearance_from_values(merged),
            wallpaper=profile.appearance.wallpaper,
        )
        new_layout = layout_from_values(merged)
        updated = dataclasses.replace(
            profile,
            appearance=new_look,
            layout=new_layout,
        )
        stored = self._profiles.update(updated)
        self.clear_override_state()
        return stored

    def save_overrides_as_profile(
        self,
        profile_id: str,
        *,
        name: str | None = None,
        description: str = "",
    ) -> ThemeProfile:
        """Clone baseline + active tweak overrides into a new active profile.

        Args:
            profile_id: New custom profile ID (must not exist or be locked).
            name: Display title (defaults to ``profile_id``).
            description: Optional profile description.

        Returns:
            Newly created and activated :class:`ThemeProfile`.
        """
        require_valid_profile_id(profile_id)
        self._profiles.ensure_writable(profile_id, update=False)
        display_name = (name or "").strip() or profile_id
        override_state = self.load_override_state()
        active_id = self._state.load_state().active_profile_id

        target_dir = self._profiles.profile_dir(profile_id)
        created_dir = not target_dir.exists()
        try:
            candidate = self._build_cloned_profile(
                profile_id=profile_id,
                display_name=display_name,
                description=description,
                active_id=active_id,
                overrides=override_state.overrides,
                target_dir=target_dir,
            )
            stored = self._profiles.create(candidate)
        except BaseException:
            if created_dir and target_dir.is_dir():
                shutil.rmtree(target_dir)
            raise

        self._state.save_state(
            AppState(
                active_profile_id=stored.profile_id,
                last_switch_at=utc_timestamp(),
            )
        )
        self.clear_override_state()
        return stored

    def discard_overrides(
        self, *, dry_run: bool = False
    ) -> TweakDiscardReport:
        """Atomically restore recorded ``base_values`` and clear overrides."""
        override_state = self.load_override_state()
        if not override_state.base_values and not override_state.overrides:
            if not dry_run:
                self.clear_override_state()
            return TweakDiscardReport(dry_run=dry_run)

        grouped, batches, to_reset, reset_ids = _build_discard_plan(
            override_state.base_values
        )
        if dry_run:
            return TweakDiscardReport(
                dry_run=True,
                restored_batches=batches,
                reset_keys=reset_ids,
            )
        for _dconf_dir, items in grouped:
            self._adapter.write_settings_batch(items)
        for key in to_reset:
            self._adapter.reset_setting(key)
        self.clear_override_state()
        return TweakDiscardReport(
            dry_run=False,
            restored_batches=batches,
            reset_keys=reset_ids,
        )

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _is_profile_locked(self, profile_id: str | None) -> bool:
        """Return whether ``profile_id`` is locked by id or manifest."""
        if profile_id is None:
            return False
        if profile_id in LOCKED_PROFILE_IDS:
            return True
        if not self._profiles.exists(profile_id):
            return False
        try:
            return self._profiles.load(profile_id).locked
        except (ManifestError, ProfileLockedError):
            return False

    def _aligned_override_state(
        self, active_id: str | None
    ) -> TweakOverrideState:
        """Load override state, resetting if the active profile changed."""
        loaded = self.load_override_state()
        if loaded.overrides and loaded.base_profile_id != active_id:
            return TweakOverrideState(base_profile_id=active_id)
        return loaded

    def _safe_extension_sets(
        self, warnings: list[str]
    ) -> tuple[frozenset[str], frozenset[str]]:
        """Read installed & enabled extensions without crashing on errors."""
        try:
            return (
                self._adapter.list_installed_extensions(),
                self._adapter.list_enabled_extensions(),
            )
        except AdapterError as error:
            warnings.append(f"读取扩展状态失败：{error}")
            return frozenset(), frozenset()

    def _blur_warning_for_updates(
        self, updates: Mapping[str, SettingValue]
    ) -> tuple[str, ...]:
        """Warn when blur keys are tweaked without ``blur-my-shell`` ready."""
        if not any(k.startswith("blur.") for k in updates):
            return ()
        warnings: list[str] = []
        installed, enabled = self._safe_extension_sets(warnings)
        if BLUR_MY_SHELL_UUID not in installed:
            warnings.append(
                "本机尚未安装 blur-my-shell@aunetx，已安全写入 dconf 配置；"
                "安装并启用该扩展后毛玻璃效果即刻生效"
            )
        elif BLUR_MY_SHELL_UUID not in enabled:
            warnings.append(
                "blur-my-shell@aunetx 已安装但尚未启用，"
                "启用后毛玻璃效果即刻生效"
            )
        return tuple(warnings)

    def _build_cloned_profile(
        self,
        *,
        profile_id: str,
        display_name: str,
        description: str,
        active_id: str | None,
        overrides: Mapping[str, SettingValue],
        target_dir: Path,
    ) -> ThemeProfile:
        """Construct a new unlocked profile from active baseline + tweaks."""
        if active_id is not None and self._profiles.exists(active_id):
            source = self._profiles.load(active_id)
            merged = profile_values(source)
            if active_id == NATIVE_PROFILE_ID and self._baseline.exists():
                for key_id, val in self._baseline.load().settings.items():
                    if merged.get(key_id) is None and val is not None:
                        merged[key_id] = val
            merged.update(overrides)
            self._copy_profile_assets(
                self._profiles.profile_dir(active_id), target_dir
            )
            new_look = dataclasses.replace(
                appearance_from_values(merged),
                wallpaper=source.appearance.wallpaper,
            )
            exts = self._extensions_for_clone(source.extensions, overrides)
            return ThemeProfile(
                profile_id=profile_id,
                name=display_name,
                description=description or source.description,
                author=source.author,
                version=source.version,
                locked=False,
                strict_restore=False,
                appearance=drop_invalid_wallpaper(new_look),
                layout=layout_from_values(merged),
                gtk4=source.gtk4,
                extensions=exts,
                extension_settings=capture_extension_settings(self._adapter),
            )

        live_values = read_appearance_settings(self._adapter)
        live_values.update(overrides)
        live_exts = deduplicate_extensions_by_slot(
            enabled_managed_extensions(self._adapter)
        )
        return ThemeProfile(
            profile_id=profile_id,
            name=display_name,
            description=description,
            locked=False,
            strict_restore=False,
            appearance=drop_invalid_wallpaper(
                appearance_from_values(live_values)
            ),
            layout=layout_from_values(live_values),
            gtk4=Gtk4Assets(),
            extensions=self._extensions_for_clone(live_exts, overrides),
            extension_settings=capture_extension_settings(self._adapter),
        )

    def _extensions_for_clone(
        self,
        base_extensions: tuple[str, ...],
        overrides: Mapping[str, SettingValue],
    ) -> tuple[str, ...]:
        """Include ``blur-my-shell`` in cloned profile if enabled & blurred."""
        candidates = set(base_extensions)
        wants_blur = bool(
            overrides.get("blur.panel-blur") or overrides.get("blur.dock-blur")
        )
        if wants_blur:
            installed, enabled = self._safe_extension_sets([])
            if BLUR_MY_SHELL_UUID in (installed & enabled):
                candidates.add(BLUR_MY_SHELL_UUID)
        return deduplicate_extensions_by_slot(candidates)

    @staticmethod
    def _copy_profile_assets(source_dir: Path, target_dir: Path) -> None:
        """Copy bundled non-manifest assets (gtk-4.0/, wallpapers/) safely."""
        if not source_dir.is_dir():
            return
        for item in source_dir.iterdir():
            if item.name == MANIFEST_FILE_NAME or item.is_symlink():
                continue
            target_dir.mkdir(parents=True, exist_ok=True)
            dest = target_dir / item.name
            if item.is_dir():
                shutil.copytree(item, dest, symlinks=False, dirs_exist_ok=True)
            elif item.is_file():
                shutil.copy2(item, dest)


def _build_discard_plan(
    base_values: Mapping[str, SettingValue | None],
) -> tuple[
    list[tuple[str, list[tuple[SettingKey, SettingValue]]]],
    tuple[TweakBatchWrite, ...],
    list[SettingKey],
    tuple[str, ...],
]:
    """Split ``base_values`` into atomic batch writes and dconf resets."""
    to_write: dict[str, SettingValue] = {}
    to_reset: list[SettingKey] = []
    for key in TWEAK_KEYS:
        if key.key_id not in base_values:
            continue
        prior_val = base_values[key.key_id]
        if prior_val is None:
            to_reset.append(key)
        else:
            to_write[key.key_id] = prior_val

    grouped = group_tweaks_by_dconf_dir(to_write)
    batches = tuple(
        TweakBatchWrite(
            dconf_dir=dconf_dir,
            entries=tuple((k.key_id, v) for k, v in items),
        )
        for dconf_dir, items in grouped
    )
    reset_ids = tuple(k.key_id for k in to_reset)
    return grouped, batches, to_reset, reset_ids


def _decode_base_values(raw_base: object) -> dict[str, SettingValue | None]:
    """Decode validated ``base_values`` mapping (allowing ``None``)."""
    if not isinstance(raw_base, Mapping):
        return {}
    result: dict[str, SettingValue | None] = {}
    for key_id, val in raw_base.items():
        if not isinstance(key_id, str) or key_id not in _TWEAK_KEY_SET:
            continue
        if val is None:
            result[key_id] = None
            continue
        try:
            result[key_id] = validate_tweak_value(key_id, val)
        except (ValidationError, SafetyViolationError):
            continue
    return result


def _decode_overrides(raw_over: object) -> dict[str, SettingValue]:
    """Decode validated non-null ``overrides`` mapping."""
    if not isinstance(raw_over, Mapping):
        return {}
    result: dict[str, SettingValue] = {}
    for key_id, val in raw_over.items():
        if not isinstance(key_id, str) or key_id not in _TWEAK_KEY_SET:
            continue
        try:
            result[key_id] = validate_tweak_value(key_id, val)
        except (ValidationError, SafetyViolationError):
            continue
    return result


def _parse_override_state(raw: Mapping[str, object]) -> TweakOverrideState:
    """Validate and decode ``tweak_overrides.json`` mapping."""
    raw_base_id = raw.get("base_profile_id")
    base_id = (
        raw_base_id
        if isinstance(raw_base_id, str)
        and validate_profile_id(raw_base_id).is_valid
        else None
    )
    updated_at = raw.get("updated_at")
    return TweakOverrideState(
        base_profile_id=base_id,
        base_values=_decode_base_values(raw.get("base_values")),
        overrides=_decode_overrides(raw.get("overrides")),
        updated_at=updated_at if isinstance(updated_at, str) else "",
    )
