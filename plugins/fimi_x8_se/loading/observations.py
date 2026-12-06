"""Produce the shared Common observation envelope at the storage boundary."""

from copy import deepcopy
from hashlib import sha256
import json
from math import isfinite, sqrt
from .raw_observations import KEY as RAW_KEY, box_raw_observation

from contracts.common.observations_v1 import (
    AXES,
    KEY,
    VERSION,
    validate_envelope,
    validate_semantic,
)

_MOBILE = frozenset(
    f"fimi.x8_se_2022_v2.{p}.{s}"
    for p in ("android", "ios")
    for s in (
        "playback",
        "playback_mapped",
        "playback_encrypted",
        "additional_log",
        "additional_log_encrypted",
    )
)
_BOX = "fimi.x8_se_2022_v2.aircraft.blackbox"
_RC_PLAYBACK = frozenset(p for p in _MOBILE if p.rsplit(".", 1)[-1].startswith("playback"))
_RAW_RC_RULE = "fimi.mobile.mode1.raw-neutral.v1"
_MODES = {1: "normal", 2: "auto_takeoff", 3: "auto_land", 7: "return", 11: "follow"}
_PHASES = {
    "ios": {1: "preflight", 2: "takeoff", 3: "airborne", 4: "landing", 5: "landed"},
    "android": {1: "ground", 2: "takeoff", 3: "airborne", 4: "landing"},
    "aircraft": {1: "ground", 2: "takeoff", 3: "airborne", 4: "landing"},
}


def _basis(kind, **evidence):
    return {"kind": kind, "evidence": evidence}


def _number(value):
    return type(value) in (int, float) and isfinite(value)


class _RecordTimes:
    """Time bases inserted after a new source record's SAVEPOINT.

    Never reuse across source records or after rollback. Keeping these receipts
    avoids repeatedly scanning time_position for the record being inserted.
    """

    def __init__(self, run_id, record_id):
        self.owner = run_id, record_id
        self.utc = set()
        self.relative = set()
        self.roles = {}

    def check_owner(self, attrs):
        if (attrs["common_run_id"], attrs["source_record_id"]) != self.owner:
            raise ValueError("FIMI time receipts belong to another source record.")

    def observe(self, attrs):
        self.check_owner(attrs)
        basis = attrs.get("time_basis_id")
        if attrs.get("sample_time_utc_s") is not None:
            self.utc.add(basis)
        if sum(attrs.get(key) is not None for key in (
                "boot_elapsed_s", "flight_elapsed_s", "log_elapsed_s")) == 1:
            self.relative.add(basis)


def _time(db, attrs, record_times=None):
    if record_times is not None:
        record_times.check_owner(attrs)
    basis = attrs.get("time_basis_id")
    status, reason = "available", None
    if attrs.get("sample_time_utc_s") is None or basis is None:
        if record_times is not None:
            # Preserve SQL semantics: an existing UTC row with a NULL basis
            # prevents fallback to a relative row, even though NULL is filtered.
            candidates = record_times.utc or record_times.relative
            candidates = {basis for basis in candidates if basis is not None}
        else:
            candidates = db.execute(
                """SELECT DISTINCT time_basis_id FROM time_position
                WHERE common_run_id=? AND source_record_id=? AND sample_time_utc_s IS NOT NULL""",
                (attrs["common_run_id"], attrs["source_record_id"]),
            ).fetchall()
            if not candidates:
                candidates = db.execute(
                    """SELECT DISTINCT time_basis_id FROM time_position
                    WHERE common_run_id=? AND source_record_id=? AND
                    ((boot_elapsed_s IS NOT NULL)+(flight_elapsed_s IS NOT NULL)+(log_elapsed_s IS NOT NULL))=1""",
                    (attrs["common_run_id"], attrs["source_record_id"]),
                ).fetchall()
            candidates = {v[0] for v in candidates if v[0] is not None}
        if len(candidates) == 1:
            basis = candidates.pop()
        elif len(candidates) > 1:
            basis, status, reason = None, "ambiguous", "multiple_common_time_bases"
        else:
            basis, status, reason = None, "unavailable", "no_common_time"
    kind = "unknown"
    if basis is not None:
        if record_times is not None and basis in record_times.roles:
            role = record_times.roles[basis]
        else:
            (definition,) = db.execute(
                "SELECT definition_json FROM value_basis WHERE common_run_id=? AND basis_id=?",
                (attrs["common_run_id"], basis),
            ).fetchone()
            role = json.loads(definition).get("clock_role")
            if record_times is not None:
                record_times.roles[basis] = role
        if role in ("sensor_sample", "app_record", "app_receipt_alignment"):
            kind = role
    return {
        "common_run_id": attrs["common_run_id"],
        "source_record_id": attrs["source_record_id"],
        "time_basis_id": basis,
        "kind": kind,
        "status": status,
        "reason": reason,
    }


