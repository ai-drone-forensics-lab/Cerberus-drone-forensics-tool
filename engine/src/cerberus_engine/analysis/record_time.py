"""Step 1: the UTC time of each record on the clock of its own source.

The plugin's normalization has already stored UTC seconds in the COMMON DB where a basis was confirmed, so the
time of a record is the COMMON value as it is. Its own time is any of time_position.sample_time_utc_s,
behavior.sample_time_utc_s and control.event_time_utc_s; a record with none of them and a media row takes
media.media_start_utc_s, with media.media_end_utc_s as its end. A record gets no time when the COMMON DB has none
for it, or when its rows carry more than one, because norm_record holds one time per record. The time is
confirmed when the record has a start or, for a media record, at least its end.
The offset between an aircraft and a device belongs to session_link.offset_s and is not added here.
"""

from dataclasses import dataclass

from .common_db import RecordTimes

RULE_VERSION = "0.3.0"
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
