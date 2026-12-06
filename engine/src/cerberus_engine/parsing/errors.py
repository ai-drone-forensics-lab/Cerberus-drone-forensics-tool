"""Structured diagnostics shared by parser components."""

from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from types import MappingProxyType
from collections.abc import Mapping
from uuid import UUID, uuid4
import base64
import struct


def freeze(value):
    value_type = type(value)
    if (value is None or value_type is str or value_type is int or value_type is float
            or value_type is bool or value_type is bytes or value_type is date or value_type is datetime):
        return value
    if value_type is dict or isinstance(value, Mapping):
        if any(not isinstance(key, str) for key in value):
            raise TypeError("Object keys must be strings")
        return MappingProxyType({key: freeze(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(freeze(item) for item in value)
    if value is None or isinstance(value, (str, int, float, bool, bytes, date)):
        return value
    raise TypeError("Unsupported raw value type")


def thaw(value):
    if isinstance(value, Mapping):
        return {key: thaw(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [thaw(item) for item in value]
    if isinstance(value, bytes):
        return {"encoding": "base64", "data": base64.b64encode(value).decode("ascii")}
    if isinstance(value, datetime):
        return {"encoding": "datetime-iso8601", "data": value.isoformat()}
    if isinstance(value, date):
        return {"encoding": "date-iso8601", "data": value.isoformat()}
    if isinstance(value, int) and not isinstance(value, bool) and abs(value) > 2**53 - 1:
        return {"encoding": "integer-decimal", "data": str(value)}
    if isinstance(value, float):
        return {"encoding": "float64-bits", "data": struct.pack(">d", value).hex()}
    return value


def utc_now():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True, slots=True)
class Diagnostic:
    code: str
    message: str
    module: str
    occurred_at: str = field(default_factory=utc_now)
    details: Mapping = field(default_factory=dict)
    scope: str = "target"
    file_ref: UUID | None = None
    locator: Mapping = field(default_factory=dict)
    severity: str = "error"
    retryable: bool = False
    error_id: UUID = field(default_factory=uuid4)

    def __post_init__(self):
        if (self.scope not in {"field", "record", "target", "run", "system"}
                or self.severity not in {"info", "warning", "error"}
                or not isinstance(self.details, Mapping) or not isinstance(self.locator, Mapping)):
            raise ValueError("Invalid diagnostic contract")
        object.__setattr__(self, "details", freeze(self.details))
        object.__setattr__(self, "locator", freeze(self.locator))

    def to_dict(self):
        result = {"code": self.code, "message": self.message, "module": self.module,
                  "occurred_at": self.occurred_at, "details": thaw(self.details),
                  "error_id": str(self.error_id), "scope": self.scope,
                  "severity": self.severity, "retryable": self.retryable,
                  "locator": thaw(self.locator)}
        if self.file_ref is not None:
            result["source_ref"] = str(self.file_ref)
        return result


class ParserError(Exception):
    def __init__(self, diagnostic: Diagnostic):
        self.diagnostic = diagnostic
        super().__init__(diagnostic.message)


def fail(code, message, module="parser.runner", **kwargs):
    return ParserError(Diagnostic(code=code, message=message, module=module, **kwargs))
