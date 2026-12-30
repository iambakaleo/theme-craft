"""Options that control a theme switch."""

from __future__ import annotations

from dataclasses import dataclass

from theme_craft.models.enums import ThemeComponent

ALL_COMPONENTS: frozenset[ThemeComponent] = frozenset(ThemeComponent)


@dataclass(frozen=True, slots=True)
class SwitchOptions:
    """User choices for one ``apply`` operation.

    Attributes:
        components: Components to switch; others are left untouched.
        dry_run: Only compute and report the plan, without side effects.
        auto_backup: Capture the native baseline first if it is missing.
    """

    components: frozenset[ThemeComponent] = ALL_COMPONENTS
    dry_run: bool = False
    auto_backup: bool = True

    def includes(self, component: ThemeComponent) -> bool:
        """Return whether ``component`` is selected for this switch.

        Args:
            component: The component to check.

        Returns:
            ``True`` if the component should be switched.
        """
        return component in self.components
