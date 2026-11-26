"""Extraction definitions keep plugins independent of readers and databases."""

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field

from cerberus_engine.parsing.errors import freeze
from cerberus_engine.parsing.models import ReadRecord
from .decoder import DecoderContext, DecoderInput


@dataclass(frozen=True, slots=True)
class CompanionBinding:
    suffix: str | None
    role: str
    required: bool
    relation_type: str
    require_adjacent_name: bool = False
    block_if_registered: bool = False
    verified_file_key: str | None = None


@dataclass(frozen=True, slots=True)
class DetectionBinding:
    artifact_key: str
    format_version: str | None
    aircraft_model: str | None = None
    manufacturer: str | None = None
    companions: tuple[CompanionBinding, ...] = ()
    data_format: str | None = None
    format_variant: str | None = None

    def __post_init__(self):
        object.__setattr__(self, "companions", tuple(self.companions))


@dataclass(frozen=True, slots=True)
class ExtractionDefinition:
    file_role: str
    reader_id: str
    record_kind: str
    options: Mapping = field(default_factory=dict)
    decoder: Callable[[ReadRecord], ReadRecord | Iterable[ReadRecord] | None] | None = None
    decoder_with_context: Callable[[ReadRecord, DecoderContext], ReadRecord | Iterable[ReadRecord] | None] | None = None
    file_decoder: Callable[[DecoderInput], Iterable[ReadRecord]] | None = None
    context: Mapping = field(default_factory=dict)

    def __post_init__(self):
        object.__setattr__(self, "options", freeze(self.options))
        object.__setattr__(self, "context", freeze(self.context))


@dataclass(frozen=True, slots=True)
class PluginSpec:
    plugin_id: str
    plugin_version: str
    profile_key: str
    profile_version: str
    parser_ruleset_version: str
    output_contract_version: str
    extractions: tuple[ExtractionDefinition, ...]
    detection_bindings: tuple[DetectionBinding, ...] = ()

    def __post_init__(self):
        object.__setattr__(self, "extractions", tuple(self.extractions))
        object.__setattr__(self, "detection_bindings", tuple(self.detection_bindings))
