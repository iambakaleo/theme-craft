"""Text and JSON rendering plus exit-code mapping for the CLI."""

from __future__ import annotations

import json
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from theme_craft.core.store_api import redact_proxy_url
from theme_craft.errors import (
    ChecksumMismatchError,
    ProfileLockedError,
    RollbackFailedError,
    SafetyViolationError,
    SwitchFailedError,
    ThemeCraftError,
    ValidationError,
)
from theme_craft.models import (
    AppSettings,
    CrashLogEntry,
    DeleteReport,
    DesktopIntegrationReport,
    DesktopIntegrationStatus,
    ExportReport,
    ExtensionCleanReport,
    ExtensionDeploymentPlan,
    ExtensionInstallReport,
    ExtensionReconcileReport,
    ExtensionsOverview,
    ExtensionToggleReport,
    ImportInspectionReport,
    ImportReport,
    NativeBaseline,
    OutputFormat,
    PlannedAction,
    PreparedStoreInstall,
    ProfileSummary,
    StatusReport,
    StoreItem,
    SwitchReport,
    ThemeProfile,
    TweakApplyReport,
    TweakBatchWrite,
    TweakDiscardReport,
    TweakStateReport,
    ValidationIssue,
)

EXIT_OK = 0
EXIT_GENERAL_ERROR = 1
EXIT_USAGE_ERROR = 2
EXIT_VALIDATION_ERROR = 3
EXIT_SWITCH_ROLLED_BACK = 4
EXIT_ROLLBACK_FAILED = 5


@dataclass(frozen=True, slots=True)
class CommandOutput:
    """Rendered payload returned by a CLI subcommand handler.

    Attributes:
        command: Subcommand name (for example ``list`` or ``apply``).
        data: JSON-serialisable dictionary for ``--format json``.
        text: Human-readable text lines for ``--format text``.
        exit_code: Process exit status code (defaults to ``EXIT_OK``).
    """

    command: str
    data: dict[str, object]
    text: str
    exit_code: int = EXIT_OK


def exit_code_for_error(error: ThemeCraftError) -> int:
    """Map a domain error to its documented CLI exit code.

    Args:
        error: The raised :class:`ThemeCraftError`.

    Returns:
        Exit status code (1, 3, 4 or 5).
    """
    if isinstance(error, RollbackFailedError):
        return EXIT_ROLLBACK_FAILED
    if isinstance(error, SwitchFailedError):
        return EXIT_SWITCH_ROLLED_BACK
    if isinstance(
        error,
        (
            ValidationError,
            SafetyViolationError,
            ProfileLockedError,
            ChecksumMismatchError,
        ),
    ):
        return EXIT_VALIDATION_ERROR
    return EXIT_GENERAL_ERROR


def emit_success(output: CommandOutput, fmt: OutputFormat) -> None:
    """Write a rendered command result to standard output.

    Args:
        output: Structured and text command output.
        fmt: Selected output format.
    """
    if fmt is OutputFormat.JSON:
        envelope: dict[str, object] = {
            "ok": output.exit_code == EXIT_OK,
            "command": output.command,
            "data": output.data,
        }
        print(json.dumps(envelope, ensure_ascii=False), file=sys.stdout)
        return
    if output.text:
        print(output.text, file=sys.stdout)


def emit_error(
    error: ThemeCraftError,
    fmt: OutputFormat,
    command: str | None = None,
) -> None:
    """Render a domain error according to ``fmt``.

    Args:
        error: The error to report.
        fmt: Selected output format.
        command: Active subcommand name, if already parsed.
    """
    if fmt is OutputFormat.JSON:
        payload: dict[str, object] = {
            "type": type(error).__name__,
            "message": str(error),
        }
        if isinstance(error, (SwitchFailedError, RollbackFailedError)):
            payload["step"] = error.step
            payload["rolled_back"] = error.rolled_back
        envelope: dict[str, object] = {"ok": False, "error": payload}
        if command is not None:
            envelope["command"] = command
        print(json.dumps(envelope, ensure_ascii=False), file=sys.stdout)
        return
    print(f"错误：{error}", file=sys.stderr)


def format_profile_list(profiles: list[ProfileSummary]) -> CommandOutput:
    """Build output for ``theme-craft list``.

    Args:
        profiles: Profile summaries ordered with native first.

    Returns:
        Rendered command output.
    """
    data: dict[str, object] = {
        "profiles": [
            {
                "id": item.profile_id,
                "name": item.name,
                "locked": item.locked,
                "is_active": item.is_active,
                "is_valid": item.is_valid,
                "problem": item.problem,
            }
            for item in profiles
        ]
    }
    if not profiles:
        text = (
            "暂无已保存的主题方案。"
            "请先运行 'theme-craft backup-native' 备份原生桌面基线。"
        )
        return CommandOutput(command="list", data=data, text=text)
    lines = [_format_profile_line(item) for item in profiles]
    return CommandOutput(command="list", data=data, text="\n".join(lines))


