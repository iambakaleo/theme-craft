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
    handle_crash_log,
    handle_delete,
    handle_desktop,
    handle_export,
    handle_extensions,
    handle_gui,
    handle_import,
    handle_list,
    handle_rollback,
    handle_save,
    handle_status,
    handle_store,
    handle_tweak,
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
    "store": handle_store,
    "desktop": handle_desktop,
    "crash-log": handle_crash_log,
    "tweak": handle_tweak,
    "extensions": handle_extensions,
}


def _parse_components(text: str) -> frozenset[ThemeComponent]:
    """Convert ``--only`` text into a component set for argparse."""
    try:
        return ThemeComponent.parse_list(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def _build_format_parent(
    dest: str = "sub_output_format",
) -> argparse.ArgumentParser:
    """Allow ``--format`` to appear after top-level or nested subcommands."""
    parent = argparse.ArgumentParser(add_help=False)
    parent.add_argument(
        "--format",
        dest=dest,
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
    _add_store_subparser(subparsers, fmt_parent)
    _add_desktop_subparser(subparsers, fmt_parent)
    _add_crash_log_subparser(subparsers, fmt_parent)
    _add_tweak_subparser(subparsers, fmt_parent)
    _add_extensions_subparser(subparsers, fmt_parent)

    subparsers.add_parser(
        "rollback",
        parents=[fmt_parent],
        help="回滚上一次主题切换",
    )
    _add_gui_subparser(subparsers, fmt_parent)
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


def _add_store_subparser(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    fmt_parent: argparse.ArgumentParser,
) -> None:
    """Register the ``store`` subcommand and ``list/install/config`` verbs."""
    nested_fmt = _build_format_parent("nested_output_format")
    store_parser = subparsers.add_parser(
        "store",
        parents=[fmt_parent],
        help="浏览在线/内置主题商店、一键安全安装方案或配置 HTTP 代理",
    )
    store_sub = store_parser.add_subparsers(
        dest="store_action",
        required=True,
        metavar="<action>",
    )

    list_parser = store_sub.add_parser(
        "list",
        parents=[nested_fmt],
        help="列出并筛选主题商店目录中的精选方案",
    )
    list_parser.add_argument(
        "--query",
        default="",
        metavar="TEXT",
        help="按关键词（名称、描述、作者或标签）搜索",
    )
    list_parser.add_argument(
        "--tag",
        default=None,
        metavar="TAG",
        help="按风格标签过滤（如 macos、windows、dark、light）",
    )

    install_parser = store_sub.add_parser(
        "install",
        parents=[nested_fmt],
        help="下载、校验 SHA-256、安全预检并原子安装商店主题方案",
    )
    install_parser.add_argument(
        "theme_id",
        metavar="<theme_id>",
        help="待安装的商店方案 ID（如 macos-glass、win11-fluent、geek-dark）",
    )
    install_parser.add_argument(
        "--id",
        dest="target_id",
        default=None,
        metavar="NEW_ID",
        help="以指定的新方案 ID 重命名安装",
    )
    install_parser.add_argument(
        "--overwrite",
        action="store_true",
        help="允许覆盖本机已存在的同名非锁定方案",
    )
    install_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="仅下载校验并执行只读安全预检，不写入本地档案库并自动清理临时包",
    )

    config_parser = store_sub.add_parser(
        "config",
        parents=[nested_fmt],
        help="查看或更新主题商店来源（builtin/remote）及 HTTP 代理设置",
    )
    config_parser.add_argument(
        "--source",
        choices=("builtin", "remote"),
        default=None,
        help="切换商店目录来源：builtin（内置精选）或 remote（远程 HTTPS）",
    )
    config_parser.add_argument(
        "--catalog-url",
        dest="catalog_url",
        default=None,
        metavar="URL",
        help="自定义远程目录 index.json 的 https:// 地址",
    )
    proxy_group = config_parser.add_mutually_exclusive_group()
    proxy_group.add_argument(
        "--proxy",
        dest="proxy_url",
        default=None,
        metavar="URL",
        help="可选 HTTP/HTTPS 代理地址（如 http://127.0.0.1:7890）",
    )
    proxy_group.add_argument(
        "--clear-proxy",
        dest="clear_proxy",
        action="store_true",
        help="清除已配置的独立 HTTP 代理，恢复使用系统默认网络环境",
    )


def _add_gui_subparser(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    fmt_parent: argparse.ArgumentParser,
) -> None:
    """Register the ``gui`` subcommand supporting safe mode and file open."""
    gui_parser = subparsers.add_parser(
        "gui",
        parents=[fmt_parent],
        help="启动 GTK 4 / Libadwaita 图形界面（支持安全模式与主题包预检）",
    )
    gui_parser.add_argument(
        "--safe-mode",
        dest="safe_mode",
        action="store_true",
        help="直接拉起独立的安全模式急救窗口（跳过商店与代理初始化）",
    )
    gui_parser.add_argument(
        "archive_path",
        nargs="?",
        default=None,
        metavar="[archive_path]",
        help="启动后自动执行只读安全预检的 .utheme.zip 归档包路径",
    )


def _add_desktop_subparser(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    fmt_parent: argparse.ArgumentParser,
) -> None:
    """Register ``desktop status|install|uninstall`` user-level commands."""
    nested_fmt = _build_format_parent("nested_output_format")
    desktop_parser = subparsers.add_parser(
        "desktop",
        parents=[fmt_parent],
        help="管理纯用户态桌面快捷方式、图标与 .utheme.zip 双击文件关联",
    )
    desktop_parser.add_argument(
        "--dry-run",
        dest="desktop_dry_run",
        action="store_true",
        help="仅预演目标路径，不写入或删除任何文件",
    )
    desktop_parser.add_argument(
        "--no-update-db",
        dest="desktop_no_update_db",
        action="store_true",
        help="跳过刷新 update-mime-database 与 update-desktop-database",
    )
    desktop_sub = desktop_parser.add_subparsers(
        dest="desktop_action",
        required=True,
        metavar="<action>",
    )

    desktop_sub.add_parser(
        "status",
        parents=[nested_fmt],
        help="查看当前 XDG_DATA_HOME 下的桌面快捷方式与 MIME 关联状态",
    )

    install_parser = desktop_sub.add_parser(
        "install",
        parents=[nested_fmt],
        help="在 XDG_DATA_HOME 注册桌面图标、启动器与 .utheme.zip 双击关联",
    )
    install_parser.add_argument(
        "--exec-path",
        dest="exec_path",
        default=None,
        metavar="PATH",
        help="覆写写入 .desktop 文件的 theme-craft 可执行文件路径",
    )
    install_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="仅预演待写入的文件路径，不修改磁盘或数据库",
    )
    install_parser.add_argument(
        "--no-update-db",
        dest="no_update_db",
        action="store_true",
        help="写入文件后跳过刷新 MIME 与桌面应用程序缓存库",
    )

    uninstall_parser = desktop_sub.add_parser(
        "uninstall",
        parents=[nested_fmt],
        help="从 XDG_DATA_HOME 卸载桌面图标、启动器与 .utheme.zip 关联",
    )
    uninstall_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="仅预演待清理的文件路径，不修改磁盘或数据库",
    )
    uninstall_parser.add_argument(
        "--no-update-db",
        dest="no_update_db",
        action="store_true",
        help="卸载文件后跳过刷新 MIME 与桌面应用程序缓存库",
    )


