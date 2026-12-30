"""Shared GTK4 / Libadwaita window session context across tabs."""

from __future__ import annotations

from collections.abc import Callable
from typing import TypeVar

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk  # noqa: E402

from theme_craft.core.service import ThemeCraftService  # noqa: E402
from theme_craft.ui.async_runner import BackgroundTaskRunner  # noqa: E402
from theme_craft.ui.presenters import (  # noqa: E402
    ErrorFeedback,
    format_error_feedback,
)

ResultT = TypeVar("ResultT")


def _run_idle_once(callback: Callable[[], None]) -> bool:
    """Execute ``callback`` on the GTK main loop and remove the source."""
    callback()
    return bool(GLib.SOURCE_REMOVE)


def schedule_on_gtk_main(callback: Callable[[], None]) -> None:
    """Queue ``callback`` to run once on the GTK main thread.

    Args:
        callback: Zero-argument callable updating GTK widgets.
    """
    GLib.idle_add(_run_idle_once, callback)


class UiContext:
    """Coordinate background tasks, toasts, error alerts and tab refreshes."""

    def __init__(
        self,
        service: ThemeCraftService,
        parent_widget: Gtk.Widget,
        toast_overlay: Adw.ToastOverlay | None = None,
    ) -> None:
        """Initialise shared UI coordination state.

        Args:
            service: Core facade instance.
            parent_widget: Root window or page widget hosting dialogs.
            toast_overlay: Optional window-level ``Adw.ToastOverlay``.
        """
        self._service = service
        self._parent = parent_widget
        self._toast_overlay = toast_overlay
        self._runner = BackgroundTaskRunner(
            schedule_on_gtk_main,
            error_logger=lambda err, lbl: service.record_crash(
                err, context=f"ui_task:{lbl}"
            ),
        )
        self._refresh_hooks: list[Callable[[], None]] = []
        self.auto_rollback_enabled = True

    @property
    def service(self) -> ThemeCraftService:
        """Active :class:`ThemeCraftService` facade."""
        return self._service

    @property
    def parent_widget(self) -> Gtk.Widget:
        """Parent widget used to present Libadwaita modal dialogs."""
        return self._parent

    @property
    def runner(self) -> BackgroundTaskRunner:
        """Shared background thread dispatcher."""
        return self._runner

    def register_refresh(self, callback: Callable[[], None]) -> None:
        """Subscribe a tab refresh callback invoked after state changes.

        Args:
            callback: Zero-argument refresh handler.
        """
        self._refresh_hooks.append(callback)

    def refresh_all(self) -> None:
        """Trigger every registered tab refresh callback."""
        for hook in self._refresh_hooks:
            hook()

    def show_toast(self, message: str, *, timeout: int = 4) -> None:
        """Display a transient ``Adw.Toast`` notification if available.

        Args:
            message: Localized notification text.
            timeout: Toast display duration in seconds.
        """
        if self._toast_overlay is None:
            return
        toast = Adw.Toast.new(message)
        toast.set_timeout(timeout)
        self._toast_overlay.add_toast(toast)

    def show_error(self, error: BaseException) -> ErrorFeedback:
        """Map ``error`` to localized Chinese copy and present toast + dialog.

        Args:
            error: Caught domain or runtime exception.

        Returns:
            Rendered :class:`ErrorFeedback`.
        """
        feedback = format_error_feedback(error)
        self.show_toast(feedback.toast, timeout=5)
        dialog = Adw.AlertDialog(
            heading=feedback.title,
            body=feedback.detail,
        )
        dialog.add_response("close", "知道了")
        dialog.set_default_response("close")
        dialog.set_close_response("close")
        dialog.present(self._parent)
        return feedback

    def run_task(
        self,
        label: str,
        work: Callable[[], ResultT],
        *,
        on_done: Callable[[ResultT], None],
    ) -> bool:
        """Submit ``work`` to the worker thread and refresh UI afterward.

        Args:
            label: Progress banner text shown while ``work`` runs.
            work: Blocking service call executed off the main thread.
            on_done: Main-thread callback invoked after ``refresh_all()``.

        Returns:
            ``True`` if accepted; ``False`` if another task is already active.
        """

        def _handle_ok(result: ResultT) -> None:
            self.refresh_all()
            on_done(result)

        def _handle_err(error: BaseException) -> None:
            self.refresh_all()
            self.show_error(error)

        started = self._runner.submit(
            label,
            work,
            on_success=_handle_ok,
            on_error=_handle_err,
        )
        if not started:
            self.show_toast("当前已有后台任务正在执行，请稍候。")
        return started