def _format_profile_line(item: ProfileSummary) -> str:
    """Format one profile summary row for text output."""
    badges: list[str] = []
    if item.is_active:
        badges.append("当前")
    if item.locked:
        badges.append("锁定")
    if not item.is_valid:
        badges.append("损坏")
    suffix = f" [{', '.join(badges)}]" if badges else ""
    line = f"- {item.profile_id}  {item.name}{suffix}"
    if item.problem:
        return f"{line}\n    问题：{item.problem}"
    return line


def format_status(report: StatusReport) -> CommandOutput:
    """Build output for ``theme-craft status``.

    Args:
        report: Aggregated desktop and store status.

    Returns:
        Rendered command output.
    """
    data: dict[str, object] = {
        "active_profile_id": report.active_profile_id,
        "last_switch_at": report.last_switch_at,
        "shell_version": report.shell_version,
        "baseline_captured_at": report.baseline_captured_at,
        "snapshot_available": report.snapshot_available,
        "extensions": [
            {
                "uuid": ext.uuid,
                "installed": ext.installed,
                "enabled": ext.enabled,
                "managed": ext.managed,
            }
            for ext in report.extensions
        ],
        "gtk4_entries": [
            {
                "name": entry.name,
                "kind": entry.kind.value,
                "link_target": entry.link_target,
                "sha256": entry.sha256,
            }
            for entry in report.gtk4_entries
        ],
        "warnings": list(report.warnings),
    }
    installed = sum(1 for ext in report.extensions if ext.installed)
    enabled = sum(1 for ext in report.extensions if ext.enabled)
    lines = [
        f"当前激活方案：{report.active_profile_id or '（未设置）'}",
        f"上次切换时间：{report.last_switch_at or '（无）'}",
        f"GNOME Shell：{report.shell_version or '（未检测到）'}",
        f"原生基线时间：{report.baseline_captured_at or '（尚未备份）'}",
        f"回滚快照状态：{'可用' if report.snapshot_available else '无'}",
        (
            f"托管扩展状态：已启用 {enabled} / "
            f"已安装 {installed} / 共 {len(report.extensions)}"
        ),
        f"GTK4 托管项：{len(report.gtk4_entries)} 项",
    ]
    for warning in report.warnings:
        lines.append(f"警告：{warning}")
    return CommandOutput(command="status", data=data, text="\n".join(lines))


def format_backup(baseline: NativeBaseline) -> CommandOutput:
    """Build output for ``theme-craft backup-native``.

    Args:
        baseline: Captured native baseline.

    Returns:
        Rendered command output.
    """
    data: dict[str, object] = {
        "captured_at": baseline.captured_at,
        "shell_version": baseline.shell_version,
        "settings_count": len(baseline.settings),
        "enabled_managed_extensions": sorted(
            baseline.enabled_managed_extensions
        ),
    }
    text = (
        "已捕获并锁定原生桌面基线（ubuntu-native），"
        f"时间：{baseline.captured_at}"
    )
    return CommandOutput(command="backup-native", data=data, text=text)


def format_switch_report(
    report: SwitchReport, *, command: str = "apply"
) -> CommandOutput:
    """Build output for ``apply`` or ``rollback``.

    Args:
        report: Switch execution or dry-run report.
        command: ``apply`` or ``rollback``.

    Returns:
        Rendered command output.
    """
    data: dict[str, object] = {
        "profile_id": report.plan.profile_id,
        "dry_run": report.dry_run,
        "executed_actions": report.executed_actions,
        "previous_profile_id": report.previous_profile_id,
        "actions": [_serialize_action(a) for a in report.plan.actions],
        "warnings": [
            {
                "severity": issue.severity.value,
                "code": issue.code,
                "message": issue.message,
                "field": issue.field,
            }
            for issue in report.plan.warnings
        ],
    }
    lines = [_switch_headline(report, command)]
    for action in report.plan.actions:
        detail = action.description or _action_summary(action)
        lines.append(f"  - [{action.kind.value}] {action.target}: {detail}")
    for issue in report.plan.warnings:
        lines.append(f"  ! 警告（{issue.code}）：{issue.message}")
    return CommandOutput(command=command, data=data, text="\n".join(lines))


def _serialize_action(action: PlannedAction) -> dict[str, object]:
    """Convert a planned action into a JSON-ready dictionary."""
    return {
        "kind": action.kind.value,
        "target": action.target,
        "before": action.before,
        "after": action.after,
        "description": action.description,
    }


def _switch_headline(report: SwitchReport, command: str) -> str:
    """Build the first summary line for ``apply`` or ``rollback``."""
    target = report.plan.profile_id
    if report.dry_run:
        count = len(report.plan.actions)
        return f"[预演模式] 切换到方案 '{target}' 的计划（共 {count} 步）："
    if command == "rollback":
        return (
            f"已回滚到上一状态（目标方案：{target}，"
            f"共执行 {report.executed_actions} 步）。"
        )
    return f"已切换到方案 '{target}'（共执行 {report.executed_actions} 步）。"


