"""Preserve reviewed libzzlog BOOTTIME text without using its wall clock as UTC."""
from decimal import Decimal
import re

RULE_VERSION='hover.aircraft-log-clock.v1'
LIBZZLOG_SHA256='68482ddddd135cfc407c46c67e1b62a2a5ef86e900b06e7380743a6b7043b587'
TOKEN=re.compile(r'[0-9]+(?:\.[0-9]{1,3})?\Z',re.ASCII)


def aligned_utc_clock_id(input_ref, source_sync):
    """Share only the reviewed AP log clock already aligned to scoped anchors."""
    session=source_sync.get('anchor_archive_session')
    if (source_sync.get('clock_kind')!='CLOCK_BOOTTIME'
            or source_sync.get('producer',{}).get('sha256')!=LIBZZLOG_SHA256
            or not isinstance(session,str) or not re.fullmatch(r'[0-9]+',session)
            or not re.fullmatch(r'[0-9a-f]{64}',source_sync.get('anchor_repair_sha256',''))):
        raise ValueError('A reviewed producer and exact archive anchor proof are required')
    from uuid import UUID
    return 'hover.ap-aligned-utc:'+UUID(str(input_ref)).hex+':'+session


def elapsed_microseconds(token):
    """The reviewed %upms formatter keeps three fractional digits of milliseconds."""
    if not isinstance(token,str) or not TOKEN.fullmatch(token):
        raise ValueError('A complete unsigned libzzlog millisecond token is required')
    return int(Decimal(token)*1000)


def record_order_segments(ticks, *, reset_threshold_us=1_000_000):
    """Keep small out-of-order writes; flag a large reverse jump as another scope."""
    segment=0
    previous=None
    for value in ticks:
        if previous is not None and value<previous-reset_threshold_us:
            segment+=1
        yield segment
        previous=value