def _add_crash_log_subparser(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    fmt_parent: argparse.ArgumentParser,
) -> None:
    """Register ``crash-log status|enable|disable|clear`` commands."""
    nested_fmt = _build_format_parent("nested_output_format")
    crash_parser = subparsers.add_parser(
        "crash-log",
        parents=[fmt_parent],
        help="查看、开启、关闭或清空本地脱敏崩溃日志",
    )
    crash_sub = crash_parser.add_subparsers(
        dest="crash_log_action",
        required=True,
        metavar="<action>",
    )
    crash_sub.add_parser(
        "status",
        parents=[nested_fmt],
        help="查看当前脱敏崩溃日志开关状态与已保留日志文件列表",
    )
    crash_sub.add_parser(
        "enable",
        parents=[nested_fmt],
        help="开启本地脱敏崩溃日志记录（最多保留最近 5 份）",
    )
    crash_sub.add_parser(
        "disable",
        parents=[nested_fmt],
        help="关闭本地脱敏崩溃日志记录（默认关闭，零磁盘写入）",
    )
    crash_sub.add_parser(
        "clear",
        parents=[nested_fmt],
        help="彻底清空所有已记录的本地崩溃日志文件",
    )


def _add_tweak_subparser(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    fmt_parent: argparse.ArgumentParser,
) -> None:
    """Register ``tweak status|preset|set|commit|save-as|discard``."""
    nested_fmt = _build_format_parent("nested_output_format")
    tweak_parser = subparsers.add_parser(
        "tweak",
        parents=[fmt_parent],
        help="仿 TranslucentTB 实时分层视觉与 Dock 手感微调（零原方案污染）",
    )
    tweak_parser.add_argument(
        "--dry-run",
        dest="tweak_dry_run",
        action="store_true",
        help="仅计算并输出原子 dconf 批量计划，不执行任何写入",
    )
    tweak_sub = tweak_parser.add_subparsers(
        dest="tweak_action",
        required=True,
        metavar="<action>",
    )
    tweak_sub.add_parser(
        "status",
        parents=[nested_fmt],
        help="查看当前微调覆盖层状态、未保存键值与扩展可用性",
    )

    preset_parser = tweak_sub.add_parser(
        "preset",
        parents=[nested_fmt],
        help="一键应用 TranslucentTB 风格预设或 Dock 手感预设",
    )
    preset_parser.add_argument(
        "preset_name",
        metavar="<name>",
        help="预设名称（native、clear、acrylic、dynamic 等）",
    )
    preset_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="仅预演预设产生的原子批量写入，不修改桌面或磁盘",
    )

    set_parser = tweak_sub.add_parser(
        "set",
        parents=[nested_fmt],
        help="按 dconf 目录分组原子下发一项或多项微调键值（<key>=<val>）",
    )
    set_parser.add_argument(
        "assignments",
        nargs="+",
        metavar="<key>=<val>",
        help="白名单微调键值（如 dock.background-opacity=0.35）",
    )
    set_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="仅预演微调批量写入，不修改桌面或磁盘",
    )

    tweak_sub.add_parser(
        "commit",
        parents=[nested_fmt],
        help="将未保存的微调合入当前激活方案并清空覆盖层（锁定方案拒绝）",
    )

    save_as_parser = tweak_sub.add_parser(
        "save-as",
        parents=[nested_fmt],
        help="以当前基线 + 微调创建全新自定义方案并设为激活",
    )
    save_as_parser.add_argument("profile_id", metavar="<id>", help="新方案 ID")
    save_as_parser.add_argument(
        "--name",
        default=None,
        help="新方案显示名称（默认使用方案 ID）",
    )
    save_as_parser.add_argument(
        "--description",
        default="",
        help="可选方案描述文本",
    )

    discard_parser = tweak_sub.add_parser(
        "discard",
        parents=[nested_fmt],
        help="按记录的基线值批量原子还原桌面并清空微调覆盖层",
    )
    discard_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="仅预演待还原的基线键值，不修改桌面或磁盘",
    )