def _action_summary(action: PlannedAction) -> str:
    """Fallback text when an action carries no explicit description."""
    if action.before is not None or action.after is not None:
        return f"{action.before!r} -> {action.after!r}"
    return action.kind.value


def format_saved_profile(
    profile: ThemeProfile, *, updated: bool
) -> CommandOutput:
    """Build output for ``theme-craft save``.

    Args:
        profile: Newly created or updated profile.
        updated: Whether ``--update`` was used.

    Returns:
        Rendered command output.
    """
    data: dict[str, object] = {
        "id": profile.profile_id,
        "name": profile.name,
        "description": profile.description,
        "updated": updated,
        "created_at": profile.created_at,
        "updated_at": profile.updated_at,
    }
    verb = "已更新" if updated else "已保存新"
    text = f"{verb}方案 '{profile.profile_id}'（{profile.name}）。"
    return CommandOutput(command="save", data=data, text=text)


def format_deleted_profile(report: DeleteReport) -> CommandOutput:
    """Build output for ``theme-craft delete``.

    Args:
        report: Outcome of deleting the profile.

    Returns:
        Rendered command output.
    """
    data: dict[str, object] = {
        "profile_id": report.profile_id,
        "reverted_to_native": report.reverted_to_native,
    }
    if report.reverted_to_native:
        text = (
            f"方案 '{report.profile_id}' 为当前激活方案，"
            "已先回退到原生方案并完成删除。"
        )
    else:
        text = f"已删除方案 '{report.profile_id}'。"
    return CommandOutput(command="delete", data=data, text=text)


def _serialize_issue(issue: ValidationIssue) -> dict[str, object]:
    """Convert one :class:`ValidationIssue` to a JSON-ready dictionary."""
    return {
        "severity": issue.severity.value,
        "code": issue.code,
        "message": issue.message,
        "field": issue.field,
    }


def format_export_report(report: ExportReport) -> CommandOutput:
    """Build output for ``theme-craft export``.

    Args:
        report: Outcome of exporting a sanitized archive.

    Returns:
        Rendered command output.
    """
    data: dict[str, object] = {
        "profile_id": report.profile_id,
        "output_path": str(report.output_path),
        "archive_bytes": report.archive_bytes,
        "entry_count": report.entry_count,
        "sha256": report.sha256,
        "included_wallpapers": list(report.included_wallpapers),
        "sanitized_wallpapers": list(report.sanitized_wallpapers),
    }
    lines = [
        f"已脱敏导出方案 '{report.profile_id}' -> {report.output_path}",
        (
            f"  归档大小：{report.archive_bytes} 字节"
            f"（共 {report.entry_count} 项）"
        ),
        f"  SHA-256：{report.sha256}",
    ]
    if report.sanitized_wallpapers:
        fields = ", ".join(report.sanitized_wallpapers)
        lines.append(f"  隐私脱敏：已清空本机绝对路径壁纸字段（{fields}）")
    if report.included_wallpapers:
        bundled = ", ".join(report.included_wallpapers)
        lines.append(f"  已打包壁纸：{bundled}")
    return CommandOutput(command="export", data=data, text="\n".join(lines))


def format_inspection_report(
    report: ImportInspectionReport, *, dry_run: bool = True
) -> CommandOutput:
    """Build output for ``theme-craft import --dry-run``.

    Args:
        report: Read-only preflight inspection report.
        dry_run: Whether invoked in ``--dry-run`` mode.

    Returns:
        Rendered command output (exit code 3 when ``is_safe`` is ``False``).
    """
    data: dict[str, object] = {
        "dry_run": dry_run,
        "archive_path": str(report.archive_path),
        "is_safe": report.is_safe,
        "profile_id": report.profile_id,
        "manifest_id": report.manifest_id,
        "name": report.name,
        "author": report.author,
        "description": report.description,
        "version": report.version,
        "file_count": report.file_count,
        "total_uncompressed_bytes": report.total_uncompressed_bytes,
        "archive_bytes": report.archive_bytes,
        "target_exists": report.target_exists,
        "target_locked": report.target_locked,
        "installed_extensions": list(report.installed_extensions),
        "missing_extensions": list(report.missing_extensions),
        "errors": [_serialize_issue(issue) for issue in report.errors],
        "warnings": [_serialize_issue(issue) for issue in report.warnings],
    }
    status = "通过（安全）" if report.is_safe else "未通过（已拦截）"
    lines = [
        f"[预检模式] 主题归档包：{report.archive_path}",
        f"  安全状态：{status}",
        f"  目标方案 ID：{report.profile_id or '（未知）'}",
        f"  方案名称：{report.name or '（未知）'} (v{report.version or '?'})",
        (
            f"  预计解压：{report.file_count} 个文件，"
            f"共 {report.total_uncompressed_bytes} 字节"
        ),
    ]
    _append_inspection_notices(lines, report)
    code = EXIT_OK if report.is_safe else EXIT_VALIDATION_ERROR
    return CommandOutput(
        command="import", data=data, text="\n".join(lines), exit_code=code
    )


