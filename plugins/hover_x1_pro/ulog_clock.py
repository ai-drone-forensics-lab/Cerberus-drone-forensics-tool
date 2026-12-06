"""Conservative FFC clock matching and bounded GNSS UTC interpolation.

Callers must verify the producer, source hashes, AP synchronization interval and
boot identity. No header timestamp, wall clock, or another file supplies a clock.
"""

from bisect import bisect_left
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal
import math
import statistics
import struct

RULE_VERSION = "hover.ulog-clock.v1"
DATASETS = frozenset(("sensor_gps", "drone_fusion", "fusion_gps", "sensor_motor", "control_captain"))
MAX_ANCHOR_GAP_US = 1_000_000
MAX_OFFSET_CHANGE_S = Decimal("0.15")
MIN_ANCHORS = 3


def gps_signature(lat, lon, height, vn, ve, vd, *, ubx=False):
    """Match coordinates plus native float32 height and three velocity axes."""
    values = (lat, lon, height, vn, ve, vd)
    if any(type(x) not in (int, float) or not math.isfinite(x) for x in values):
        raise ValueError("A complete finite GPS signature is required")
    if ubx:
        if any(type(x) is not int for x in values):
            raise ValueError("UBX signatures require original integer fields")
        ilat, ilon = lat, lon
        # The reviewed FFC producer multiplies in float32, including the scale.
        f32 = lambda x: struct.unpack('<f', struct.pack('<f', x))[0]
        rest = tuple(f32(x) * f32(0.001) for x in values[2:])
    else:
        ilat, ilon = round(lat * 1e7), round(lon * 1e7)
        if abs(lat - ilat * 1e-7) > 1e-10 or abs(lon - ilon * 1e-7) > 1e-10:
            raise ValueError("ULog coordinates do not match the UBX integer grid")
        rest = values[2:]
    if not -900000000 <= ilat <= 900000000 or not -1800000000 <= ilon <= 1800000000:
        raise ValueError("GPS coordinates are outside their valid range")
    return struct.pack("<ii4f", ilat, ilon, *rest)


@dataclass(frozen=True)
class GpsObservation:
    record_id: str
    signature: bytes
    order: int
    boot_us: int | None = None
    utc: Decimal | None = None
    itow_ms: int | None = None


@dataclass(frozen=True)
class Anchor:
    ulog_record_id: str
    ubx_record_id: str
    boot_us: int
    utc: Decimal
    ubx_order: int
    itow_ms: int


def match_anchors(ulog, ubx):
    """Require both-sided uniqueness; a corrupt/ambiguous epoch creates no anchor."""
    lc, rc = Counter(x.signature for x in ulog), Counter(x.signature for x in ubx)
    right = {x.signature: x for x in ubx if rc[x.signature] == 1}
    anchors = []
    for left in ulog:
        r = right.get(left.signature)
        if lc[left.signature] != 1 or r is None or left.boot_us is None or r.utc is None or r.itow_ms is None:
            continue
        anchors.append(Anchor(left.record_id, r.record_id, left.boot_us, r.utc, r.order, r.itow_ms))
    return anchors


def anchor_segments(anchors):
    """Reject isolated/stale epochs and never bridge clock jumps or long gaps.

    Input remains in ULog source order; sorting must not hide a clock reset.
    Every accepted group needs three locally consistent GNSS epochs. Offsets are
    tested against the group median as well as adjacent epochs.
    """
    groups, current = [], []
    for a in anchors:
        if current:
            p = current[-1]
            db = a.boot_us - p.boot_us
            du = a.utc - p.utc
            dtow = a.itow_ms - p.itow_ms
            incompatible = (not 0 < db <= MAX_ANCHOR_GAP_US or du <= 0 or
                a.ubx_order <= p.ubx_order or dtow <= 0 or
                abs(du - Decimal(dtow) / 1000) > Decimal("0.002") or
                abs(du - Decimal(db) / 1_000_000) > MAX_OFFSET_CHANGE_S)
            if incompatible:
                groups.append(current)
                current = []
        current.append(a)
    if current:
        groups.append(current)
    accepted = []
    for group in groups:
        if len(group) < MIN_ANCHORS:
            continue
        offsets = [a.utc - Decimal(a.boot_us) / 1_000_000 for a in group]
        median = statistics.median(offsets)
        if max(abs(x - median) for x in offsets) > MAX_OFFSET_CHANGE_S:
            continue
        accepted.append(tuple(group))
    return tuple(accepted)


def interpolate_utc(boot_us, segments):
    """Return UTC and its two anchors only inside one supported interval."""
    if type(boot_us) is not int or boot_us < 0:
        raise ValueError("A nonnegative native integer clock is required")
    for group in segments:
        if not group[0].boot_us <= boot_us <= group[-1].boot_us:
            continue
        i = bisect_left(group, boot_us, key=lambda a: a.boot_us)
        if i < len(group) and group[i].boot_us == boot_us:
            a = group[i]
            return a.utc, (a,)
        p, a = group[i - 1], group[i]
        fraction = Decimal(boot_us - p.boot_us) / Decimal(a.boot_us - p.boot_us)
        return p.utc + (a.utc - p.utc) * fraction, (p, a)
    return None


def segment_diagnostics(group):
    """Report a centered fit residual; it is not an absolute accuracy bound."""
    first=group[0]
    xs=[(a.boot_us-first.boot_us)/1e6 for a in group]
    ys=[float(a.utc-first.utc) for a in group]
    mx,my=statistics.mean(xs),statistics.mean(ys)
    spread=sum((x-mx)**2 for x in xs)
    slope=sum((x-mx)*(y-my) for x,y in zip(xs,ys))/spread if spread else 1.0
    intercept=my-slope*mx
    residuals=sorted(abs(y-intercept-slope*x) for x,y in zip(xs,ys))
    return {'first_boot_us':first.boot_us,'last_boot_us':group[-1].boot_us,'anchor_count':len(group),
            'diagnostic_fit_scale':slope,'diagnostic_fit_offset_s':intercept,
            'fit_residual_p95_s':residuals[math.ceil(.95*len(residuals))-1],
            'absolute_accuracy_bound_s':None,'method':'adjacent_anchor_interpolation_no_extrapolation'}
