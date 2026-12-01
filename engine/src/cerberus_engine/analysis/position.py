"""Step 2: the position and height of each record, and whether the position can be used.

Normalization has already stored degrees, metres and the takeoff origin in the COMMON DB, so the values are
taken as they are together with the COMMON value_basis they refer to (pos_basis_ref, height_basis_ref).
Nothing is converted or filled from another record here. The step decides the kind of the position and its
status, by the same test for every aircraft, and chooses the height apart from the horizontal position:

    zero_coord    latitude and longitude are both 0
    axis_unknown  local coordinates whose basis is not a north-east-up frame (COMMON frame SOURCE_LOCAL keeps
                  the axes of the source)
    valid         none of the above

Latitude and longitude are degrees under both COMMON frames, WGS84 and GNSS_NATIVE; which one applies stays
readable through pos_basis_ref. Values outside their range cannot reach this step: the COMMON DB refuses them.
COMMON position_status keeps the text or code of each manufacturer, which has no common reading, so it is not
used and gps_invalid is not given.

norm_record holds one position per record. A source may write several positions in one record, each in its own
time_position row and observation role: the navigation fix of a frame together with the home point or a second
fix, say. Two observation roles have a common meaning (spec 11.7): home_point, the home point the aircraft
returns to, and secondary_control_frame_position, a second fix of the control frame. Neither is the position of
the aircraft in the record, so their rows give no position or height, take no part in the choice below and are no
disagreement; a record with only such rows has no position, so they are drawn in no track either. They stay in
the COMMON DB and in the trace. The names of the other roles are not read. When the other rows of a record have
several roles (a row without one counts as a role of its own), the position is taken from the rows of its main
role, the role written in the most records of the COMMON run. Only position roles count, here and in the run:
roles whose rows hold a coordinate or a height in at least one record of the run. A role that never does, a clock
or metadata stream, is no position of any kind, so however many records have it, it never outweighs the
navigation fix (issue #83). A time-only row of a position role still counts: it is a frame of that stream without
a fix. The rows of the other roles are not a disagreement;
they stay in the COMMON DB and in the trace. A frame whose main rows hold no fix takes no fix of another role: it
keeps their height, or has no position. A record gets no position, and counts as a disagreement, when two of its
roles that hold a position or a height are written in as many records and no other role in more, or when the
rows of its main role carry two different positions: one of them is not chosen at random. One exception: when
the main rows hold one GNSS fix (not 0, 0) and every other main row with a coordinate holds local coordinates
whose axes are not known (a frame other than NEU or WGS84+NEU, COMMON SOURCE_LOCAL), the fix is the position
(issue #84). The local row stays in the COMMON DB and the trace; it is no second fix, as its axes cannot be turned
into one.

Height (issue #156). The horizontal position and the height of a record are chosen apart: each has its own basis
in COMMON, and a row may state one without the other. Only rows with a coordinate take part in the choice of the
position above, so a main row that states a height alone is no second position and no disagreement. The height
is the one the position row states. When that row states none, it is the height of the other main rows of the
same observation role, when they state one height: one value, one reference and one height basis
(height_source other_row). Unknown axes of a local row say nothing against its height, which has a basis of its
own. No height is taken, and the record keeps its position without one, when those rows state several heights,
two values or two bases (several_heights: a relative height of one basis is no number on the scale of another,
and none is chosen), or when the only heights are in main rows of another role (other_role). A height of an
unknown reference is taken as it is, with the reference unknown; none is turned into another reference and no
missing height is set to 0. Heights of rows that are not main rows are not read, as before. The height keeps the
COMMON value and height_basis_ref of its row: within the record that basis and value name the row, and the trace
marks it (trace.py, gives). The run summary counts the records by height_source.
"""

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass

from .common_db import PositionRow

RULE_VERSION = "0.7.0"
GNSS, VIO = "gnss", "vio"
# time_position.observation_role values of a common meaning: positions other than the aircraft's own (spec 11.7)
NOT_OWN_POSITION = ("home_point", "secondary_control_frame_position")
VALID, ZERO_COORD, AXIS_UNKNOWN = "valid", "zero_coord", "axis_unknown"
# COMMON height_ref values and the height_ref of the analysis DB. Any other value is unknown.
HEIGHT_REF = {"msl": "msl", "relative": "relative", "takeoff_relative": "relative", "local": "local"}
LOCAL_FRAMES = ("NEU", "WGS84+NEU")
# where the height of a record comes from when its position row states none, or why none is taken (issue #156)
OTHER_ROW, SEVERAL_HEIGHTS, OTHER_ROLE = "other_row", "several_heights", "other_role"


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
    observation_role: str | None = None     # role of the time_position row the position comes from
    height_source: str | None = None        # other_row, several_heights, other_role; None for the row's own height

    @property
    def usable(self) -> bool:
        return self.pos_status == VALID