def _append_inspection_notices(
    lines: list[str], report: ImportInspectionReport
) -> None:
    """Append missing-extension, error and warning lines to ``lines``."""
    if report.missing_extensions:
        joined = ", ".join(report.missing_extensions)
        lines.append(f"  缺失托管扩展：{joined}")
    for err in report.errors:
        lines.append(f"  x 错误（{err.code}）：{err.message}")
    for warn in report.warnings:
        lines.append(f"  ! 警告（{warn.code}）：{warn.message}")


def format_import_report(report: ImportReport) -> CommandOutput:
    """Build output for ``theme-craft import``.

    Args:
        report: Outcome of importing the theme archive.

    Returns:
        Rendered command output.
    """
    profile = report.profile
    inspection = report.inspection
    data: dict[str, object] = {
        "dry_run": False,
        "id": profile.profile_id,
        "manifest_id": inspection.manifest_id,
        "name": profile.name,
        "author": profile.author,
        "version": profile.version,
        "overwritten": report.overwritten,
        "renamed": report.renamed,
        "file_count": inspection.file_count,
        "total_uncompressed_bytes": inspection.total_uncompressed_bytes,
        "missing_extensions": list(inspection.missing_extensions),
        "warnings": [_serialize_issue(w) for w in inspection.warnings],
    }
    verb = "已覆盖导入" if report.overwritten else "已导入"
    lines = [f"{verb}方案 '{profile.profile_id}'（{profile.name}）。"]
    if inspection.missing_extensions:
        joined = ", ".join(inspection.missing_extensions)
        lines.append(
            f"  ! 提示：本机未安装托管扩展 {joined}（应用时自动跳过）"
        )
    return CommandOutput(command="import", data=data, text="\n".join(lines))


def format_store_list(
    items: Sequence[StoreItem],
    *,
    settings: AppSettings,
    installed_ids: set[str],
    query: str = "",
    tag: str | None = None,
) -> CommandOutput:
    """Build output for ``theme-craft store list``.

    Args:
        items: Matching store catalog entries.
        settings: Active store settings.
        installed_ids: Profile IDs currently installed locally.
        query: Active search query string.
        tag: Active style tag filter.

    Returns:
        Rendered command output.
    """
    data: dict[str, object] = {
        "source": settings.store_source.value,
        "query": query,
        "tag": tag,
        "themes": [
            {
                "id": item.item_id,
                "name": item.name,
                "author": item.author,
                "version": item.version,
                "description": item.description,
                "tags": list(item.tags),
                "size_bytes": item.size_bytes,
                "sha256": item.sha256,
                "download_url": item.download_url,
                "installed": item.item_id in installed_ids,
            }
            for item in items
        ],
    }
    if not items:
        return CommandOutput(
            command="store list",
            data=data,
            text="未找到匹配的主题商店方案。",
        )
    lines = [f"主题商店精选目录（来源：{settings.store_source.value}）："]
    for item in items:
        badge = " [已安装]" if item.item_id in installed_ids else ""
        tags_str = ", ".join(item.tags)
        lines.append(f"- {item.item_id}  {item.name} (v{item.version}){badge}")
        lines.append(
            f"    标签：[{tags_str}] · 作者：{item.author} · "
            f"大小：{item.size_bytes} 字节"
        )
        lines.append(f"    简介：{item.description}")
    return CommandOutput(
        command="store list", data=data, text="\n".join(lines)
    )


def format_store_dry_run(prepared: PreparedStoreInstall) -> CommandOutput:
    """Build output for ``theme-craft store install --dry-run``.

    Args:
        prepared: SHA-256-verified and preflight-scanned store package.

    Returns:
        Rendered command output (exit code 3 if unsafe).
    """
    report = prepared.inspection
    item = prepared.item
    data: dict[str, object] = {
        "dry_run": True,
        "theme_id": item.item_id,
        "sha256": item.sha256,
        "sha256_verified": True,
        "is_safe": report.is_safe,
        "profile_id": report.profile_id,
        "manifest_id": report.manifest_id,
        "name": report.name,
        "author": report.author,
        "version": report.version,
        "file_count": report.file_count,
        "total_uncompressed_bytes": report.total_uncompressed_bytes,
        "archive_bytes": report.archive_bytes,
        "target_exists": report.target_exists,
        "target_locked": report.target_locked,
        "installed_extensions": list(report.installed_extensions),
        "missing_extensions": list(report.missing_extensions),
        "errors": [_serialize_issue(issue) for issue in report.errors],
        "warnings": [_serialize_issue(issue) for issue in report.warnings],
    }
    status = "通过（SHA-256 与安全预检均通过）" if report.is_safe else "未通过"
    lines = [
        f"[商店预演模式] 主题方案：{item.item_id}（{item.name}）",
        f"  校验状态：{status}",
        f"  目标方案 ID：{report.profile_id or '（未知）'}",
        f"  SHA-256：{item.sha256}",
    ]
    _append_inspection_notices(lines, report)
    code = EXIT_OK if report.is_safe else EXIT_VALIDATION_ERROR
    return CommandOutput(
        command="store install",
        data=data,
        text="\n".join(lines),
        exit_code=code,
    )


