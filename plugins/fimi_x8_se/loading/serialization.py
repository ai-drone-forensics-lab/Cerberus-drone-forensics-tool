"""Canonical serialization for FIMI loading metadata."""

from datetime import UTC, datetime
from hashlib import sha256
import json
from plugins.fimi_x8_se.normalization.normalizer import _load_json


_JSON_ENCODER = json.JSONEncoder(ensure_ascii=False, allow_nan=False, separators=(",", ":"), sort_keys=True)


def _json(value):
    return _JSON_ENCODER.encode(value)


def _load(value):
    return _load_json(value)


def _digest(value):
    return sha256(_json(value).encode("utf-8")).hexdigest()


def _take(value, keys):
    return {key: value[key] for key in keys if key in value}


def _utc_now():
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
