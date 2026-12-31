"""Unit tests for the 15-second rollback countdown and background runner."""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path

import pytest

from theme_craft.core.constants import NATIVE_PROFILE_ID
from theme_craft.errors import Gtk4ConflictError
from theme_craft.ui.async_runner import BackgroundTaskRunner
from theme_craft.ui.countdown import (
    DEFAULT_ROLLBACK_SECONDS,
    CountdownPhase,
    RollbackCountdownController,
    should_prompt_rollback,
)


def test_15_second_countdown_decrements_and_rolls_back_at_zero() -> None:
    rollbacks: list[str] = []
    controller = RollbackCountdownController(
        on_rollback=lambda: rollbacks.append("rollback"),
    )
    assert controller.total_seconds == DEFAULT_ROLLBACK_SECONDS == 15
    assert controller.phase is CountdownPhase.IDLE
    assert controller.is_running is False

    initial = controller.start("mac-light")
    assert initial.phase is CountdownPhase.RUNNING
    assert initial.profile_id == "mac-light"
    assert initial.remaining_seconds == 15
    assert initial.should_trigger_rollback is False
    assert "mac-light" in controller.format_message()
    assert "15 秒" in controller.format_message()

    for expected in range(14, 0, -1):
        snap = controller.tick()
        assert snap.phase is CountdownPhase.RUNNING
        assert snap.remaining_seconds == expected
        assert snap.should_trigger_rollback is False
        assert rollbacks == []

    final = controller.tick()
    assert final.remaining_seconds == 0
    assert final.phase is CountdownPhase.ROLLED_BACK
    assert final.should_trigger_rollback is True
    assert controller.is_running is False
    assert controller.rollback_triggered is True
    assert rollbacks == ["rollback"]

    # Trailing ticks, dismiss or manual rollback calls are idempotent no-ops.
    assert controller.tick().should_trigger_rollback is False
    assert controller.dismiss().should_trigger_rollback is False
    assert controller.request_rollback().should_trigger_rollback is False
    assert rollbacks == ["rollback"]


def test_confirm_keep_cancels_rollback_and_ignores_late_signals() -> None:
    rollbacks = 0
    keeps = 0

    def _on_rollback() -> None:
        nonlocal rollbacks
        rollbacks += 1

    def _on_keep() -> None:
        nonlocal keeps
        keeps += 1

    controller = RollbackCountdownController(
        total_seconds=15,
        on_rollback=_on_rollback,
        on_keep=_on_keep,
    )
    controller.start("nord-dark")
    for _ in range(4):
        controller.tick()
    assert controller.remaining_seconds == 11

    kept_snap = controller.confirm_keep()
    assert kept_snap.phase is CountdownPhase.CONFIRMED
    assert kept_snap.should_trigger_rollback is False
    assert controller.kept is True
    assert controller.is_running is False
    assert keeps == 1
    assert rollbacks == 0

    # Late ticks, dialog close signal, or duplicate clicks must do nothing.
    for _ in range(20):
        late_tick = controller.tick()
        assert late_tick.should_trigger_rollback is False
    assert controller.dismiss().should_trigger_rollback is False
    assert controller.request_rollback().should_trigger_rollback is False
    assert controller.confirm_keep().should_trigger_rollback is False
    assert rollbacks == 0
    assert keeps == 1
    assert controller.rollback_triggered is False


def test_request_rollback_triggers_immediately_without_duplicate() -> None:
    rollbacks = 0

    def _on_rollback() -> None:
        nonlocal rollbacks
        rollbacks += 1

    controller = RollbackCountdownController(on_rollback=_on_rollback)
    controller.start("dracula")
    controller.tick()

    snap = controller.request_rollback()
    assert snap.phase is CountdownPhase.ROLLED_BACK
    assert snap.remaining_seconds == 0
    assert snap.should_trigger_rollback is True
    assert rollbacks == 1

    # Dialog 'closed' signal firing right after 'response' must not re-trigger.
    after_close = controller.dismiss()
    assert after_close.should_trigger_rollback is False
    assert controller.tick().should_trigger_rollback is False
    assert controller.request_rollback().should_trigger_rollback is False
    assert rollbacks == 1


def test_dismiss_while_running_triggers_immediate_rollback_once() -> None:
    rollbacks = 0

    def _on_rollback() -> None:
        nonlocal rollbacks
        rollbacks += 1

    controller = RollbackCountdownController(
        total_seconds=5,
        on_rollback=_on_rollback,
    )
    controller.start("catppuccin")

    closed = controller.dismiss()
    assert closed.phase is CountdownPhase.ROLLED_BACK
    assert closed.remaining_seconds == 0
    assert closed.should_trigger_rollback is True
    assert rollbacks == 1

    # Subsequent dismiss, tick or late keep cannot fire rollback or mark kept.
    assert controller.dismiss().should_trigger_rollback is False
    assert controller.tick().should_trigger_rollback is False
    assert controller.confirm_keep().phase is CountdownPhase.ROLLED_BACK
    assert controller.kept is False
    assert rollbacks == 1


