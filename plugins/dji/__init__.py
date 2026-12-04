"""Shared DJI Fly FlightRecord parsing primitives.

The package intentionally stops at parsing.  Common-field mapping and unit
normalization consume the immutable :class:`ParsedRecord` values exported
here, but are separate stages.
"""

from ._shared.decoder import (
    DecodeContext,
    DecoderRegistry,
    FieldDecodeError,
)
from .app.dji_fly.flightrecord.reader import DecryptedV1FlightRecordParser
from ._shared.errors import ParseError
from .models import (
    EvidenceFileRef,
    FieldLocator,
    FlightRecordTarget,
    IdentityEvidence,
    LocalPreparedFlightRecordTarget,
    InputProfile,
    IssueLocator,
    ParseIssue,
    ParsedField,
    ParsedRecord,
    PreparedFlightRecordTarget,
    RecordRef,
)
from .stages import (
    AnalysisKey,
    MappedRecord,
    MappedValue,
    NormalizedField,
    NormalizedRecord,
)

__all__ = [
    "DecodeContext",
    "DecoderRegistry",
    "FieldDecodeError",
    "DecryptedV1FlightRecordParser",
    "EvidenceFileRef",
    "FieldLocator",
    "FlightRecordTarget",
    "IdentityEvidence",
    "LocalPreparedFlightRecordTarget",
    "InputProfile",
    "IssueLocator",
    "ParseError",
    "ParseIssue",
    "ParsedField",
    "ParsedRecord",
    "PreparedFlightRecordTarget",
    "RecordRef",
    "AnalysisKey",
    "MappedRecord",
    "MappedValue",
    "NormalizedField",
    "NormalizedRecord",
]


