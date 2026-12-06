"""Source-specific normalization rules and immutable settings."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from cerberus_engine.parsing.errors import freeze


class _NotBuiltinJson(Exception):
    pass


def _freeze_shared_json(value, memo, shared):
    kind = type(value)
    if value is None or kind in (str, int, float, bool):
        return value
    if kind not in (dict, list, tuple):
        raise _NotBuiltinJson
    key = id(value)
    remember = key in shared
    if remember and key in memo:
        original, frozen = memo[key]
        if original is value:
            if frozen is None:
                raise _NotBuiltinJson
            return frozen
    if remember:
        memo[key] = (value, None)
    if kind is dict:
        if any(type(key) is not str for key in value):
            raise _NotBuiltinJson
        frozen = MappingProxyType({key: _freeze_shared_json(item, memo, shared) for key, item in value.items()})
    else:
        frozen = tuple(_freeze_shared_json(item, memo, shared) for item in value)
    if remember:
        memo[key] = (value, frozen)
    return frozen


@dataclass(frozen=True, slots=True)
class NormalizationRule:
    table: str
    column: str
    operation: str
    parameters: Mapping = field(default_factory=dict, kw_only=True)
    group: str = field(default="default", kw_only=True)
    context: Mapping = field(default_factory=dict, kw_only=True)

    def __post_init__(self):
        object.__setattr__(self, "parameters", freeze(self.parameters))
        object.__setattr__(self, "context", freeze(self.context))
        if not self.table or not self.column or not self.group:
            raise ValueError("A normalization rule needs a target and a source group")

    def derives_ground_state(self, observation):
        return (self.table == "behavior" and self.column == "on_ground"
                and self.operation == "state_boolean" and observation["common_field"] == "flight_state")


@dataclass(frozen=True, slots=True)
class RoutedRecord:
    """Keep verified Common preparation separate from the immutable v4 output."""

    _row: Mapping = field(repr=False)
    direct_records: tuple = ()
    common_records: tuple = ()
    common_bases: tuple = ()
    counts: Mapping = field(default_factory=dict)

    def __post_init__(self):
        names = ("_row", "direct_records", "common_records", "common_bases", "counts")
        try:
            memo = {}
            # Track projection roots only; most snapshot containers never repeat.
            shared = set()
            for name in ("direct_records", "common_records", "common_bases"):
                parts = getattr(self, name)
                if type(parts) in (list, tuple):
                    shared.update(id(part) for part in parts if type(part) in (dict, list, tuple))
            values = [_freeze_shared_json(getattr(self, name), memo, shared) for name in names]
        except (_NotBuiltinJson, RecursionError):
            values = [freeze(getattr(self, name)) for name in names]
        for name, value in zip(names, values):
            object.__setattr__(self, name, value)

    @property
    def row(self):
        from .context import native
        return native(self._row)
