"""'My Profiles' page: interactive profile switcher, saver and deleter."""

from __future__ import annotations

from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk  # noqa: E402

from theme_craft.core.service import ThemeCraftService  # noqa: E402
from theme_craft.errors import ThemeCraftError  # noqa: E402
from theme_craft.models import (  # noqa: E402
    DeleteReport,
    ExportReport,
    SwitchReport,
    ThemeComponent,
)
from theme_craft.ui.context import UiContext  # noqa: E402
from theme_craft.ui.countdown import should_prompt_rollback  # noqa: E402
from theme_craft.ui.dialogs import (  # noqa: E402
    choose_export_archive_path,
    present_confirm_dialog,
    present_rollback_countdown_dialog,
    present_save_profile_dialog,
    prompt_missing_profile_extensions,
)
from theme_craft.ui.i18n import tr  # noqa: E402
from theme_craft.ui.presenters import (  # noqa: E402
    ProfileRowViewModel,
    build_my_profiles_view,
    build_switch_options,
    list_component_choices,
    prepare_delete_profile,
    summarize_selected_components,
)


class _MyProfilesPageController:
    """Manage widgets, component selection and actions for Tab 1."""

    def __init__(self, ctx: UiContext) -> None:
        """Assemble the toolbar, component expander and profile list."""
        self._ctx = ctx
        self._rows: tuple[ProfileRowViewModel, ...] = ()
        self._component_switches: dict[ThemeComponent, Adw.SwitchRow] = {}
        self._row_buttons: list[tuple[Gtk.Button, bool]] = []

        self.root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self._save_btn = Gtk.Button(label=tr("保存当前桌面为方案"))
        self._save_btn.add_css_class("suggested-action")
        self._refresh_btn = Gtk.Button(label=tr("刷新"))
        self._select_all_btn = Gtk.Button(
            label=tr("全选"),
            valign=Gtk.Align.CENTER,
        )
        self._select_all_btn.add_css_class("flat")
        self._scope_expander = Adw.ExpanderRow(title=tr("局部应用组件范围"))
        self._profiles_host = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            vexpand=True,
        )

        self._build_layout()
        self._ctx.register_refresh(self.refresh)
        self._ctx.register_page_busy(self._on_busy_changed)
        self.refresh()

    def _build_layout(self) -> None:
        """Construct the scrollable page content and wire static buttons."""
        self._save_btn.connect("clicked", self._on_save_clicked)
        self._refresh_btn.connect("clicked", self._on_refresh_clicked)
        self._select_all_btn.connect("clicked", self._on_select_all_clicked)

        toolbar = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=8,
            margin_top=16,
            margin_bottom=4,
            margin_start=12,
            margin_end=12,
        )
        title_label = Gtk.Label(
            label=tr("管理并事务式切换桌面外观方案"),
            hexpand=True,
            xalign=0.0,
        )
        title_label.add_css_class("dim-label")
        toolbar.append(title_label)
        toolbar.append(self._refresh_btn)
        toolbar.append(self._save_btn)

        scope_group = Adw.PreferencesGroup(title=tr("应用选项"))
        self._scope_expander.add_suffix(self._select_all_btn)
        for choice in list_component_choices():
            switch_row = Adw.SwitchRow(
                title=choice.label,
                subtitle=choice.description,
                active=True,
            )
            switch_row.connect("notify::active", self._on_component_toggled)
            self._component_switches[choice.component] = switch_row
            self._scope_expander.add_row(switch_row)
        self._update_scope_subtitle()
        scope_group.add(self._scope_expander)

        inner = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=16,
            margin_bottom=24,
            margin_start=12,
            margin_end=12,
        )
        inner.append(scope_group)
        inner.append(self._profiles_host)

        header_clamp = Adw.Clamp(maximum_size=720, child=toolbar)
        body_clamp = Adw.Clamp(maximum_size=720, child=inner)

        content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        content_box.append(header_clamp)
        content_box.append(body_clamp)

        scrolled = Gtk.ScrolledWindow(
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            vexpand=True,
            child=content_box,
        )
        self.root.append(scrolled)

    def _selected_components(self) -> list[ThemeComponent]:
        """Return currently checked :class:`ThemeComponent` items."""
        return [
            comp
            for comp, row in self._component_switches.items()
            if row.get_active()
        ]

    def _update_scope_subtitle(self) -> None:
        """Refresh the expander subtitle summarizing selected components."""
        summary = summarize_selected_components(self._selected_components())
        self._scope_expander.set_subtitle(summary)

    def _on_component_toggled(
        self, _row: Adw.SwitchRow, _pspec: object
    ) -> None:
        """Update the component scope summary whenever a switch changes."""
        self._update_scope_subtitle()

    def _on_select_all_clicked(self, _button: Gtk.Button) -> None:
        """Check every component switch row."""
        for switch_row in self._component_switches.values():
            switch_row.set_active(True)
        self._update_scope_subtitle()

    def _on_refresh_clicked(self, _button: Gtk.Button) -> None:
        """Reload profiles across all tabs and confirm via Toast."""
        self._ctx.refresh_all()
        self._ctx.show_toast(tr("已刷新主题方案列表"))

    def _on_save_clicked(self, _button: Gtk.Button) -> None:
        """Open the 'Save Current Desktop' form dialog."""
        present_save_profile_dialog(self._ctx, self._rows)

    def refresh(self) -> None:
        """Rebuild the profile cards section from the service facade."""
        view = build_my_profiles_view(self._ctx.service)
        self._rows = view.rows
        self._row_buttons.clear()

        while (child := self._profiles_host.get_first_child()) is not None:
            self._profiles_host.remove(child)

        if view.empty_state is not None:
            status = Adw.StatusPage(
                icon_name=view.empty_state.icon_name,
                title=view.empty_state.title,
                description=view.empty_state.description,
                vexpand=True,
            )
            self._profiles_host.append(status)
            self._sync_sensitivity(self._ctx.runner.is_busy)
            return

        group = Adw.PreferencesGroup(
            title=tr("已保存的主题方案"),
            description=tr(
                "点击「应用」按所选范围事务式切换；锁定方案禁止删除。"
            ),
        )
        for row_vm in view.rows:
            group.add(self._build_profile_row(row_vm))
        self._profiles_host.append(group)
        self._sync_sensitivity(self._ctx.runner.is_busy)

    def _build_profile_row(self, row_vm: ProfileRowViewModel) -> Adw.ActionRow:
        """Construct one profile card row with badges and action buttons."""
        row = Adw.ActionRow()
        row.set_use_markup(False)
        row.set_title(row_vm.title)
        row.set_subtitle(row_vm.subtitle)

        for badge in row_vm.badges:
            label = Gtk.Label(label=badge, valign=Gtk.Align.CENTER)
            label.add_css_class("caption")
            label.add_css_class(_badge_css_class(badge))
            row.add_suffix(label)

        if row_vm.missing_extensions:
            repair_btn = Gtk.Button(
                label=tr("补齐扩展"),
                valign=Gtk.Align.CENTER,
            )
            repair_btn.add_css_class("suggested-action")
            repair_btn.set_tooltip_text(
                tr(
                    "本机缺少 {count} 项配套扩展，点击一键下载安装",
                    count=len(row_vm.missing_extensions),
                )
            )
            repair_btn.connect(
                "clicked",
                lambda _b, vm=row_vm: self._on_repair_extensions_clicked(vm),
            )
            self._row_buttons.append((repair_btn, True))
            row.add_suffix(repair_btn)

        apply_btn = Gtk.Button(label=tr("应用"), valign=Gtk.Align.CENTER)
        if not row_vm.is_active and row_vm.can_apply:
            apply_btn.add_css_class("suggested-action")
        apply_btn.connect(
            "clicked", lambda _b, vm=row_vm: self._on_apply_clicked(vm)
        )

        export_btn = Gtk.Button(label=tr("导出"), valign=Gtk.Align.CENTER)
        export_btn.set_tooltip_text(tr("脱敏导出为 .utheme.zip 主题归档包"))
        export_btn.connect(
            "clicked", lambda _b, vm=row_vm: self._on_export_clicked(vm)
        )

        delete_btn = Gtk.Button(label=tr("删除"), valign=Gtk.Align.CENTER)
        if row_vm.can_delete:
            delete_btn.add_css_class("destructive-action")
        else:
            delete_btn.set_tooltip_text(tr("锁定方案受安全策略保护，禁止删除"))
        delete_btn.connect(
            "clicked", lambda _b, vm=row_vm: self._on_delete_clicked(vm)
        )

        self._row_buttons.append((apply_btn, row_vm.can_apply))
        self._row_buttons.append((export_btn, row_vm.can_export))
        self._row_buttons.append((delete_btn, row_vm.can_delete))
        row.add_suffix(apply_btn)
        row.add_suffix(export_btn)
        row.add_suffix(delete_btn)
        return row

    def _on_repair_extensions_clicked(
        self, row_vm: ProfileRowViewModel
    ) -> None:
        """Open missing-extension install prompt directly for ``row_vm``."""
        prompt_missing_profile_extensions(
            self._ctx, row_vm.profile_id, row_vm.title
        )

    def _on_apply_clicked(self, row_vm: ProfileRowViewModel) -> None:
        """Validate component options and switch to ``row_vm.profile_id``."""
        try:
            options = build_switch_options(self._selected_components())
        except ThemeCraftError as error:
            self._ctx.show_error(error)
            return

        def _work() -> SwitchReport:
            return self._ctx.service.apply_profile(row_vm.profile_id, options)

        def _done(report: SwitchReport) -> None:
            def _check_missing() -> None:
                prompt_missing_profile_extensions(
                    self._ctx,
                    row_vm.profile_id,
                    row_vm.title,
                )

            if should_prompt_rollback(
                row_vm.profile_id,
                protection_enabled=self._ctx.auto_rollback_enabled,
            ):
                present_rollback_countdown_dialog(
                    self._ctx,
                    row_vm.profile_id,
                    on_keep=_check_missing,
                )
                return
            self._ctx.show_toast(
                tr(
                    "已应用方案「{title}」（共执行 {steps} 步）",
                    title=row_vm.title,
                    steps=report.executed_actions,
                )
            )
            _check_missing()

        self._ctx.run_task(
            tr("正在应用方案「{title}」", title=row_vm.title),
            _work,
            on_done=_done,
        )

    def _on_export_clicked(self, row_vm: ProfileRowViewModel) -> None:
        """Choose an output file and export ``row_vm`` asynchronously."""
        choose_export_archive_path(
            self._ctx,
            row_vm.profile_id,
            row_vm.title,
            lambda dest: self._dispatch_export(row_vm, dest),
        )

    def _dispatch_export(
        self, row_vm: ProfileRowViewModel, output_path: Path
    ) -> None:
        """Run sanitized ``export_profile`` on the background worker."""

        def _work() -> ExportReport:
            return self._ctx.service.export_profile(
                row_vm.profile_id, output_path
            )

        def _done(report: ExportReport) -> None:
            self._ctx.show_toast(
                tr(
                    "已脱敏导出方案「{title}」至 {filename}",
                    title=row_vm.title,
                    filename=report.output_path.name,
                )
            )

        self._ctx.run_task(
            tr("正在脱敏导出方案「{title}」", title=row_vm.title),
            _work,
            on_done=_done,
        )

    def _on_delete_clicked(self, row_vm: ProfileRowViewModel) -> None:
        """Guard against locked deletion and ask for confirmation."""
        try:
            confirm = prepare_delete_profile(row_vm)
        except ThemeCraftError as error:
            self._ctx.show_error(error)
            return

        present_confirm_dialog(
            self._ctx.parent_widget,
            heading=confirm.heading,
            body=confirm.body,
            confirm_label=tr("确认删除"),
            destructive=True,
            on_confirm=lambda: self._dispatch_delete(row_vm.profile_id),
        )

    def _dispatch_delete(self, profile_id: str) -> None:
        """Delete ``profile_id`` on the background thread."""

        def _work() -> DeleteReport:
            return self._ctx.service.delete_profile(profile_id)

        def _done(report: DeleteReport) -> None:
            if report.reverted_to_native:
                self._ctx.show_toast(
                    tr(
                        "已先自动切回 Ubuntu 原生并删除方案「{profile_id}」",
                        profile_id=profile_id,
                    )
                )
            else:
                self._ctx.show_toast(
                    tr(
                        "已删除主题方案「{profile_id}」",
                        profile_id=profile_id,
                    )
                )

        self._ctx.run_task(
            tr("正在删除方案「{profile_id}」", profile_id=profile_id),
            _work,
            on_done=_done,
        )

    def _on_busy_changed(self, is_busy: bool, _label: str) -> None:
        """Lock or unlock interactive controls during background tasks."""
        self._sync_sensitivity(is_busy)

    def _sync_sensitivity(self, is_busy: bool) -> None:
        """Apply button sensitivity taking both row rules and busy state."""
        enabled = not is_busy
        self._save_btn.set_sensitive(enabled)
        self._refresh_btn.set_sensitive(enabled)
        self._select_all_btn.set_sensitive(enabled)
        for switch_row in self._component_switches.values():
            switch_row.set_sensitive(enabled)
        for button, allowed in self._row_buttons:
            button.set_sensitive(enabled and allowed)


def build_my_profiles_page(
    service: ThemeCraftService,
    ctx: UiContext | None = None,
) -> Gtk.Widget:
    """Build the interactive 'My Profiles' page widget.

    Args:
        service: Facade used to query and mutate stored profiles.
        ctx: Optional shared window UI context; a standalone context is
            created when omitted.

    Returns:
        Root GTK widget for the stack page.
    """
    if ctx is None:
        placeholder_root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        ctx = UiContext(service=service, parent_widget=placeholder_root)
        controller = _MyProfilesPageController(ctx)
        placeholder_root.append(controller.root)
        return placeholder_root
    return _MyProfilesPageController(ctx).root


def _badge_css_class(badge: str) -> str:
    """Choose a semantic Libadwaita style class for ``badge``."""
    if badge == tr("当前"):
        return "accent"
    if badge == tr("损坏"):
        return "error"
    if badge == tr("锁定"):
        return "dim-label"
    return "warning"
