"""The records of one analysis run as the steps pass them on."""

from dataclasses import dataclass

from .position import Position

UTC = "utc"     # the timeline of every UTC time


@dataclass(slots=True, eq=False)
class Rec:
    """One norm_record row with what later steps need of its COMMON rows."""

    record_id: int
    source_record_id: str
    input_ref: str                  # Evidence input_source_id of the COMMON run, hex
    plugin_id: str
    platform: str | None
    file_ref: str
    order: int | None               # COMMON source_sequence
    utc_s: float | None
    end_utc_s: float | None
    roles: tuple[str, ...] = ()     # observation roles of its time_position rows that describe a position
    elapsed: tuple[str, float] | None = None
    position: Position | None = None
    session_key: str | None = None
    model: str | None = None        # COMMON aircraft.model the record carries
    session_id: int | None = None   # step 3
    clock: str | None = None        # input and COMMON time basis key of its time: times on one clock compare
    clock_root: str | None = None   # the clock that clock follows, through every clock in between (clock_root)
    rel_s: float | None = None      # seconds on a relative clock (step 1), for a record of one such clock
    rel_base: str | None = None     # the relative clock: one counter of one source (common_db.record_rel_times)
    rel_seg: int = 0                # the stretch of that counter in its file: resets before it, in source order
    run_ref: str | None = None      # COMMON common_run_id of the record: value_basis ids are per run
    home: tuple[float, float] | None = None     # the home point the record states (role home_point), lat and lon
    speed: float | None = None      # COMMON behavior.horizontal_speed_m_s of the record (the highest of its rows)

    @property
    def when(self) -> float | None:
        """The time that places the record: its own, or the end time of a media record that has no start."""
        return self.utc_s if self.utc_s is not None else self.end_utc_s

    @property
    def rel_clock(self) -> str | None:
        """The relative clock and its stretch, where seconds of two records compare: no reset lies between them.
        The stretch before any reset is shared by the files of the clock; a later one is its file's own."""
        if self.rel_base is None:
            return None
        return f"{self.rel_base}#0" if self.rel_seg == 0 else f"{self.rel_base}#{self.file_ref}:{self.rel_seg}"

    @property
    def line(self) -> str | None:
        """The timeline the record is placed on: UTC when it has a UTC time, else its relative clock stretch."""
        return UTC if self.when is not None else self.rel_clock

    @property
    def at(self) -> float | None:
        """The time of the record on its timeline (line)."""
        return self.when if self.when is not None else (self.rel_s if self.rel_base is not None else None)

    @property
    def raw_time(self) -> str | None:
        """The elapsed time of the record as the source counts it, for a session without a UTC time."""
        return None if self.elapsed is None else f"{self.elapsed[0]}={self.elapsed[1]!r}"


def clock_root(clock: str, bounds: dict) -> str:
    """The clock a clock follows, through every clock in between; itself when it follows none. bounds maps a clock
    to the clock it follows and the bounds of its offset (common_db.time_clocks, spec 4.3 clock.follows)."""
    seen = {clock}
    while clock in bounds and bounds[clock][0] not in seen:
        clock = bounds[clock][0]
        seen.add(clock)
    return clock


def utc_clock(rec: Rec) -> str | None:
    """The clock the UTC time of a record is followed on in a stream: the root of its clock. Two time bases that
    follow one clock within bounds read that clock, each with its own error, so their times stand in one order;
    two clocks with no such relation do not (issue #167)."""
    return rec.clock_root if rec.clock_root is not None else rec.clock


def line_key(rec: Rec) -> tuple:
    """Where the times of two records compare: on UTC the clock that gives the time (utc_clock), else the relative
    clock stretch."""
    return (UTC, utc_clock(rec)) if rec.line == UTC else (rec.line,)


def source_key(rec: Rec) -> tuple[str, str | None, str]:
    """The source of a record: one analysis group, the plugin of its COMMON run, of one Evidence input and platform.
    One extraction may give an input the records of two plugins (a flight log plugin and an app media plugin, say);
    they are two sources, so no session, stream or attachment mixes them and none takes the plugin of whichever
    record was read first (issue #145)."""
    return rec.input_ref, rec.platform, rec.plugin_id


def order_key(rec: Rec) -> tuple[bool, int, int]:
    """Source order inside one file; records without a sequence number come last."""
    return rec.order is None, rec.order or 0, rec.record_id


def time_key(rec: Rec) -> tuple:
    """Order on one timeline: by time, then file and source order."""
    return rec.at, rec.file_ref, order_key(rec)


def reset_between(a: Rec, b: Rec) -> bool:
    """A confirmed reset of a clock lies between two records of one file: both hold seconds of one clock, on two of
    its stretches (step 1: the seconds went back between them)."""
    return (a.file_ref == b.file_ref and a.rel_base is not None and a.rel_base == b.rel_base
            and a.rel_seg != b.rel_seg)