def test_invalid_duration_idle_calls_and_session_restart() -> None:
    with pytest.raises(ValueError, match="正整数"):
        RollbackCountdownController(total_seconds=0)
    with pytest.raises(ValueError, match="正整数"):
        RollbackCountdownController(total_seconds=-3)

    rollbacks = 0

    def _on_rollback() -> None:
        nonlocal rollbacks
        rollbacks += 1

    controller = RollbackCountdownController(
        total_seconds=2,
        on_rollback=_on_rollback,
    )
    assert controller.tick().phase is CountdownPhase.IDLE
    assert controller.confirm_keep().phase is CountdownPhase.IDLE
    assert controller.request_rollback().phase is CountdownPhase.IDLE
    assert controller.dismiss().phase is CountdownPhase.IDLE
    assert rollbacks == 0

    controller.start("first")
    controller.request_rollback()
    assert rollbacks == 1

    restarted = controller.start("second")
    assert restarted.phase is CountdownPhase.RUNNING
    assert restarted.remaining_seconds == 2
    assert controller.rollback_triggered is False


def test_should_prompt_rollback_skips_native_and_honors_switch() -> None:
    assert should_prompt_rollback("mac-light", protection_enabled=True) is True
    assert (
        should_prompt_rollback("mac-light", protection_enabled=False) is False
    )
    assert (
        should_prompt_rollback(NATIVE_PROFILE_ID, protection_enabled=True)
        is False
    )
    assert (
        should_prompt_rollback(NATIVE_PROFILE_ID, protection_enabled=False)
        is False
    )


def test_background_task_runner_serializes_and_delivers_results() -> None:
    scheduled: list[Callable[[], None]] = []
    scheduled_event = threading.Event()

    def _capture_main(callback: Callable[[], None]) -> None:
        scheduled.append(callback)
        scheduled_event.set()

    runner = BackgroundTaskRunner(_capture_main)
    busy_states: list[tuple[bool, str]] = []
    runner.subscribe_busy(
        lambda busy, label: busy_states.append((busy, label))
    )

    gate = threading.Event()
    started_worker = threading.Event()
    results: list[str] = []
    errors: list[BaseException] = []

    def _slow_work() -> str:
        started_worker.set()
        gate.wait(timeout=2.0)
        return "done"

    accepted = runner.submit(
        "正在应用",
        _slow_work,
        on_success=results.append,
        on_error=errors.append,
    )
    assert accepted is True
    assert runner.is_busy is True
    assert runner.current_label == "正在应用"
    assert started_worker.wait(timeout=2.0)

    # Concurrent double-click must be rejected while busy.
    duplicate = runner.submit(
        "重复点击",
        lambda: "ignored",
        on_success=results.append,
        on_error=errors.append,
    )
    assert duplicate is False

    gate.set()
    assert scheduled_event.wait(timeout=2.0)
    while scheduled:
        scheduled.pop(0)()

    assert runner.is_busy is False
    assert runner.current_label == ""
    assert results == ["done"]
    assert errors == []
    assert busy_states == [(True, "正在应用"), (False, "")]

    # Error path unlocks runner and forwards domain exception to on_error.
    scheduled_event.clear()

    def _failing_work() -> str:
        raise Gtk4ConflictError("gtk.css 已存在")

    assert runner.submit(
        "测试冲突",
        _failing_work,
        on_success=results.append,
        on_error=errors.append,
    )
    assert scheduled_event.wait(timeout=2.0)
    while scheduled:
        scheduled.pop(0)()

    assert runner.is_busy is False
    assert len(errors) == 1
    assert isinstance(errors[0], Gtk4ConflictError)


def test_countdown_dialog_uses_choose_without_closed_race() -> None:
    """Ensure countdown uses choose() and never binds closed signal."""
    dialogs_path = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "theme_craft"
        / "ui"
        / "dialogs.py"
    )
    source = dialogs_path.read_text(encoding="utf-8")
    cls_body = source.split("class _CountdownDialogSession:", 1)[1].split(
        "\ndef present_rollback_countdown_dialog(", 1
    )[0]
    assert "self.dialog.choose(" in cls_body
    assert "dialog.choose_finish(" in cls_body
    assert 'connect("closed"' not in cls_body
    assert 'connect_after("closed"' not in cls_body