def format_store_install(theme_id: str, report: ImportReport) -> CommandOutput:
    """Build output for ``theme-craft store install``.

    Args:
        theme_id: Store catalog item identifier that was downloaded.
        report: Resulting import report.

    Returns:
        Rendered command output.
    """
    profile = report.profile
    inspection = report.inspection
    data: dict[str, object] = {
        "dry_run": False,
        "theme_id": theme_id,
        "id": profile.profile_id,
        "manifest_id": inspection.manifest_id,
        "name": profile.name,
        "author": profile.author,
        "version": profile.version,
        "overwritten": report.overwritten,
        "renamed": report.renamed,
        "file_count": inspection.file_count,
        "total_uncompressed_bytes": inspection.total_uncompressed_bytes,
        "missing_extensions": list(inspection.missing_extensions),
        "warnings": [_serialize_issue(w) for w in inspection.warnings],
    }
    verb = "已覆盖安装" if report.overwritten else "已从主题商店安装"
    lines = [
        f"{verb}方案 '{profile.profile_id}'"
        f"（{profile.name} v{profile.version}）。"
    ]
    if inspection.missing_extensions:
        joined = ", ".join(inspection.missing_extensions)
        lines.append(
            f"  ! 提示：本机未安装托管扩展 {joined}（应用时自动跳过）"
        )
    return CommandOutput(
        command="store install", data=data, text="\n".join(lines)
    )


def format_store_config(
    settings: AppSettings, *, updated: bool
) -> CommandOutput:
    """Build output for ``theme-craft store config``.

    Args:
        settings: Active or newly persisted store settings.
        updated: Whether settings were modified by this invocation.

    Returns:
        Rendered command output with proxy credentials redacted.
    """
    safe_proxy = redact_proxy_url(settings.proxy_url)
    data: dict[str, object] = {
        "updated": updated,
        "store_source": settings.store_source.value,
        "catalog_url": settings.catalog_url,
        "proxy_url": safe_proxy,
        "proxy_configured": bool(settings.proxy_url),
    }
    prefix = "已保存主题商店设置：" if updated else "当前主题商店设置："
    lines = [
        prefix,
        f"  目录来源：{settings.store_source.value}",
        f"  远程目录 URL：{settings.catalog_url or '（未配置）'}",
        f"  HTTP 代理：{safe_proxy or '（未设置，使用系统默认）'}",
    ]
    return CommandOutput(
        command="store config", data=data, text="\n".join(lines)
    )


def format_desktop_status(status: DesktopIntegrationStatus) -> CommandOutput:
    """Build output for ``theme-craft desktop status``.

    Args:
        status: Current user-level XDG desktop integration state.

    Returns:
        Rendered command output.
    """
    data: dict[str, object] = {
        "installed": status.is_installed,
        "desktop_installed": status.desktop_installed,
        "icon_installed": status.icon_installed,
        "mime_installed": status.mime_installed,
        "xdg_data_home": str(status.xdg_data_home),
        "desktop_file": str(status.desktop_file),
        "icon_file": str(status.icon_file),
        "mime_file": str(status.mime_file),
        "exec_path": status.exec_path,
    }
    overall = "已完整注册" if status.is_installed else "未完整注册"
    lines = [
        f"用户态桌面集成状态：{overall}",
        f"  XDG 数据目录：{status.xdg_data_home}",
        (
            "  应用启动器："
            f"{'已安装' if status.desktop_installed else '未安装'} "
            f"({status.desktop_file})"
        ),
        (
            f"  矢量图标：{'已安装' if status.icon_installed else '未安装'} "
            f"({status.icon_file})"
        ),
        (
            "  .utheme.zip 关联："
            f"{'已安装' if status.mime_installed else '未安装'} "
            f"({status.mime_file})"
        ),
    ]
    if status.exec_path:
        lines.append(f"  绑定命令：{status.exec_path}")
    return CommandOutput(
        command="desktop status", data=data, text="\n".join(lines)
    )


