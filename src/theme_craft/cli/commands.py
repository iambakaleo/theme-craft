"""Subcommand handlers bridging argparse namespaces to ThemeCraftService."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from pathlib import Path

from theme_craft.cli.output import (
    CommandOutput,
    format_backup,
    format_crash_log_report,
    format_deleted_profile,
    format_desktop_report,
    format_desktop_status,
    format_export_report,
    format_extension_clean,
    format_extension_install,
    format_extension_plan,
    format_extension_reconcile,
    format_extension_toggle,
    format_extensions_overview,
    format_import_report,
    format_inspection_report,
    format_profile_list,
    format_saved_profile,
    format_status,
    format_store_config,
    format_store_dry_run,
    format_store_install,
    format_store_list,
    format_switch_report,
    format_tweak_apply,
    format_tweak_commit_or_save,
    format_tweak_discard,
    format_tweak_status,
)
from theme_craft.core.service import ThemeCraftService
from theme_craft.errors import ThemeCraftError, ValidationError
from theme_craft.models import ALL_COMPONENTS, SwitchOptions
from theme_craft.ui.presenters import resolve_gui_launch_options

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


def handle_store(
    args: argparse.Namespace, service: ThemeCraftService
) -> CommandOutput:
    """Execute ``theme-craft store list|install|config``.

    Args:
        args: Parsed CLI arguments carrying ``store_action`` and options.
        service: Active facade instance.

    Returns:
        Rendered store command output.
    """
    action = str(args.store_action)
    if action == "list":
        settings = service.get_settings()
        items = service.list_store_themes(args.query, tag=args.tag)
        installed_ids = {p.profile_id for p in service.list_profiles()}
        return format_store_list(
            items,
            settings=settings,
            installed_ids=installed_ids,
            query=args.query,
            tag=args.tag,
        )
    if action == "install":
        if args.dry_run:
            prepared = service.prepare_store_install(
                args.theme_id, target_id=args.target_id
            )
            try:
                return format_store_dry_run(prepared)
            finally:
                service.cleanup_prepared_install(prepared)
        imported = service.install_store_theme(
            args.theme_id,
            target_id=args.target_id,
            overwrite=bool(args.overwrite),
        )
        return format_store_install(args.theme_id, imported)

    has_mutation = any(
        (
            args.source is not None,
            args.catalog_url is not None,
            args.proxy_url is not None,
            bool(args.clear_proxy),
        )
    )
    if has_mutation:
        settings = service.update_settings(
            store_source=args.source,
            catalog_url=args.catalog_url,
            proxy_url=args.proxy_url,
            clear_proxy=bool(args.clear_proxy),
        )
    else:
        settings = service.get_settings()
    return format_store_config(settings, updated=has_mutation)


def handle_desktop(
    args: argparse.Namespace, service: ThemeCraftService
) -> CommandOutput:
    """Execute ``theme-craft desktop status|install|uninstall``.

    Args:
        args: Parsed CLI arguments carrying ``desktop_action`` and flags.
        service: Active facade instance.

    Returns:
        Rendered desktop integration status or mutation report.
    """
    action = str(args.desktop_action)
    if action == "status":
        return format_desktop_status(service.get_desktop_integration_status())

    dry_run = bool(
        getattr(args, "dry_run", False)
        or getattr(args, "desktop_dry_run", False)
    )
    no_update_db = bool(
        getattr(args, "no_update_db", False)
        or getattr(args, "desktop_no_update_db", False)
    )
    update_db = not no_update_db
    if action == "install":
        report = service.install_desktop_integration(
            exec_path=getattr(args, "exec_path", None),
            update_databases=update_db,
            dry_run=dry_run,
        )
        return format_desktop_report(report)

    report = service.uninstall_desktop_integration(
        update_databases=update_db,
        dry_run=dry_run,
    )
    return format_desktop_report(report)


def handle_crash_log(
    args: argparse.Namespace, service: ThemeCraftService
) -> CommandOutput:
    """Execute ``theme-craft crash-log status|enable|disable|clear``.

    Args:
        args: Parsed CLI arguments carrying ``crash_log_action``.
        service: Active facade instance.

    Returns:
        Rendered crash-log status or update report.
    """
    action = str(args.crash_log_action)
    removed_count: int | None = None
    if action == "enable":
        settings = service.update_settings(crash_logging_enabled=True)
    elif action == "disable":
        settings = service.update_settings(crash_logging_enabled=False)
    elif action == "clear":
        removed_count = service.clear_crash_logs()
        settings = service.get_settings()
    else:
        settings = service.get_settings()
    return format_crash_log_report(
        action,
        enabled=settings.crash_logging_enabled,
        logs_dir=service.paths.logs_dir,
        logs=service.list_crash_logs(),
        removed_count=removed_count,
    )


def handle_gui(
    args: argparse.Namespace,
    service_factory: ServiceFactory,
) -> int:
    """Validate GUI options, lazily import GTK4/Adw and launch the window.

    Args:
        args: Parsed CLI arguments carrying ``safe_mode`` and ``archive_path``.
        service_factory: Factory creating :class:`ThemeCraftService`.

    Returns:
        Application exit status code.

    Raises:
        ValidationError: If ``archive_path`` or flag combination is invalid.
        ThemeCraftError: If PyGObject / GTK 4 / Libadwaita 1 is unavailable.
    """
    options = resolve_gui_launch_options(
        safe_mode=bool(getattr(args, "safe_mode", False)),
        archive_path=getattr(args, "archive_path", None),
    )
    try:
        from theme_craft.ui.app import run_gui  # noqa: PLC0415
    except (ImportError, ValueError) as error:
        raise ThemeCraftError(
            "无法加载 GTK 4 / Libadwaita 图形界面组件，请确认已安装 "
            f"python3-gi、gir1.2-gtk-4.0 与 gir1.2-adw-1：{error}"
        ) from error
    return run_gui(
        service_factory=service_factory,
        safe_mode=options.safe_mode,
        archive_path=options.archive_path,
    )


def handle_tweak(
    args: argparse.Namespace, service: ThemeCraftService
) -> CommandOutput:
    """Execute ``theme-craft tweak`` subcommands."""
    action = str(args.tweak_action)
    dry_run = bool(
        getattr(args, "dry_run", False)
        or getattr(args, "tweak_dry_run", False)
    )
    if action == "status":
        return format_tweak_status(service.get_tweak_state())
    if action == "preset":
        report = service.apply_tweak_preset(args.preset_name, dry_run=dry_run)
        return format_tweak_apply(report, command="tweak preset")
    if action == "set":
        updates = service.parse_tweak_assignments(args.assignments)
        report = service.apply_tweaks(updates, dry_run=dry_run)
        return format_tweak_apply(report, command="tweak set")
    if action == "commit":
        profile = service.commit_tweaks_to_active()
        return format_tweak_commit_or_save(profile, mode="commit")
    if action == "save-as":
        profile = service.save_tweaks_as_profile(
            args.profile_id,
            name=args.name,
            description=args.description,
        )
        return format_tweak_commit_or_save(profile, mode="save-as")
    discarded = service.discard_tweaks(dry_run=dry_run)
    return format_tweak_discard(discarded)


def _ext_flags(args: argparse.Namespace) -> tuple[bool, bool]:
    """Extract ``(dry_run, yes)`` flags for ``extensions`` commands."""
    dry_run = bool(
        getattr(args, "dry_run", False) or getattr(args, "ext_dry_run", False)
    )
    yes = bool(getattr(args, "yes", False) or getattr(args, "ext_yes", False))
    return dry_run, yes


def handle_extensions(
    args: argparse.Namespace, service: ThemeCraftService
) -> CommandOutput:
    """Execute ``theme-craft extensions`` lifecycle commands."""
    action = str(args.extensions_action)
    dry_run, _yes = _ext_flags(args)

    if action == "status":
        return format_extensions_overview(service.get_extensions_overview())
    if action == "plan":
        return format_extension_plan(
            service.plan_profile_extensions(args.profile_id)
        )
    if action == "reconcile":
        return format_extension_reconcile(
            service.reconcile_pending_extensions()
        )
    if action in {"enable", "disable"}:
        return format_extension_toggle(
            service.toggle_managed_extension(
                args.uuid, enabled=(action == "enable"), dry_run=dry_run
            )
        )
    return _handle_extensions_mutation(action, args, service)


def _handle_extensions_mutation(
    action: str,
    args: argparse.Namespace,
    service: ThemeCraftService,
) -> CommandOutput:
    """Handle ``extensions install`` and ``extensions clean`` commands."""
    dry_run, yes = _ext_flags(args)
    if action == "install":
        plan = service.plan_install_extensions(args.uuids)
        if not dry_run and not yes and plan.to_download:
            _confirm_extension_install(plan.to_download)
        report = service.install_managed_extensions(
            args.uuids, dry_run=dry_run
        )
        return format_extension_install(report)

    preview = service.clean_managed_extension(args.uuid, dry_run=True)
    if not dry_run and not yes:
        _confirm_extension_clean(args.uuid, preview.message)
    if dry_run:
        return format_extension_clean(preview)
    cleaned = service.clean_managed_extension(args.uuid, dry_run=False)
    return format_extension_clean(cleaned)


def _confirm_extension_install(to_download: tuple[str, ...]) -> None:
    """Display pre-deployment notice on TTY before online E.G.O. downloads."""
    if not sys.stdin.isatty():
        raise ValidationError(
            "非交互模式下执行 extensions install 必须显式指定 --yes"
        )
    joined = ", ".join(to_download)
    sys.stderr.write(
        f"即将从 extensions.gnome.org 下载安装托管扩展：{joined}\n"
        "提示：Wayland 会话下新装扩展下载落盘后需注销重登方可激活。"
        "继续？[y/N]: "
    )
    sys.stderr.flush()
    if sys.stdin.readline().strip().lower() not in {"y", "yes"}:
        raise ThemeCraftError("用户已取消扩展在线安装")


def _confirm_extension_clean(uuid: str, preview_message: str) -> None:
    """Prompt on TTY before cleaning ``uuid``."""
    if not sys.stdin.isatty():
        raise ValidationError(
            "非交互模式下执行 extensions clean 必须显式指定 --yes"
        )
    sys.stderr.write(f"{preview_message}\n确认清除 '{uuid}'？[y/N]: ")
    sys.stderr.flush()
    if sys.stdin.readline().strip().lower() not in {"y", "yes"}:
        raise ThemeCraftError("用户已取消扩展清除操作")
