"""The single place where Theme Craft starts external processes."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Sequence

from theme_craft.adapters.base import CommandResult
from theme_craft.core.constants import COMMAND_TIMEOUT_SECONDS
from theme_craft.errors import CommandNotFoundError, CommandTimeoutError


class SubprocessRunner:
    """Run commands with ``subprocess.run(args, shell=False)``."""

    def __init__(self, timeout: float = COMMAND_TIMEOUT_SECONDS) -> None:
        """Configure the runner.

        Args:
            timeout: Seconds before a command is aborted.
        """
        self._timeout = timeout

    def run(
        self, argv: Sequence[str], *, input_text: str | None = None
    ) -> CommandResult:
        """Execute ``argv`` without a shell and capture its output.

        Args:
            argv: Program name followed by its arguments.
            input_text: Optional standard input text passed to the process.

        Returns:
            The captured result; non-zero exit codes do not raise.

        Raises:
            CommandNotFoundError: If the program is not installed.
            CommandTimeoutError: If the command exceeds the timeout.
        """
        args = [str(part) for part in argv]
        environment = {**os.environ, "LC_ALL": "C"}
        try:
            completed = subprocess.run(  # noqa: S603 - fixed argv, no shell
                args,
                input=input_text,
                shell=False,
                check=False,
                capture_output=True,
                text=True,
                timeout=self._timeout,
                env=environment,
            )
        except FileNotFoundError as error:
            raise CommandNotFoundError(f"找不到命令：{args[0]}") from error
        except subprocess.TimeoutExpired as error:
            raise CommandTimeoutError(
                f"命令超时（{self._timeout} 秒）：{' '.join(args)}"
            ) from error
        return CommandResult(
            argv=tuple(args),
            returncode=completed.returncode,
            stdout=completed.stdout,
            stderr=completed.stderr,
        )
