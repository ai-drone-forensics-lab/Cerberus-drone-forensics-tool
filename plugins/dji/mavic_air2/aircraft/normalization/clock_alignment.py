"""Validate explicit common-event anchors without inventing UTC or extrapolating."""
from dataclasses import dataclass
import math,statistics,re

VERSION='dji.mavic_air2.companion_alignment.v1'


def source_elapsed(kind,value):
    if not isinstance(value,str) or re.fullmatch(r'\d+(?:\.\d+)?',value) is None:return None
    if kind=='navi_tracking.message':
        if not value.isdigit():return None
        result=int(value)/1_000_000
    elif kind=='target_manager.message':result=float(value)
    else:return None
    return result if math.isfinite(result) and result>=0 else None


class SourceClockSegments:
    def __init__(self):self.previous={}
    def observe(self,data):
        data['record_ref']['structure'].pop('companion_clock_segment',None)
        values=[o for o in data['observations'] if o['common_field']=='raw_companion_elapsed']
        if len(values)!=1:return
        value=source_elapsed(data['record_ref']['record_kind'],values[0]['raw_value'])
        if value is None:return
        key=data['record_ref']['source']['source_file']
        old,segment=self.previous.get(key,(None,0))
        if old is not None and value<old:segment+=1
        self.previous[key]=(value,segment)
        data['record_ref']['structure']['companion_clock_segment']=segment


@dataclass(frozen=True)
class Anchor:
    dat_s: float
    source_s: float
    dat_ref: str
    source_ref: str
    event_key: str


@dataclass(frozen=True)
class Alignment:
    dat_clock: str
    source_clock: str
    offset_s: float
    uncertainty_s: float
    source_start_s: float
    source_end_s: float
    anchors: tuple[Anchor,...]

    def resolve(self,source_s):
        if (type(source_s) not in (int,float) or not math.isfinite(source_s)
                or not self.source_start_s<=source_s<=self.source_end_s):return None
        return {'log_elapsed_s':source_s-self.offset_s,'dat_clock':self.dat_clock,
                'source_clock':self.source_clock,'uncertainty_s':self.uncertainty_s,
                'method':VERSION,'status':'estimated','utc_s':None}


def calibrate(anchors,*,dat_clock,source_clock):
    """Require unique, independently matched events in one monotone segment.

    Callers must establish event equivalence from source semantics, not pair
    nearest timestamps. A sortie or filename alone cannot supply an anchor.
    Returns (alignment, rejection_reason) for explicit audit and testing.
    """
    values=tuple(anchors)
    if not dat_clock or not source_clock or dat_clock==source_clock:return None,'CLOCK_ID_INVALID'
    if len(values)<4:return None,'ANCHORS_INSUFFICIENT'
    if any(type(v) not in (int,float) or not math.isfinite(v) for a in values for v in (a.dat_s,a.source_s)):
        return None,'ANCHOR_TIME_INVALID'
    for attr in ('dat_ref','source_ref','event_key'):
        keys=[getattr(a,attr) for a in values]
        if any(not k for k in keys) or len(set(keys))!=len(keys):return None,'ANCHORS_AMBIGUOUS'
    if any(b.dat_s<=a.dat_s or b.source_s<=a.source_s for a,b in zip(values,values[1:])):
        return None,'CLOCK_RESET_OR_ORDER'
    span=values[-1].source_s-values[0].source_s
    if span<60:return None,'CALIBRATION_SPAN_SHORT'
    ratio=(values[-1].dat_s-values[0].dat_s)/span
    if abs(ratio-1)>.001:return None,'CLOCK_RATE_MISMATCH'
    offsets=[a.source_s-a.dat_s for a in values];offset=statistics.median(offsets)
    residual=max(abs(v-offset) for v in offsets)
    if residual>.08:return None,'CLOCK_OFFSET_UNSTABLE'
    return Alignment(dat_clock,source_clock,offset,.1+residual,values[0].source_s,values[-1].source_s,values),None