def _add_extensions_subparser(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    fmt_parent: argparse.ArgumentParser,
) -> None:
    """Register ``extensions status|plan|install|enable|disable|clean``."""
    nested_fmt = _build_format_parent("nested_output_format")
    ext_parser = subparsers.add_parser(
        "extensions",
        parents=[fmt_parent],
        help="管理 12 项白名单托管扩展生命周期、所有权账本与 Wayland 队列",
    )
    ext_parser.add_argument(
        "--yes",
        dest="ext_yes",
        action="store_true",
        help="跳过联网下载或清除操作前的二次交互确认",
    )
    ext_parser.add_argument(
        "--dry-run",
        dest="ext_dry_run",
        action="store_true",
        help="仅预演部署或清理动作，不发起下载或系统修改",
    )
    ext_sub = ext_parser.add_subparsers(
        dest="extensions_action",
        required=True,
        metavar="<action>",
    )
    ext_sub.add_parser(
        "status",
        parents=[nested_fmt],
        help="查看托管扩展互斥槽位、来源所有权、启停状态与待重登队列",
    )

    plan_parser = ext_sub.add_parser(
        "plan",
        parents=[nested_fmt],
        help="生成指定主题方案的四类扩展部署前声明清单（零网络请求）",
    )
    plan_parser.add_argument("profile_id", metavar="<profile_id>")

    install_parser = ext_sub.add_parser(
        "install",
        parents=[nested_fmt],
        help="从 extensions.gnome.org 安全下载校验并安装白名单托管扩展",
    )
    install_parser.add_argument("uuids", nargs="+", metavar="<uuid>")
    install_parser.add_argument("--yes", action="store_true")
    install_parser.add_argument("--dry-run", action="store_true")

    for verb, desc in (
        ("enable", "启用已安装的白名单托管扩展（自动停用同槽位互斥扩展）"),
        (
            "disable",
            "停用白名单托管扩展（失败时自动压制 disabled-extensions）",
        ),
    ):
        toggle_p = ext_sub.add_parser(verb, parents=[nested_fmt], help=desc)
        toggle_p.add_argument("uuid", metavar="<uuid>")
        toggle_p.add_argument("--yes", action="store_true")
        toggle_p.add_argument("--dry-run", action="store_true")

    clean_parser = ext_sub.add_parser(
        "clean",
        parents=[nested_fmt],
        help="安全清除托管扩展（本工具安装则卸载，系统/用户扩展仅停用重置）",
    )
    clean_parser.add_argument("uuid", metavar="<uuid>")
    clean_parser.add_argument("--yes", action="store_true")
    clean_parser.add_argument("--dry-run", action="store_true")

    ext_sub.add_parser(
        "reconcile",
        parents=[nested_fmt],
        help="对注销重登后已被 GNOME Shell 识别的队列扩展完成启用",
    )


def _resolve_format(args: argparse.Namespace) -> OutputFormat:
    """Pick the active output format from top-level or subcommand flags."""
    raw = (
        getattr(args, "nested_output_format", None)
        or getattr(args, "sub_output_format", None)
        or args.output_format
    )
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
            return handle_gui(args, service_factory)
        service = service_factory()
        output = _HANDLERS[command](args, service)
    except ThemeCraftError as error:
        emit_error(error, fmt, command=command)
        return exit_code_for_error(error)

    emit_success(output, fmt)
    return output.exit_code
