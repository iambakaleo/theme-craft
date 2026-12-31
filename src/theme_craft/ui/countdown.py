"""Pure-Python 15-second auto-rollback confirmation state machine.

This module intentionally avoids importing ``gi`` so that every countdown
transition, boundary condition and idempotency guarantee can be verified
in headless CI environments.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum

from theme_craft.core.constants import NATIVE_PROFILE_ID
from theme_craft.ui.i18n import tr

DEFAULT_ROLLBACK_SECONDS = 15


class CountdownPhase(str, Enum):
    """Lifecycle phase of the post-switch confirmation dialog."""

    IDLE = "idle"
    RUNNING = "running"
    CONFIRMED = "confirmed"
    ROLLED_BACK = "rolled-back"


@dataclass(frozen=True, slots=True)
class CountdownSnapshot:
    """Immutable snapshot returned after each state machine transition.

    Attributes:
        phase: Current phase of the countdown controller.
        profile_id: Target profile being confirmed, if started.
        total_seconds: Configured countdown duration in seconds.
        remaining_seconds: Seconds left before automatic rollback.
        should_trigger_rollback: ``True`` only on the single transition
            that initiates rollback; ``False`` on all subsequent calls.
    """

    phase: CountdownPhase
    profile_id: str | None
    total_seconds: int
    remaining_seconds: int
    should_trigger_rollback: bool = False


def should_prompt_rollback(
    profile_id: str, *, protection_enabled: bool = True
) -> bool:
    """Return whether switching to ``profile_id`` requires confirmation.

    Switching back to ``ubuntu-native`` is itself the recovery target and
    therefore skips the countdown prompt.

    Args:
        profile_id: Newly applied profile identifier.
        protection_enabled: Whether the 15-second guard switch is enabled.

    Returns:
        ``True`` when the countdown confirmation dialog should appear.
    """
    return protection_enabled and profile_id != NATIVE_PROFILE_ID


class RollbackCountdownController:
    """State machine governing the post-apply auto-rollback countdown.

    Guarantees:
    - Counting down to zero triggers rollback exactly once.
    - Calling :meth:`confirm_keep` cancels the guard permanently for the
      current session; late ``tick()`` or ``dismiss()`` signals never
      trigger an unintended rollback.
    - Calling :meth:`request_rollback` or :meth:`dismiss` while running
      triggers rollback immediately and idempotently.
    """

    def __init__(
        self,
        total_seconds: int = DEFAULT_ROLLBACK_SECONDS,
        *,
        on_rollback: Callable[[], None] | None = None,
        on_keep: Callable[[], None] | None = None,
    ) -> None:
        """Initialise the controller in :attr:`CountdownPhase.IDLE`.

        Args:
            total_seconds: Positive countdown duration in seconds.
            on_rollback: Optional callback invoked at most once per cycle
                when rollback is triggered.
            on_keep: Optional callback invoked at most once per cycle
                when the user confirms keeping the theme.

        Raises:
            ValueError: If ``total_seconds`` is less than or equal to zero.
        """
        if total_seconds <= 0:
            raise ValueError("倒计时总秒数必须为正整数")
        self._total_seconds = total_seconds
        self._on_rollback = on_rollback
        self._on_keep = on_keep
        self._phase = CountdownPhase.IDLE
        self._profile_id: str | None = None
        self._remaining = 0
        self._rollback_triggered = False

    @property
    def total_seconds(self) -> int:
        """Configured countdown duration in seconds."""
        return self._total_seconds

    @property
    def remaining_seconds(self) -> int:
        """Remaining seconds before automatic rollback."""
        return self._remaining

    @property
    def phase(self) -> CountdownPhase:
        """Current phase of the countdown controller."""
        return self._phase

    @property
    def profile_id(self) -> str | None:
        """Identifier of the profile awaiting confirmation."""
        return self._profile_id

    @property
    def is_running(self) -> bool:
        """Return ``True`` while actively counting down."""
        return self._phase is CountdownPhase.RUNNING

    @property
    def kept(self) -> bool:
        """Return ``True`` if the user confirmed keeping the switch."""
        return self._phase is CountdownPhase.CONFIRMED

    @property
    def rollback_triggered(self) -> bool:
        """Return ``True`` if rollback has been triggered in this cycle."""
        return self._rollback_triggered

    def snapshot(
        self, *, should_trigger_rollback: bool = False
    ) -> CountdownSnapshot:
        """Capture the current controller state as an immutable snapshot.

        Args:
            should_trigger_rollback: Whether this transition initiated
                rollback.

        Returns:
            Current :class:`CountdownSnapshot`.
        """
        return CountdownSnapshot(
            phase=self._phase,
            profile_id=self._profile_id,
            total_seconds=self._total_seconds,
            remaining_seconds=self._remaining,
            should_trigger_rollback=should_trigger_rollback,
        )

    def start(self, profile_id: str = "") -> CountdownSnapshot:
        """Begin a new countdown session for ``profile_id``.

        Args:
            profile_id: Identifier of the profile just applied.

        Returns:
            Initial running snapshot with ``remaining_seconds`` reset.
        """
        self._profile_id = profile_id or None
        self._remaining = self._total_seconds
        self._phase = CountdownPhase.RUNNING
        self._rollback_triggered = False
        return self.snapshot()

    def tick(self) -> CountdownSnapshot:
        """Advance the countdown by one second if still running.

        Returns:
            Updated snapshot; triggers rollback when reaching zero.
        """
        if self._phase is not CountdownPhase.RUNNING:
            return self.snapshot()
        self._remaining = max(0, self._remaining - 1)
        if self._remaining == 0:
            return self._trigger_rollback()
        return self.snapshot()

    def confirm_keep(self) -> CountdownSnapshot:
        """Confirm keeping the applied profile and disarm auto-rollback.

        Returns:
            Updated snapshot in :attr:`CountdownPhase.CONFIRMED` when
            called while running; idempotent no-op otherwise.
        """
        if self._phase is not CountdownPhase.RUNNING:
            return self.snapshot()
        self._phase = CountdownPhase.CONFIRMED
        if self._on_keep is not None:
            self._on_keep()
        return self.snapshot()

    def request_rollback(self) -> CountdownSnapshot:
        """Trigger rollback immediately at the user's explicit request.

        Returns:
            Snapshot marking rollback on first active call; idempotent
            no-op if already confirmed, rolled back, or idle.
        """
        if self._phase is not CountdownPhase.RUNNING:
            return self.snapshot()
        self._remaining = 0
        return self._trigger_rollback()

    def dismiss(self) -> CountdownSnapshot:
        """Handle dialog closure or Escape key dismissal.

        Closing the dialog while still running acts as an immediate
        rollback for safety; closing after :meth:`confirm_keep` or after
        rollback has already started is a safe no-op.

        Returns:
            Updated snapshot.
        """
        if self._phase is not CountdownPhase.RUNNING:
            return self.snapshot()
        self._remaining = 0
        return self._trigger_rollback()

    def format_message(self) -> str:
        """Format the user-facing confirmation dialog body with seconds.

        Returns:
            Localized prompt string showing ``remaining_seconds``.
        """
        target = self._profile_id or tr("当前新主题")
        return tr(
            "已应用主题方案「{target}」。\n"
            "若桌面显示正常请点击「保留更改」，否则将在 "
            "{seconds} 秒后自动回滚至切换前状态。",
            target=target,
            seconds=self._remaining,
        )

    def _trigger_rollback(self) -> CountdownSnapshot:
        """Transition into ``ROLLED_BACK`` and invoke callback once."""
        self._phase = CountdownPhase.ROLLED_BACK
        self._rollback_triggered = True
        if self._on_rollback is not None:
            self._on_rollback()
        return self.snapshot(should_trigger_rollback=True)
