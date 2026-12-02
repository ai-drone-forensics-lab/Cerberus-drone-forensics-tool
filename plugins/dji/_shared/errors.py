"""Stable errors raised before a record can be safely represented."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping


@dataclass(frozen=True, slots=True)
class ParseFailure:
    code: str
    message: str
    path: Path | None = None
    record_index: int | None = None
    details: Mapping[str, Any] | None = None


class ParseError(Exception):
    """Fatal input or framing error with a machine-readable code.

    Field-decoder failures are represented on ``ParsedRecord.issues`` and do
    not use this exception.  This exception is reserved for cases where the
    sidecar/binary pair cannot be trusted or safely framed.
    """

    def __init__(
        self,
        code: str,
        message: str,
        *,
        path: Path | None = None,
        record_index: int | None = None,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        self.failure = ParseFailure(
            code=code,
            message=message,
            path=path,
            record_index=record_index,
            details=details,
        )
        super().__init__(f"{code}: {message}")

    @property
    def code(self) -> str:
        return self.failure.code

    @property
    def path(self) -> Path | None:
        return self.failure.path

    @property
    def record_index(self) -> int | None:
        return self.failure.record_index

