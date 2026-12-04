"""Public v14 clock API; each validated model uses the same bounded-cycle checks.

CUSTOM retains UTC and can anchor OSD/RC relative elapsed in one source file.
The association describes an update cycle, not sensor simultaneity.
Reference: olavbolav/dji-flightlog-parser frame/builder.py records_to_frames.
"""
from .cycle_clock import (
    CLOCK_RULES, ClockAssessment, assess_osd_clock, control_cycle_links,
    osd_clock_links,
)

__all__ = ['CLOCK_RULES', 'ClockAssessment', 'assess_osd_clock',
           'control_cycle_links', 'osd_clock_links']
