"""Filesystem helpers: atomic writes, bounded reads, hashing and locking."""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import tempfile
from collections.abc import Iterator, Mapping
from datetime import datetime, timezone
from pathlib import Path

from theme_craft.errors import ManifestError, SwitchInProgressError

_CHUNK_SIZE = 64 * 1024


def utc_timestamp() -> str:
    """Return the current UTC time as an ISO-8601 string."""
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def atomic_write_text(path: Path, content: str) -> None:
    """Write ``content`` to ``path`` atomically (temp file + rename).

    Args:
        path: Destination file; parent directories are created.
        content: Text to write (UTF-8).
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(  # noqa: SIM115 - closed below
        mode="w",
        encoding="utf-8",
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
        delete=False,
    )
    temp_path = Path(handle.name)
    try:
        with handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        temp_path.replace(path)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise


def atomic_write_json(path: Path, data: Mapping[str, object]) -> None:
    """Serialise ``data`` as pretty UTF-8 JSON and write it atomically.

    Args:
        path: Destination file.
        data: JSON-serialisable mapping.
    """
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    atomic_write_text(path, text)


def read_json(path: Path, max_bytes: int) -> object:
    """Read a JSON document, refusing files larger than ``max_bytes``.

    Args:
        path: File to read.
        max_bytes: Maximum accepted file size.

    Returns:
        The decoded JSON value.

    Raises:
        ManifestError: If the file is too large, unreadable or invalid.
    """
    try:
        size = path.stat().st_size
        if size > max_bytes:
            raise ManifestError(f"文件过大（{size} 字节）：{path}")
        return json.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise ManifestError(f"无法读取 {path}：{error}") from error
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise ManifestError(f"JSON 格式错误 {path}：{error}") from error


def file_sha256(path: Path) -> str:
    """Return the SHA-256 hex digest of a regular file.

    Args:
        path: File to hash.

    Returns:
        Hex digest.
    """
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(_CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def tree_sha256(root: Path) -> str:
    """Return a digest covering every relative path and file in ``root``.

    Args:
        root: Directory to hash.

    Returns:
        Hex digest that changes if any name, link or content changes.
    """
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            digest.update(f"L:{relative}->{path.readlink()}\n".encode())
        elif path.is_file():
            digest.update(f"F:{relative}:{file_sha256(path)}\n".encode())
        else:
            digest.update(f"D:{relative}\n".encode())
    return digest.hexdigest()


@contextlib.contextmanager
def exclusive_lock(lock_path: Path) -> Iterator[None]:
    """Hold a non-blocking exclusive ``flock`` for the ``with`` block.

    Args:
        lock_path: Lock file; created if missing.

    Yields:
        Nothing; the lock is released on exit.

    Raises:
        SwitchInProgressError: If another process holds the lock.
    """
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+") as stream:
        try:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise SwitchInProgressError(
                "另一个 Theme Craft 进程正在切换主题，请稍后再试"
            ) from error
        try:
            yield
        finally:
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