def row_kind(row: PositionRow) -> str | None:
    if row.latitude_deg is not None:
        return GNSS
    return VIO if row.position_x_m is not None or row.position_y_m is not None else None


def position_roles(samples: Iterable) -> set[str | None]:
    """Observation roles (None for rows without one) whose rows hold a coordinate or a height somewhere in a run."""
    return {row.observation_role for sample in samples for row in sample.positions}


def role_counts(records: Iterable[tuple[str | None, ...]]) -> Counter:
    """Records of a COMMON run with a time_position row of each observation role, from the roles of each
    record's rows (None for a row without a role)."""
    counts: Counter = Counter()
    for roles in records:
        counts.update(set(roles))
    return counts


def _main_rows(rows: tuple[PositionRow, ...], roles: tuple[str | None, ...], counts: Counter) -> tuple[PositionRow, ...]:
    """The position rows of the main role of a record, none when its main rows hold no position or height. Rows of
    two roles written in as many records are both kept, and so disagree."""
    every = set(roles) | {row.observation_role for row in rows}
    if len(every) == 1:
        return rows
    most = max(counts[role] for role in every)
    return tuple(row for row in rows if counts[row.observation_role] == most)


def _position_row(main: tuple[PositionRow, ...], frames: dict[str, str]) -> tuple[PositionRow | None, bool]:
    """The main row that gives the horizontal position of a record, and whether the rows disagree. Rows without a
    coordinate take no part (issue #156). Of several rows with one, the one GNSS fix when every other holds local
    coordinates whose axes are not known (issue #84): such coordinates cannot be a second fix of the aircraft.
    They disagree otherwise: two GNSS fixes, a zero fix, a local position in a north-east-up frame. Rows that
    state heights alone are one height when there is one row, and disagree when there are several."""
    placed = [row for row in main if row_kind(row) is not None]
    if not placed:
        return None, len(main) > 1
    if len(placed) == 1:
        return placed[0], False
    gnss = [row for row in placed if row_kind(row) == GNSS]
    if (len(gnss) == 1 and not (gnss[0].latitude_deg == 0 and gnss[0].longitude_deg == 0)
            and all(frames.get(row.pos_basis_id) not in LOCAL_FRAMES for row in placed if row is not gnss[0])):
        return gnss[0], False
    return None, True


def _height_row(row: PositionRow, main: tuple[PositionRow, ...]) -> tuple[PositionRow | None, str | None]:
    """The row that gives the height of a record, and height_source (issue #156): the position row itself, else
    the other main rows of its role when they state one height."""
    if row.height_m is not None:
        return row, None
    others = [other for other in main if other is not row and other.height_m is not None]
    if not others:
        return None, None
    stated = {(other.height_m, other.height_ref, other.height_basis_id): other
              for other in others if other.observation_role == row.observation_role}
    if len(stated) == 1:
        return next(iter(stated.values())), OTHER_ROW
    return None, SEVERAL_HEIGHTS if stated else OTHER_ROLE


def check(rows: tuple[PositionRow, ...], frames: dict[str, str], counts: Counter | None = None,
          roles: tuple[str | None, ...] = ()) -> tuple[Position | None, bool]:
    """Position of a record from its time_position rows, and whether the rows disagree. roles are the roles of
    all its rows and counts the role_counts of its run."""
    rows = tuple(row for row in rows if row.observation_role not in NOT_OWN_POSITION)
    roles = tuple(role for role in roles if role not in NOT_OWN_POSITION)
    if not rows:
        return None, False
    main = _main_rows(rows, roles, counts if counts is not None else Counter())
    row, differs = _position_row(main, frames)
    if differs:
        return None, True
    if row is None:
        if not main:
            return None, False
        row = main[0]                   # a height alone
    kind = row_kind(row)
    status = None
    if kind == GNSS:
        status = ZERO_COORD if row.latitude_deg == 0 and row.longitude_deg == 0 else VALID
    elif kind == VIO:
        status = VALID if frames.get(row.pos_basis_id) in LOCAL_FRAMES else AXIS_UNKNOWN
    high, source = _height_row(row, main)
    height_ref = None if high is None else HEIGHT_REF.get(high.height_ref or "", "unknown")
    return Position(
        kind, row.latitude_deg, row.longitude_deg, row.position_x_m, row.position_y_m,
        row.pos_basis_id if kind is not None else None, None if high is None else high.height_m, height_ref,
        None if high is None else high.height_basis_id, status, row.observation_role, source,
    ), False
