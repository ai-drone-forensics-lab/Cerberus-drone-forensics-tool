"""FIMI normalization and evidence-backed correspondence."""
from .normalizer import VERSION, normalize_jsonl
from .runner import FimiNormalizationResult, normalize_mapped_handoff

__all__ = ("VERSION", "normalize_jsonl", "FimiNormalizationResult", "normalize_mapped_handoff")
