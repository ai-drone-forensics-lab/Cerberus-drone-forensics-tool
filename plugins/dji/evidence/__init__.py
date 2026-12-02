"""Read-only Evidence DB target selection shared by DJI aircraft profiles."""

from .reader import EvidenceTarget, EvidenceTargetFile, read_ready_target, read_ready_targets
from .registrar import register_aircraft_targets
from .runner import (AircraftRunResult, run_aircraft_evidence_input,
                     run_registered_aircraft_target)

__all__ = ["EvidenceTarget", "EvidenceTargetFile", "read_ready_target",
           "read_ready_targets", "register_aircraft_targets", "AircraftRunResult",
           "run_aircraft_evidence_input", "run_registered_aircraft_target"]
