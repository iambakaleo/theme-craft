"""Validation, sanitization, capture and atomic assembly of extension settings.

All extension settings stored in ``manifest.json`` are pure-data GVariant
literals scoped strictly to :data:`MANAGED_EXTENSION_DCONF_DIRS`.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path

from theme_craft.adapters.base import SystemAdapter
from theme_craft.adapters.dconf_ini import is_single_line_gvariant
from theme_craft.adapters.gvariant import format_gvariant
from theme_craft.core.constants import (
    APPEARANCE_KEYS_BY_ID,
    EXTENSION_SETTINGS_KEY_PATTERN,
    EXTENSION_SETTINGS_SECTION_PATTERN,
    FORBIDDEN_KEYS,
    MANAGED_EXTENSION_DCONF_DIRS,
    MANAGED_EXTENSION_UUIDS,
    MANAGED_EXTENSIONS,
    MAX_EXTENSION_SETTINGS_BYTES,
    MAX_EXTENSION_SETTINGS_KEYS_PER_EXT,
    extension_dconf_dir,
)
from theme_craft.models.profile import ExtensionSettingsMap
from theme_craft.models.results import ValidationIssue, ValidationResult
from theme_craft.models.settings import SettingValue

_HOME_PATH_RE = re.compile(r"(?:file://)?/home/[^/'\"\s]+/")


def validate_extension_settings(
    raw: object,
    *,
    field: str = "extension_settings",
) -> tuple[dict[str, dict[str, dict[str, str]]], ValidationResult]:
    """Strictly validate ``extension_settings`` from JSON input.

    Args:
        raw: Decoded JSON value for ``extension_settings`` (``None`` means
            absent, which defaults smoothly to ``{}``).
        field: Dotted field prefix for reported :class:`ValidationIssue`.

    Returns:
        ``(normalised_mapping, validation_result)``.
    """
    if raw is None:
        return {}, ValidationResult()
    if not isinstance(raw, Mapping):
        issue = ValidationIssue.error("type", "必须是 JSON 对象", field)
        return {}, ValidationResult((issue,))

    issues: list[ValidationIssue] = []
    _check_serialized_byte_budget(raw, field, issues)
    normalised: dict[str, dict[str, dict[str, str]]] = {}

    for uuid, sections_raw in raw.items():
        if not isinstance(uuid, str) or uuid not in MANAGED_EXTENSION_UUIDS:
            issues.append(
                ValidationIssue.error(
                    "unmanaged-extension",
                    f"扩展 {uuid!r} 不在托管扩展白名单中，拒绝导入配置",
                    f"{field}.{uuid}",
                )
            )
            continue
        parsed_sections = _validate_extension_sections(
            uuid, sections_raw, f"{field}.{uuid}", issues
        )
        if parsed_sections:
            normalised[uuid] = parsed_sections

    result = ValidationResult(tuple(issues))
    return (normalised if result.is_valid else {}), result


def _check_serialized_byte_budget(
    raw: Mapping[object, object],
    field: str,
    issues: list[ValidationIssue],
) -> None:
    """Enforce the 256 KiB serialized payload budget on extension settings."""
    try:
        encoded = json.dumps(raw, ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError):
        return
    if len(encoded) > MAX_EXTENSION_SETTINGS_BYTES:
        issues.append(
            ValidationIssue.error(
                "extension-settings-limit",
                f"扩展配置总大小超限（{len(encoded)} > "
                f"{MAX_EXTENSION_SETTINGS_BYTES} 字节）",
                field,
            )
        )


def _validate_extension_sections(
    uuid: str,
    sections_raw: object,
    prefix: str,
    issues: list[ValidationIssue],
) -> dict[str, dict[str, str]]:
    """Validate all relative sections and keys for one managed extension."""
    if not isinstance(sections_raw, Mapping):
        issues.append(
            ValidationIssue.error("type", "扩展配置必须是 JSON 对象", prefix)
        )
        return {}
    sections: dict[str, dict[str, str]] = {}
    key_count = 0
    for rel_section, keys_raw in sections_raw.items():
        if not _is_valid_relative_section(rel_section):
            issues.append(
                ValidationIssue.error(
                    "invalid-extension-section",
                    f"非法扩展配置子节路径：{rel_section!r}",
                    f"{prefix}.{rel_section}",
                )
            )
            continue
        validated_keys = _validate_section_keys(
            keys_raw, f"{prefix}.{rel_section}", issues
        )
        key_count += len(validated_keys)
        if validated_keys:
            sections[str(rel_section)] = validated_keys
    if key_count > MAX_EXTENSION_SETTINGS_KEYS_PER_EXT:
        issues.append(
            ValidationIssue.error(
                "extension-settings-limit",
                f"扩展 {uuid} 的配置键数量超限（{key_count} > "
                f"{MAX_EXTENSION_SETTINGS_KEYS_PER_EXT}）",
                prefix,
            )
        )
    return sections


def _is_valid_relative_section(section: object) -> bool:
    """Return ``True`` for root ``""`` or safe relative section segments."""
    if not isinstance(section, str):
        return False
    if section == "":
        return True
    return EXTENSION_SETTINGS_SECTION_PATTERN.fullmatch(section) is not None


def _validate_section_keys(
    keys_raw: object,
    prefix: str,
    issues: list[ValidationIssue],
) -> dict[str, str]:
    """Validate key names and single-line GVariant literals for one section."""
    if not isinstance(keys_raw, Mapping):
        issues.append(
            ValidationIssue.error("type", "配置节必须是 JSON 对象", prefix)
        )
        return {}
    clean: dict[str, str] = {}
    for key, value in keys_raw.items():
        key_field = f"{prefix}.{key}"
        if (
            not isinstance(key, str)
            or EXTENSION_SETTINGS_KEY_PATTERN.fullmatch(key) is None
            or key in FORBIDDEN_KEYS
        ):
            issues.append(
                ValidationIssue.error(
                    "invalid-extension-key",
                    f"非法扩展配置键名：{key!r}",
                    key_field,
                )
            )
            continue
        if not isinstance(value, str) or not is_single_line_gvariant(value):
            issues.append(
                ValidationIssue.error(
                    "invalid-extension-value",
                    "扩展配置值必须是非空单行 GVariant 字面量（禁止换行符）",
                    key_field,
                )
            )
            continue
        clean[key] = value
    return clean


def serialize_extension_settings(
    ext_settings: ExtensionSettingsMap,
) -> dict[str, dict[str, dict[str, str]]]:
    """Return a canonical, sorted JSON-serialisable copy."""
    payload: dict[str, dict[str, dict[str, str]]] = {}
    for uuid in sorted(ext_settings):
        sections: dict[str, dict[str, str]] = {}
        for rel_section in sorted(ext_settings[uuid]):
            entries = ext_settings[uuid][rel_section]
            if not entries:
                continue
            sections[rel_section] = {k: entries[k] for k in sorted(entries)}
        if sections:
            payload[uuid] = sections
    return payload


def count_extension_settings(
    ext_settings: ExtensionSettingsMap,
) -> tuple[int, int]:
    """Return ``(extension_count, parameter_count)`` for non-empty subtrees."""
    ext_count = 0
    key_count = 0
    for sections in ext_settings.values():
        ext_keys = sum(len(entries) for entries in sections.values())
        if ext_keys > 0:
            ext_count += 1
            key_count += ext_keys
    return ext_count, key_count


def _contains_host_home_path(value: str, home_posix: str | None) -> bool:
    """Return ``True`` if ``value`` references a host user home directory."""
    if _HOME_PATH_RE.search(value) or "file:///home/" in value:
        return True
    if home_posix and home_posix != "/":
        return f"{home_posix}/" in value
    return False


def sanitize_extension_settings_for_export(
    ext_settings: ExtensionSettingsMap,
    *,
    home_dir: Path | None = None,
) -> tuple[dict[str, dict[str, dict[str, str]]], int]:
    """Strip extension setting values containing host home-directory paths.

    Args:
        ext_settings: Raw extension settings from a profile.
        home_dir: Optional home directory override (defaults to ``Path.home``).

    Returns:
        ``(sanitized_settings, stripped_key_count)``.
    """
    resolved_home = home_dir if home_dir is not None else Path.home()
    home_posix = resolved_home.as_posix().rstrip("/")
    cleaned: dict[str, dict[str, dict[str, str]]] = {}
    stripped = 0

    for uuid in sorted(ext_settings):
        sections: dict[str, dict[str, str]] = {}
        for rel_section in sorted(ext_settings[uuid]):
            entries: dict[str, str] = {}
            for key in sorted(ext_settings[uuid][rel_section]):
                value = ext_settings[uuid][rel_section][key]
                if _contains_host_home_path(value, home_posix):
                    stripped += 1
                    continue
                entries[key] = value
            if entries:
                sections[rel_section] = entries
        if sections:
            cleaned[uuid] = sections
    return cleaned, stripped


def _canonical_uuid_for_prefix(
    prefix: str,
    enabled: frozenset[str],
) -> str:
    """Pick the canonical managed UUID for ``prefix`` (handles dock pair)."""
    candidates = [
        ext.uuid
        for ext in MANAGED_EXTENSIONS
        if MANAGED_EXTENSION_DCONF_DIRS[ext.uuid] == prefix
    ]
    for uuid in candidates:
        if uuid in enabled:
            return uuid
    return candidates[0]


def capture_extension_settings(
    adapter: SystemAdapter,
) -> dict[str, dict[str, dict[str, str]]]:
    """Capture all non-empty whitelisted managed-extension dconf subtrees.

    Args:
        adapter: System adapter used to read dconf subtrees and enabled state.

    Returns:
        Validated ``{extension_uuid: {relative_section: {key: gvariant}}}``.
    """
    enabled = adapter.list_enabled_extensions() & MANAGED_EXTENSION_UUIDS
    seen_prefixes: set[str] = set()
    captured: dict[str, dict[str, dict[str, str]]] = {}

    for ext in MANAGED_EXTENSIONS:
        prefix = MANAGED_EXTENSION_DCONF_DIRS[ext.uuid]
        if prefix in seen_prefixes:
            continue
        seen_prefixes.add(prefix)
        subtree = adapter.read_dconf_subtree(prefix)
        filtered = _filter_safe_subtree(subtree)
        if not filtered:
            continue
        owner_uuid = _canonical_uuid_for_prefix(prefix, enabled)
        captured[owner_uuid] = filtered
    return serialize_extension_settings(captured)


def _filter_safe_subtree(
    subtree: Mapping[str, Mapping[str, str]],
) -> dict[str, dict[str, str]]:
    """Keep only valid sections, whitelisted key names and single-line vals."""
    clean: dict[str, dict[str, str]] = {}
    for rel_section, entries in subtree.items():
        if not _is_valid_relative_section(rel_section):
            continue
        safe_entries = {
            key: value
            for key, value in entries.items()
            if EXTENSION_SETTINGS_KEY_PATTERN.fullmatch(key)
            and key not in FORBIDDEN_KEYS
            and is_single_line_gvariant(value)
        }
        if safe_entries:
            clean[rel_section] = safe_entries
    return clean


def _full_dconf_section(prefix: str, rel_section: str) -> str:
    """Combine dconf ``prefix`` and ``rel_section`` without outer slashes."""
    base = prefix.strip("/")
    return f"{base}/{rel_section}" if rel_section else base


def build_atomic_dconf_sections(
    extension_settings: ExtensionSettingsMap,
    explicit_settings: Mapping[str, SettingValue],
) -> dict[str, dict[str, str]]:
    """Merge extension subtrees and explicit settings for ``dconf load /``.

    Extension subtrees are applied first; explicit ``APPEARANCE_KEYS``
    (including ``dock.*`` and ``blur.*``) are overlaid second so profile
    visual/dock fields deterministically take precedence.

    Args:
        extension_settings: Managed extension dconf subtrees to load.
        explicit_settings: Non-null whitelisted appearance settings to overlay.

    Returns:
        ``{absolute_section_no_slashes: {key: gvariant_literal}}``.
    """
    merged: dict[str, dict[str, str]] = {}
    for uuid in sorted(extension_settings):
        prefix = extension_dconf_dir(uuid)
        for rel_section in sorted(extension_settings[uuid]):
            target_section = _full_dconf_section(prefix, rel_section)
            bucket = merged.setdefault(target_section, {})
            for key in sorted(extension_settings[uuid][rel_section]):
                bucket[key] = extension_settings[uuid][rel_section][key]

    for key_id, value in explicit_settings.items():
        setting_key = APPEARANCE_KEYS_BY_ID[key_id]
        parent, leaf = setting_key.dconf_path.rsplit("/", 1)
        section = parent.lstrip("/")
        merged.setdefault(section, {})[leaf] = format_gvariant(
            value, setting_key.value_type
        )
    return merged
