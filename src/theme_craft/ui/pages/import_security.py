"""'Import & Security' page: protection, local import, store & HTTP proxy."""

from __future__ import annotations

from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk  # noqa: E402

from theme_craft.core.constants import NATIVE_PROFILE_ID  # noqa: E402
from theme_craft.core.service import ThemeCraftService  # noqa: E402
from theme_craft.errors import ThemeCraftError  # noqa: E402
from theme_craft.models import (  # noqa: E402
    DesktopIntegrationReport,
    ImportInspectionReport,
    NativeBaseline,
    StoreSource,
    SwitchOptions,
    SwitchReport,
)
from theme_craft.ui.context import UiContext  # noqa: E402
from theme_craft.ui.dialogs import (  # noqa: E402
    choose_import_archive_path,
    present_confirm_dialog,
    present_import_preflight_dialog,
)
from theme_craft.ui.i18n import (  # noqa: E402
    SUPPORTED_UI_LANGUAGES,
    normalize_ui_language,
    set_ui_language,
    tr,
)
from theme_craft.ui.presenters import (  # noqa: E402
    build_desktop_integration_view,
    build_diagnostics_view,
    build_import_security_view,
    build_store_settings_view,
    validate_store_settings_form,
)


class _ImportSecurityPageController:
    """Manage safety switches, baseline, local import and store proxy form."""

    def __init__(
        self,
        service: ThemeCraftService | None,
        ctx: UiContext | None,
    ) -> None:
        """Build the ``Adw.PreferencesPage`` sections."""
        self._service = service
        self._ctx = ctx
        self._syncing_settings = False
        self.page = Adw.PreferencesPage()

        initial_guard = ctx.auto_rollback_enabled if ctx is not None else True
        self._language_row = Adw.ComboRow(
            title=tr("界面语言 / Interface Language"),
            subtitle=tr("即时切换图形界面显示语言，重启后自动记住选择"),
            model=Gtk.StringList.new(
                ["跟随系统 (Auto)", "简体中文", "English"]
            ),
        )
        self._rollback_switch = Adw.SwitchRow(
            title=tr("15 秒自动回滚保护"),
            subtitle=tr(
                "切换到非原生主题后弹出 15 秒确认框，超时未确认自动回滚"
            ),
            active=initial_guard,
        )
        self._baseline_row = Adw.ActionRow(title=tr("Ubuntu 原生桌面基线"))
        self._baseline_row.set_use_markup(False)
        self._baseline_btn = Gtk.Button(
            label=tr("备份原生基线"),
            valign=Gtk.Align.CENTER,
        )
        self._emergency_btn = Gtk.Button(
            label=tr("紧急恢复 Ubuntu 原生"),
            valign=Gtk.Align.CENTER,
        )
        self._emergency_btn.add_css_class("destructive-action")
        self._import_btn = Gtk.Button(
            label=tr("选择归档包…"),
            valign=Gtk.Align.CENTER,
        )

        self._source_row = Adw.ComboRow(
            title=tr("主题商店目录来源"),
            subtitle=tr(
                "内置精选目录支持离线浏览安装；远程目录仅允许 https://"
            ),
            model=Gtk.StringList.new(
                [
                    tr("内置精选目录（离线可用）"),
                    tr("远程自定义 HTTPS 仓库"),
                ]
            ),
        )
        self._catalog_url_row = Adw.EntryRow(
            title=tr(
                "远程目录 URL（仅限 https://，如 https://.../index.json）"
            )
        )
        self._proxy_url_row = Adw.EntryRow(
            title=tr("HTTP 代理地址（可选，如 http://127.0.0.1:7890）")
        )
        self._proxy_url_row.set_tooltip_text(
            tr("示例：http://127.0.0.1:7890；留空则使用系统默认网络环境")
        )
        self._store_status_row = Adw.ActionRow(
            title=tr("商店与代理当前状态"),
        )
        self._store_status_row.set_use_markup(False)
        self._clear_proxy_btn = Gtk.Button(
            label=tr("清除代理"),
            valign=Gtk.Align.CENTER,
        )
        self._save_settings_btn = Gtk.Button(
            label=tr("保存设置"),
            valign=Gtk.Align.CENTER,
        )
        self._save_settings_btn.add_css_class("suggested-action")

        self._desktop_row = Adw.ActionRow(
            title=tr("用户态桌面快捷方式与 .utheme.zip 双击关联"),
        )
        self._desktop_row.set_use_markup(False)
        self._desktop_install_btn = Gtk.Button(
            label=tr("一键注册"),
            valign=Gtk.Align.CENTER,
        )
        self._desktop_uninstall_btn = Gtk.Button(
            label=tr("卸载关联"),
            valign=Gtk.Align.CENTER,
        )

        self._crash_switch = Adw.SwitchRow(
            title=tr("记录本地脱敏崩溃日志（默认关闭）"),
            subtitle=tr(
                "开启后最多保留最近 5 份异常堆栈，"
                "自动脱敏代理密码与用户主目录路径"
            ),
        )
        self._crash_logs_row = Adw.ActionRow(title=tr("本地崩溃日志文件"))
        self._crash_logs_row.set_use_markup(False)
        self._clear_logs_btn = Gtk.Button(
            label=tr("清空崩溃日志"),
            valign=Gtk.Align.CENTER,
        )

        self._assemble()
        if self._ctx is not None:
            self._ctx.register_refresh(self.refresh)
            self._ctx.register_page_busy(self._on_busy_changed)
        self._load_settings_into_form()
        self.refresh()

    def _assemble(self) -> None:
        """Construct protection, import, store/proxy and red-line groups."""
        view = build_import_security_view(self._service)

        self.page.add(self._build_language_group())

        guard_group = Adw.PreferencesGroup(
            title=tr("安全保护与紧急恢复"),
            description=tr(
                "保护当前桌面会话，随时可无损退回 Ubuntu 原生状态。"
            ),
        )
        self._rollback_switch.connect(
            "notify::active", self._on_guard_switch_toggled
        )
        guard_group.add(self._rollback_switch)

        self._baseline_btn.connect("clicked", self._on_backup_clicked)
        self._baseline_row.add_suffix(self._baseline_btn)
        guard_group.add(self._baseline_row)

        emergency_row = Adw.ActionRow(
            title=tr("紧急恢复 Ubuntu 原生"),
            subtitle=tr(
                "一键将外观、布局、受管 GTK4 与托管扩展还原至原生基线"
            ),
        )
        emergency_row.set_use_markup(False)
        self._emergency_btn.connect("clicked", self._on_emergency_clicked)
        emergency_row.add_suffix(self._emergency_btn)
        guard_group.add(emergency_row)
        self.page.add(guard_group)

        self.page.add(self._build_import_group())
        self.page.add(self._build_store_network_group())
        self.page.add(self._build_diagnostics_group())
        self.page.add(self._build_red_lines_group(view.red_lines))
        self.page.add(self._build_extensions_group(view.managed_extensions))

    def _build_language_group(self) -> Adw.PreferencesGroup:
        """Build the prominent interface language preference group."""
        group = Adw.PreferencesGroup(
            title=tr("外观与语言"),
            description=tr(
                "自定义图形界面显示语言，切换后立即生效且无需重启。"
            ),
        )
        self._language_row.connect(
            "notify::selected", self._on_language_combo_changed
        )
        group.add(self._language_row)
        return group

    def _build_import_group(self) -> Adw.PreferencesGroup:
        """Build the local ``.utheme.zip`` archive preflight & import group."""
        group = Adw.PreferencesGroup(
            title=tr("本地主题包导入"),
            description=tr(
                "先执行只读安全扫描与扩展兼容性预检，通过后再原子导入。"
            ),
        )
        import_row = Adw.ActionRow(
            title=tr("导入本地主题包（.utheme.zip）"),
            subtitle=tr("支持防路径穿越、防压缩炸弹、禁脚本扫描与重命名导入"),
        )
        import_row.set_use_markup(False)
        self._import_btn.connect("clicked", self._on_import_clicked)
        import_row.add_suffix(self._import_btn)
        group.add(import_row)
        return group

    def _build_store_network_group(self) -> Adw.PreferencesGroup:
        """Build the store source and HTTP proxy configuration group."""
        group = Adw.PreferencesGroup(
            title=tr("商店来源与网络代理"),
            description=tr(
                "仅作用于 Theme Craft 主题商店 HTTPS 请求，"
                "绝不修改 Ubuntu 系统全局网络代理"
                "（如 http://127.0.0.1:7890）。"
            ),
        )
        self._source_row.connect(
            "notify::selected", self._on_source_combo_changed
        )
        self._clear_proxy_btn.connect("clicked", self._on_clear_proxy_clicked)
        self._save_settings_btn.connect(
            "clicked", self._on_save_settings_clicked
        )

        self._store_status_row.add_suffix(self._clear_proxy_btn)
        self._store_status_row.add_suffix(self._save_settings_btn)

        group.add(self._source_row)
        group.add(self._catalog_url_row)
        group.add(self._proxy_url_row)
        group.add(self._store_status_row)
        return group

    def _build_diagnostics_group(self) -> Adw.PreferencesGroup:
        """Build the desktop integration and opt-in crash log group."""
        group = Adw.PreferencesGroup(
            title=tr("诊断与崩溃日志"),
            description=tr(
                "纯用户态桌面快捷方式关联与本地脱敏异常日志开关"
                "（默认关闭零写入，全程无需管理员权限）。"
            ),
        )
        self._desktop_install_btn.connect(
            "clicked", self._on_desktop_install_clicked
        )
        self._desktop_uninstall_btn.connect(
            "clicked", self._on_desktop_uninstall_clicked
        )
        self._desktop_row.add_suffix(self._desktop_install_btn)
        self._desktop_row.add_suffix(self._desktop_uninstall_btn)
        group.add(self._desktop_row)

        self._crash_switch.connect(
            "notify::active", self._on_crash_switch_toggled
        )
        self._clear_logs_btn.connect(
            "clicked", self._on_clear_crash_logs_clicked
        )
        self._crash_logs_row.add_suffix(self._clear_logs_btn)
        group.add(self._crash_switch)
        group.add(self._crash_logs_row)
        return group

    @staticmethod
    def _build_red_lines_group(
        red_lines: tuple[str, ...],
    ) -> Adw.PreferencesGroup:
        """Build the read-only safety commitments group."""
        group = Adw.PreferencesGroup(
            title=tr("核心安全红线"),
            description=tr("以下边界由核心层与系统适配器双重强制执行："),
        )
        for line in red_lines:
            row = Adw.ActionRow(title=line)
            row.set_use_markup(False)
            group.add(row)
        return group

    @staticmethod
    def _build_extensions_group(
        extensions: tuple[str, ...],
    ) -> Adw.PreferencesGroup:
        """Build a collapsible list of the 12 whitelisted extensions."""
        group = Adw.PreferencesGroup(title=tr("托管扩展边界"))
        expander = Adw.ExpanderRow(
            title=tr("查看托管扩展白名单池（共 12 项）"),
            subtitle=tr(
                "池外日常扩展（桌面图标、系统托盘、输入增强等）永不触碰"
            ),
        )
        for label in extensions:
            row = Adw.ActionRow(title=label)
            row.set_use_markup(False)
            expander.add_row(row)
        group.add(expander)
        return group

    def _load_settings_into_form(self) -> None:
        """Populate language, store source, catalog URL and proxy entries."""
        settings_vm = build_store_settings_view(self._service)
        saved_lang = (
            normalize_ui_language(self._service.get_settings().ui_language)
            if self._service is not None
            else "auto"
        )
        lang_index = SUPPORTED_UI_LANGUAGES.index(saved_lang)
        self._syncing_settings = True
        try:
            self._language_row.set_selected(lang_index)
            self._source_row.set_selected(settings_vm.source_index)
            self._catalog_url_row.set_text(settings_vm.catalog_url)
            self._proxy_url_row.set_text(settings_vm.proxy_url)
            self._store_status_row.set_subtitle(settings_vm.status_summary)
        finally:
            self._syncing_settings = False

    def refresh(self) -> None:
        """Refresh baseline availability, store status summary and buttons."""
        view = build_import_security_view(self._service)
        if view.has_baseline:
            self._baseline_row.set_subtitle(
                tr(
                    "已锁定原生基线（ubuntu-native）；"
                    "重新捕获会自动轮换备份旧基线"
                )
            )
            self._baseline_btn.set_label(tr("重新捕获基线"))
        else:
            self._baseline_row.set_subtitle(
                tr("尚未备份原生基线，建议首次切换主题前立即备份锁定")
            )
            self._baseline_btn.set_label(tr("备份原生基线"))

        settings_vm = build_store_settings_view(self._service)
        self._store_status_row.set_subtitle(settings_vm.status_summary)
        self._refresh_diagnostics_and_desktop()
        is_busy = self._ctx.runner.is_busy if self._ctx is not None else False
        self._sync_sensitivity(is_busy)

    def _refresh_diagnostics_and_desktop(self) -> None:
        """Refresh desktop integration and crash-log rows from presenters."""
        desktop_vm = build_desktop_integration_view(self._service)
        self._desktop_row.set_subtitle(desktop_vm.status_subtitle)
        self._desktop_install_btn.set_label(desktop_vm.install_label)

        diag_vm = build_diagnostics_view(self._service)
        self._syncing_settings = True
        try:
            self._crash_switch.set_active(diag_vm.crash_logging_enabled)
        finally:
            self._syncing_settings = False
        self._crash_logs_row.set_subtitle(diag_vm.status_subtitle)

    def _selected_source_mode(self) -> StoreSource:
        """Map ComboRow selection index to :class:`StoreSource`."""
        if int(self._source_row.get_selected()) == 1:
            return StoreSource.REMOTE
        return StoreSource.BUILTIN

    def _on_language_combo_changed(
        self, combo: Adw.ComboRow, _pspec: object
    ) -> None:
        """Persist new UI language and defer window rebuild to next idle."""
        if self._syncing_settings or self._ctx is None:
            return
        idx = int(combo.get_selected())
        selected = (
            SUPPORTED_UI_LANGUAGES[idx]
            if 0 <= idx < len(SUPPORTED_UI_LANGUAGES)
            else "auto"
        )
        try:
            self._ctx.service.update_settings(ui_language=selected)
        except ThemeCraftError as error:
            self._ctx.show_error(error)
            self._load_settings_into_form()
            return
        set_ui_language(selected)
        self._ctx.request_language_reload(selected)

    def _on_source_combo_changed(
        self, _row: Adw.ComboRow, _pspec: object
    ) -> None:
        """Sync URL entry sensitivity when switching builtin vs remote."""
        if self._syncing_settings:
            return
        is_busy = self._ctx.runner.is_busy if self._ctx is not None else False
        self._sync_sensitivity(is_busy)

    def _on_save_settings_clicked(self, _button: Gtk.Button) -> None:
        """Validate form fields, persist settings and refresh Theme Store."""
        if self._ctx is None:
            return
        try:
            request = validate_store_settings_form(
                self._selected_source_mode(),
                self._catalog_url_row.get_text(),
                self._proxy_url_row.get_text(),
            )
            self._ctx.service.update_settings(
                store_source=request.store_source,
                catalog_url=request.catalog_url,
                proxy_url=request.proxy_url,
            )
        except ThemeCraftError as error:
            self._ctx.show_error(error)
            return

        self._load_settings_into_form()
        self._ctx.refresh_all()
        self._ctx.show_toast(tr("已保存商店来源与网络代理设置"))

    def _on_clear_proxy_clicked(self, _button: Gtk.Button) -> None:
        """Clear persisted HTTP proxy URL and refresh Theme Store."""
        if self._ctx is None:
            return
        try:
            self._ctx.service.update_settings(clear_proxy=True)
        except ThemeCraftError as error:
            self._ctx.show_error(error)
            return

        self._proxy_url_row.set_text("")
        self._ctx.refresh_all()
        self._ctx.show_toast(tr("已清除 HTTP 代理配置，恢复使用系统默认网络"))

    def _on_guard_switch_toggled(
        self, switch_row: Adw.SwitchRow, _pspec: object
    ) -> None:
        """Sync the 15-second guard preference with the shared UI context."""
        if self._ctx is None:
            return
        enabled = switch_row.get_active()
        self._ctx.auto_rollback_enabled = enabled
        msg = (
            tr("已开启 15 秒自动回滚保护")
            if enabled
            else tr("已关闭 15 秒自动回滚保护")
        )
        self._ctx.show_toast(msg)

    def _on_backup_clicked(self, _button: Gtk.Button) -> None:
        """Capture native baseline, prompting first if one already exists."""
        if self._ctx is None:
            return
        if self._ctx.service.has_native_baseline():
            present_confirm_dialog(
                self._ctx.parent_widget,
                heading=tr("确认覆盖并重新捕获原生基线？"),
                body=tr(
                    "当前已存在锁定的 Ubuntu 原生基线。继续操作将以当前桌面"
                    "外观覆盖基线（旧基线会自动轮换备份为 baseline.bak）。"
                ),
                confirm_label=tr("覆盖重新捕获"),
                destructive=True,
                on_confirm=lambda: self._dispatch_backup(force=True),
            )
            return
        self._dispatch_backup(force=False)

    def _dispatch_backup(self, *, force: bool) -> None:
        """Run ``service.backup_native`` on the background worker."""
        if self._ctx is None:
            return

        def _work() -> NativeBaseline:
            return self._ctx.service.backup_native(force=force)

        def _done(baseline: NativeBaseline) -> None:
            msg = (
                tr(
                    "已重新捕获 Ubuntu 原生桌面基线（{captured_at}）",
                    captured_at=baseline.captured_at,
                )
                if force
                else tr(
                    "已备份锁定 Ubuntu 原生桌面基线（{captured_at}）",
                    captured_at=baseline.captured_at,
                )
            )
            self._ctx.show_toast(msg)

        self._ctx.run_task(
            tr("正在捕获并锁定 Ubuntu 原生基线"),
            _work,
            on_done=_done,
        )

    def _on_emergency_clicked(self, _button: Gtk.Button) -> None:
        """Confirm and immediately switch back to ``ubuntu-native``."""
        if self._ctx is None:
            return
        present_confirm_dialog(
            self._ctx.parent_widget,
            heading=tr("确认紧急恢复至 Ubuntu 原生？"),
            body=tr(
                "将立即事务式切回锁定的 ubuntu-native 原生方案，"
                "还原全部受管外观键、托管扩展与 GTK4 配置。"
            ),
            confirm_label=tr("立即恢复原生"),
            destructive=True,
            on_confirm=self._dispatch_emergency_restore,
        )

    def _dispatch_emergency_restore(self) -> None:
        """Run ``apply_profile('ubuntu-native')`` on the background worker."""
        if self._ctx is None:
            return

        def _work() -> SwitchReport:
            return self._ctx.service.apply_profile(
                NATIVE_PROFILE_ID, SwitchOptions()
            )

        def _done(report: SwitchReport) -> None:
            steps = report.executed_actions
            self._ctx.show_toast(
                tr(
                    "已紧急恢复至 Ubuntu 原生桌面（共执行 {steps} 步）",
                    steps=steps,
                )
            )

        self._ctx.run_task(
            tr("正在紧急恢复至 Ubuntu 原生外观"),
            _work,
            on_done=_done,
        )

    def _on_import_clicked(self, _button: Gtk.Button) -> None:
        """Select a ``.utheme.zip`` file and run read-only preflight."""
        if self._ctx is None:
            return
        choose_import_archive_path(self._ctx, self._dispatch_preflight)

    def _dispatch_preflight(self, archive_path: Path) -> None:
        """Run ``service.inspect_package`` in background and show report."""
        if self._ctx is None:
            return
        ctx = self._ctx

        def _work() -> ImportInspectionReport:
            return ctx.service.inspect_package(archive_path)

        def _done(report: ImportInspectionReport) -> None:
            present_import_preflight_dialog(ctx, report)

        ctx.run_task(
            tr("正在安全预检「{name}」", name=archive_path.name),
            _work,
            on_done=_done,
        )

    def _on_busy_changed(self, is_busy: bool, _label: str) -> None:
        """Disable action controls while a background operation runs."""
        self._sync_sensitivity(is_busy)

    def _on_crash_switch_toggled(
        self, switch_row: Adw.SwitchRow, _pspec: object
    ) -> None:
        """Persist ``crash_logging_enabled`` to ``settings.json`` at once."""
        if self._syncing_settings or self._ctx is None:
            return
        enabled = switch_row.get_active()
        try:
            self._ctx.service.update_settings(crash_logging_enabled=enabled)
        except ThemeCraftError as error:
            self._ctx.show_error(error)
            self.refresh()
            return
        self._ctx.refresh_all()
        msg = (
            tr("已开启本地脱敏崩溃日志记录")
            if enabled
            else tr("已关闭本地脱敏崩溃日志记录")
        )
        self._ctx.show_toast(msg)

    def _on_clear_crash_logs_clicked(self, _button: Gtk.Button) -> None:
        """Delete all retained local crash log files."""
        if self._ctx is None:
            return
        removed = self._ctx.service.clear_crash_logs()
        self._ctx.refresh_all()
        self._ctx.show_toast(
            tr(
                "已清空本地脱敏崩溃日志（共清理 {count} 份）",
                count=removed,
            )
        )

    def _on_desktop_install_clicked(self, _button: Gtk.Button) -> None:
        """Register user-level shortcut, SVG icon and MIME association."""
        if self._ctx is None:
            return
        ctx = self._ctx

        def _work() -> DesktopIntegrationReport:
            return ctx.service.install_desktop_integration()

        def _done(_report: DesktopIntegrationReport) -> None:
            ctx.show_toast(
                tr("已注册用户态桌面快捷方式与 .utheme.zip 双击关联")
            )

        ctx.run_task(tr("正在注册用户态桌面集成"), _work, on_done=_done)

    def _on_desktop_uninstall_clicked(self, _button: Gtk.Button) -> None:
        """Remove user-level shortcut, SVG icon and MIME association."""
        if self._ctx is None:
            return
        ctx = self._ctx

        def _work() -> DesktopIntegrationReport:
            return ctx.service.uninstall_desktop_integration()

        def _done(_report: DesktopIntegrationReport) -> None:
            ctx.show_toast(
                tr("已卸载用户态桌面快捷方式与 .utheme.zip 文件关联")
            )

        ctx.run_task(tr("正在卸载用户态桌面集成"), _work, on_done=_done)

    def _sync_sensitivity(self, is_busy: bool) -> None:
        """Update sensitivity of buttons according to service availability."""
        has_service = self._ctx is not None and self._service is not None
        allowed = has_service and not is_busy
        desktop_vm = build_desktop_integration_view(self._service)
        diag_vm = build_diagnostics_view(self._service)
        self._language_row.set_sensitive(allowed)
        self._rollback_switch.set_sensitive(allowed)
        self._baseline_btn.set_sensitive(allowed)
        self._emergency_btn.set_sensitive(allowed)
        self._import_btn.set_sensitive(allowed)
        self._source_row.set_sensitive(allowed)
        self._catalog_url_row.set_sensitive(allowed)
        self._proxy_url_row.set_sensitive(allowed)
        self._clear_proxy_btn.set_sensitive(allowed)
        self._save_settings_btn.set_sensitive(allowed)
        self._desktop_install_btn.set_sensitive(
            allowed and desktop_vm.can_install
        )
        self._desktop_uninstall_btn.set_sensitive(
            allowed and desktop_vm.can_uninstall
        )
        self._crash_switch.set_sensitive(allowed)
        self._clear_logs_btn.set_sensitive(allowed and diag_vm.can_clear)


def build_import_security_page(
    service: ThemeCraftService | None = None,
    ctx: UiContext | None = None,
) -> Gtk.Widget:
    """Build the 'Import & Security' ``Adw.PreferencesPage``.

    Args:
        service: Optional facade instance providing safety metadata and
            baseline operations.
        ctx: Optional shared window UI context.

    Returns:
        Root GTK widget for the import and security page.
    """
    if ctx is None and service is not None:
        host = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        standalone_ctx = UiContext(service=service, parent_widget=host)
        controller = _ImportSecurityPageController(service, standalone_ctx)
        host.append(controller.page)
        return host
    return _ImportSecurityPageController(service, ctx).page
