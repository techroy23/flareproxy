"""Console log forwarding helpers."""

import os
import re
import sys
import threading
from typing import TextIO


ANSI_ESCAPE_PATTERN = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
BELOW_INFO_LOG_PATTERN = re.compile(r"\b(?:TRACE|DEBUG)\b")


class ConsoleInfoFilter:
    """Filter below-INFO output from this process and its inherited child streams."""

    def __init__(self) -> None:
        self._stdout_descriptor: int | None = None
        self._stderr_descriptor: int | None = None
        self._source_stream: TextIO | None = None
        self._output_stream: TextIO | None = None
        self._forwarding_thread: threading.Thread | None = None

    def start(self) -> None:
        """Redirect process stdout/stderr through an INFO-level console filter."""
        if self._forwarding_thread is not None:
            raise RuntimeError("ConsoleInfoFilter is already running.")

        stdout_descriptor = sys.stdout.fileno()
        stderr_descriptor = sys.stderr.fileno()
        self._stdout_descriptor = os.dup(stdout_descriptor)
        self._stderr_descriptor = os.dup(stderr_descriptor)
        read_descriptor, write_descriptor = os.pipe()
        os.dup2(write_descriptor, stdout_descriptor)
        os.dup2(write_descriptor, stderr_descriptor)
        os.close(write_descriptor)

        self._source_stream = os.fdopen(
            read_descriptor, "r", encoding="utf-8", errors="replace"
        )
        self._output_stream = os.fdopen(
            os.dup(self._stdout_descriptor),
            "w",
            encoding="utf-8",
            errors="replace",
            buffering=1,
        )
        self._forwarding_thread = threading.Thread(
            target=forward_console_logs_at_info_level,
            args=(self._source_stream, self._output_stream),
            name="console-info-filter",
            daemon=True,
        )
        self._forwarding_thread.start()

    def stop(self) -> None:
        """Restore stdout/stderr and drain all remaining child output."""
        if self._forwarding_thread is None:
            return

        stdout_descriptor = sys.stdout.fileno()
        stderr_descriptor = sys.stderr.fileno()
        if self._stdout_descriptor is not None:
            os.dup2(self._stdout_descriptor, stdout_descriptor)
        if self._stderr_descriptor is not None:
            os.dup2(self._stderr_descriptor, stderr_descriptor)

        self._forwarding_thread.join(timeout=5)
        if self._forwarding_thread.is_alive():
            raise RuntimeError("Console log filter did not stop after stdout/stderr restoration.")

        if self._source_stream is not None:
            self._source_stream.close()
        if self._output_stream is not None:
            self._output_stream.close()
        if self._stdout_descriptor is not None:
            os.close(self._stdout_descriptor)
        if self._stderr_descriptor is not None:
            os.close(self._stderr_descriptor)

        self._forwarding_thread = None
        self._source_stream = None
        self._output_stream = None
        self._stdout_descriptor = None
        self._stderr_descriptor = None


def forward_console_logs_at_info_level(
    source_stream: TextIO,
    output_stream: TextIO = sys.stdout,
) -> None:
    """Forward child logs at INFO level and above."""
    for log_line in source_stream:
        uncolored_log_line = ANSI_ESCAPE_PATTERN.sub("", log_line)
        if BELOW_INFO_LOG_PATTERN.search(uncolored_log_line):
            continue
        output_stream.write(log_line)
        output_stream.flush()
