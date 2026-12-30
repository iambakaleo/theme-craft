"""'Import & Security' page: protection controls, baseline and red lines."""

from __future__ import annotations

from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk  # noqa: E402

from theme_craft.core.constants import NATIVE_PROFILE_ID  # noqa: E402
from theme_craft.core.service import ThemeCraftService  # noqa: E402
from theme_craft.models import (  # noqa: E402
    ImportInspectionReport,
    NativeBaseline,
    SwitchOptions,
    SwitchReport,
)
from theme_craft.ui.context import UiContext  # noqa: E402
from theme_craft.ui.dialogs import (  # noqa: E402
    choose_import_archive_path,
    present_confirm_dialog,
    present_import_preflight_dialog,
)
from theme_craft.ui.presenters import build_import_security_view  # noqa: E402


class _ImportSecurityPageController:
    """Manage safety switches, baseline backup and emergency restore."""

    def __init__(
        self,
        service: ThemeCraftService | None,
        ctx: UiContext | None,
    ) -> None:
        """Build the ``Adw.PreferencesPage`` sections."""
        self._service = service
        self._ctx = ctx
        self.page = Adw.PreferencesPage()

        initial_guard = ctx.auto_rollback_enabled if ctx is not None else True
        self._rollback_switch = Adw.SwitchRow(
            title="15 秒自动回滚保护",
            subtitle="切换到非原生主题后弹出 15 秒确认框，超时未确认自动回滚",
            active=initial_guard,
        )
        self._baseline_row = Adw.ActionRow(title="Ubuntu 原生桌面基线")
        self._baseline_row.set_use_markup(False)
        self._baseline_btn = Gtk.Button(
            label="备份原生基线",
            valign=Gtk.Align.CENTER,
        )
        self._emergency_btn = Gtk.Button(
            label="紧急恢复 Ubuntu 原生",
            valign=Gtk.Align.CENTER,
        )
        self._emergency_btn.add_css_class("destructive-action")
        self._import_btn = Gtk.Button(
            label="选择归档包…",
            valign=Gtk.Align.CENTER,
        )

        self._assemble()
        if self._ctx is not None:
            self._ctx.register_refresh(self.refresh)
            self._ctx.runner.subscribe_busy(self._on_busy_changed)
        self.refresh()

    def _assemble(self) -> None:
        """Construct protection, phase-two placeholder and red-line groups."""
        view = build_import_security_view(self._service)

        guard_group = Adw.PreferencesGroup(
            title="安全保护与紧急恢复",
            description="保护当前桌面会话，随时可无损退回 Ubuntu 原生状态。",
        )
        self._rollback_switch.connect(
            "notify::active", self._on_guard_switch_toggled
        )
        guard_group.add(self._rollback_switch)

        self._baseline_btn.connect("clicked", self._on_backup_clicked)
        self._baseline_row.add_suffix(self._baseline_btn)
        guard_group.add(self._baseline_row)

        emergency_row = Adw.ActionRow(
            title="紧急恢复 Ubuntu 原生",
            subtitle="一键将外观、布局、受管 GTK4 与托管扩展还原至原生基线",
        )
        emergency_row.set_use_markup(False)
        self._emergency_btn.connect("clicked", self._on_emergency_clicked)
        emergency_row.add_suffix(self._emergency_btn)
        guard_group.add(emergency_row)
        self.page.add(guard_group)

        self.page.add(self._build_import_group())
        self.page.add(self._build_red_lines_group(view.red_lines))
        self.page.add(self._build_extensions_group(view.managed_extensions))

    def _build_import_group(self) -> Adw.PreferencesGroup:
        """Build the active ``.utheme.zip`` import and proxy settings group."""
        group = Adw.PreferencesGroup(
            title="本地主题包导入与网络代理",
            description="先执行只读安全扫描与扩展兼容性预检，通过后再原子导入。",
        )
        import_row = Adw.ActionRow(
            title="导入本地主题包（.utheme.zip）",
            subtitle="支持防路径穿越、防压缩炸弹、禁脚本扫描与重命名导入",
        )
        import_row.set_use_markup(False)
        self._import_btn.connect("clicked", self._on_import_clicked)
        import_row.add_suffix(self._import_btn)
        group.add(import_row)

        proxy_row = Adw.ActionRow(
            title="在线主题商店网络与代理设置",
            subtitle="仅用于主题商店 HTTPS 下载，绝不修改系统全局网络代理",
        )
        proxy_row.set_use_markup(False)
        proxy_badge = Gtk.Label(
            label="商店阶段开放",
            valign=Gtk.Align.CENTER,
        )
        proxy_badge.add_css_class("caption")
        proxy_badge.add_css_class("dim-label")
        proxy_row.add_suffix(proxy_badge)
        group.add(proxy_row)
        return group

    @staticmethod
    def _build_red_lines_group(
        red_lines: tuple[str, ...],
    ) -> Adw.PreferencesGroup:
        """Build the read-only safety commitments group."""
        group = Adw.PreferencesGroup(
            title="核心安全红线",
            description="以下边界由核心层与系统适配器双重强制执行：",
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
        group = Adw.PreferencesGroup(title="托管扩展边界")
        expander = Adw.ExpanderRow(
            title="查看托管扩展白名单池（共 12 项）",
            subtitle="池外日常扩展（桌面图标、系统托盘、输入增强等）永不触碰",
        )
        for label in extensions:
            row = Adw.ActionRow(title=label)
            row.set_use_markup(False)
            expander.add_row(row)
        group.add(expander)
        return group

    def refresh(self) -> None:
        """Refresh baseline availability and button sensitivity."""
        view = build_import_security_view(self._service)
        if view.has_baseline:
            self._baseline_row.set_subtitle(
                "已锁定原生基线（ubuntu-native）；重新捕获会自动轮换备份旧基线"
            )
            self._baseline_btn.set_label("重新捕获基线")
        else:
            self._baseline_row.set_subtitle(
                "尚未备份原生基线，建议首次切换主题前立即备份锁定"
            )
            self._baseline_btn.set_label("备份原生基线")
        is_busy = self._ctx.runner.is_busy if self._ctx is not None else False
        self._sync_sensitivity(is_busy)

    def _on_guard_switch_toggled(
        self, switch_row: Adw.SwitchRow, _pspec: object
    ) -> None:
        """Sync the 15-second guard preference with the shared UI context."""
        if self._ctx is None:
            return
        enabled = switch_row.get_active()
        self._ctx.auto_rollback_enabled = enabled
        state_text = "已开启" if enabled else "已关闭"
        self._ctx.show_toast(f"{state_text} 15 秒自动回滚保护")

    def _on_backup_clicked(self, _button: Gtk.Button) -> None:
        """Capture native baseline, prompting first if one already exists."""
        if self._ctx is None:
            return
        if self._ctx.service.has_native_baseline():
            present_confirm_dialog(
                self._ctx.parent_widget,
                heading="确认覆盖并重新捕获原生基线？",
                body=(
                    "当前已存在锁定的 Ubuntu 原生基线。继续操作将以当前桌面"
                    "外观覆盖基线（旧基线会自动轮换备份为 baseline.bak）。"
                ),
                confirm_label="覆盖重新捕获",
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
            verb = "已重新捕获" if force else "已备份锁定"
            self._ctx.show_toast(
                f"{verb} Ubuntu 原生桌面基线（{baseline.captured_at}）"
            )

        self._ctx.run_task(
            "正在捕获并锁定 Ubuntu 原生基线",
            _work,
            on_done=_done,
        )

    def _on_emergency_clicked(self, _button: Gtk.Button) -> None:
        """Confirm and immediately switch back to ``ubuntu-native``."""
        if self._ctx is None:
            return
        present_confirm_dialog(
            self._ctx.parent_widget,
            heading="确认紧急恢复至 Ubuntu 原生？",
            body=(
                "将立即事务式切回锁定的 ubuntu-native 原生方案，"
                "还原全部受管外观键、托管扩展与 GTK4 配置。"
            ),
            confirm_label="立即恢复原生",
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
                f"已紧急恢复至 Ubuntu 原生桌面（共执行 {steps} 步）"
            )

        self._ctx.run_task(
            "正在紧急恢复至 Ubuntu 原生外观",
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
            f"正在安全预检「{archive_path.name}」",
            _work,
            on_done=_done,
        )

    def _on_busy_changed(self, is_busy: bool, _label: str) -> None:
        """Disable action controls while a background operation runs."""
        self._sync_sensitivity(is_busy)

    def _sync_sensitivity(self, is_busy: bool) -> None:
        """Update sensitivity of buttons according to service availability."""
        has_service = self._ctx is not None and self._service is not None
        allowed = has_service and not is_busy
        self._rollback_switch.set_sensitive(allowed)
        self._baseline_btn.set_sensitive(allowed)
        self._emergency_btn.set_sensitive(allowed)
        self._import_btn.set_sensitive(allowed)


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
