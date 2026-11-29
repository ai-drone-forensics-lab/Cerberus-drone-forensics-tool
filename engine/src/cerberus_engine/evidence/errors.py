"""Convert evidence errors to the engine's shared error format."""

import sqlite3
from datetime import UTC, datetime

from .limits import ResourceLimitError


class InputRegistrationCancelled(InterruptedError):
    """The caller cancelled evidence registration."""


_MESSAGES = {
    "INPUT_NOT_FOUND": "The input could not be opened because it was not found.",
    "INPUT_ACCESS_DENIED": "Permission to access the input was denied.",
    "INPUT_READ_FAILED": "The input could not be read.",
    "UNSUPPORTED_FORMAT": "The identified input format is unsupported.",
    "UNSUPPORTED_VERSION": "The identified format version is unsupported.",
    "PARSE_INVALID_HEADER": "The header violates the rules of the identified format.",
    "PARSE_TRUNCATED_RECORD": "The record could not be parsed because its data is incomplete.",
    "PARSE_CHECKSUM_MISMATCH": "The recorded checksum differs from the computed checksum.",
    "NORMALIZE_FAILED": "The value could not be normalized using the applicable rule.",
    "STORE_WRITE_FAILED": "The result could not be saved.",
    "INTERNAL_UNEXPECTED": "The operation failed unexpectedly.",
}


def _error_code(error: BaseException) -> str:
    if isinstance(error, ResourceLimitError):
        return "STORE_WRITE_FAILED" if error.reason == "INSUFFICIENT_SPACE" else "INPUT_READ_FAILED"
    if isinstance(error, FileNotFoundError):
        return "INPUT_NOT_FOUND"
    if isinstance(error, PermissionError):
        return "INPUT_ACCESS_DENIED"
    if isinstance(error, sqlite3.Error):
        name = getattr(error, "sqlite_errorname", None)
        if name in {"SQLITE_IOERR_READ", "SQLITE_IOERR_SHORT_READ"}:
            return "INPUT_READ_FAILED"
        if name in {"SQLITE_IOERR_WRITE", "SQLITE_IOERR_FSYNC", "SQLITE_IOERR_TRUNCATE"}:
            return "STORE_WRITE_FAILED"
        return "INTERNAL_UNEXPECTED"
    if isinstance(error, OSError):
        return "INPUT_READ_FAILED"
    return "INTERNAL_UNEXPECTED"


def error_detail(
    error: BaseException, *, module: str, details: dict | None = None, code: str | None = None,
) -> dict:
    """Build a common error object with a safe message and diagnostic details."""
    code = code if code is not None else _error_code(error)
    diagnostic = dict(details or {})
    if isinstance(error, ResourceLimitError):
        diagnostic.setdefault("reason", error.reason)
    detail = str(error)
    if detail:
        diagnostic.setdefault("detail", detail)
    message = _MESSAGES.get(code, _MESSAGES["INTERNAL_UNEXPECTED"])
    if isinstance(error, InputRegistrationCancelled):
        message = "Evidence registration was cancelled."
    elif isinstance(error, KeyboardInterrupt):
        message = "The operation was interrupted."
    return {
        "code": code,
        "message": message,
        "module": module,
        "occurred_at": datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "details": diagnostic,
    }
