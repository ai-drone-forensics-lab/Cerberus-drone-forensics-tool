"""Select dated records without changing their values or source locations."""
from collections import Counter
from dataclasses import replace
from datetime import datetime, timedelta
import re

_HEADER = re.compile(r'^\[[0-9]+(?:\.[0-9]+)? (\d{4}-\d{2}-\d{2}) ', re.M)


def navigation_day(record):
    if record.record_kind != 'ubx_nav_pvt':
        return None
    utc = next((item.value for item in record.fields if item.field_path == 'utc'
                and item.value_state == 'present'), None)
    if utc is None:
        return None
    try:
        if utc['valid'] & 3 != 3:
            return None
        stamp = datetime(*(utc[key] for key in ('year', 'month', 'day', 'hour', 'minute')),
                         min(utc['second'], 59))
        stamp += timedelta(hours=9, seconds=utc['nano'] // 1_000_000_000 + int(utc['second'] == 60))
        return stamp.date().isoformat()
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


def scope_profile(profile, days, counts=None):
    """Record the scope in execution configuration; never relabel target status."""
    days = frozenset(days)
    for day in days:
        if datetime.strptime(day, '%Y-%m-%d').date().isoformat() != day:
            raise ValueError('A scope date must be an ISO calendar day')
    counts = counts if counts is not None else Counter()
    definitions = []
    for definition in profile.extractions:
        if profile.profile_key.endswith('.aircraft.app_log'):
            original = definition.decoder_with_context
            if original is None:
                raise ValueError('The text profile requires its registered decoder')

            def text_decoder(record, context, decode=original):
                raw = record.fields[0]
                dates = set(_HEADER.findall(raw.value)) if raw.value_state == 'present' else set()
                if not dates & days:
                    counts['text_blocks_excluded_date'] += 1
                    return
                for decoded in decode(record, context):
                    day = next((item.value[:10] for item in decoded.fields
                                if item.field_path == '__parsed.log.clock' and item.value_state == 'present'), None)
                    if day in days:
                        counts['text_records_selected'] += 1
                        yield decoded
                    else:
                        counts['text_records_excluded_date'] += 1

            definition = replace(definition, decoder_with_context=text_decoder)
        elif profile.profile_key.endswith('.aircraft.gps_ubx'):
            original = definition.file_decoder
            if original is None:
                raise ValueError('The GPS profile requires its registered decoder')

            def gps_decoder(source, decode=original):
                for record in decode(source):
                    day = navigation_day(record)
                    if day in days:
                        counts['gps_records_selected'] += 1
                        yield record
                    else:
                        counts['gps_records_excluded_date_or_undated'] += 1
                        for field in record.fields:
                            if field.diagnostic is not None:
                                counts['excluded_diagnostic_' + field.diagnostic.code] += 1

            definition = replace(definition, file_decoder=gps_decoder)
        else:
            raise ValueError('Only text and GPS profiles support record-level date selection')
        definitions.append(replace(definition, context={**definition.context, 'date_scope': {
            'version': 'hover.calendar_scope.v1', 'days': sorted(days),
            'calendar': 'recorded_log_date_or_gnss_utc_plus_09'}}))
    return replace(profile, extractions=tuple(definitions))
