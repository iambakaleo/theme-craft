"""Tweaker & Extensions page: live tweaks and extension manager."""

from __future__ import annotations

from collections.abc import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk  # noqa: E402

from theme_craft.core.constants import BLUR_MY_SHELL_UUID  # noqa: E402
from theme_craft.core.service import ThemeCraftService  # noqa: E402
from theme_craft.errors import ThemeCraftError  # noqa: E402
from theme_craft.models import (  # noqa: E402
    ExtensionCleanReport,
    ExtensionOwnership,
    ExtensionReconcileReport,
    ExtensionToggleReport,
    SettingValue,
    ThemeProfile,
    TweakApplyReport,
    TweakDiscardReport,
    TweakPreset,
)
from theme_craft.ui.context import UiContext  # noqa: E402
from theme_craft.ui.dialogs import (  # noqa: E402
    present_confirm_dialog,
    present_extension_install_confirm_dialog,
    present_save_tweaks_as_dialog,
)
from theme_craft.ui.i18n import tr  # noqa: E402
from theme_craft.ui.presenters import (  # noqa: E402
    DEFAULT_DEBOUNCE_MS,
    DebouncedBatcher,
    ManagedExtensionRowViewModel,
    TweakerPageViewModel,
    build_click_minimize_patch,
    build_extension_clean_confirm_view,
    build_floating_island_patch,
    build_profile_rows,
    build_smart_autohide_patch,
    build_tweaker_page_view,
    transparency_mode_from_index,
)


def _glib_arm_timer(delay_ms: int, callback: Callable[[], None]) -> int:
    """Install a one-shot GLib main-loop timeout source."""

    def _fire_once() -> bool:
        callback()
        return bool(GLib.SOURCE_REMOVE)

    return int(GLib.timeout_add(delay_ms, _fire_once))


def _glib_cancel_timer(source_id: int) -> None:
    """Cancel an active GLib main-loop timeout source."""
    if source_id > 0:
        GLib.source_remove(source_id)


