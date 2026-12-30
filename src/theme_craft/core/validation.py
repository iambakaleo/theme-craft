"""Validation of profile ids, relative paths and wallpaper URIs."""

from __future__ import annotations

from pathlib import Path, PurePosixPath
from urllib.parse import urlparse

from theme_craft.core.constants import PROFILE_ID_PATTERN
from theme_craft.errors import InvalidProfileIdError, SafetyViolationError
from theme_craft.models.results import ValidationIssue, ValidationResult


def validate_profile_id(
    profile_id: object, field: str = "id"
) -> ValidationResult:
    """Check that ``profile_id`` is a safe, canonical profile id.

    Valid ids are 1-64 characters of ``a-z``, ``0-9`` and ``-``, and do
    not start or end with ``-``. This rules out ``..``, ``/`` and NUL.

    Args:
        profile_id: Candidate id (any type, so JSON input can be checked).
        field: Field name reported in the issue.

    Returns:
        A result with an ``invalid-id`` error if the id is not valid.
    """
    if isinstance(profile_id, str) and PROFILE_ID_PATTERN.fullmatch(
        profile_id
    ):
        return ValidationResult()
    issue = ValidationIssue.error(
        "invalid-id",
        f"非法方案 ID {profile_id!r}：只允许小写字母、数字和连字符（1-64 位，"
        "首尾不能是连字符）",
        field,
    )
    return ValidationResult((issue,))


def require_valid_profile_id(profile_id: str) -> str:
    """Return ``profile_id`` unchanged or raise if it is not valid.

    Args:
        profile_id: Candidate id.

    Returns:
        The validated id.

    Raises:
        InvalidProfileIdError: If the id is malformed.
    """
    validate_profile_id(profile_id).raise_if_invalid(InvalidProfileIdError)
    return profile_id


def validate_relative_path(value: str, field: str) -> ValidationResult:
    """Check that ``value`` is a relative path without ``..`` segments.

    Args:
        value: Path text from a manifest.
        field: Field name reported in issues.

    Returns:
        A result with a ``path-traversal`` error if the path is unsafe.
    """
    path = PurePosixPath(value)
    unsafe = (
        not value
        or "\x00" in value
        or "\\" in value
        or path.is_absolute()
        or ".." in path.parts
    )
    if not unsafe:
        return ValidationResult()
    issue = ValidationIssue.error(
        "path-traversal", f"路径必须是方案目录内的相对路径：{value!r}", field
    )
    return ValidationResult((issue,))


def validate_entry_name(value: str, field: str) -> ValidationResult:
    """Check that ``value`` is a single, safe path component.

    Args:
        value: Entry name such as ``gtk.css``.
        field: Field name reported in issues.

    Returns:
        A result with an error if the name is not a plain file name.
    """
    if value not in {"", ".", ".."} and "/" not in value and "\\" not in value:
        return validate_relative_path(value, field)
    issue = ValidationIssue.error(
        "path-traversal", f"条目名必须是单个文件名：{value!r}", field
    )
    return ValidationResult((issue,))


def resolve_inside(root: Path, relative: str) -> Path:
    """Resolve ``relative`` below ``root`` and refuse any escape.

    Symlinks are followed, so a link pointing outside ``root`` is
    rejected as well.

    Args:
        root: Trusted base directory.
        relative: Untrusted relative path.

    Returns:
        The resolved absolute path inside ``root``.

    Raises:
        SafetyViolationError: If the path escapes ``root``.
    """
    validate_relative_path(relative, "path").raise_if_invalid()
    base = root.resolve()
    candidate = (base / relative).resolve()
    if candidate != base and not candidate.is_relative_to(base):
        raise SafetyViolationError(f"路径越界：{relative!r} 不在 {base} 内")
    return candidate


def validate_wallpaper_uri(value: str, field: str) -> ValidationResult:
    """Accept ``file://`` URIs, profile-relative paths or an empty string.

    Args:
        value: Wallpaper value from a manifest.
        field: Field name reported in issues.

    Returns:
        A result with an error for remote schemes or traversal.
    """
    if value == "":
        return ValidationResult()
    scheme = urlparse(value).scheme
    if scheme == "file":
        return _validate_file_uri(value, field)
    if scheme:
        issue = ValidationIssue.error(
            "unsupported-uri",
            f"壁纸只支持 file:// 或方案内相对路径：{value!r}",
            field,
        )
        return ValidationResult((issue,))
    return validate_relative_path(value, field)


def _validate_file_uri(value: str, field: str) -> ValidationResult:
    """Require an absolute local ``file://`` URI without NUL bytes."""
    parsed = urlparse(value)
    if (
        parsed.netloc in {"", "localhost"}
        and parsed.path.startswith("/")
        and "\x00" not in value
    ):
        return ValidationResult()
    issue = ValidationIssue.error(
        "unsupported-uri", f"非法 file:// URI：{value!r}", field
    )
    return ValidationResult((issue,))


def resolve_wallpaper_uri(value: str, profile_dir: Path) -> str:
    """Turn a manifest wallpaper value into a URI usable by GNOME.

    Args:
        value: ``file://`` URI, empty string or profile-relative path.
        profile_dir: Directory of the profile.

    Returns:
        A ``file://`` URI (or the empty string).

    Raises:
        SafetyViolationError: If a relative path escapes the profile.
    """
    validate_wallpaper_uri(value, "wallpaper").raise_if_invalid()
    if value == "" or urlparse(value).scheme == "file":
        return value
    return resolve_inside(profile_dir, value).as_uri()
