"""Canonical serialization for FIMI loading metadata."""

from datetime import UTC, datetime
from hashlib import sha256
import json
from plugins.fimi_x8_se.normalization.normalizer import _bad_constant, _finite_json_number, _object


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"), sort_keys=True)


def _load(value):
    return json.loads(value, object_pairs_hook=_object, parse_constant=_bad_constant,
                      parse_float=_finite_json_number)


def _digest(value):
    return sha256(_json(value).encode("utf-8")).hexdigest()


def _take(value, keys):
    return {key: value[key] for key in keys if key in value}


def _utc_now():
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
