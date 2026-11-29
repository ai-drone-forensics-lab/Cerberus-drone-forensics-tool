"""Step 1: the time of each record on the clock of its own source.

UTC. The plugin's normalization has already stored UTC seconds in the COMMON DB where a basis was confirmed, so the
UTC time of a record is the COMMON value as it is. Its own time is any of time_position.sample_time_utc_s,
behavior.sample_time_utc_s and control.event_time_utc_s; a record with none of them and a media row takes
media.media_start_utc_s, with media.media_end_utc_s as its end. A record gets no time when the COMMON DB has none
for it, or when its rows carry more than one, because norm_record holds one time per record. The time is
confirmed when the record has a start or, for a media record, at least its end.

Relative. A record without a UTC time may still hold seconds on a counter of its source: a time_position row
without a UTC time whose time basis reads a relative clock (value_basis.time_basis 'relative') and that holds
exactly one of boot_elapsed_s, log_elapsed_s and flight_elapsed_s (common_db.record_rel_times). The engine keeps
those seconds as they are and makes no UTC of them. Two counters are one clock only where COMMON says so: the same
clock.id of the basis within one Evidence input, else the same reference_key within the input, else the same
basis_key within one file; the elapsed column is part of the name. A record with seconds on two clocks, or two
values on one, gets none. Going through the records of a clock inside one file in source order (source_sequence),
a value lower than the one before is a reset: a new stretch begins, and seconds of two stretches are not compared.
The stretch before any reset is the clock as COMMON names it (rel_clock <clock>#0), shared by every file of that
clock; a later stretch belongs to its file alone (<clock>#<file>:<n>). Files are not put in an order of their own.

The offset between an aircraft and a device belongs to session_link.offset_s and is not added here.
"""

from collections import defaultdict
from dataclasses import dataclass

from .common_db import RecordTimes
from .records import Rec, order_key

RULE_VERSION = "0.4.0"
CONFIRMED, UNCONFIRMED = "confirmed", "unconfirmed"


@dataclass(frozen=True, slots=True)
class RecordTime:
    utc_s: float | None
    end_utc_s: float | None
    time_status: str
    ambiguous: bool  # the rows of the record carry more than one start or end time


def _single(values: tuple[float, ...]) -> float | None:
    return values[0] if len(values) == 1 else None


def record_time(times: RecordTimes | None) -> RecordTime:
    if times is None:
        return RecordTime(None, None, UNCONFIRMED, False)
    if times.samples:
        # A sample, a log entry, a state or a control record: its time is its own. Media rows of such a record
        # describe the files it lists, so they give it no end time.
        utc_s, end_utc_s, ambiguous = _single(times.samples), None, len(times.samples) > 1
    else:
        utc_s, end_utc_s = _single(times.media_starts), _single(times.media_ends)
        ambiguous = len(times.media_starts) > 1 or len(times.media_ends) > 1
    known = utc_s is not None or end_utc_s is not None      # a media record may hold its end time only
    return RecordTime(utc_s, end_utc_s, CONFIRMED if known else UNCONFIRMED, ambiguous)


def record_rel(entries: tuple[tuple[str, float], ...] | None) -> tuple[str, float] | None:
    """The relative clock and seconds of a record: one entry, else none (two clocks or two values)."""
    return entries[0] if entries and len(entries) == 1 else None


def clock_stretches(recs: list[Rec]) -> None:
    """Set rel_seg of every record with a relative time: the stretch of its clock between resets in its file."""
    by_file: dict[tuple[str, str], list[Rec]] = defaultdict(list)
    for rec in recs:
        if rec.rel_base is not None:
            by_file[(rec.rel_base, rec.file_ref)].append(rec)
    for group in by_file.values():
        group.sort(key=order_key)
        stretch, last = 0, None
        for rec in group:
            if last is not None and rec.rel_s < last:
                stretch += 1
            rec.rel_seg, last = stretch, rec.rel_s