def augment_quality(db, row, attrs, quality, *, primary_time=False, frame_height=None, record_times=None):
    """Leave normalized column/quality validation intact; enrich only stored Common JSON."""
    if (
        row["profile_revision"] != "1"
        or row["profile_id"] not in _MOBILE | {_BOX}
        or row["parsed_snapshot"]["parse_status"] != "ok"
    ):
        return quality
    owner = {k: attrs[k] for k in ("common_run_id", "source_record_id")}
    owner.update(
        source_file_ref=str(row["record_ref"]["locator"]["file_entry_id"]),
        source_input_ref=str(row["record_ref"]["locator"]["source_input_ref"]),
    )
    fields = {}
    for field in row["parsed_snapshot"]["fields"]:
        fields.setdefault(field["field_path"], []).append(field)
    envelope = {
        "schema_version": VERSION,
        "measurements": [],
        "control_axes": {"required_axes": [], "definitions": {}},
        "diagnostics": [],
    }

    def native(name):
        matches = fields.get(name, ())
        if len(matches) != 1:
            return None
        f = matches[0]
        if (
            f.get("field_status") != "ok"
            or f.get("presence") != "present"
            or f.get("value_encoding") != "native"
            or not _number(f.get("value"))
            or not f.get("locator")
        ):
            return None
        return f

    def source(f):
        return {
            "common_run_id": owner["common_run_id"],
            "source_record_id": owner["source_record_id"],
            "source_file_ref": owner["source_file_ref"],
            "field_path": f["field_path"],
            "locator_space": row["record_ref"]["locator_space"],
            "field_locator": deepcopy(f["locator"]),
        }

    def diagnostic(code, message, refs=(), **detail):
        envelope["diagnostics"].append(
            {"code": code, "message": message, "source_refs": list(refs), **detail}
        )

    def measure(name, quantity, reference):
        f = native(name)
        if f is None:
            diagnostic(
                "measurement_unavailable",
                "Missing, ambiguous or non-finite source measurement.",
                quantity=quantity,
            )
            return
        ref = source(f)
        if f.get("source_semantics", {}).get("unit") != "m" or (
            quantity != "height" and f["value"] < 0
        ):
            diagnostic(
                "measurement_rejected",
                "Source unit or domain is unsupported.",
                [ref],
                quantity=quantity,
            )
            return
        if quantity == "height" and frame_height and frame_height["value"] == f["value"]:
            reference = {k: frame_height[k] for k in ("kind", "key", "status")}
        envelope["measurements"].append(
            {
                "measurement_id": name,
                "quantity": quantity,
                "value": f["value"],
                "unit": "m",
                "value_kind": "reported",
                "reference": reference,
                "basis": _basis(
                    "source_layout_verified",
                    profile_id=row["profile_id"],
                    profile_revision=row["profile_revision"],
                    parser_version=row["parser_version"],
                ),
                "source_refs": [ref],
                "time_ref": _time(db, attrs, record_times),
            }
        )

    layout = row["record_ref"]["structure"].get("record_structure")
    if primary_time:
        home = {"kind": "home", "key": None, "status": "unconfirmed"}
        height = {"kind": "unknown", "key": None, "status": "unconfirmed"}
        if layout == "playback / 0C:02 / FcSportState":
            measure("homeDistance", "distance_from_home", home)
            measure("height", "height", height)
        elif layout == "BOX / 0x0A / 431B":
            measure("home_dist", "distance_from_home", home)
        elif layout == "BOX / 0x32 / 519B":
            measure("rel_alt", "height", height)
        elif layout == "fc / 0A:31 / 64B":
            measure("baro_alt", "height", height)
        elif layout == "BOX / 0x64 / 66B":
            for sensor in (1, 2):
                components = [native(f"acc{sensor}_{axis}") for axis in "xyz"]
                if any(
                    f is None or f.get("source_semantics", {}).get("unit") != "g"
                    for f in components
                ):
                    diagnostic(
                        "acceleration_components_unavailable",
                        "Three finite source axes in g are required.",
                        quantity="acceleration_norm",
                    )
                    continue
                envelope["measurements"].append(
                    {
                        "measurement_id": f"imu{sensor}.norm",
                        "quantity": "acceleration_norm",
                        "value": sqrt(sum(f["value"] ** 2 for f in components)),
                        "unit": "g",
                        "value_kind": "derived",
                        "reference": {
                            "kind": "sensor",
                            "key": owner["source_input_ref"]
                            + "/"
                            + owner["source_file_ref"]
                            + f"/imu{sensor}",
                            "status": "supported",
                        },
                        "basis": _basis(
                            "source_layout_verified",
                            profile_id=row["profile_id"],
                            profile_revision="1",
                            parser_version=row["parser_version"],
                        ),
                        "source_refs": [source(f) for f in components],
                        "time_ref": _time(db, attrs, record_times),
                        "derivation": {
                            "algorithm": "euclidean_norm.v1",
                            "parameters": {"components": [f["field_path"] for f in components]},
                        },
                    }
                )
    if any(axis in attrs for axis in AXES):
        envelope["control_axes"]["required_axes"] = list(AXES)
        mobile = row["platform"] in ("android", "ios")
        names = (
            ("rc0", "rc1", "rc2", "rc3")
            if mobile
            else ("stick_roll", "stick_pitch", "stick_throttle", "stick_yaw")
        )
        configuration = row["record_ref"]["structure"].get("rc_axis_profile") or "native-box-stick"
        for axis, name in zip(AXES, names):
            if axis not in attrs:
                continue
            f = native(name)
            if f is None or attrs[axis] != f["value"]:
                diagnostic(
                    "axis_source_unavailable",
                    "Control value does not match a native source field.",
                    axis=axis,
                )
                continue
            identity = sha256(
                json.dumps(
                    [owner["source_file_ref"], row["profile_id"], configuration, axis],
                    separators=(",", ":"),
                ).encode()
            ).hexdigest()
            envelope["control_axes"]["definitions"][axis] = {
                "definition_id": identity,
                "unit": "raw",
                "minimum": None,
                "maximum": None,
                "neutral_band": None,
                "direction": None,
                "basis": {
                    "unit": _basis(
                        "source_layout_verified", profile_id=row["profile_id"], field=name
                    ),
                    **{
                        k: _basis("unconfirmed", reason="No verified calibration for this scope.")
                        for k in ("range", "neutral_band", "direction")
                    },
                },
                "scope": {
                    "source_input_ref": owner["source_input_ref"],
                    "source_file_ref": owner["source_file_ref"],
                    "profile_id": row["profile_id"],
                    "profile_revision": "1",
                    "configuration_key": configuration,
                    "from_sequence": 0,
                    "until_sequence": None,
                },
                "source_refs": [source(f)],
            }
            definition = envelope["control_axes"]["definitions"][axis]
            if (row["profile_id"] in _RC_PLAYBACK
                    and configuration == row["platform"] + "-mode1"
                    and row["record_ref"]["structure"].get("record_structure") == "playback / 0B:02 / RC"
                    and type(f["value"]) is int):
                # This is the documented raw-count comparison used by the
                # scenario report, not a physical stick deadband/calibration.
                # Keep out-of-range values: the consumer marks them unknown.
                basis = _basis(
                    "source_layout_verified", rule=_RAW_RC_RULE,
                    document="plugins/fimi_x8_se/IOS_SCENARIO_SEMANTICS.md",
                    profile_id=row["profile_id"], profile_revision="1",
                    configuration=configuration, field=name,
                    interpretation="reported raw counts only; no hardware calibration or actor inference",
                )
                definition.update(minimum=0, maximum=1023, neutral_band=[512, 512])
                definition["basis"].update(range=deepcopy(basis), neutral_band=deepcopy(basis))
                definition["definition_id"] = sha256(
                    (identity + "/" + _RAW_RC_RULE).encode()
                ).hexdigest()
                diagnostic(
                    "rc_direction_unconfirmed",
                    "Raw-count neutrality is defined; physical axis direction and hardware deadband are unconfirmed.",
                    [source(f)], axis=axis,
                )
            else:
                diagnostic(
                    "rc_calibration_unconfirmed",
                    "No reviewed raw-count neutrality rule for this profile/configuration.",
                    [source(f)], axis=axis,
                )
    updated = dict(quality)
    for column in ("flight_mode", "flight_state"):
        info = quality.get(column, {})
        meaning = info.get("context", {}).get("code_meaning")
        if not meaning or column not in attrs:
            continue
        code = meaning.get("code")
        suffix = (
            _MODES.get(code)
            if column == "flight_mode"
            else _PHASES.get(row["platform"], {}).get(code)
        )
        if suffix is None:
            continue
        semantic = {
            **meaning,
            "semantic_version": 1,
            "semantic_key": ("flight.mode." if column == "flight_mode" else "flight.phase.")
            + suffix,
        }
        validate_semantic(semantic, attrs[column])
        updated[column] = {**info, "context": {**info["context"], "code_meaning": semantic}}
    for column, name in (
        ("tracking_state", "ai_vision_on"),
        ("target_detection_state", "trk_status"),
    ):
        if row["profile_id"] == _BOX and column in attrs:
            f = native(name)
            diagnostic(
                "state_semantics_unconfirmed",
                "Internal tracking code has no verified common semantic.",
                [source(f)] if f else [],
                column=column,
            )
    if (
        envelope["measurements"]
        or envelope["control_axes"]["required_axes"]
        or envelope["diagnostics"]
    ):

        def record_exists(run, record, file):
            return (
                db.execute(
                    "SELECT 1 FROM source_record WHERE common_run_id=? AND source_record_id=? AND lower(hex(source_file_ref))=?",
                    (run, record, file.replace("-", "")),
                ).fetchone()
                is not None
            )

        def basis_exists(run, basis):
            return (
                db.execute(
                    "SELECT 1 FROM value_basis WHERE common_run_id=? AND basis_id=?", (run, basis)
                ).fetchone()
                is not None
            )

        validate_envelope(
            envelope, owner=owner, record_exists=record_exists, basis_exists=basis_exists
        )
        updated[KEY] = envelope
    if row["profile_id"] == _BOX and (
        any(k in attrs for k in ("tracking_state", "target_detection_state"))
        or any(k in attrs for k in AXES)
    ):
        raw = box_raw_observation(row, source)
        if raw is not None:
            updated[RAW_KEY] = raw
    return updated
