"""Modal Libadwaita dialogs for confirmation, profile saving and rollback."""

from __future__ import annotations

from collections.abc import Callable, Sequence

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk  # noqa: E402

from theme_craft.core.constants import LOCKED_PROFILE_IDS  # noqa: E402
from theme_craft.errors import ThemeCraftError  # noqa: E402
from theme_craft.models import SwitchReport, ThemeProfile  # noqa: E402
from theme_craft.ui.context import UiContext  # noqa: E402
from theme_craft.ui.countdown import (  # noqa: E402
    DEFAULT_ROLLBACK_SECONDS,
    RollbackCountdownController,
)
from theme_craft.ui.presenters import (  # noqa: E402
    ProfileRowViewModel,
    SaveProfileRequest,
    format_error_feedback,
    validate_save_profile_form,
)


def present_confirm_dialog(
    parent: Gtk.Widget,
    *,
    heading: str,
    body: str,
    confirm_label: str,
    destructive: bool = False,
    on_confirm: Callable[[], None],
) -> None:
    """Present a two-button confirmation ``Adw.AlertDialog``.

    Args:
        parent: Parent GTK widget.
        heading: Dialog title.
        body: Supporting warning or explanation text.
        confirm_label: Label for the affirmative button.
        destructive: Whether to style the confirm button as destructive.
        on_confirm: Callback invoked only when the user confirms.
    """
    dialog = Adw.AlertDialog(heading=heading, body=body)
    dialog.add_response("cancel", "取消")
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
            title="保存当前桌面为方案",
            content_width=460,
        )
        self.id_row = Adw.EntryRow(title="方案 ID（小写字母、数字、连字符）")
        self.name_row = Adw.EntryRow(title="显示名称")
        self.desc_row = Adw.EntryRow(title="方案描述（可选）")
        self.update_row = Adw.SwitchRow(
            title="覆盖更新已有自定义方案",
            subtitle="仅可覆盖非锁定自定义方案；原生基线不可覆盖",
        )
        self.error_label = Gtk.Label(
            wrap=True,
            xalign=0.0,
            visible=False,
            margin_top=8,
        )
        self.error_label.add_css_class("error")
        self.save_button = Gtk.Button(label="保存")
        self.save_button.add_css_class("suggested-action")
        self._assemble()

    def _assemble(self) -> None:
        """Wire the header bar, form group and input change listeners."""
        cancel_btn = Gtk.Button(label="取消")
        cancel_btn.connect("clicked", lambda _btn: self.dialog.close())
        self.save_button.connect("clicked", self._on_save_clicked)

        header = Adw.HeaderBar(show_end_title_buttons=False)
        header.pack_start(cancel_btn)
        header.pack_end(self.save_button)

        group = Adw.PreferencesGroup(
            description="仅采集外观白名单键值、托管扩展开关与受管 GTK4 资产。"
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
            self._set_error(f"方案「{candidate}」已锁定，不可创建或覆盖。")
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
            verb = "已更新" if request.update else "已保存"
            self._ctx.show_toast(
                f"{verb}主题方案「{profile.name}」（{profile.profile_id}）"
            )

        self._ctx.run_task(
            f"正在保存主题方案「{request.profile_id}」",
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
    ) -> None:
        """Create the dialog and arm the 1-second GLib timer."""
        self._ctx = ctx
        self._profile_id = profile_id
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
            heading="确认保留当前主题更改？",
            body=self.controller.format_message(),
        )
        dialog.add_response("rollback", "立即恢复")
        dialog.set_response_appearance(
            "rollback", Adw.ResponseAppearance.DESTRUCTIVE
        )
        dialog.add_response("keep", "保留更改")
        dialog.set_response_appearance(
            "keep", Adw.ResponseAppearance.SUGGESTED
        )
        dialog.set_default_response("keep")
        dialog.set_close_response("dismiss")
        dialog.connect("response", self._on_response)
        dialog.connect("closed", self._on_closed)
        return dialog

    def present(self) -> None:
        """Show the countdown dialog and start the 1-second tick source."""
        self.dialog.present(self._ctx.parent_widget)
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

    def _on_response(self, _dialog: Adw.AlertDialog, response: str) -> None:
        """Translate button responses into controller transitions."""
        self._stop_timer()
        if response == "keep":
            self.controller.confirm_keep()
        elif response == "rollback":
            self.controller.request_rollback()
        else:
            self.controller.dismiss()

    def _on_closed(self, _dialog: Adw.AlertDialog) -> None:
        """Treat direct window closure while running as rollback."""
        self._stop_timer()
        self.controller.dismiss()

    def _on_keep_confirmed(self) -> None:
        """Notify the user that the newly applied theme was kept."""
        self._ctx.show_toast(f"已保留主题方案「{self._profile_id}」")

    def _run_auto_rollback(self) -> None:
        """Schedule ``service.rollback()`` in the background worker."""

        def _done(report: SwitchReport) -> None:
            target = report.plan.profile_id
            self._ctx.show_toast(
                f"已自动回滚并恢复切换前状态（目标：{target}）",
                timeout=5,
            )

        self._ctx.run_task(
            "正在回滚并恢复切换前桌面状态",
            self._ctx.service.rollback,
            on_done=_done,
        )


def present_rollback_countdown_dialog(
    ctx: UiContext,
    profile_id: str,
    *,
    total_seconds: int = DEFAULT_ROLLBACK_SECONDS,
) -> RollbackCountdownController:
    """Present the 15-second auto-rollback confirmation dialog.

    Args:
        ctx: Shared window UI context.
        profile_id: Identifier of the profile just applied.
        total_seconds: Countdown duration in seconds (defaults to 15).

    Returns:
        Active :class:`RollbackCountdownController` driving the dialog.
    """
    session = _CountdownDialogSession(ctx, profile_id, total_seconds)
    session.present()
    return session.controller
