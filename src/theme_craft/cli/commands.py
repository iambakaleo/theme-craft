"""Subcommand handlers bridging argparse namespaces to ThemeCraftService."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from pathlib import Path

from theme_craft.cli.output import (
    CommandOutput,
    format_backup,
    format_deleted_profile,
    format_export_report,
    format_import_report,
    format_inspection_report,
    format_profile_list,
    format_saved_profile,
    format_status,
    format_switch_report,
)
from theme_craft.core.service import ThemeCraftService
from theme_craft.errors import ThemeCraftError, ValidationError
from theme_craft.models import ALL_COMPONENTS, SwitchOptions

ServiceFactory = Callable[[], ThemeCraftService]


def handle_list(
    args: argparse.Namespace, service: ThemeCraftService
) -> CommandOutput:
    """Execute ``theme-craft list``.

    Args:
        args: Parsed CLI arguments (unused).
        service: Active facade instance.

    Returns:
        Rendered list output.
    """
    del args
    return format_profile_list(service.list_profiles())


def handle_status(
    args: argparse.Namespace, service: ThemeCraftService
) -> CommandOutput:
    """Execute ``theme-craft status``.

    Args:
        args: Parsed CLI arguments (unused).
        service: Active facade instance.

    Returns:
        Rendered status output.
    """
    del args
    return format_status(service.get_status())


def handle_backup_native(
    args: argparse.Namespace, service: ThemeCraftService
) -> CommandOutput:
    """Execute ``theme-craft backup-native``.

    Args:
        args: Parsed CLI arguments carrying ``force``.
        service: Active facade instance.

    Returns:
        Rendered baseline capture output.
    """
    baseline = service.backup_native(force=bool(args.force))
    return format_backup(baseline)


def handle_apply(
    args: argparse.Namespace, service: ThemeCraftService
) -> CommandOutput:
    """Execute ``theme-craft apply``.

    Args:
        args: Parsed CLI arguments carrying ``profile_id``, ``dry_run``,
            and ``only``.
        service: Active facade instance.

    Returns:
        Rendered switch report.
    """
    components = args.only if args.only is not None else ALL_COMPONENTS
    options = SwitchOptions(
        components=components,
        dry_run=bool(args.dry_run),
    )
    report = service.apply_profile(args.profile_id, options)
    return format_switch_report(report, command="apply")


def handle_save(
    args: argparse.Namespace, service: ThemeCraftService
) -> CommandOutput:
    """Execute ``theme-craft save``.

    Args:
        args: Parsed CLI arguments carrying ``profile_id``, ``name``,
            ``description``, and ``update``.
        service: Active facade instance.

    Returns:
        Rendered saved-profile output.
    """
    updated = bool(args.update)
    profile = service.save_profile(
        args.profile_id,
        name=args.name,
        description=args.description,
        update=updated,
    )
    return format_saved_profile(profile, updated=updated)


def handle_delete(
    args: argparse.Namespace, service: ThemeCraftService
) -> CommandOutput:
    """Execute ``theme-craft delete`` with TTY confirmation guard.

    Args:
        args: Parsed CLI arguments carrying ``profile_id`` and ``yes``.
        service: Active facade instance.

    Returns:
        Rendered deletion report.

    Raises:
        ValidationError: If stdin is non-interactive and ``--yes`` is omitted.
        ThemeCraftError: If the user declines interactive confirmation.
    """
    if not args.yes:
        _confirm_deletion(args.profile_id)
    report = service.delete_profile(args.profile_id)
    return format_deleted_profile(report)


def _confirm_deletion(profile_id: str) -> None:
    """Prompt on TTY or refuse when standard input is not interactive."""
    if not sys.stdin.isatty():
        raise ValidationError("非交互模式下执行 delete 必须显式指定 --yes")
    sys.stderr.write(f"确认删除方案 '{profile_id}'？[y/N]: ")
    sys.stderr.flush()
    answer = sys.stdin.readline().strip().lower()
    if answer not in {"y", "yes"}:
        raise ThemeCraftError("用户已取消删除操作")


def handle_rollback(
    args: argparse.Namespace, service: ThemeCraftService
) -> CommandOutput:
    """Execute ``theme-craft rollback``.

    Args:
        args: Parsed CLI arguments (unused).
        service: Active facade instance.

    Returns:
        Rendered rollback switch report.
    """
    del args
    report = service.rollback()
    return format_switch_report(report, command="rollback")


def handle_export(
    args: argparse.Namespace, service: ThemeCraftService
) -> CommandOutput:
    """Execute ``theme-craft export``.

    Args:
        args: Parsed CLI arguments carrying ``profile_id``, ``output_path``,
            and ``include_wallpaper``.
        service: Active facade instance.

    Returns:
        Rendered export report.
    """
    report = service.export_profile(
        args.profile_id,
        Path(args.output_path),
        include_wallpaper=bool(args.include_wallpaper),
    )
    return format_export_report(report)


def handle_import(
    args: argparse.Namespace, service: ThemeCraftService
) -> CommandOutput:
    """Execute ``theme-craft import`` (or ``--dry-run`` preflight scan).

    Args:
        args: Parsed CLI arguments carrying ``archive_path``, ``target_id``,
            ``overwrite``, and ``dry_run``.
        service: Active facade instance.

    Returns:
        Rendered preflight inspection report or import report.
    """
    archive_path = Path(args.archive_path)
    if args.dry_run:
        inspection = service.inspect_package(
            archive_path,
            target_id=args.target_id,
        )
        return format_inspection_report(inspection, dry_run=True)
    imported = service.import_package(
        archive_path,
        target_id=args.target_id,
        overwrite=bool(args.overwrite),
    )
    return format_import_report(imported)


def handle_gui(service_factory: ServiceFactory) -> int:
    """Lazily import ``theme_craft.ui.app`` and launch the GTK4 window.

    Args:
        service_factory: Factory creating :class:`ThemeCraftService`.

    Returns:
        Application exit status code.

    Raises:
        ThemeCraftError: If PyGObject / GTK 4 / Libadwaita 1 is unavailable.
    """
    try:
        from theme_craft.ui.app import run_gui  # noqa: PLC0415
    except (ImportError, ValueError) as error:
        raise ThemeCraftError(
            "无法加载 GTK 4 / Libadwaita 图形界面组件，请确认已安装 "
            f"python3-gi、gir1.2-gtk-4.0 与 gir1.2-adw-1：{error}"
        ) from error
    return run_gui(service_factory=service_factory)
