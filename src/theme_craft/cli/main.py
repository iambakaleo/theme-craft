"""Argument parser construction and CLI entry point."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence

from theme_craft import __version__
from theme_craft.cli.commands import (
    CommandOutput,
    ServiceFactory,
    handle_apply,
    handle_backup_native,
    handle_delete,
    handle_export,
    handle_gui,
    handle_import,
    handle_list,
    handle_rollback,
    handle_save,
    handle_status,
)
from theme_craft.cli.output import (
    EXIT_OK,
    EXIT_USAGE_ERROR,
    emit_error,
    emit_success,
    exit_code_for_error,
)
from theme_craft.core.service import ThemeCraftService
from theme_craft.errors import ThemeCraftError
from theme_craft.models import OutputFormat, ThemeComponent

CommandHandler = Callable[
    [argparse.Namespace, ThemeCraftService], CommandOutput
]

_HANDLERS: dict[str, CommandHandler] = {
    "list": handle_list,
    "status": handle_status,
    "backup-native": handle_backup_native,
    "apply": handle_apply,
    "save": handle_save,
    "delete": handle_delete,
    "rollback": handle_rollback,
    "export": handle_export,
    "import": handle_import,
}


def _parse_components(text: str) -> frozenset[ThemeComponent]:
    """Convert ``--only`` text into a component set for argparse."""
    try:
        return ThemeComponent.parse_list(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def _build_format_parent() -> argparse.ArgumentParser:
    """Allow ``--format`` to appear after a subcommand as well as before."""
    parent = argparse.ArgumentParser(add_help=False)
    parent.add_argument(
        "--format",
        dest="sub_output_format",
        choices=("text", "json"),
        default=None,
        help="输出格式：text（默认）或 json",
    )
    return parent


def build_parser() -> argparse.ArgumentParser:
    """Construct the top-level ``theme-craft`` argument parser.

    Returns:
        Configured :class:`argparse.ArgumentParser`.
    """
    parser = argparse.ArgumentParser(
        prog="theme-craft",
        description="面向 Ubuntu (GNOME) 的安全、事务式桌面主题切换工具。",
    )
    parser.add_argument(
        "--format",
        dest="output_format",
        choices=("text", "json"),
        default="text",
        help="输出格式：text（默认）或 json",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )

    fmt_parent = _build_format_parent()
    subparsers = parser.add_subparsers(
        dest="command",
        required=True,
        metavar="<command>",
    )

    subparsers.add_parser(
        "list",
        parents=[fmt_parent],
        help="列出所有已保存的主题方案",
    )
    subparsers.add_parser(
        "status",
        parents=[fmt_parent],
        help="查看当前激活方案、原生基线、托管扩展与 GTK4 状态",
    )

    backup_parser = subparsers.add_parser(
        "backup-native",
        parents=[fmt_parent],
        help="捕获并锁定当前 Ubuntu 原生桌面基线",
    )
    backup_parser.add_argument(
        "--force",
        action="store_true",
        help="若基线已存在，将旧基线轮换备份后重新捕获",
    )

    _add_apply_subparser(subparsers, fmt_parent)
    _add_save_subparser(subparsers, fmt_parent)
    _add_delete_subparser(subparsers, fmt_parent)
    _add_export_subparser(subparsers, fmt_parent)
    _add_import_subparser(subparsers, fmt_parent)

    subparsers.add_parser(
        "rollback",
        parents=[fmt_parent],
        help="回滚上一次主题切换",
    )
    subparsers.add_parser(
        "gui",
        parents=[fmt_parent],
        help="启动 GTK 4 / Libadwaita 图形界面",
    )
    return parser


def _add_apply_subparser(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    fmt_parent: argparse.ArgumentParser,
) -> None:
    """Register the ``apply`` subcommand."""
    choices = ",".join(member.value for member in ThemeComponent)
    apply_parser = subparsers.add_parser(
        "apply",
        parents=[fmt_parent],
        help="事务式切换到指定主题方案（或预演切换计划）",
    )
    apply_parser.add_argument("profile_id", metavar="<id>", help="目标方案 ID")
    apply_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="仅计算并输出切换计划，不执行任何写入",
    )
    apply_parser.add_argument(
        "--only",
        type=_parse_components,
        default=None,
        metavar="COMPONENTS",
        help=f"仅切换逗号分隔的组件子集（可选：{choices}）",
    )


def _add_save_subparser(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    fmt_parent: argparse.ArgumentParser,
) -> None:
    """Register the ``save`` subcommand."""
    save_parser = subparsers.add_parser(
        "save",
        parents=[fmt_parent],
        help="将当前桌面外观快照保存为主题方案",
    )
    save_parser.add_argument("profile_id", metavar="<id>", help="方案 ID")
    save_parser.add_argument(
        "--name",
        default=None,
        help="方案显示名称（默认使用方案 ID 或原名称）",
    )
    save_parser.add_argument(
        "--description",
        default="",
        help="方案描述文本",
    )
    save_parser.add_argument(
        "--update",
        action="store_true",
        help="覆盖更新已存在的非锁定方案",
    )


def _add_delete_subparser(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    fmt_parent: argparse.ArgumentParser,
) -> None:
    """Register the ``delete`` subcommand."""
    delete_parser = subparsers.add_parser(
        "delete",
        parents=[fmt_parent],
        help="删除指定方案（若为当前激活方案则先回退原生）",
    )
    delete_parser.add_argument(
        "profile_id", metavar="<id>", help="待删除方案 ID"
    )
    delete_parser.add_argument(
        "--yes",
        action="store_true",
        help="跳过交互确认（非交互终端必填）",
    )


def _add_export_subparser(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    fmt_parent: argparse.ArgumentParser,
) -> None:
    """Register the ``export`` subcommand."""
    export_parser = subparsers.add_parser(
        "export",
        parents=[fmt_parent],
        help="将指定主题方案脱敏导出为 .utheme.zip 归档包",
    )
    export_parser.add_argument(
        "profile_id", metavar="<id>", help="待导出的方案 ID"
    )
    export_parser.add_argument(
        "output_path",
        metavar="<output_path>",
        help="导出的 .utheme.zip 目标文件路径",
    )
    export_parser.add_argument(
        "--include-wallpaper",
        action="store_true",
        help="将本机 file:// 壁纸复制到归档 wallpapers/ 并改写为相对路径",
    )


def _add_import_subparser(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    fmt_parent: argparse.ArgumentParser,
) -> None:
    """Register the ``import`` subcommand."""
    import_parser = subparsers.add_parser(
        "import",
        parents=[fmt_parent],
        help="只读安全预检并原子导入本地 .utheme.zip 主题包",
    )
    import_parser.add_argument(
        "archive_path",
        metavar="<archive_path>",
        help="待导入的 .utheme.zip 归档文件路径",
    )
    import_parser.add_argument(
        "--id",
        dest="target_id",
        default=None,
        metavar="NEW_ID",
        help="以指定的新方案 ID 重命名导入",
    )
    import_parser.add_argument(
        "--overwrite",
        action="store_true",
        help="允许覆盖已存在的同名非锁定自定义方案",
    )
    import_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="仅执行只读安全与依赖预检并输出报告，不执行任何写入",
    )


def _resolve_format(args: argparse.Namespace) -> OutputFormat:
    """Pick the active output format from top-level or subcommand flags."""
    raw = getattr(args, "sub_output_format", None) or args.output_format
    return OutputFormat(raw)


def main(
    argv: Sequence[str] | None = None,
    service_factory: ServiceFactory = ThemeCraftService.create_default,
) -> int:
    """Run the Theme Craft CLI and return a process exit code.

    Args:
        argv: Command-line arguments excluding ``prog``; ``None`` uses
            ``sys.argv[1:]``.
        service_factory: Factory building :class:`ThemeCraftService`
            (overridden in unit tests).

    Returns:
        Documented process exit status (0..5).
    """
    parser = build_parser()
    arg_list = list(argv) if argv is not None else None
    try:
        args = parser.parse_args(arg_list)
    except SystemExit as exc:
        if isinstance(exc.code, int):
            return exc.code
        return EXIT_OK if exc.code is None else EXIT_USAGE_ERROR

    fmt = _resolve_format(args)
    command = str(args.command)
    try:
        if command == "gui":
            return handle_gui(service_factory)
        service = service_factory()
        output = _HANDLERS[command](args, service)
    except ThemeCraftError as error:
        emit_error(error, fmt, command=command)
        return exit_code_for_error(error)

    emit_success(output, fmt)
    return output.exit_code
