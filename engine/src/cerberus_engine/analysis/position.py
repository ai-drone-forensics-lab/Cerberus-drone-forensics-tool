"""Step 2: the position and height of each record, and whether the position can be used.

Normalization has already stored degrees, metres and the takeoff origin in the COMMON DB, so the values are
taken as they are together with the COMMON value_basis they refer to (pos_basis_ref, height_basis_ref).
Nothing is converted or filled from another record here. The step decides the kind of the position and its
status, by the same test for every aircraft:

    zero_coord    latitude and longitude are both 0
    axis_unknown  local coordinates whose basis is not a north-east-up frame (COMMON frame SOURCE_LOCAL keeps
                  the axes of the source)
    valid         none of the above

Latitude and longitude are degrees under both COMMON frames, WGS84 and GNSS_NATIVE; which one applies stays
readable through pos_basis_ref. Values outside their range cannot reach this step: the COMMON DB refuses them.
COMMON position_status keeps the text or code of each manufacturer, which has no common reading, so it is not
used and gps_invalid is not given.
A record whose rows carry two different positions gets none, because norm_record holds one per record.
"""

from dataclasses import dataclass

from .common_db import PositionRow

RULE_VERSION = "0.2.0"
GNSS, VIO = "gnss", "vio"
VALID, ZERO_COORD, AXIS_UNKNOWN = "valid", "zero_coord", "axis_unknown"
# COMMON height_ref values and the height_ref of the analysis DB. Any other value is unknown.
HEIGHT_REF = {"msl": "msl", "relative": "relative", "takeoff_relative": "relative", "local": "local"}
LOCAL_FRAMES = ("NEU", "WGS84+NEU")


@dataclass(frozen=True, slots=True)
class Position:
    pos_kind: str | None
    lat: float | None
    lon: float | None
    x_m: float | None
    y_m: float | None
    pos_basis_ref: str | None
    alt_m: float | None
    height_ref: str | None
    height_basis_ref: str | None
    pos_status: str | None

    @property
    def usable(self) -> bool:
        return self.pos_status == VALID


def check(rows: tuple[PositionRow, ...], frames: dict[str, str]) -> tuple[Position | None, bool]:
    """Position of a record from its time_position rows, and whether the rows disagree."""
    if not rows:
        return None, False
    if len(rows) > 1:
        return None, True
    row = rows[0]
    has_gnss = row.latitude_deg is not None
    has_local = row.position_x_m is not None or row.position_y_m is not None
    kind = GNSS if has_gnss else VIO if has_local else None
    status = None
    if kind == GNSS:
        status = ZERO_COORD if row.latitude_deg == 0 and row.longitude_deg == 0 else VALID
    elif kind == VIO:
        status = VALID if frames.get(row.pos_basis_id) in LOCAL_FRAMES else AXIS_UNKNOWN
    height_ref = None if row.height_m is None else HEIGHT_REF.get(row.height_ref or "", "unknown")
    return Position(
        kind, row.latitude_deg, row.longitude_deg, row.position_x_m, row.position_y_m,
        row.pos_basis_id if kind is not None else None, row.height_m, height_ref,
        row.height_basis_id if row.height_m is not None else None, status,
    ), False