def format_desktop_report(report: DesktopIntegrationReport) -> CommandOutput:
    """Build output for ``theme-craft desktop install|uninstall``.

    Args:
        report: Outcome of installing or uninstalling desktop integration.

    Returns:
        Rendered command output.
    """
    data: dict[str, object] = {
        "action": report.action,
        "dry_run": report.dry_run,
        "installed": report.status.is_installed,
        "xdg_data_home": str(report.status.xdg_data_home),
        "exec_command": report.exec_command,
        "written_files": [str(path) for path in report.written_files],
        "removed_files": [str(path) for path in report.removed_files],
        "updated_databases": list(report.updated_databases),
        "warnings": list(report.warnings),
    }
    lines = [_desktop_report_headline(report)]
    for path in report.written_files:
        lines.append(f"  + {path}")
    for path in report.removed_files:
        lines.append(f"  - {path}")
    if report.updated_databases:
        joined = ", ".join(report.updated_databases)
        lines.append(f"  已刷新索引库：{joined}")
    for warn in report.warnings:
        lines.append(f"  ! 提示：{warn}")
    return CommandOutput(
        command=f"desktop {report.action}",
        data=data,
        text="\n".join(lines),
    )


def _desktop_report_headline(report: DesktopIntegrationReport) -> str:
    """Build the headline sentence for ``desktop install|uninstall``."""
    if report.action == "install":
        if report.dry_run:
            return "[预演模式] 将写入以下用户态桌面集成文件："
        return "已完成用户态桌面快捷方式与 .utheme.zip 文件关联注册："
    if report.dry_run:
        return "[预演模式] 将移除以下用户态桌面集成文件："
    if not report.removed_files:
        return "当前未检测到已注册的用户态桌面集成文件（无需清理）。"
    return "已卸载用户态桌面快捷方式与 .utheme.zip 文件关联："


def format_crash_log_report(
    action: str,
    *,
    enabled: bool,
    logs_dir: Path,
    logs: Sequence[CrashLogEntry],
    removed_count: int | None = None,
) -> CommandOutput:
    """Build output for ``theme-craft crash-log status|enable|disable|clear``.

    Args:
        action: Executed verb (``status``, ``enable``, ``disable``, ``clear``).
        enabled: Whether ``crash_logging_enabled`` is currently active.
        logs_dir: Directory path where sanitized crash logs are stored.
        logs: Currently retained crash log entries.
        removed_count: Number of deleted log files for ``clear``.

    Returns:
        Rendered command output.
    """
    data: dict[str, object] = {
        "action": action,
        "enabled": enabled,
        "logs_dir": str(logs_dir),
        "log_count": len(logs),
        "logs": [
            {
                "name": entry.name,
                "path": str(entry.path),
                "size_bytes": entry.size_bytes,
                "created_at": entry.created_at,
            }
            for entry in logs
        ],
    }
    if removed_count is not None:
        data["removed_count"] = removed_count

    lines = [_crash_log_headline(action, enabled, removed_count)]
    lines.append(f"  日志目录：{logs_dir}")
    lines.append(f"  当前日志数：{len(logs)} 份（最多保留最近 5 份）")
    for entry in logs:
        lines.append(
            f"  - {entry.name} ({entry.size_bytes} 字节, {entry.created_at})"
        )
    return CommandOutput(
        command=f"crash-log {action}",
        data=data,
        text="\n".join(lines),
    )


def _crash_log_headline(
    action: str,
    enabled: bool,
    removed_count: int | None,
) -> str:
    """Build the headline line for ``crash-log`` actions."""
    if action == "enable":
        return "已开启本地脱敏崩溃日志记录。"
    if action == "disable":
        return "已关闭本地脱敏崩溃日志记录（后续零写入）。"
    if action == "clear":
        count = removed_count or 0
        return f"已清空本地脱敏崩溃日志（共清理 {count} 份）。"
    state = "已开启" if enabled else "已关闭（默认）"
    return f"本地脱敏崩溃日志状态：{state}"


def _serialize_batch(batch: TweakBatchWrite) -> dict[str, object]:
    """Serialise one :class:`TweakBatchWrite` for JSON output."""
    return {
        "dconf_dir": batch.dconf_dir,
        "entries": {k: v for k, v in batch.entries},
    }


