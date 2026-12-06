"""Resource limits for evidence extraction."""

import shutil
import time
from threading import Lock
from pathlib import Path
from typing import BinaryIO


MAX_INPUT_ENTRIES = 100_000
MAX_ARCHIVE_METADATA_BYTES = 8 * 1024 * 1024
WORKSPACE_RESERVE_BYTES = 64 * 1024 * 1024


class ResourceLimitError(Exception):
    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


def check_entry_limit(count: int) -> None:
    if count > MAX_INPUT_ENTRIES:
        raise ResourceLimitError(
            "INPUT_LIMIT_EXCEEDED", f"Evidence inventory exceeds {MAX_INPUT_ENTRIES:,} entries or paths.",
        )


def usable_space(free_bytes: int) -> int:
    return max(0, free_bytes - WORKSPACE_RESERVE_BYTES)


class WorkspaceBudget:
    def __init__(self, workspace: Path):
        self.workspace = workspace
        self.remaining: int | None = None
        self._available: int | None = None
        self._checked_at = 0.0
        self._written_since_check = 0
        self._lock = Lock()

    def write(self, target: BinaryIO, chunk: bytes) -> None:
        with self._lock:
            self._write(target, chunk)

    def _write(self, target: BinaryIO, chunk: bytes) -> None:
        now = time.monotonic()
        # Bound cached free space by both time and bytes, below the 64 MiB reserve.
        if (self._available is None or now - self._checked_at >= 0.25
                or self._written_since_check + len(chunk) > 8 * 1024 * 1024
                or len(chunk) > self._available):
            self._available = usable_space(shutil.disk_usage(self.workspace).free)
            self._checked_at = now
            self._written_since_check = 0
            if self.remaining is None:
                self.remaining = self._available
        if len(chunk) > min(self._available, self.remaining):
            raise ResourceLimitError(
                "INSUFFICIENT_SPACE", f"Cannot write {len(chunk)} bytes within the workspace budget.",
            )
        target.write(chunk)
        self.remaining -= len(chunk)
        self._available -= len(chunk)
        self._written_since_check += len(chunk)
