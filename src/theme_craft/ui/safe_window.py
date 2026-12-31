"""Minimal standalone Libadwaita Safe Mode emergency recovery window."""

from __future__ import annotations

from collections.abc import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk  # noqa: E402

from theme_craft.core.constants import NATIVE_PROFILE_ID  # noqa: E402
from theme_craft.core.service import ThemeCraftService  # noqa: E402
from theme_craft.errors import ThemeCraftError  # noqa: E402
from theme_craft.models import SwitchOptions, SwitchReport  # noqa: E402
from theme_craft.ui.context import UiContext  # noqa: E402
from theme_craft.ui.dialogs import present_confirm_dialog  # noqa: E402
from theme_craft.ui.i18n import (  # noqa: E402
    DEFAULT_UI_LANGUAGE,
    set_ui_language,
    tr,
)
from theme_craft.ui.presenters import (  # noqa: E402
    SafeModeActionViewModel,
    build_safe_mode_view,
)


class SafeModeWindow(Adw.ApplicationWindow):
    """Lightweight offline recovery window skipping store/proxy startup."""

    def __init__(
        self,
        application: Adw.Application,
        service: ThemeCraftService,
        *,
        on_continue_normal: Callable[[], None] | None = None,
    ) -> None:
        """Assemble emergency actions and crash-log controls.

        Args:
            application: Owning Libadwaita application.
            service: Core facade instance.
            on_continue_normal: Callback opening the full ``MainWindow``.
        """
        try:
            saved_lang = service.get_settings().ui_language
        except ThemeCraftError:
            saved_lang = DEFAULT_UI_LANGUAGE
        set_ui_language(saved_lang)

        super().__init__(
            application=application,
            title=tr("Theme Craft 安全模式"),
            default_width=680,
            default_height=560,
        )
        self._service = service
        self._on_continue_normal = on_continue_normal
        self._syncing = False
        self._action_rows: dict[str, Adw.ActionRow] = {}
        self._action_buttons: dict[str, Gtk.Button] = {}

        self._toast_overlay = Adw.ToastOverlay()
        self._busy_banner = Adw.Banner(revealed=False)
        self._ctx = UiContext(
            service=service,
            parent_widget=self,
            toast_overlay=self._toast_overlay,
        )
        self._ctx.register_refresh(self.refresh)
        self._ctx.runner.subscribe_busy(self._on_busy_changed)

        self._crash_switch = Adw.SwitchRow(
            title=tr("记录本地脱敏崩溃日志（默认关闭）"),
            subtitle=tr(
                "开启后最多保留最近 5 份异常堆栈，自动抹除代理密码与主目录"
            ),
        )
        self._crash_status_row = Adw.ActionRow(title=tr("本地崩溃日志状态"))
        self._crash_status_row.set_use_markup(False)
        self._clear_logs_btn = Gtk.Button(
            label=tr("清空崩溃日志"),
            valign=Gtk.Align.CENTER,
        )
        self._emergency_group = Adw.PreferencesGroup()

        self._assemble()
        self.refresh()

    @property
    def ui_context(self) -> UiContext:
        """Shared coordination context used for emergency background tasks."""
        return self._ctx

    def _assemble(self) -> None:
        """Construct ToolbarView, emergency action rows and log diagnostics."""
        vm = build_safe_mode_view(self._service)
        self._emergency_group.set_title(vm.headline)
        self._emergency_group.set_description(vm.description)

        for item in vm.actions:
            row, button = self._create_action_widgets(item)
            self._action_rows[item.action_id] = row
            self._action_buttons[item.action_id] = button
            self._emergency_group.add(row)

        diag_group = Adw.PreferencesGroup(
            title=tr("诊断与崩溃日志"),
            description=tr("崩溃日志保存在本地状态目录，默认关闭零写入。"),
        )
        self._crash_switch.connect(
            "notify::active", self._on_crash_switch_toggled
        )
        self._clear_logs_btn.connect("clicked", self._on_clear_logs_clicked)
        self._crash_status_row.add_suffix(self._clear_logs_btn)
        diag_group.add(self._crash_switch)
        diag_group.add(self._crash_status_row)

        page = Adw.PreferencesPage()
        page.add(self._emergency_group)
        page.add(diag_group)

        header = Adw.HeaderBar()
        toolbar_view = Adw.ToolbarView()
        toolbar_view.add_top_bar(header)
        toolbar_view.add_top_bar(self._busy_banner)
        toolbar_view.set_content(page)

        self._toast_overlay.set_child(toolbar_view)
        self.set_content(self._toast_overlay)

    def _create_action_widgets(
        self,
        item: SafeModeActionViewModel,
    ) -> tuple[Adw.ActionRow, Gtk.Button]:
        """Build one ``Adw.ActionRow`` + ``Gtk.Button`` for ``item``."""
        row = Adw.ActionRow(title=item.title, subtitle=item.subtitle)
        row.set_use_markup(False)
        btn = Gtk.Button(label=item.button_label, valign=Gtk.Align.CENTER)
        if item.destructive:
            btn.add_css_class("destructive-action")
        elif item.action_id == "continue-normal":
            btn.add_css_class("suggested-action")
        btn.connect(
            "clicked",
            lambda _b, action_id=item.action_id: self._handle_action(
                action_id
            ),
        )
        row.add_suffix(btn)
        return row, btn

    def refresh(self) -> None:
        """Recompute safe-mode action availability and crash-log summary."""
        vm = build_safe_mode_view(self._service)
        self._emergency_group.set_title(vm.headline)
        self._emergency_group.set_description(vm.description)
        is_busy = self._ctx.runner.is_busy

        for item in vm.actions:
            row = self._action_rows.get(item.action_id)
            btn = self._action_buttons.get(item.action_id)
            if row is not None:
                row.set_subtitle(item.subtitle)
            if btn is not None:
                btn.set_sensitive(item.enabled and not is_busy)

        self._syncing = True
        try:
            self._crash_switch.set_active(vm.diagnostics.crash_logging_enabled)
        finally:
            self._syncing = False
        self._crash_switch.set_sensitive(not is_busy)
        self._crash_status_row.set_subtitle(vm.diagnostics.status_subtitle)
        self._clear_logs_btn.set_sensitive(
            vm.diagnostics.can_clear and not is_busy
        )

    def _on_busy_changed(self, is_busy: bool, label: str) -> None:
        """Show or hide progress banner and refresh widget sensitivity."""
        if is_busy:
            self._busy_banner.set_title(tr("{label}，请稍候…", label=label))
            self._busy_banner.set_revealed(True)
        else:
            self._busy_banner.set_revealed(False)
        self.refresh()

    def _handle_action(self, action_id: str) -> None:
        """Dispatch one of the four emergency actions."""
        if action_id == "rollback":
            self._dispatch_rollback()
        elif action_id == "restore-native":
            self._dispatch_restore_native()
        elif action_id == "disable-extensions":
            self._confirm_disable_extensions()
        elif action_id == "continue-normal" and self._on_continue_normal:
            self._on_continue_normal()

    def _dispatch_rollback(self) -> None:
        """Run ``service.rollback()`` on the background worker."""

        def _done(report: SwitchReport) -> None:
            target = report.plan.profile_id
            self._ctx.show_toast(
                tr(
                    "已回滚至切换前快照（目标方案：{target}）",
                    target=target,
                ),
                timeout=5,
            )

        self._ctx.run_task(
            tr("正在回滚到切换前快照"),
            self._service.rollback,
            on_done=_done,
        )

    def _dispatch_restore_native(self) -> None:
        """Run ``service.apply_profile('ubuntu-native')`` in background."""

        def _work() -> SwitchReport:
            return self._service.apply_profile(
                NATIVE_PROFILE_ID, SwitchOptions()
            )

        def _done(report: SwitchReport) -> None:
            steps = report.executed_actions
            self._ctx.show_toast(
                tr(
                    "已恢复至 Ubuntu 原生基线（共执行 {steps} 步）",
                    steps=steps,
                ),
                timeout=5,
            )

        self._ctx.run_task(
            tr("正在恢复 Ubuntu 原生桌面基线"),
            _work,
            on_done=_done,
        )

    def _confirm_disable_extensions(self) -> None:
        """Ask for explicit confirmation before fusing all user extensions."""
        vm = build_safe_mode_view(self._service)
        item = next(
            act for act in vm.actions if act.action_id == "disable-extensions"
        )
        present_confirm_dialog(
            self,
            heading=item.confirm_heading,
            body=item.confirm_body,
            confirm_label=tr("确认熔断扩展"),
            destructive=True,
            on_confirm=self._dispatch_disable_extensions,
        )

    def _dispatch_disable_extensions(self) -> None:
        """Run ``service.disable_all_user_extensions()`` in background."""

        def _done(_ok: bool) -> None:
            self._ctx.show_toast(
                tr(
                    "已紧急熔断全部 GNOME 用户扩展"
                    "（可在扩展应用中手动重新开启）"
                ),
                timeout=6,
            )

        self._ctx.run_task(
            tr("正在紧急熔断全部 GNOME 用户扩展"),
            self._service.disable_all_user_extensions,
            on_done=_done,
        )

    def _on_crash_switch_toggled(
        self, switch_row: Adw.SwitchRow, _pspec: object
    ) -> None:
        """Persist opt-in crash logging toggle immediately."""
        if self._syncing:
            return
        enabled = switch_row.get_active()
        try:
            self._service.update_settings(crash_logging_enabled=enabled)
        except ThemeCraftError as error:
            self._ctx.show_error(error)
            self.refresh()
            return
        self.refresh()
        msg = (
            tr("已开启本地脱敏崩溃日志记录")
            if enabled
            else tr("已关闭本地脱敏崩溃日志记录")
        )
        self._ctx.show_toast(msg)

    def _on_clear_logs_clicked(self, _button: Gtk.Button) -> None:
        """Remove all retained crash log files."""
        removed = self._service.clear_crash_logs()
        self.refresh()
        self._ctx.show_toast(
            tr(
                "已清空本地脱敏崩溃日志（共清理 {count} 份）",
                count=removed,
            )
        )