def format_tweak_status(report: TweakStateReport) -> CommandOutput:
    """Build output for ``theme-craft tweak status``."""
    data: dict[str, object] = {
        "active_profile_id": report.active_profile_id,
        "active_profile_locked": report.active_profile_locked,
        "can_commit_to_active": report.can_commit_to_active,
        "is_dirty": report.is_dirty,
        "base_profile_id": report.base_profile_id,
        "current_values": dict(report.current_values),
        "base_values": dict(report.base_values),
        "overrides": dict(report.overrides),
        "blur_installed": report.blur_installed,
        "blur_enabled": report.blur_enabled,
        "blur_pending": report.blur_pending,
        "dock_installed": report.dock_installed,
        "warnings": list(report.warnings),
    }
    dirty_text = (
        f"存在 {len(report.overrides)} 项未保存微调"
        if report.is_dirty
        else "干净（无未保存微调）"
    )
    lines = [
        f"当前激活方案：{report.active_profile_id or '（未设置）'}"
        f"{' [锁定]' if report.active_profile_locked else ''}",
        f"微调覆盖层状态：{dirty_text}",
        (
            "Blur my Shell 状态："
            f"{'已启用' if report.blur_enabled else '未启用'} "
            f"（{'已安装' if report.blur_installed else '未安装'}）"
        ),
    ]
    for key_id, value in report.overrides.items():
        before = report.base_values.get(key_id)
        lines.append(f"  * {key_id}: {before!r} -> {value!r}")
    for warn in report.warnings:
        lines.append(f"  ! 提示：{warn}")
    return CommandOutput(
        command="tweak status", data=data, text="\n".join(lines)
    )


def format_tweak_apply(
    report: TweakApplyReport, *, command: str
) -> CommandOutput:
    """Build output for ``theme-craft tweak preset|set``."""
    data: dict[str, object] = {
        "dry_run": report.dry_run,
        "preset": report.preset,
        "is_dirty": report.state.is_dirty,
        "base_profile_id": report.state.base_profile_id,
        "batches": [_serialize_batch(b) for b in report.batches],
        "overrides": dict(report.state.overrides),
        "warnings": list(report.warnings),
    }
    prefix = "[预演模式] " if report.dry_run else ""
    label = f"预设 '{report.preset}'" if report.preset else "自定义微调参数"
    lines = [
        f"{prefix}已下发{label}"
        f"（共 {len(report.batches)} 个原子 dconf 批次）："
    ]
    for batch in report.batches:
        pairs = ", ".join(f"{k}={v!r}" for k, v in batch.entries)
        lines.append(f"  - [dconf load {batch.dconf_dir}] {pairs}")
    for warn in report.warnings:
        lines.append(f"  ! 提示：{warn}")
    return CommandOutput(command=command, data=data, text="\n".join(lines))


def format_tweak_commit_or_save(
    profile: ThemeProfile, *, mode: str
) -> CommandOutput:
    """Build output for ``theme-craft tweak commit|save-as``."""
    data: dict[str, object] = {
        "mode": mode,
        "id": profile.profile_id,
        "name": profile.name,
        "updated_at": profile.updated_at,
        "is_dirty": False,
    }
    if mode == "commit":
        text = (
            f"已将微调合入当前方案 '{profile.profile_id}'"
            f"（{profile.name}）并清空覆盖层。"
        )
    else:
        text = (
            f"已将当前基线 + 微调另存为新方案 '{profile.profile_id}'"
            f"（{profile.name}）并设为当前激活。"
        )
    return CommandOutput(command=f"tweak {mode}", data=data, text=text)


def format_tweak_discard(report: TweakDiscardReport) -> CommandOutput:
    """Build output for ``theme-craft tweak discard``."""
    data: dict[str, object] = {
        "dry_run": report.dry_run,
        "restored_batches": [
            _serialize_batch(b) for b in report.restored_batches
        ],
        "reset_keys": list(report.reset_keys),
    }
    prefix = "[预演模式] " if report.dry_run else ""
    total = len(report.restored_batches) + len(report.reset_keys)
    lines = [f"{prefix}已放弃未保存微调并批量还原基线（共 {total} 步）。"]
    for batch in report.restored_batches:
        pairs = ", ".join(f"{k}={v!r}" for k, v in batch.entries)
        lines.append(f"  - [还原 {batch.dconf_dir}] {pairs}")
    for key_id in report.reset_keys:
        lines.append(f"  - [重置默认] {key_id}")
    return CommandOutput(
        command="tweak discard", data=data, text="\n".join(lines)
    )


def format_extensions_overview(overview: ExtensionsOverview) -> CommandOutput:
    """Build output for ``theme-craft extensions status``."""
    data: dict[str, object] = {
        "shell_version": overview.shell_version,
        "pending_enable": list(overview.pending_enable),
        "extensions": [
            {
                "uuid": item.uuid,
                "display_name": item.display_name,
                "role": item.role.value,
                "slot": item.slot.value,
                "installed": item.installed,
                "enabled": item.enabled,
                "pending_enable": item.pending_enable,
                "ownership": item.ownership.value,
            }
            for item in overview.items
        ],
        "warnings": list(overview.warnings),
    }
    lines = [
        "托管扩展白名单池状态"
        f"（GNOME Shell: {overview.shell_version or '?'}）："
    ]
    for item in overview.items:
        state = (
            "已启用"
            if item.enabled
            else (
                "待重登生效"
                if item.pending_enable
                else ("已停用" if item.installed else "未安装")
            )
        )
        lines.append(
            f"- {item.uuid} ({item.display_name}) "
            f"[槽位:{item.slot.value} | 来源:{item.ownership.value} | {state}]"
        )
    for warn in overview.warnings:
        lines.append(f"警告：{warn}")
    return CommandOutput(
        command="extensions status", data=data, text="\n".join(lines)
    )