class _TweakerPageController:
    """Coordinate dirty-state banner, 200ms debounced sliders & extensions."""

    def __init__(self, ctx: UiContext) -> None:
        """Build widgets and connect ``DebouncedBatcher`` to GLib timeouts."""
        self._ctx = ctx
        self._syncing = False
        self._deferred_batch: dict[str, SettingValue] = {}
        self._ext_buttons: list[tuple[Gtk.Button, bool]] = []
        self._batcher = DebouncedBatcher(
            self._on_debounced_flush,
            delay_ms=DEFAULT_DEBOUNCE_MS,
            arm_timer=_glib_arm_timer,
            cancel_timer=_glib_cancel_timer,
        )

        self.root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self._scrolled = Gtk.ScrolledWindow(
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            vexpand=True,
        )
        self._dirty_box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=8,
            visible=False,
            margin_top=12,
            margin_bottom=4,
            margin_start=12,
            margin_end=12,
        )
        self._dirty_title = Gtk.Label(xalign=0.0, wrap=True)
        self._dirty_title.add_css_class("heading")
        self._dirty_sub = Gtk.Label(xalign=0.0, wrap=True)
        self._dirty_sub.add_css_class("dim-label")
        self._commit_btn = Gtk.Button(label=tr("更新到当前方案"))
        self._commit_btn.add_css_class("suggested-action")
        self._save_as_btn = Gtk.Button(label=tr("另存为新方案"))
        self._discard_btn = Gtk.Button(label=tr("放弃微调"))
        self._discard_btn.add_css_class("destructive-action")

        self._blur_notice_row = Adw.ActionRow(
            title=tr("Blur my Shell 毛玻璃扩展提示"),
            visible=False,
        )
        self._blur_notice_row.set_use_markup(False)
        self._jump_blur_btn = Gtk.Button(
            label=tr("前往下方安装"),
            valign=Gtk.Align.CENTER,
        )
        self._jump_blur_btn.add_css_class("suggested-action")

        self._mode_combo = Adw.ComboRow(
            title=tr("Dock 透明策略"),
            subtitle=tr("切换原生默认、固定透明度或窗口最大化动态变实色"),
            model=Gtk.StringList.new(
                [
                    tr("原生默认 (DEFAULT)"),
                    tr("固定透明度 (FIXED)"),
                    tr("动态自适应 (DYNAMIC)"),
                ]
            ),
        )
        self._opacity_scale = Gtk.Scale.new_with_range(
            Gtk.Orientation.HORIZONTAL, 0.0, 1.0, 0.05
        )
        self._panel_blur_switch = Adw.SwitchRow(
            title=tr("顶栏毛玻璃模糊"),
            subtitle=tr("开启顶栏背景高斯模糊或全透明管线"),
        )
        self._panel_sigma_scale = Gtk.Scale.new_with_range(
            Gtk.Orientation.HORIZONTAL, 0.0, 100.0, 2.0
        )
        self._panel_bright_scale = Gtk.Scale.new_with_range(
            Gtk.Orientation.HORIZONTAL, 0.0, 1.0, 0.05
        )
        self._dock_blur_switch = Adw.SwitchRow(
            title=tr("Dock 毛玻璃模糊"),
            subtitle=tr("为浮动 Dock 背板叠加亚克力高斯模糊"),
        )
        self._dock_sigma_scale = Gtk.Scale.new_with_range(
            Gtk.Orientation.HORIZONTAL, 0.0, 100.0, 2.0
        )

        self._click_min_switch = Adw.SwitchRow(
            title=tr("点击图标最小化"),
            subtitle=tr("点击已聚焦应用图标立即最小化或展开窗口预览"),
        )
        self._island_switch = Adw.SwitchRow(
            title=tr("底部悬浮岛模式"),
            subtitle=tr(
                "取消通栏拉伸（extend-height=false）并停靠于屏幕底部居中"
            ),
        )
        self._autohide_switch = Adw.SwitchRow(
            title=tr("智能避让隐藏"),
            subtitle=tr("窗口靠近时自动收起 Dock，释放完整工作区高度"),
        )
        self._visual_expander = Adw.ExpanderRow(
            title=tr("透明度与毛玻璃精细微调（200ms 防抖合并）"),
        )
        self._visual_expander.set_use_markup(False)
        self._visual_expander.set_expanded(False)
        self._dock_feel_expander = Adw.ExpanderRow(
            title=tr("Ubuntu Dock 痛点手感快捷开关"),
        )
        self._dock_feel_expander.set_use_markup(False)
        self._dock_feel_expander.set_expanded(False)
        self._toggle_tweaks_btn = Gtk.Button(
            label=tr("展开全部"),
            valign=Gtk.Align.CENTER,
        )
        self._toggle_tweaks_btn.add_css_class("flat")

        self._reconcile_row = Adw.ActionRow(
            title=tr("Wayland 待生效扩展队列"),
            visible=False,
        )
        self._reconcile_row.set_use_markup(False)
        self._reconcile_btn = Gtk.Button(
            label=tr("同步启用"),
            valign=Gtk.Align.CENTER,
        )
        self._extensions_host = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=12,
        )
        self._preset_buttons: list[Gtk.Button] = []

        self._assemble()
        self._ctx.register_refresh(self.refresh)
        self._ctx.register_cleanup(self._cleanup)
        self._ctx.register_page_busy(self._on_busy_changed)
        self.refresh()

    def _cleanup(self) -> None:
        """Cancel pending 200ms debounce timers before UI hot-reload."""
        self._batcher.cancel()
        self._deferred_batch.clear()

    def _assemble(self) -> None:
        """Assemble the dirty bar, upper visual controls and lower manager."""
        self._build_dirty_bar()
        inner = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=18,
            margin_top=16,
            margin_bottom=24,
            margin_start=12,
            margin_end=12,
        )
        inner.append(self._build_presets_group())
        inner.append(self._build_tweaks_accordion_group())
        inner.append(self._extensions_host)

        self._scrolled.set_child(Adw.Clamp(maximum_size=740, child=inner))
        self.root.append(Adw.Clamp(maximum_size=740, child=self._dirty_box))
        self.root.append(self._scrolled)
        self._wire_signals()

    def _build_dirty_bar(self) -> None:
        """Construct the top dirty-state warning bar with 3 exit actions."""
        card = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=8,
            margin_top=8,
            margin_bottom=8,
            margin_start=12,
            margin_end=12,
        )
        card.add_css_class("card")
        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        btn_row.append(self._commit_btn)
        btn_row.append(self._save_as_btn)
        btn_row.append(self._discard_btn)
        card.append(self._dirty_title)
        card.append(self._dirty_sub)
        card.append(btn_row)
        self._dirty_box.append(card)

    def _build_presets_group(self) -> Adw.PreferencesGroup:
        """Build the TranslucentTB-inspired one-click visual preset group."""
        group = Adw.PreferencesGroup(
            title=tr("仿 TranslucentTB 视觉预设"),
            description=tr(
                "单次 dconf load 原子下发，防止 GNOME Shell 高频重排冻结。"
            ),
        )
        self._blur_notice_row.add_suffix(self._jump_blur_btn)
        group.add(self._blur_notice_row)

        flow = Gtk.FlowBox(
            selection_mode=Gtk.SelectionMode.NONE,
            max_children_per_line=4,
            min_children_per_line=2,
            column_spacing=8,
            row_spacing=8,
            margin_top=6,
        )
        for choice in build_tweaker_page_view(self._ctx.service).presets:
            btn = Gtk.Button(label=choice.label)
            btn.set_tooltip_text(choice.description)
            btn.connect(
                "clicked",
                lambda _b, p=choice.preset: self._on_preset_clicked(p),
            )
            self._preset_buttons.append(btn)
            flow.append(btn)
        host_row = Adw.ActionRow(
            title=tr("一键切换顶栏与 Dock 材质风格"),
            subtitle=tr(
                "原生默认 / 全透明 / 毛玻璃亚克力 / 窗口最大化动态自适应"
            ),
        )
        host_row.set_use_markup(False)
        group.add(host_row)
        group.add(flow)
        return group

    def _build_tweaks_accordion_group(self) -> Adw.PreferencesGroup:
        """Build collapsible expanders for sliders and Dock feel switches."""
        group = Adw.PreferencesGroup(
            title=tr("精细微调与 Dock 手感"),
            description=tr(
                "默认收起以兼顾首屏预设与托管扩展管理；"
                "拖动滑块将在 200ms 静默窗口后原子合并写入。"
            ),
        )
        group.set_header_suffix(self._toggle_tweaks_btn)

        self._visual_expander.add_row(self._mode_combo)
        self._visual_expander.add_row(
            _make_scale_row(
                tr("Dock 背景不透明度"),
                tr("0.00 为全透明，1.00 为完全不透明"),
                self._opacity_scale,
                digits=2,
            )
        )
        self._visual_expander.add_row(self._panel_blur_switch)
        self._visual_expander.add_row(
            _make_scale_row(
                tr("顶栏毛玻璃模糊半径 (Sigma)"),
                tr("0 为无模糊全透，建议亚克力区间 20–45"),
                self._panel_sigma_scale,
                digits=0,
            )
        )
        self._visual_expander.add_row(
            _make_scale_row(
                tr("顶栏毛玻璃亮度"),
                tr("调节顶栏模糊层透光亮度（0.00–1.00）"),
                self._panel_bright_scale,
                digits=2,
            )
        )
        self._visual_expander.add_row(self._dock_blur_switch)
        self._visual_expander.add_row(
            _make_scale_row(
                tr("Dock 毛玻璃模糊半径 (Sigma)"),
                tr("调节 Dock 背板高斯模糊半径（0–100）"),
                self._dock_sigma_scale,
                digits=0,
            )
        )

        self._dock_feel_expander.add_row(self._click_min_switch)
        self._dock_feel_expander.add_row(self._island_switch)
        self._dock_feel_expander.add_row(self._autohide_switch)

        group.add(self._visual_expander)
        group.add(self._dock_feel_expander)
        return group

    def _wire_signals(self) -> None:
        """Connect slider/switch signals to the 200ms ``DebouncedBatcher``."""
        self._commit_btn.connect("clicked", self._on_commit_clicked)
        self._save_as_btn.connect("clicked", self._on_save_as_clicked)
        self._discard_btn.connect("clicked", self._on_discard_clicked)
        self._jump_blur_btn.connect("clicked", self._on_install_blur_cta)
        self._reconcile_btn.connect("clicked", self._on_reconcile_clicked)
        self._toggle_tweaks_btn.connect(
            "clicked", self._on_toggle_tweaks_clicked
        )
        self._visual_expander.connect(
            "notify::expanded", self._on_expander_toggled
        )
        self._dock_feel_expander.connect(
            "notify::expanded", self._on_expander_toggled
        )

        self._mode_combo.connect("notify::selected", self._on_mode_changed)
        self._opacity_scale.connect(
            "value-changed",
            lambda s: self._schedule_key(
                "dock.background-opacity", round(s.get_value(), 2)
            ),
        )
        self._panel_blur_switch.connect(
            "notify::active",
            lambda r, _p: self._schedule_key(
                "blur.panel-blur", r.get_active()
            ),
        )
        self._panel_sigma_scale.connect(
            "value-changed",
            lambda s: self._schedule_key(
                "blur.panel-sigma", round(s.get_value())
            ),
        )
        self._panel_bright_scale.connect(
            "value-changed",
            lambda s: self._schedule_key(
                "blur.panel-brightness", round(s.get_value(), 2)
            ),
        )
        self._dock_blur_switch.connect(
            "notify::active",
            lambda r, _p: self._schedule_key("blur.dock-blur", r.get_active()),
        )
        self._dock_sigma_scale.connect(
            "value-changed",
            lambda s: self._schedule_key(
                "blur.dock-sigma", round(s.get_value())
            ),
        )
        self._click_min_switch.connect(
            "notify::active",
            lambda r, _p: self._schedule_patch(
                build_click_minimize_patch(r.get_active())
            ),
        )
        self._island_switch.connect(
            "notify::active",
            lambda r, _p: self._schedule_patch(
                build_floating_island_patch(r.get_active())
            ),
        )
        self._autohide_switch.connect(
            "notify::active",
            lambda r, _p: self._schedule_patch(
                build_smart_autohide_patch(r.get_active())
            ),
        )

    def _schedule_key(self, key_id: str, value: SettingValue) -> None:
        """Feed one slider/switch change into the 200ms debouncer."""
        if not self._syncing:
            self._batcher.schedule(key_id, value)

    def _schedule_patch(self, updates: dict[str, SettingValue]) -> None:
        """Feed a multi-key quick-toggle patch into the 200ms debouncer."""
        if not self._syncing:
            self._batcher.schedule_many(updates)

    def _on_mode_changed(self, combo: Adw.ComboRow, _pspec: object) -> None:
        """Queue Dock transparency mode update when changed interactively."""
        if self._syncing:
            return
        mode = transparency_mode_from_index(int(combo.get_selected()))
        self._batcher.schedule("dock.transparency-mode", mode.value)

    def _on_debounced_flush(self, batch: dict[str, SettingValue]) -> None:
        """Dispatch merged 200ms slider updates onto the worker thread."""
        if self._ctx.runner.is_busy:
            self._deferred_batch.update(batch)
            return
        merged = {**self._deferred_batch, **batch}
        self._deferred_batch.clear()

        def _work() -> TweakApplyReport:
            return self._ctx.service.apply_tweaks(merged)

        def _done(_report: TweakApplyReport) -> None:
            return None

        self._ctx.run_task(
            tr("正在原子应用实时视觉微调"), _work, on_done=_done
        )

    def refresh(self) -> None:
        """Sync dirty banner, sliders/switches and extension cards."""
        vm = build_tweaker_page_view(self._ctx.service)
        self._sync_dirty_banner(vm)
        self._sync_controls(vm)
        self._rebuild_extensions_section(vm)
        self._sync_sensitivity(self._ctx.runner.is_busy, vm)

    def _sync_dirty_banner(self, vm: TweakerPageViewModel) -> None:
        """Update visibility and lock sensitivity of the top dirty bar."""
        banner = vm.dirty_banner
        self._dirty_box.set_visible(banner.visible)
        self._dirty_title.set_label(banner.headline)
        self._dirty_sub.set_label(banner.subtitle)
        self._commit_btn.set_tooltip_text(banner.commit_tooltip)

    def _sync_controls(self, vm: TweakerPageViewModel) -> None:
        """Update slider/switch positions without re-triggering writes."""
        ctrl = vm.controls
        self._syncing = True
        try:
            self._mode_combo.set_selected(ctrl.transparency_index)
            self._opacity_scale.set_value(ctrl.background_opacity)
            self._panel_blur_switch.set_active(ctrl.panel_blur)
            self._panel_sigma_scale.set_value(float(ctrl.panel_sigma))
            self._panel_bright_scale.set_value(ctrl.panel_brightness)
            self._dock_blur_switch.set_active(ctrl.dock_blur)
            self._dock_sigma_scale.set_value(float(ctrl.dock_sigma))
            self._click_min_switch.set_active(ctrl.click_minimize)
            self._island_switch.set_active(ctrl.floating_island)
            self._autohide_switch.set_active(ctrl.smart_autohide)
        finally:
            self._syncing = False

        has_notice = bool(ctrl.blur_notice)
        self._blur_notice_row.set_visible(has_notice)
        self._blur_notice_row.set_subtitle(ctrl.blur_notice)
        self._jump_blur_btn.set_visible(ctrl.show_install_blur_cta)
        self._visual_expander.set_subtitle(ctrl.visual_summary)
        self._dock_feel_expander.set_subtitle(ctrl.dock_summary)

    def _on_toggle_tweaks_clicked(self, _button: Gtk.Button) -> None:
        """Expand or collapse both fine-tuning expanders in one click."""
        both_open = (
            self._visual_expander.get_expanded()
            and self._dock_feel_expander.get_expanded()
        )
        target = not both_open
        self._visual_expander.set_expanded(target)
        self._dock_feel_expander.set_expanded(target)

    def _on_expander_toggled(
        self, _row: Adw.ExpanderRow, _pspec: object
    ) -> None:
        """Keep the header toggle button label aligned with expander state."""
        both_open = (
            self._visual_expander.get_expanded()
            and self._dock_feel_expander.get_expanded()
        )
        self._toggle_tweaks_btn.set_label(
            tr("收起全部") if both_open else tr("展开全部")
        )

    def _rebuild_extensions_section(self, vm: TweakerPageViewModel) -> None:
        """Rebuild the lower 12-item managed extension lifecycle list."""
        self._ext_buttons.clear()
        while (child := self._extensions_host.get_first_child()) is not None:
            self._extensions_host.remove(child)

        group = Adw.PreferencesGroup(
            title=tr("托管扩展管理（共 12 项白名单池）"),
            description=tr(
                "标注功能互斥槽位与安装来源所有权；系统预装或用户自装扩展"
                "受账本保护，清除时仅停用并重置配置，绝不强删磁盘文件。"
            ),
        )
        if vm.pending_count > 0:
            reconcile_row = Adw.ActionRow(
                title=tr("Wayland 待重登生效队列"),
                subtitle=vm.reconcile_subtitle,
            )
            reconcile_row.set_use_markup(False)
            sync_btn = Gtk.Button(
                label=tr("同步启用"), valign=Gtk.Align.CENTER
            )
            sync_btn.add_css_class("suggested-action")
            sync_btn.connect("clicked", self._on_reconcile_clicked)
            self._ext_buttons.append((sync_btn, True))
            reconcile_row.add_suffix(sync_btn)
            group.add(reconcile_row)

        for row_vm in vm.extensions:
            group.add(self._build_extension_row(row_vm))
        self._extensions_host.append(group)

    def _build_extension_row(
        self, row_vm: ManagedExtensionRowViewModel
    ) -> Adw.ActionRow:
        """Build one extension row with slot/ownership/state badges & CTAs."""
        row = Adw.ActionRow(
            title=row_vm.display_name, subtitle=row_vm.subtitle
        )
        row.set_use_markup(False)

        for text, css in (
            (row_vm.slot_badge, "dim-label"),
            (row_vm.ownership_badge, "dim-label"),
            (row_vm.status_badge, _ext_status_css(row_vm)),
        ):
            badge = Gtk.Label(label=text, valign=Gtk.Align.CENTER)
            badge.add_css_class("caption")
            badge.add_css_class(css)
            row.add_suffix(badge)

        if row_vm.can_install:
            inst_btn = Gtk.Button(
                label=tr("一键安装"), valign=Gtk.Align.CENTER
            )
            inst_btn.add_css_class("suggested-action")
            inst_btn.connect(
                "clicked",
                lambda _b, u=row_vm.uuid: self._prompt_install_extension(u),
            )
            self._ext_buttons.append((inst_btn, True))
            row.add_suffix(inst_btn)
        elif row_vm.can_toggle:
            tog_btn = Gtk.Button(
                label=row_vm.toggle_label, valign=Gtk.Align.CENTER
            )
            tog_btn.connect(
                "clicked",
                lambda _b, vm=row_vm: self._on_toggle_extension(vm),
            )
            self._ext_buttons.append((tog_btn, True))
            row.add_suffix(tog_btn)

        if row_vm.can_clean:
            clean_btn = Gtk.Button(
                label=row_vm.clean_label, valign=Gtk.Align.CENTER
            )
            if row_vm.ownership is ExtensionOwnership.TOOL:
                clean_btn.add_css_class("destructive-action")
            clean_btn.connect(
                "clicked",
                lambda _b, vm=row_vm: self._on_clean_extension(vm),
            )
            self._ext_buttons.append((clean_btn, True))
            row.add_suffix(clean_btn)
        return row

    def _on_preset_clicked(self, preset: TweakPreset) -> None:
        """Cancel pending slider timer and apply ``preset`` atomically."""
        self._batcher.cancel()

        def _work() -> TweakApplyReport:
            return self._ctx.service.apply_tweak_preset(preset)

        def _done(_report: TweakApplyReport) -> None:
            self._ctx.show_toast(
                tr("已应用视觉预设：{preset}", preset=preset.value)
            )

        self._ctx.run_task(
            tr("正在应用视觉预设「{preset}」", preset=preset.value),
            _work,
            on_done=_done,
        )

    def _on_commit_clicked(self, _button: Gtk.Button) -> None:
        """Flush pending debounce updates and commit tweaks into active."""
        self._batcher.cancel()

        def _work() -> ThemeProfile:
            return self._ctx.service.commit_tweaks_to_active()

        def _done(profile: ThemeProfile) -> None:
            self._ctx.show_toast(
                tr("已将微调保存至当前方案「{name}」", name=profile.name)
            )

        self._ctx.run_task(tr("正在将微调合入当前方案"), _work, on_done=_done)

    def _on_save_as_clicked(self, _button: Gtk.Button) -> None:
        """Open the 'Save Tweaks As New Profile' modal dialog."""
        self._batcher.flush()
        present_save_tweaks_as_dialog(
            self._ctx, build_profile_rows(self._ctx.service)
        )

    def _on_discard_clicked(self, _button: Gtk.Button) -> None:
        """Confirm and discard all uncommitted tweaks atomically."""
        self._batcher.cancel()

        def _dispatch() -> None:
            def _work() -> TweakDiscardReport:
                return self._ctx.service.discard_tweaks()

            def _done(_report: TweakDiscardReport) -> None:
                self._ctx.show_toast(tr("已放弃未保存微调并恢复基线外观"))

            self._ctx.run_task(
                tr("正在批量还原基线外观"), _work, on_done=_done
            )

        present_confirm_dialog(
            self._ctx.parent_widget,
            heading=tr("确认放弃当前未保存的视觉微调？"),
            body=tr(
                "将按微调前记录的基线值批量原子还原桌面外观，并清空覆盖层。"
            ),
            confirm_label=tr("放弃并还原"),
            destructive=True,
            on_confirm=_dispatch,
        )

    def _on_install_blur_cta(self, _button: Gtk.Button) -> None:
        """Scroll to extensions and open install dialog for Blur."""
        vadj = self._scrolled.get_vadjustment()
        vadj.set_value(max(0.0, vadj.get_upper() - vadj.get_page_size()))
        self._prompt_install_extension(BLUR_MY_SHELL_UUID)

    def _prompt_install_extension(self, uuid: str) -> None:
        """Build pre-deployment plan and show confirmation before download."""
        try:
            plan = self._ctx.service.plan_install_extensions((uuid,))
        except ThemeCraftError as error:
            self._ctx.show_error(error)
            return
        present_extension_install_confirm_dialog(self._ctx, plan, (uuid,))

    def _on_toggle_extension(
        self, row_vm: ManagedExtensionRowViewModel
    ) -> None:
        """Enable or disable ``row_vm.uuid`` on the worker thread."""
        desired = not row_vm.enabled

        def _work() -> ExtensionToggleReport:
            return self._ctx.service.toggle_managed_extension(
                row_vm.uuid, enabled=desired
            )

        def _done(report: ExtensionToggleReport) -> None:
            self._ctx.show_toast(report.message)

        label = (
            tr("正在启用扩展「{name}」", name=row_vm.display_name)
            if desired
            else tr("正在停用扩展「{name}」", name=row_vm.display_name)
        )
        self._ctx.run_task(label, _work, on_done=_done)

    def _on_clean_extension(
        self, row_vm: ManagedExtensionRowViewModel
    ) -> None:
        """Confirm ownership-aware clean and execute on background worker."""
        confirm = build_extension_clean_confirm_view(row_vm)

        def _dispatch() -> None:
            def _work() -> ExtensionCleanReport:
                return self._ctx.service.clean_managed_extension(row_vm.uuid)

            def _done(report: ExtensionCleanReport) -> None:
                self._ctx.show_toast(report.message, timeout=5)

            self._ctx.run_task(
                tr("正在安全清除扩展「{name}」", name=row_vm.display_name),
                _work,
                on_done=_done,
            )

        present_confirm_dialog(
            self._ctx.parent_widget,
            heading=confirm.heading,
            body=confirm.body,
            confirm_label=confirm.confirm_label,
            destructive=confirm.destructive,
            on_confirm=_dispatch,
        )

    def _on_reconcile_clicked(self, _button: Gtk.Button) -> None:
        """Enable queued Wayland extensions recognised after re-login."""

        def _work() -> ExtensionReconcileReport:
            return self._ctx.service.reconcile_pending_extensions()

        def _done(report: ExtensionReconcileReport) -> None:
            if report.enabled:
                self._ctx.show_toast(
                    tr(
                        "已激活 {count} 项待生效扩展",
                        count=len(report.enabled),
                    )
                )
            else:
                self._ctx.show_toast(
                    tr("队列中的扩展尚未被 GNOME Shell 加载，请先注销重登")
                )

        self._ctx.run_task(tr("正在同步待生效托管扩展"), _work, on_done=_done)

    def _on_busy_changed(self, is_busy: bool, _label: str) -> None:
        """Update sensitivity and flush any deferred slider updates."""
        vm = build_tweaker_page_view(self._ctx.service)
        self._sync_sensitivity(is_busy, vm)
        if not is_busy and self._deferred_batch:
            pending = dict(self._deferred_batch)
            self._deferred_batch.clear()
            self._on_debounced_flush(pending)

    def _sync_sensitivity(
        self, is_busy: bool, vm: TweakerPageViewModel
    ) -> None:
        """Sync dirty-bar buttons (`ubuntu-native` commit greyed out!)."""
        ready = not is_busy
        banner = vm.dirty_banner
        self._commit_btn.set_sensitive(ready and banner.can_commit)
        self._save_as_btn.set_sensitive(ready and banner.can_save_as)
        self._discard_btn.set_sensitive(ready and banner.can_discard)
        self._jump_blur_btn.set_sensitive(ready)
        for btn in self._preset_buttons:
            btn.set_sensitive(ready)
        for button, allowed in self._ext_buttons:
            button.set_sensitive(ready and allowed)


