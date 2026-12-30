"""System adapters: the only layer that touches the desktop session."""

from theme_craft.adapters.base import (
    CommandResult,
    CommandRunner,
    SystemAdapter,
)

__all__ = ["CommandResult", "CommandRunner", "SystemAdapter"]
