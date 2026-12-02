"""Data for rules in the artifact condition table."""

from dataclasses import dataclass, field
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO

from .models import CompanionRule, DetectionContext, FormatProbe

if TYPE_CHECKING:
    from .format_rules import FormatRule
    from ..persistence.detection_store import DetectionInventory, InventoryFile


@dataclass(frozen=True, slots=True)
class CatalogProfile:
    """Bind a known parser profile to the enclosing artifact rule."""

    key: str
    version: str
    format_version: str | None = None
    aircraft_model: str | None = None
    manufacturer: str | None = None
    data_format: str | None = None
    format_variant: str | None = None
    companions: tuple[CompanionRule, ...] = ()
    content_copy_safe: bool = False


@dataclass(frozen=True, slots=True)
class Artifact:
    id: str
    paths: tuple[str, ...] = ()
    names: tuple[str, ...] = ()
    kind: str = "pending"
    evidence: dict = field(default_factory=dict)
    pending: str | None = None
    note: str | None = None
    entry_types: tuple[str, ...] = ("file",)
    check: Callable[[BinaryIO, Path], FormatProbe] | None = None
    signature: Callable[[bytes], bool] | None = None
    formats: tuple[str, ...] | None = None
    context_check: Callable[[DetectionContext, FormatProbe], FormatProbe] | None = None
    input_check: Callable[["DetectionInventory", Iterable[DetectionContext]], dict] | None = None
    requirements: tuple[str, ...] = ()
    context_check_on_unknown: bool = False
    input_source_rules: tuple[str, ...] = ()
    model_condition: str | None = None
    companions: tuple[CompanionRule, ...] = ()
    platform_hints: tuple[str, ...] = ()
    extended_signature: bool = False
    version: str = "1"
    entry_check: Callable[["InventoryFile"], FormatProbe] | None = None
    redetect_versions: tuple[str, ...] = ()
    require_observed_model: bool = False
    normalize_observed_model: Callable[[str], str] = str.casefold
    readiness_check: Callable[[FormatProbe], tuple[str, str] | None] | None = None
    integrity_formats: tuple["FormatRule", ...] = ()
    profiles: tuple[CatalogProfile, ...] = ()
