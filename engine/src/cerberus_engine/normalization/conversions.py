"""Pure conversions; callers must verify source roles, scopes, and bases."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, localcontext
import math
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


class ConversionError(ValueError):
    """A conversion failure with a canonical normalization reason."""

    def __init__(self, code, message):
        self.code = code
        self.message = message
        super().__init__(message)


_INVALID = "NORMALIZATION_VALUE_INVALID"
_RANGE = "NORMALIZATION_VALUE_OUT_OF_RANGE"
_UNIT = "NORMALIZATION_UNIT_UNCONFIRMED"
_TIME = "NORMALIZATION_TIME_BASIS_UNCONFIRMED"
_ANCHOR = "NORMALIZATION_TIME_ANCHOR_UNAVAILABLE"
_ORIGIN = "NORMALIZATION_HEIGHT_ORIGIN_UNAVAILABLE"
_PAIR = "NORMALIZATION_PAIR_INCOMPLETE"
_DECIMAL = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?\Z")
_DATE = r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
_TIME_TEXT = r"(?P<hour>[0-9]{2}):(?P<minute>[0-9]{2}):(?P<second>[0-9]{2})(?P<fraction>\.[0-9]{1,9})?(?P<zone>Z|[+-][0-9]{2}:[0-9]{2})?"
_CALENDAR = re.compile(r"(?:(?P<date>" + _DATE + r")[T ])?" + _TIME_TEXT + r"\Z")
_TIME_DIVISORS = {"s": Decimal(1), "ms": Decimal(1000), "us": Decimal(1000000), "tenths_s": Decimal(10)}
_LENGTH_FACTORS = {"m": Decimal(1), "mm": Decimal("0.001"), "cm": Decimal("0.01"),
                   "dm": Decimal("0.1"), "ft": Decimal("0.3048")}
_UTC = timezone.utc


def calendar_elapsed_seconds(value, origin):
    """Elapsed wall-clock seconds; never infer a timezone or a boot origin."""
    if not isinstance(value,str) or not isinstance(origin,str):
        raise ConversionError(_TIME,'A source-scoped log clock origin is required.')
    def parse(token):
        match=_CALENDAR.fullmatch(token)
        if match is None or match['zone'] is not None:
            raise ConversionError(_TIME,'A complete unzoned source clock is required.')
        try:
            return datetime.fromisoformat(token if match['date'] else '2000-01-01T'+token)
        except ValueError:
            raise ConversionError(_INVALID,'Invalid calendar clock.') from None
    seconds=(parse(value)-parse(origin)).total_seconds()
    if seconds<0:
        raise ConversionError(_TIME,'A reverse clock must start another source segment.')
    return seconds
_UNIX = datetime(1970, 1, 1, tzinfo=_UTC)
_PRECISION_TOLERANCE = Decimal("0.000001")


def _decimal(raw, *, allow_numeric_string=False):
    if type(raw) is int:
        return Decimal(raw)
    if type(raw) is float:
        if not math.isfinite(raw):
            raise ConversionError(_INVALID, "A finite numeric value is required.")
        return Decimal.from_float(raw)
    if allow_numeric_string is True and isinstance(raw, str) and _DECIMAL.fullmatch(raw):
        try:
            result = Decimal(raw)
        except InvalidOperation:
            raise ConversionError(_INVALID, "The complete numeric string is invalid.") from None
        if result.is_finite():
            return result
    raise ConversionError(_INVALID, "A number is required; booleans and partial strings are invalid.")


def _precision(*values):
    return max((len(value.as_tuple().digits) + abs(value.as_tuple().exponent) + 20 for value in values), default=60,)


def _float(value):
    try:
        result = float(value)
    except (OverflowError, ValueError):
        raise ConversionError(_RANGE, "The final value is outside the finite REAL range.") from None
    if not math.isfinite(result) or result == 0 and value != 0:
        raise ConversionError(_RANGE, "The final value overflows or underflows REAL.")
    with localcontext() as context:
        context.prec = max(60, _precision(value))
        if abs(Decimal.from_float(result) - value) > _PRECISION_TOLERANCE:
            raise ConversionError(_INVALID, "The REAL result loses required numeric precision.")
    return result


def _time_unit(unit):
    if not isinstance(unit, str) or unit not in _TIME_DIVISORS:
        raise ConversionError(_UNIT, "The source clock unit is not confirmed.")
    return _TIME_DIVISORS[unit]


def _length_unit(unit):
    if not isinstance(unit, str) or unit not in _LENGTH_FACTORS:
        raise ConversionError(_UNIT, "The source length unit is not confirmed.")
    return _LENGTH_FACTORS[unit]


def numeric(raw, *, allow_numeric_string=False):
    """Validate a complete numeric value without guessing a string format."""
    return _float(_decimal(raw, allow_numeric_string=allow_numeric_string))


def epoch_seconds(raw, *, unit, epoch, gps_utc_offset=None):
    """Convert an explicitly defined epoch; GPS needs a date-valid offset."""
    divisor = _time_unit(unit)
    value = _decimal(raw)
    if not isinstance(epoch, str) or epoch not in {"unix", "apple", "gps"}:
        raise ConversionError(_TIME, "The source epoch is not confirmed.")
    if epoch != "gps" and gps_utc_offset is not None:
        raise ConversionError(_TIME, "A GPS offset cannot be applied to an already defined UTC epoch.")
    offset = Decimal(0)
    if epoch == "apple":
        offset = Decimal(978307200)
    elif epoch == "gps":
        if gps_utc_offset is None:
            raise ConversionError(_TIME, "A date-valid GPS minus UTC offset is required.")
        leap_offset = _decimal(gps_utc_offset)
        if leap_offset < 0 or leap_offset != leap_offset.to_integral_value() or value < 0:
            raise ConversionError(_RANGE, "The GPS counter and whole-second offset must be nonnegative.")
        # GPS epoch: 1980-01-06 UTC (IS-GPS-800, section 3.4.1).
        offset = Decimal(315964800) - leap_offset
    with localcontext() as context:
        context.prec = max(60, _precision(value, offset))
        return _float(value / divisor + offset)


def elapsed_seconds(raw, *, unit, allow_numeric_string=False):
    divisor = _time_unit(unit)
    value = _decimal(raw, allow_numeric_string=allow_numeric_string)
    if value < 0:
        raise ConversionError(_RANGE, "An elapsed duration cannot be negative.")
    with localcontext() as context:
        context.prec = max(60, _precision(value))
        return _float(value / divisor)


def _zone(name):
    if not isinstance(name, str) or not name:
        raise ConversionError(_TIME, "An explicit timezone is required.")
    if name in {"UTC", "Z"}:
        return _UTC
    if name == "KST":
        return timezone(timedelta(hours=9))
    if name == "-00:00":
        raise ConversionError(_TIME, "An unknown local UTC offset cannot define a timezone.")
    if re.fullmatch(r"[+-][0-9]{2}:[0-9]{2}", name):
        hour, minute = int(name[1:3]), int(name[4:])
        if hour >= 24 or minute >= 60:
            raise ConversionError(_INVALID, "The timezone offset is invalid.")
        return timezone((1 if name[0] == "+" else -1) * timedelta(hours=hour, minutes=minute))
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise ConversionError(_TIME, "The named timezone is not available or confirmed.") from None


def _aware(naive, explicit, timezone_name):
    if timezone_name is None:
        if explicit is None:
            raise ConversionError(_TIME, "The calendar value has no confirmed timezone.")
        return naive.replace(tzinfo=explicit)
    zone = _zone(timezone_name)
    candidates = {}
    for fold in (0, 1):
        candidate = naive.replace(tzinfo=zone, fold=fold)
        if candidate.astimezone(_UTC).astimezone(zone).replace(tzinfo=None) != naive:
            continue
        if explicit is not None and candidate.utcoffset() != explicit.utcoffset(None):
            continue
        candidates[candidate.utcoffset()] = candidate
    if not candidates:
        raise ConversionError(_INVALID, "The local clock is nonexistent or conflicts with its explicit offset.")
    if len(candidates) != 1:
        raise ConversionError(_TIME, "The local clock is ambiguous without an explicit offset.")
    return next(iter(candidates.values()))


def calendar_utc_seconds(text, *, timezone_name=None, date_text=None):
    """Parse a complete ISO calendar value or a clock with an explicit date."""
    match = _CALENDAR.fullmatch(text) if isinstance(text, str) else None
    if match is None:
        raise ConversionError(_INVALID, "A complete calendar or clock expression is required.")
    date = match["date"]
    if date_text is not None and (not isinstance(date_text, str) or re.fullmatch(_DATE, date_text) is None):
        raise ConversionError(_INVALID, "The supplied date must be a complete ISO date.")
    if date is not None and date_text not in (None, date):
        raise ConversionError(_INVALID, "The supplied date conflicts with the calendar value.")
    date = date or date_text
    if date is None:
        raise ConversionError(_TIME, "A clock without its actual date cannot identify a UTC instant.")
    try:
        year, month, day = (int(part) for part in date.split("-"))
        naive = datetime(year, month, day, int(match["hour"]), int(match["minute"]), int(match["second"]))
        explicit = _zone(match["zone"]) if match["zone"] is not None else None
        aware = _aware(naive, explicit, timezone_name).astimezone(_UTC)
    except (ValueError, OverflowError) as error:
        if isinstance(error, ConversionError):
            raise
        raise ConversionError(_INVALID, "The calendar date, clock, or timezone is invalid.") from None
    delta = aware - _UNIX
    fraction = Decimal(match["fraction"] or "0")
    return _float(Decimal(delta.days * 86400 + delta.seconds) + fraction)


def anchored_seconds(counter, *, anchor_counter, anchor_utc, rate):
    """Apply one verified clock relation; scope and reset checks belong to callers."""
    if anchor_counter is None or anchor_utc is None or rate is None:
        raise ConversionError(_ANCHOR, "A complete confirmed clock anchor and rate are required.")
    current, start, utc, frequency = map(_decimal, (counter, anchor_counter, anchor_utc, rate))
    if frequency <= 0:
        raise ConversionError(_RANGE, "The confirmed counter rate must be positive.")
    with localcontext() as context:
        context.prec = max(60, _precision(current, start, utc, frequency))
        return _float(utc + (current - start) / frequency)


def angle_degrees(raw, *, unit):
    if not isinstance(unit, str) or unit not in {"deg", "rad"}:
        raise ConversionError(_UNIT, "The source angle unit is not confirmed.")
    value = _decimal(raw)
    with localcontext() as context:
        context.prec = max(60, _precision(value))
        return _float(value if unit == "deg" else value * 180 / Decimal.from_float(math.pi))


def wgs84_pair(lat, lon, *, unit, scale=None):
    """Convert a pair after the caller confirms its axes and WGS84 datum."""
    if lat is None or lon is None:
        raise ConversionError(_PAIR, "Both coordinates from the same sample are required.")
    if not isinstance(unit, str) or unit not in {"deg", "rad", "scaled_integer"}:
        raise ConversionError(_UNIT, "The source coordinate unit is not confirmed.")
    latitude, longitude = _decimal(lat), _decimal(lon)
    if unit == "scaled_integer":
        if scale is None:
            raise ConversionError(_UNIT, "An explicit integer coordinate scale is required.")
        factor = _decimal(scale)
        if factor <= 0:
            raise ConversionError(_RANGE, "The confirmed coordinate scale must be positive.")
        if any(value != value.to_integral_value() for value in (latitude, longitude)):
            raise ConversionError(_INVALID, "Scaled integer coordinates require whole numeric values.")
    else:
        if scale is not None:
            raise ConversionError(_INVALID, "A scale cannot be silently added to degree or radian coordinates.")
        factor = Decimal(1) if unit == "deg" else Decimal(180) / Decimal.from_float(math.pi)
    with localcontext() as context:
        context.prec = max(60, _precision(latitude, longitude, factor))
        latitude, longitude = latitude * factor, longitude * factor
        latitude, longitude = _float(latitude), _float(longitude)
        if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
            raise ConversionError(_RANGE, "The final WGS84 coordinates are outside their allowed ranges.")
        return latitude, longitude


def _vector(values, message):
    if not isinstance(values, (tuple, list)) or len(values) != 3:
        raise ConversionError(_INVALID, message)
    return tuple(_decimal(value) for value in values)


def _rotation(matrix):
    if not isinstance(matrix, (tuple, list)) or len(matrix) != 3:
        raise ConversionError(_INVALID, "A verified rotation must be a 3 by 3 matrix.")
    rows = tuple(_vector(row, "A rotation row must contain three finite numbers.") for row in matrix)
    tolerance = Decimal("0.000000001")
    for i in range(3):
        for j in range(3):
            dot = sum((rows[i][k] * rows[j][k] for k in range(3)), Decimal(0))
            if abs(dot - (1 if i == j else 0)) > tolerance:
                raise ConversionError(_INVALID, "The verified rotation must be orthonormal.")
    a, b, c = rows
    determinant = (a[0] * (b[1] * c[2] - b[2] * c[1]) - a[1] * (b[0] * c[2] - b[2] * c[0])
                   + a[2] * (b[0] * c[1] - b[1] * c[0]))
    if abs(determinant - 1) > tolerance:
        raise ConversionError(_INVALID, "The verified rotation must have determinant positive one.")
    return rows


def local_neu(xyz, *, unit, frame, origin, rotation=None):
    """Convert source coordinates and an explicit same-unit takeoff origin."""
    factor = _length_unit(unit)
    if origin is None:
        raise ConversionError(_ORIGIN, "The actual takeoff origin is not supplied.")
    if not isinstance(frame, str) or not frame:
        raise ConversionError(_UNIT, "The source coordinate frame is not confirmed.")
    values = _vector(xyz, "The same sample must supply three coordinate components.")
    start = _vector(origin, "The takeoff origin must supply three coordinate components.")
    if frame not in {"NED", "NEU"} and rotation is None:
        raise ConversionError(_UNIT, "The source axes and their conversion are not confirmed.")
    if rotation is not None and frame in {"NED", "NEU"}:
        raise ConversionError(_INVALID, "A predefined frame cannot silently receive another rotation.")
    rows = _rotation(rotation) if rotation is not None else None
    with localcontext() as context:
        context.prec = max(60, _precision(*values, *start))
        delta = tuple((value - anchor) * factor for value, anchor in zip(values, start))
        if rows is not None:
            delta = tuple(sum((row[i] * delta[i] for i in range(3)), Decimal(0)) for row in rows)
        elif frame == "NED":
            delta = (delta[0], delta[1], -delta[2])
        return tuple(_float(value) for value in delta)


def height_relative(raw, *, unit, direction, takeoff_height, datum, takeoff_datum):
    """Subtract a confirmed takeoff height in the same datum and source unit."""
    factor = _length_unit(unit)
    if takeoff_height is None or not isinstance(datum, str) or not datum or datum != takeoff_datum:
        raise ConversionError(_ORIGIN, "A takeoff height in the same confirmed datum is required.")
    if not isinstance(direction, str) or direction not in {"up", "down"}:
        raise ConversionError(_UNIT, "The source height direction is not confirmed.")
    value, start = _decimal(raw), _decimal(takeoff_height)
    with localcontext() as context:
        context.prec = max(60, _precision(value, start))
        return _float((value - start) * factor * (1 if direction == "up" else -1))


def speed_m_s(raw, *, unit, direction="up"):
    if (not isinstance(unit, str) or unit not in {"m_s", "km_h"}
            or not isinstance(direction, str) or direction not in {"up", "down"}):
        raise ConversionError(_UNIT, "The source speed unit and direction are not confirmed.")
    value = _decimal(raw)
    with localcontext() as context:
        context.prec = max(60, _precision(value))
        return _float(value / (Decimal("3.6") if unit == "km_h" else 1) * (1 if direction == "up" else -1))