def _make_scale_row(
    title: str,
    subtitle: str,
    scale: Gtk.Scale,
    *,
    digits: int,
) -> Adw.ActionRow:
    """Wrap a ``Gtk.Scale`` inside a standard ``Adw.ActionRow``."""
    scale.set_digits(digits)
    scale.set_draw_value(True)
    scale.set_size_request(210, -1)
    scale.set_valign(Gtk.Align.CENTER)
    row = Adw.ActionRow(title=title, subtitle=subtitle)
    row.set_use_markup(False)
    row.add_suffix(scale)
    return row


def _ext_status_css(row_vm: ManagedExtensionRowViewModel) -> str:
    """Choose semantic Libadwaita badge CSS class for extension state."""
    if row_vm.enabled:
        return "accent"
    if row_vm.pending_enable:
        return "warning"
    return "dim-label"


def build_tweaker_page(
    service: ThemeCraftService,
    ctx: UiContext | None = None,
) -> Gtk.Widget:
    """Build Tab 4 ('微调与扩展') widget for the main ``Adw.ViewStack``."""
    if ctx is None:
        host = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        standalone_ctx = UiContext(service=service, parent_widget=host)
        controller = _TweakerPageController(standalone_ctx)
        host.append(controller.root)
        return host
    return _TweakerPageController(ctx).root
