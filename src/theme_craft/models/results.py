"""Validation results, switch plans and reports."""

from __future__ import annotations

from dataclasses import dataclass

from theme_craft.errors import ValidationError
from theme_craft.models.enums import ActionKind, Severity
from theme_craft.models.settings import SettingValue


@dataclass(frozen=True, slots=True)
class ValidationIssue:
    """One problem found while validating input.

    Attributes:
        severity: Error (blocking) or warning (informational).
        code: Machine-readable code such as ``path-traversal``.
        message: Human-readable explanation.
        field: Dotted path of the offending field, if any.
    """

    severity: Severity
    code: str
    message: str
    field: str = ""

    @classmethod
    def error(
        cls, code: str, message: str, field: str = ""
    ) -> ValidationIssue:
        """Create an error-level issue.

        Args:
            code: Machine-readable code.
            message: Human-readable explanation.
            field: Dotted path of the offending field.

        Returns:
            The new issue.
        """
        return cls(Severity.ERROR, code, message, field)

    @classmethod
    def warning(
        cls, code: str, message: str, field: str = ""
    ) -> ValidationIssue:
        """Create a warning-level issue.

        Args:
            code: Machine-readable code.
            message: Human-readable explanation.
            field: Dotted path of the offending field.

        Returns:
            The new issue.
        """
        return cls(Severity.WARNING, code, message, field)


@dataclass(frozen=True, slots=True)
class ValidationResult:
    """An immutable collection of validation issues."""

    issues: tuple[ValidationIssue, ...] = ()

    @property
    def errors(self) -> tuple[ValidationIssue, ...]:
        """Return only the error-level issues."""
        return tuple(i for i in self.issues if i.severity is Severity.ERROR)

    @property
    def warnings(self) -> tuple[ValidationIssue, ...]:
        """Return only the warning-level issues."""
        return tuple(i for i in self.issues if i.severity is Severity.WARNING)

    @property
    def is_valid(self) -> bool:
        """Return ``True`` when there is no error-level issue."""
        return not self.errors

    def merge(self, other: ValidationResult) -> ValidationResult:
        """Return a new result holding the issues of both results.

        Args:
            other: The result to append.

        Returns:
            A combined result, preserving order.
        """
        return ValidationResult(self.issues + other.issues)

    def raise_if_invalid(
        self, error_type: type[ValidationError] = ValidationError
    ) -> None:
        """Raise ``error_type`` if any error-level issue exists.

        Args:
            error_type: The ``ValidationError`` subclass to raise.

        Raises:
            ValidationError: If the result is not valid.
        """
        if self.is_valid:
            return
        details = "; ".join(_describe(issue) for issue in self.errors)
        raise error_type(details)


def _describe(issue: ValidationIssue) -> str:
    """Format an issue as ``field: message`` for error messages."""
    if issue.field:
        return f"{issue.field}: {issue.message}"
    return issue.message


@dataclass(frozen=True, slots=True)
class PlannedAction:
    """One step of a switch plan.

    Attributes:
        kind: The kind of step.
        target: Key id, extension UUID or file name.
        before: Current value (settings only).
        after: Desired value (settings only).
        description: Human-readable description.
    """

    kind: ActionKind
    target: str
    before: SettingValue | None = None
    after: SettingValue | None = None
    description: str = ""


@dataclass(frozen=True, slots=True)
class SwitchPlan:
    """The complete, ordered list of steps for one switch."""

    profile_id: str
    actions: tuple[PlannedAction, ...]
    warnings: tuple[ValidationIssue, ...] = ()


@dataclass(frozen=True, slots=True)
class SwitchReport:
    """Outcome of an ``apply`` or ``rollback`` operation."""

    plan: SwitchPlan
    dry_run: bool
    executed_actions: int
    previous_profile_id: str | None


SwitchWarning = ValidationIssue
