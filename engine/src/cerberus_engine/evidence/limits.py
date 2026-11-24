"""Resource limits for evidence extraction."""

import shutil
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

    def write(self, target: BinaryIO, chunk: bytes) -> None:
        available = usable_space(shutil.disk_usage(self.workspace).free)
        if self.remaining is None:
            self.remaining = available
        if len(chunk) > min(available, self.remaining):
            raise ResourceLimitError(
                "INSUFFICIENT_SPACE", f"Cannot write {len(chunk)} bytes within the workspace budget.",
            )
        target.write(chunk)
        self.remaining -= len(chunk)
