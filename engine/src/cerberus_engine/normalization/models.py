"""Source-specific normalization rules and immutable settings."""

from collections.abc import Mapping
from dataclasses import dataclass, field

from cerberus_engine.parsing.errors import freeze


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
        for name in ("_row", "direct_records", "common_records", "common_bases", "counts"):
            object.__setattr__(self, name, freeze(getattr(self, name)))

    @property
    def row(self):
        from .context import native
        return native(self._row)