def format_extension_plan(plan: ExtensionDeploymentPlan) -> CommandOutput:
    """Build output for ``theme-craft extensions plan <profile_id>``."""
    data: dict[str, object] = {
        "profile_id": plan.target_label,
        "to_download": list(plan.to_download),
        "to_enable": list(plan.to_enable),
        "to_disable": list(plan.to_disable),
        "pending_relogin": list(plan.pending_relogin),
        "already_enabled": list(plan.already_enabled),
        "relogin_required": plan.relogin_required,
    }
    lines = [
        f"方案 '{plan.target_label}' 的托管扩展部署前声明清单：",
        f"  需下载安装：{', '.join(plan.to_download) or '（无）'}",
        f"  已装将启用：{', '.join(plan.to_enable) or '（无）'}",
        f"  切换将自动停用：{', '.join(plan.to_disable) or '（无）'}",
        f"  待重登生效：{', '.join(plan.pending_relogin) or '（无）'}",
    ]
    if plan.relogin_required:
        lines.append(
            "  ! 提示：Wayland 会话下新下载的扩展落盘后需注销重登方可启用。"
        )
    return CommandOutput(
        command="extensions plan", data=data, text="\n".join(lines)
    )


def format_extension_install(report: ExtensionInstallReport) -> CommandOutput:
    """Build output for ``theme-craft extensions install``."""
    data: dict[str, object] = {
        "dry_run": report.dry_run,
        "shell_version": report.shell_version,
        "pending_enable": list(report.pending_enable),
        "items": [
            {
                "uuid": item.uuid,
                "action": item.action,
                "enabled": item.enabled,
                "pending_relogin": item.pending_relogin,
                "version_tag": item.version_tag,
                "message": item.message,
            }
            for item in report.items
        ],
        "warnings": list(report.warnings),
    }
    prefix = "[预演模式] " if report.dry_run else ""
    lines = [f"{prefix}托管扩展安装结果："]
    for item in report.items:
        lines.append(f"  - {item.uuid} [{item.action}]: {item.message}")
    for warn in report.warnings:
        lines.append(f"  ! 提示：{warn}")
    return CommandOutput(
        command="extensions install", data=data, text="\n".join(lines)
    )


def format_extension_toggle(report: ExtensionToggleReport) -> CommandOutput:
    """Build output for ``theme-craft extensions enable|disable``."""
    verb = "enable" if report.desired_enabled else "disable"
    data: dict[str, object] = {
        "uuid": report.uuid,
        "desired_enabled": report.desired_enabled,
        "dry_run": report.dry_run,
        "changed": report.changed,
        "disabled_conflicts": list(report.disabled_conflicts),
        "suppressed_in_dconf": report.suppressed_in_dconf,
        "message": report.message,
    }
    lines = [report.message]
    if report.disabled_conflicts:
        joined = ", ".join(report.disabled_conflicts)
        lines.append(f"  已自动停用同槽位互斥扩展：{joined}")
    return CommandOutput(
        command=f"extensions {verb}", data=data, text="\n".join(lines)
    )


def format_extension_clean(report: ExtensionCleanReport) -> CommandOutput:
    """Build output for ``theme-craft extensions clean``."""
    data: dict[str, object] = {
        "uuid": report.uuid,
        "ownership": report.ownership.value,
        "mode": report.mode.value,
        "dry_run": report.dry_run,
        "uninstalled": report.uninstalled,
        "disabled": report.disabled,
        "reset_keys": list(report.reset_keys),
        "message": report.message,
    }
    lines = [report.message]
    if report.reset_keys:
        lines.append(f"  已重置白名单键：{', '.join(report.reset_keys)}")
    return CommandOutput(
        command="extensions clean", data=data, text="\n".join(lines)
    )


def format_extension_reconcile(
    report: ExtensionReconcileReport,
) -> CommandOutput:
    """Build output for ``theme-craft extensions reconcile``."""
    data: dict[str, object] = {
        "enabled": list(report.enabled),
        "still_pending": list(report.still_pending),
        "warnings": list(report.warnings),
    }
    lines = [
        f"已同步待生效扩展：新启用 {len(report.enabled)} 项，"
        f"仍待重登 {len(report.still_pending)} 项。"
    ]
    for uuid in report.enabled:
        lines.append(f"  + 已启用：{uuid}")
    for uuid in report.still_pending:
        lines.append(f"  ~ 待重登：{uuid}")
    for warn in report.warnings:
        lines.append(f"  ! 警告：{warn}")
    return CommandOutput(
        command="extensions reconcile", data=data, text="\n".join(lines)
    )
