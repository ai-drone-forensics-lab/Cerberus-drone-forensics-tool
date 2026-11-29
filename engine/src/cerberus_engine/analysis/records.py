"""The records of one analysis run as the steps pass them on."""

from dataclasses import dataclass

from .position import Position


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
    roles: tuple[str, ...] = ()     # observation roles of its time_position rows
    elapsed: tuple[str, float] | None = None
    position: Position | None = None
    session_key: str | None = None
    model: str | None = None        # COMMON aircraft.model the record carries
    session_id: int | None = None   # step 3
    clock: str | None = None        # input and COMMON time basis key of its time: times on one clock compare

    @property
    def when(self) -> float | None:
        """The time that places the record: its own, or the end time of a media record that has no start."""
        return self.utc_s if self.utc_s is not None else self.end_utc_s

    @property
    def raw_time(self) -> str | None:
        """The elapsed time of the record as the source counts it, for a session without a UTC time."""
        return None if self.elapsed is None else f"{self.elapsed[0]}={self.elapsed[1]!r}"


def order_key(rec: Rec) -> tuple[bool, int, int]:
    """Source order inside one file; records without a sequence number come last."""
    return rec.order is None, rec.order or 0, rec.record_id
