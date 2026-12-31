"""Modal Libadwaita dialogs for confirmation, profile saving and rollback."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from theme_craft.core.constants import (  # noqa: E402
    LOCKED_PROFILE_IDS,
    NATIVE_PROFILE_ID,
)
from theme_craft.errors import ThemeCraftError  # noqa: E402
from theme_craft.models import (  # noqa: E402
    ExtensionDeploymentPlan,
    ExtensionInstallReport,
    ImportInspectionReport,
    ImportReport,
    SwitchReport,
    ThemeProfile,
)
from theme_craft.ui.context import (  # noqa: E402
    UiContext,
    schedule_on_gtk_main,
)
from theme_craft.ui.countdown import (  # noqa: E402
    DEFAULT_ROLLBACK_SECONDS,
    RollbackCountdownController,
)
from theme_craft.ui.i18n import tr  # noqa: E402
from theme_craft.ui.presenters import (  # noqa: E402
    ExtensionInstallConfirmViewModel,
    ImportPreflightViewModel,
    ImportTargetRequest,
    ProfileRowViewModel,
    SaveProfileRequest,
    build_extension_install_confirm_view,
    build_import_preflight_view,
    build_missing_extensions_prompt_view,
    build_profile_rows,
    default_export_filename,
    format_error_feedback,
    should_prompt_missing_extensions,
    validate_import_target_form,
    validate_save_profile_form,
)


def present_confirm_dialog(
    parent: Gtk.Widget,
    *,
    heading: str,
    body: str,
    confirm_label: str,
    cancel_label: str | None = None,
    destructive: bool = False,
    extra_child: Gtk.Widget | None = None,
    on_confirm: Callable[[], None],
) -> None:
    """Present a two-button confirmation ``Adw.AlertDialog``.

    Args:
        parent: Parent GTK widget.
        heading: Dialog title.
        body: Supporting warning or explanation text.
        confirm_label: Label for the affirmative button.
        cancel_label: Label for the cancel/dismiss button.
        destructive: Whether to style the confirm button as destructive.
        extra_child: Optional custom widget placed below ``heading``/``body``.
        on_confirm: Callback invoked only when the user confirms.
    """
    dialog = Adw.AlertDialog(heading=heading, body=body)
    if extra_child is not None:
        dialog.set_extra_child(extra_child)
    dialog.add_response(
        "cancel",
        tr("取消") if cancel_label is None else cancel_label,
    )
    dialog.add_response("confirm", confirm_label)
    appearance = (
        Adw.ResponseAppearance.DESTRUCTIVE
        if destructive
        else Adw.ResponseAppearance.SUGGESTED
    )
    dialog.set_response_appearance("confirm", appearance)
    dialog.set_default_response("cancel" if destructive else "confirm")
    dialog.set_close_response("cancel")

    def _on_response(_dlg: Adw.AlertDialog, response: str) -> None:
        if response == "confirm":
            on_confirm()

    dialog.connect("response", _on_response)
    dialog.present(parent)


class _SaveProfileDialogState:
    """Encapsulate widgets and validation callbacks of the save dialog."""

    def __init__(
        self,
        ctx: UiContext,
        existing_rows: Sequence[ProfileRowViewModel],
    ) -> None:
        """Build the ``Adw.Dialog`` form widgets."""
        self._ctx = ctx
        self._existing = tuple(existing_rows)
        self._locked_ids = set(LOCKED_PROFILE_IDS) | {
            row.profile_id for row in existing_rows if row.is_locked
        }
        self.dialog = Adw.Dialog(
            title=tr("保存当前桌面为方案"),
            content_width=460,
        )
        self.id_row = Adw.EntryRow(
            title=tr("方案 ID（小写字母、数字、连字符）")
        )
        self.name_row = Adw.EntryRow(title=tr("显示名称"))
        self.desc_row = Adw.EntryRow(title=tr("方案描述（可选）"))
        self.update_row = Adw.SwitchRow(
            title=tr("覆盖更新已有自定义方案"),
            subtitle=tr("仅可覆盖非锁定自定义方案；原生基线不可覆盖"),
        )
        self.error_label = Gtk.Label(
            wrap=True,
            xalign=0.0,
            visible=False,
            margin_top=8,
        )
        self.error_label.add_css_class("error")
        self.save_button = Gtk.Button(label=tr("保存"))
        self.save_button.add_css_class("suggested-action")
        self._assemble()

    def _assemble(self) -> None:
        """Wire the header bar, form group and input change listeners."""
        cancel_btn = Gtk.Button(label=tr("取消"))
        cancel_btn.connect("clicked", lambda _btn: self.dialog.close())
        self.save_button.connect("clicked", self._on_save_clicked)

        header = Adw.HeaderBar(show_end_title_buttons=False)
        header.pack_start(cancel_btn)
        header.pack_end(self.save_button)

        group = Adw.PreferencesGroup(
            description=tr(
                "仅采集外观白名单键值、托管扩展开关与受管 GTK4 资产。"
            )
        )
        group.add(self.id_row)
        group.add(self.name_row)
        group.add(self.desc_row)
        group.add(self.update_row)

        box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=8,
            margin_top=16,
            margin_bottom=16,
            margin_start=16,
            margin_end=16,
        )
        box.append(group)
        box.append(self.error_label)

        toolbar_view = Adw.ToolbarView()
        toolbar_view.add_top_bar(header)
        toolbar_view.set_content(box)
        self.dialog.set_child(toolbar_view)
        self.id_row.connect("changed", self._on_id_changed)

    def _on_id_changed(self, _entry: Adw.EntryRow) -> None:
        """Disable overwriting and warn immediately if a locked id is typed."""
        candidate = self.id_row.get_text().strip()
        if candidate in self._locked_ids:
            self.save_button.set_sensitive(False)
            self._set_error(
                tr(
                    "方案「{profile_id}」已锁定，不可创建或覆盖。",
                    profile_id=candidate,
                )
            )
            return
        self.save_button.set_sensitive(True)
        self.error_label.set_visible(False)

    def _set_error(self, text: str) -> None:
        """Reveal inline form validation guidance."""
        self.error_label.set_label(text)
        self.error_label.set_visible(True)

    def _on_save_clicked(self, _button: Gtk.Button) -> None:
        """Validate form fields and dispatch ``service.save_profile``."""
        try:
            request = validate_save_profile_form(
                self.id_row.get_text(),
                self.name_row.get_text(),
                self.desc_row.get_text(),
                update=self.update_row.get_active(),
                existing_profiles=self._existing,
            )
        except ThemeCraftError as error:
            feedback = format_error_feedback(error)
            self._set_error(feedback.detail)
            self._ctx.show_toast(feedback.toast)
            return

        self.dialog.close()
        self._dispatch_save(request)

    def _dispatch_save(self, request: SaveProfileRequest) -> None:
        """Execute ``save_profile`` on the background worker thread."""

        def _work() -> ThemeProfile:
            return self._ctx.service.save_profile(
                request.profile_id,
                name=request.name,
                description=request.description,
                update=request.update,
            )

        def _done(profile: ThemeProfile) -> None:
            msg = (
                tr(
                    "已更新主题方案「{name}」（{profile_id}）",
                    name=profile.name,
                    profile_id=profile.profile_id,
                )
                if request.update
                else tr(
                    "已保存主题方案「{name}」（{profile_id}）",
                    name=profile.name,
                    profile_id=profile.profile_id,
                )
            )
            self._ctx.show_toast(msg)

        self._ctx.run_task(
            tr(
                "正在保存主题方案「{profile_id}」",
                profile_id=request.profile_id,
            ),
            _work,
            on_done=_done,
        )


def present_save_profile_dialog(
    ctx: UiContext,
    existing_rows: Sequence[ProfileRowViewModel],
) -> None:
    """Open the modal form dialog to snapshot the current desktop.

    Args:
        ctx: Shared window UI context.
        existing_rows: Current profile rows for lock and collision checks.
    """
    state = _SaveProfileDialogState(ctx, existing_rows)
    state.dialog.present(ctx.parent_widget)


class _CountdownDialogSession:
    """Bind :class:`RollbackCountdownController` to an ``Adw.AlertDialog``."""

    def __init__(
        self,
        ctx: UiContext,
        profile_id: str,
        total_seconds: int,
        *,
        on_keep: Callable[[], None] | None = None,
    ) -> None:
        """Create the dialog and arm the 1-second GLib timer."""
        self._ctx = ctx
        self._profile_id = profile_id
        self._on_keep_callback = on_keep
        self._timer_id: int = 0
        self.controller = RollbackCountdownController(
            total_seconds=total_seconds,
            on_rollback=self._run_auto_rollback,
            on_keep=self._on_keep_confirmed,
        )
        self.controller.start(profile_id)
        self.dialog = self._build_dialog()

    def _build_dialog(self) -> Adw.AlertDialog:
        """Construct the confirmation ``Adw.AlertDialog``."""
        dialog = Adw.AlertDialog(
            heading=tr("确认保留当前主题更改？"),
            body=self.controller.format_message(),
        )
        dialog.add_response("rollback", tr("立即恢复"))
        dialog.set_response_appearance(
            "rollback", Adw.ResponseAppearance.DESTRUCTIVE
        )
        dialog.add_response("keep", tr("保留更改"))
        dialog.set_response_appearance(
            "keep", Adw.ResponseAppearance.SUGGESTED
        )
        dialog.set_default_response("keep")
        dialog.set_close_response("dismiss")
        return dialog

    def present(self) -> None:
        """Show the countdown dialog and start the 1-second tick source."""
        self.dialog.choose(
            self._ctx.parent_widget, None, self._on_choose_finished
        )
        self._timer_id = GLib.timeout_add_seconds(1, self._on_tick)

    def _stop_timer(self) -> None:
        """Cancel the active GLib timer source if still registered."""
        if self._timer_id:
            GLib.source_remove(self._timer_id)
            self._timer_id = 0

    def _on_tick(self) -> bool:
        """Advance the state machine once per second on the GTK main loop."""
        if not self.controller.is_running:
            self._timer_id = 0
            return bool(GLib.SOURCE_REMOVE)
        self.controller.tick()
        if self.controller.is_running:
            self.dialog.set_body(self.controller.format_message())
            return bool(GLib.SOURCE_CONTINUE)
        self._timer_id = 0
        self.dialog.force_close()
        return bool(GLib.SOURCE_REMOVE)

    def _on_choose_finished(
        self, dialog: Adw.AlertDialog, result: object
    ) -> None:
        """Translate final dialog choice into controller transitions."""
        self._stop_timer()
        response = str(dialog.choose_finish(result))
        if response == "keep":
            self.controller.confirm_keep()
        elif response == "rollback":
            self.controller.request_rollback()
        else:
            self.controller.dismiss()

    def _on_keep_confirmed(self) -> None:
        """Notify the user that the newly applied theme was kept."""
        self._ctx.show_toast(
            tr(
                "已保留主题方案「{profile_id}」",
                profile_id=self._profile_id,
            )
        )
        if self._on_keep_callback is not None:
            schedule_on_gtk_main(self._on_keep_callback)

    def _run_auto_rollback(self) -> None:
        """Schedule ``service.rollback()`` in the background worker."""

        def _done(report: SwitchReport) -> None:
            target = report.plan.profile_id
            self._ctx.show_toast(
                tr(
                    "已自动回滚并恢复切换前状态（目标：{target}）",
                    target=target,
                ),
                timeout=5,
            )

        self._ctx.run_task(
            tr("正在回滚并恢复切换前桌面状态"),
            self._ctx.service.rollback,
            on_done=_done,
        )


def present_rollback_countdown_dialog(
    ctx: UiContext,
    profile_id: str,
    *,
    total_seconds: int = DEFAULT_ROLLBACK_SECONDS,
    on_keep: Callable[[], None] | None = None,
) -> RollbackCountdownController:
    """Present the 15-second auto-rollback confirmation dialog.

    Args:
        ctx: Shared window UI context.
        profile_id: Identifier of the profile just applied.
        total_seconds: Countdown duration in seconds (defaults to 15).
        on_keep: Optional main-thread callback invoked after the user
            explicitly confirms keeping the theme.

    Returns:
        Active :class:`RollbackCountdownController` driving the dialog.
    """
    session = _CountdownDialogSession(
        ctx, profile_id, total_seconds, on_keep=on_keep
    )
    session.present()
    return session.controller


def _resolve_parent_window(widget: Gtk.Widget) -> Gtk.Window | None:
    """Return the enclosing ``Gtk.Window`` of ``widget``, if any."""
    if isinstance(widget, Gtk.Window):
        return widget
    root = widget.get_root()
    return root if isinstance(root, Gtk.Window) else None


def _build_utheme_filter_store() -> tuple[Gio.ListStore, Gtk.FileFilter]:
    """Build a ``Gio.ListStore`` with the ``.utheme.zip`` file filter."""
    utheme_filter = Gtk.FileFilter()
    utheme_filter.set_name(tr("Theme Craft 主题包 (*.utheme.zip)"))
    utheme_filter.add_pattern("*.utheme.zip")
    utheme_filter.add_pattern("*.zip")
    store = Gio.ListStore.new(Gtk.FileFilter)
    store.append(utheme_filter)
    return store, utheme_filter


def choose_export_archive_path(
    ctx: UiContext,
    profile_id: str,
    title: str,
    on_chosen: Callable[[Path], None],
) -> None:
    """Open ``Gtk.FileDialog.save`` for exporting ``<id>.utheme.zip``.

    Args:
        ctx: Shared window UI context.
        profile_id: Identifier of the profile being exported.
        title: Display name shown in the dialog title.
        on_chosen: Callback invoked on the GTK main loop with the chosen path.
    """
    filters, default_filter = _build_utheme_filter_store()
    dialog = Gtk.FileDialog(
        title=tr("脱敏导出主题方案「{title}」", title=title),
        initial_name=default_export_filename(profile_id),
    )
    dialog.set_filters(filters)
    dialog.set_default_filter(default_filter)

    def _on_saved(source: Gtk.FileDialog, result: Gio.AsyncResult) -> None:
        try:
            gfile = source.save_finish(result)
        except GLib.Error:
            return
        local_path = gfile.get_path() if gfile is not None else None
        if local_path:
            on_chosen(Path(local_path))

    dialog.save(_resolve_parent_window(ctx.parent_widget), None, _on_saved)


def choose_import_archive_path(
    ctx: UiContext,
    on_chosen: Callable[[Path], None],
) -> None:
    """Open ``Gtk.FileDialog.open`` for picking a ``.utheme.zip`` archive.

    Args:
        ctx: Shared window UI context.
        on_chosen: Callback invoked on the GTK main loop with the chosen path.
    """
    filters, default_filter = _build_utheme_filter_store()
    dialog = Gtk.FileDialog(title=tr("选择本地主题归档包（.utheme.zip）"))
    dialog.set_filters(filters)
    dialog.set_default_filter(default_filter)

    def _on_opened(source: Gtk.FileDialog, result: Gio.AsyncResult) -> None:
        try:
            gfile = source.open_finish(result)
        except GLib.Error:
            return
        local_path = gfile.get_path() if gfile is not None else None
        if local_path:
            on_chosen(Path(local_path))

    dialog.open(_resolve_parent_window(ctx.parent_widget), None, _on_opened)


class _ImportPreflightDialogState:
    """Encapsulate widgets and live validation for package preflight."""

    def __init__(
        self,
        ctx: UiContext,
        report: ImportInspectionReport,
        existing_rows: Sequence[ProfileRowViewModel],
        *,
        cleanup_archive: Callable[[], None] | None = None,
        on_imported: Callable[[ImportReport], None] | None = None,
    ) -> None:
        """Build the preflight inspection ``Adw.Dialog``."""
        self._ctx = ctx
        self._report = report
        self._existing = tuple(existing_rows)
        self._cleanup_archive = cleanup_archive
        self._on_imported = on_imported
        self._import_dispatched = False
        self._cleaned_up = False
        self._vm: ImportPreflightViewModel = build_import_preflight_view(
            report, self._existing
        )
        self.dialog = Adw.Dialog(
            title=tr("主题包导入安全预检报告"),
            content_width=520,
        )
        self.dialog.connect("closed", self._on_dialog_closed)
        self.id_row = Adw.EntryRow(
            title=tr("导入目标方案 ID"),
            text=self._vm.initial_profile_id,
        )
        self.overwrite_row = Adw.SwitchRow(
            title=tr("允许覆盖同名自定义方案"),
            subtitle=tr("仅对非锁定方案生效；原生基线不可覆盖"),
            active=False,
        )
        self.feedback_label = Gtk.Label(
            wrap=True,
            xalign=0.0,
            visible=False,
            margin_top=4,
        )
        self.confirm_button = Gtk.Button(
            label=tr("确认导入"),
            sensitive=self._vm.can_confirm,
        )
        self.confirm_button.add_css_class("suggested-action")
        self._assemble()
        if self._vm.is_safe:
            self._revalidate_live()

    def _assemble(self) -> None:
        """Construct header bar, metadata, security status and target form."""
        cancel_btn = Gtk.Button(label=tr("取消"))
        cancel_btn.connect("clicked", lambda _btn: self.dialog.close())
        self.confirm_button.connect("clicked", self._on_confirm_clicked)

        header = Adw.HeaderBar(show_end_title_buttons=False)
        header.pack_start(cancel_btn)
        header.pack_end(self.confirm_button)

        body_box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=14,
            margin_top=16,
            margin_bottom=16,
            margin_start=16,
            margin_end=16,
        )
        body_box.append(self._build_metadata_group())
        body_box.append(self._build_security_group())
        if self._vm.is_safe:
            body_box.append(self._build_target_group())
            body_box.append(self.feedback_label)

        scrolled = Gtk.ScrolledWindow(
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            propagate_natural_height=True,
            max_content_height=460,
            child=body_box,
        )
        toolbar_view = Adw.ToolbarView()
        toolbar_view.add_top_bar(header)
        toolbar_view.set_content(scrolled)
        self.dialog.set_child(toolbar_view)

    def _build_metadata_group(self) -> Adw.PreferencesGroup:
        """Build the package metadata summary group."""
        group = Adw.PreferencesGroup(
            title=tr("主题包元信息"),
            description=tr("归档文件：{name}", name=self._vm.archive_name),
        )
        for title, subtitle in (
            (
                tr("方案名称与版本"),
                f"{self._vm.name} (v{self._vm.version})",
            ),
            (tr("作者"), self._vm.author),
            (tr("描述"), self._vm.description),
            (tr("预计解压规模"), self._vm.size_summary),
            (tr("内含扩展配置"), self._vm.extension_settings_summary),
        ):
            row = Adw.ActionRow(title=title, subtitle=subtitle)
            row.set_use_markup(False)
            group.add(row)
        return group

    def _build_security_group(self) -> Adw.PreferencesGroup:
        """Build the security check status, blockers and extension group."""
        group = Adw.PreferencesGroup(title=tr("安全预检与依赖检查"))
        status_row = Adw.ActionRow(
            title=tr("安全状态：{badge}", badge=self._vm.status_badge),
            subtitle=self._vm.status_summary,
        )
        status_row.set_use_markup(False)
        badge = Gtk.Label(label=self._vm.status_badge, valign=Gtk.Align.CENTER)
        badge.add_css_class("caption")
        badge.add_css_class("accent" if self._vm.is_safe else "error")
        status_row.add_suffix(badge)
        group.add(status_row)

        for reason in self._vm.blocking_reasons:
            err_row = Adw.ActionRow(title=tr("拦截原因"), subtitle=reason)
            err_row.set_use_markup(False)
            err_row.add_css_class("error")
            group.add(err_row)

        if self._vm.missing_extensions:
            count = len(self._vm.missing_extensions)
            expander = Adw.ExpanderRow(
                title=tr(
                    "本机未安装的托管扩展（共 {count} 项，应用时自动跳过）",
                    count=count,
                ),
                subtitle=tr("导入后可在「我的方案」或「主题商店」一键补齐"),
            )
            expander.set_use_markup(False)
            expander.set_expanded(True)
            for ext_label in self._vm.missing_extensions:
                sub_row = Adw.ActionRow(title=ext_label)
                sub_row.set_use_markup(False)
                expander.add_row(sub_row)
            group.add(expander)

        for warn in self._vm.warnings:
            warn_row = Adw.ActionRow(title=tr("预检提示"), subtitle=warn)
            warn_row.set_use_markup(False)
            group.add(warn_row)
        return group

    def _build_target_group(self) -> Adw.PreferencesGroup:
        """Build the editable target ID and overwrite option group."""
        group = Adw.PreferencesGroup(
            title=tr("导入目标设置"),
            description=tr("若与本地已有方案重名，可直接修改为新的方案 ID。"),
        )
        self.id_row.connect("changed", lambda _e: self._revalidate_live())
        self.overwrite_row.connect(
            "notify::active", lambda _r, _p: self._revalidate_live()
        )
        group.add(self.id_row)
        group.add(self.overwrite_row)
        return group

    def _revalidate_live(self) -> None:
        """Update button sensitivity and inline notice as target ID changes."""
        try:
            validate_import_target_form(
                self._report,
                self.id_row.get_text(),
                overwrite=self.overwrite_row.get_active(),
                existing_profiles=self._existing,
            )
        except ThemeCraftError as error:
            self.confirm_button.set_sensitive(False)
            self.feedback_label.set_label(str(error))
            self.feedback_label.add_css_class("error")
            self.feedback_label.set_visible(True)
            return
        self.confirm_button.set_sensitive(True)
        self.feedback_label.set_visible(False)

    def _on_confirm_clicked(self, _button: Gtk.Button) -> None:
        """Validate target request and dispatch ``import_package``."""
        try:
            request = validate_import_target_form(
                self._report,
                self.id_row.get_text(),
                overwrite=self.overwrite_row.get_active(),
                existing_profiles=self._existing,
            )
        except ThemeCraftError as error:
            feedback = format_error_feedback(error)
            self.feedback_label.set_label(feedback.detail)
            self.feedback_label.set_visible(True)
            self._ctx.show_toast(feedback.toast)
            return

        self._import_dispatched = True
        self.dialog.close()
        self._dispatch_import(request)

    def _run_cleanup_once(self) -> None:
        """Invoke ``cleanup_archive`` at most once for temporary downloads."""
        if self._cleaned_up or self._cleanup_archive is None:
            return
        self._cleaned_up = True
        self._cleanup_archive()

    def _on_dialog_closed(self, _dialog: Adw.Dialog) -> None:
        """Clean up temporary store archives if preflight was cancelled."""
        if not self._import_dispatched:
            self._run_cleanup_once()

    def _dispatch_import(self, request: ImportTargetRequest) -> None:
        """Execute ``service.import_package`` on the background worker."""
        archive_path = self._report.archive_path

        def _work() -> ImportReport:
            try:
                return self._ctx.service.import_package(
                    archive_path,
                    target_id=request.target_id,
                    overwrite=request.overwrite,
                )
            finally:
                self._run_cleanup_once()

        def _done(imported: ImportReport) -> None:
            msg = (
                tr(
                    "已覆盖导入主题方案「{name}」（{profile_id}）",
                    name=imported.profile.name,
                    profile_id=imported.profile.profile_id,
                )
                if imported.overwritten
                else tr(
                    "已导入主题方案「{name}」（{profile_id}）",
                    name=imported.profile.name,
                    profile_id=imported.profile.profile_id,
                )
            )
            self._ctx.show_toast(msg)
            if self._on_imported is not None:
                self._on_imported(imported)

        started = self._ctx.run_task(
            tr(
                "正在安全导入主题方案「{target_id}」",
                target_id=request.target_id,
            ),
            _work,
            on_done=_done,
        )
        if not started:
            self._run_cleanup_once()


def present_import_preflight_dialog(
    ctx: UiContext,
    report: ImportInspectionReport,
    *,
    cleanup_archive: Callable[[], None] | None = None,
    on_imported: Callable[[ImportReport], None] | None = None,
) -> None:
    """Present the modal ``.utheme.zip`` preflight inspection dialog.

    Args:
        ctx: Shared window UI context.
        report: Read-only preflight inspection report.
        cleanup_archive: Optional callback deleting temporary store files once
            import finishes or the dialog is dismissed.
        on_imported: Optional callback invoked on the main loop once the
            archive is successfully imported.
    """
    existing_rows = build_profile_rows(ctx.service)
    state = _ImportPreflightDialogState(
        ctx,
        report,
        existing_rows,
        cleanup_archive=cleanup_archive,
        on_imported=on_imported,
    )
    state.dialog.present(ctx.parent_widget)


class _SaveTweaksAsDialogState:
    """Modal dialog saving baseline + tweaks into a new profile."""

    def __init__(
        self,
        ctx: UiContext,
        existing_rows: Sequence[ProfileRowViewModel],
    ) -> None:
        """Build the 'Save Tweaks As New Profile' ``Adw.Dialog``."""
        self._ctx = ctx
        self._existing = tuple(existing_rows)
        self._locked_ids = set(LOCKED_PROFILE_IDS) | {
            row.profile_id for row in existing_rows if row.is_locked
        }
        self.dialog = Adw.Dialog(
            title=tr("将微调另存为新主题方案"),
            content_width=460,
        )
        self.id_row = Adw.EntryRow(
            title=tr("新方案 ID（小写字母、数字、连字符）")
        )
        self.name_row = Adw.EntryRow(title=tr("显示名称"))
        self.desc_row = Adw.EntryRow(title=tr("方案描述（可选）"))
        self.error_label = Gtk.Label(
            wrap=True,
            xalign=0.0,
            visible=False,
            margin_top=8,
        )
        self.error_label.add_css_class("error")
        self.save_button = Gtk.Button(label=tr("另存并激活"))
        self.save_button.add_css_class("suggested-action")
        self._assemble()

    def _assemble(self) -> None:
        """Construct header bar and form inputs."""
        cancel_btn = Gtk.Button(label=tr("取消"))
        cancel_btn.connect("clicked", lambda _btn: self.dialog.close())
        self.save_button.connect("clicked", self._on_save_clicked)

        header = Adw.HeaderBar(show_end_title_buttons=False)
        header.pack_start(cancel_btn)
        header.pack_end(self.save_button)

        group = Adw.PreferencesGroup(
            description=tr(
                "以当前基线方案叠加上未保存的视觉微调创建全新方案，"
                "原基线方案（如 Ubuntu 原生）保持完好无损。"
            )
        )
        group.add(self.id_row)
        group.add(self.name_row)
        group.add(self.desc_row)

        box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=8,
            margin_top=16,
            margin_bottom=16,
            margin_start=16,
            margin_end=16,
        )
        box.append(group)
        box.append(self.error_label)

        toolbar_view = Adw.ToolbarView()
        toolbar_view.add_top_bar(header)
        toolbar_view.set_content(box)
        self.dialog.set_child(toolbar_view)
        self.id_row.connect("changed", self._on_id_changed)

    def _on_id_changed(self, _entry: Adw.EntryRow) -> None:
        """Guard against locked profile IDs interactively."""
        candidate = self.id_row.get_text().strip()
        if candidate in self._locked_ids:
            self.save_button.set_sensitive(False)
            self.error_label.set_label(
                tr(
                    "方案「{profile_id}」已锁定，不可覆盖。",
                    profile_id=candidate,
                )
            )
            self.error_label.set_visible(True)
            return
        self.save_button.set_sensitive(True)
        self.error_label.set_visible(False)

    def _on_save_clicked(self, _button: Gtk.Button) -> None:
        """Validate form fields and dispatch ``save_tweaks_as_profile``."""
        try:
            request = validate_save_profile_form(
                self.id_row.get_text(),
                self.name_row.get_text(),
                self.desc_row.get_text(),
                update=False,
                existing_profiles=self._existing,
            )
        except ThemeCraftError as error:
            feedback = format_error_feedback(error)
            self.error_label.set_label(feedback.detail)
            self.error_label.set_visible(True)
            self._ctx.show_toast(feedback.toast)
            return

        self.dialog.close()

        def _work() -> ThemeProfile:
            return self._ctx.service.save_tweaks_as_profile(
                request.profile_id,
                name=request.name,
                description=request.description,
            )

        def _done(profile: ThemeProfile) -> None:
            self._ctx.show_toast(
                tr(
                    "已另存并激活新方案「{name}」（{profile_id}）",
                    name=profile.name,
                    profile_id=profile.profile_id,
                )
            )

        self._ctx.run_task(
            tr(
                "正在另存新主题方案「{profile_id}」",
                profile_id=request.profile_id,
            ),
            _work,
            on_done=_done,
        )


def present_save_tweaks_as_dialog(
    ctx: UiContext,
    existing_rows: Sequence[ProfileRowViewModel],
) -> None:
    """Present the modal dialog saving current tweaks as a new profile."""
    state = _SaveTweaksAsDialogState(ctx, existing_rows)
    state.dialog.present(ctx.parent_widget)


def _make_left_aligned_label(
    text: str, *, css_classes: Sequence[str] = ()
) -> Gtk.Label:
    """Build a strictly left-aligned wrapping ``Gtk.Label``."""
    label = Gtk.Label(
        label=text,
        xalign=0.0,
        halign=Gtk.Align.FILL,
        wrap=True,
    )
    for css in css_classes:
        label.add_css_class(css)
    return label


def _build_extension_confirm_extra_child(
    vm: ExtensionInstallConfirmViewModel,
) -> Gtk.Box:
    """Build a top-to-bottom left-aligned widget for extension lists."""
    root = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=10,
        halign=Gtk.Align.FILL,
        hexpand=True,
    )
    root.append(
        _make_left_aligned_label(
            tr(
                "仅从官方 HTTPS 仓库 extensions.gnome.org 下载白名单扩展，"
                "并在安装前校验路径安全、无符号链接及 metadata.json UUID "
                "一致性。"
            ),
            css_classes=("dim-label",),
        )
    )
    buckets = (
        (tr("需下载安装："), vm.to_download),
        (tr("已装将启用："), vm.to_enable),
        (tr("切换将自动停用："), vm.to_disable),
        (tr("待重登生效："), vm.pending_relogin),
    )
    for header, items in buckets:
        if not items:
            continue
        section = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=4,
            halign=Gtk.Align.FILL,
        )
        section.append(
            _make_left_aligned_label(header, css_classes=("heading",))
        )
        for item in items:
            item_lbl = _make_left_aligned_label(f"• {item}")
            item_lbl.set_margin_start(8)
            section.append(item_lbl)
        root.append(section)
    if vm.relogin_required:
        root.append(
            _make_left_aligned_label(
                tr(
                    "Wayland 会话提示：新下载落盘的扩展在当前 Wayland 会话中"
                    "无法由 GNOME Shell 热加载，下载完成后需注销并重新登录"
                    "桌面方可生效。"
                ),
                css_classes=("dim-label",),
            )
        )
    return root


def present_extension_install_confirm_dialog(
    ctx: UiContext,
    plan: ExtensionDeploymentPlan,
    uuids: Sequence[str],
    *,
    view_model: ExtensionInstallConfirmViewModel | None = None,
) -> None:
    """Present the pre-deployment confirmation dialog before E.G.O. downloads.

    Args:
        ctx: Shared window UI context.
        plan: Read-only 4-bucket extension deployment plan.
        uuids: Whitelisted extension UUIDs to install once confirmed.
        view_model: Optional pre-built dialog view model override.
    """
    vm = (
        view_model
        if view_model is not None
        else build_extension_install_confirm_view(plan)
    )
    target_uuids = tuple(uuids)

    def _dispatch() -> None:
        def _work() -> ExtensionInstallReport:
            return ctx.service.install_managed_extensions(target_uuids)

        def _done(report: ExtensionInstallReport) -> None:
            if any(item.pending_relogin for item in report.items):
                ctx.show_toast(
                    tr("扩展已安全下载就绪，注销并重新登录后自动生效"),
                    timeout=6,
                )
                return
            ctx.show_toast(tr("托管扩展已安装就绪"))

        ctx.run_task(
            tr("正在从 extensions.gnome.org 下载校验扩展"),
            _work,
            on_done=_done,
        )

    present_confirm_dialog(
        ctx.parent_widget,
        heading=vm.heading,
        body="",
        confirm_label=vm.confirm_label,
        cancel_label=vm.cancel_label,
        destructive=False,
        extra_child=_build_extension_confirm_extra_child(vm),
        on_confirm=_dispatch,
    )


def prompt_missing_profile_extensions(
    ctx: UiContext,
    profile_id: str,
    profile_name: str,
) -> None:
    """Prompt to download missing managed extensions needed by a profile.

    Skips ``ubuntu-native`` and silently returns when no extension needs to
    be downloaded (for example when already installed or awaiting re-login).

    Args:
        ctx: Shared window UI context.
        profile_id: Profile identifier whose extensions should be inspected.
        profile_name: Human-readable profile name shown in the dialog heading.
    """
    if profile_id == NATIVE_PROFILE_ID:
        return
    try:
        plan = ctx.service.plan_profile_extensions(profile_id)
    except ThemeCraftError as error:
        ctx.show_error(error)
        return
    if not should_prompt_missing_extensions(plan):
        return
    vm = build_missing_extensions_prompt_view(profile_name, plan)
    present_extension_install_confirm_dialog(
        ctx,
        plan,
        plan.to_download,
        view_model=vm,
    )
