"""Lightweight background thread dispatcher for non-blocking UI tasks.

Uses standard-library :class:`threading.Thread` and delegates UI callbacks
back to the GTK main loop through an injected ``main_scheduler`` (such as
``GLib.idle_add``), keeping this module free of ``gi`` imports.
"""

from __future__ import annotations

import contextlib
import functools
import threading
from collections.abc import Callable
from typing import TypeVar

ResultT = TypeVar("ResultT")
MainScheduler = Callable[[Callable[[], None]], None]
BusyListener = Callable[[bool, str], None]
ErrorLogger = Callable[[BaseException, str], None]


class BackgroundTaskRunner:
    """Serialise blocking service calls onto a worker thread safely.

    Prevents concurrent double-click submissions while a task is active and
    notifies UI listeners whenever the busy state changes.
    """

    def __init__(
        self,
        main_scheduler: MainScheduler,
        *,
        error_logger: ErrorLogger | None = None,
    ) -> None:
        """Create the task runner.

        Args:
            main_scheduler: Function scheduling a zero-argument callback on
                the UI main thread.
            error_logger: Optional callback recording background exceptions
                (for example ``ThemeCraftService.record_crash``).
        """
        self._schedule_main = main_scheduler
        self._error_logger = error_logger
        self._lock = threading.Lock()
        self._busy = False
        self._label = ""
        self._listeners: list[BusyListener] = []

    @property
    def is_busy(self) -> bool:
        """Return whether a background task is currently executing."""
        with self._lock:
            return self._busy

    @property
    def current_label(self) -> str:
        """Return the progress label of the running task, if any."""
        with self._lock:
            return self._label

    def subscribe_busy(self, listener: BusyListener) -> None:
        """Register a main-thread listener for ``(is_busy, label)`` updates.

        Args:
            listener: Callback receiving ``is_busy`` and task description.
        """
        self._listeners.append(listener)

    def unsubscribe_busy(self, listener: BusyListener) -> None:
        """Remove a previously registered busy-state listener if present.

        Args:
            listener: Listener callback to remove.
        """
        if listener in self._listeners:
            self._listeners.remove(listener)

    def submit(
        self,
        label: str,
        work: Callable[[], ResultT],
        *,
        on_success: Callable[[ResultT], None],
        on_error: Callable[[BaseException], None],
    ) -> bool:
        """Start ``work`` in a background thread if idle.

        Args:
            label: Human-readable progress message shown while busy.
            work: Blocking callable invoking :class:`ThemeCraftService`.
            on_success: Main-thread callback receiving ``work()``'s result.
            on_error: Main-thread callback receiving any raised error.

        Returns:
            ``True`` if the task was accepted and started; ``False`` if
            another task is already running.
        """
        with self._lock:
            if self._busy:
                return False
            self._busy = True
            self._label = label

        self._notify_busy(True, label)
        worker = threading.Thread(
            target=self._run_worker,
            args=(label, work, on_success, on_error),
            daemon=True,
        )
        worker.start()
        return True

    def _run_worker(
        self,
        label: str,
        work: Callable[[], ResultT],
        on_success: Callable[[ResultT], None],
        on_error: Callable[[BaseException], None],
    ) -> None:
        """Execute ``work`` off the main thread and schedule completion."""
        try:
            result = work()
        except Exception as error:  # noqa: BLE001 - worker boundary
            if self._error_logger is not None:
                with contextlib.suppress(Exception):
                    self._error_logger(error, label)
            self._schedule_main(
                functools.partial(self._finish_error, error, on_error)
            )
            return
        self._schedule_main(
            functools.partial(self._finish_ok, result, on_success)
        )

    def _finish_ok(
        self, result: ResultT, on_success: Callable[[ResultT], None]
    ) -> None:
        """Release busy lock on the main thread and deliver ``result``."""
        self._clear_busy()
        on_success(result)

    def _finish_error(
        self,
        error: BaseException,
        on_error: Callable[[BaseException], None],
    ) -> None:
        """Release busy lock on the main thread and deliver ``error``."""
        self._clear_busy()
        on_error(error)

    def _clear_busy(self) -> None:
        """Reset internal busy flags and notify listeners."""
        with self._lock:
            self._busy = False
            self._label = ""
        self._notify_busy(False, "")

    def _notify_busy(self, is_busy: bool, label: str) -> None:
        """Broadcast busy state to every registered UI listener."""
        for listener in self._listeners:
            listener(is_busy, label)
