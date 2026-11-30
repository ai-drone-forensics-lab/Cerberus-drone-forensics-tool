"""Bounded per-motor-run height origins for the verified Air 2 OSD layout."""
from copy import deepcopy

RULE = "dji.mavic_air2.osd_physical.v1"
VERIFICATION = {
    "method": "native_mobile_OSD_equivalence_and_GNSS_velocity_crosscheck",
    "fixtures": ["FLY056.DAT", "FLY057.DAT"],
    "paired_OSD_records": 8469, "exact_all_nine_fields": 8467,
    "limitations": "Source equivalence and empirical axis corroboration; not independent sensor calibration",
}


class HeightOrigins:
    """Keep only recent samples; never propagate an origin through a reset.

    A zero near a confirmed motor start is checked again by canonical FS air
    state. Missing starts, stale samples, and nonzero origins remain unknown.
    """
    def __init__(self):
        self.key = None
        self.motor = None
        self.ground = None
        self.osd = None
        self.pending = None
        self.origin = None

    def observe(self, ref, snapshot):
        structure = ref["structure"]
        structure.pop("height_origin", None)
        key = (ref["source"]["source_file"], structure.get("clock_segment"))
        if "clock_segment" not in structure:
            return
        if key != self.key:
            self.__init__()
            self.key = key
        values = {f["field_path"]: f["value"] for f in snapshot["fields"]
                  if f["field_status"] == "ok" and f["presence"] == "present"}
        tick = values.get("dat.header_counter24")
        if tick is None:
            return
        if ref["record_kind"] == "dat.mr_controller":
            motor = values.get("mr_controller.motor_state")
            if motor == 1 and self.motor == 0:
                self.pending = None
                if (self.osd and 0 <= tick-self.osd[0] <= 15000
                        and abs(self.osd[1]) <= 2 and self.ground
                        and self.ground[1] == 1 and 0 <= tick-self.ground[0] <= 15000):
                    self.pending = {"osd": self.osd[2], "baseline_dm": self.osd[1],
                                    "motor_start": deepcopy(ref), "motor_start_counter": tick}
            if motor == 0:
                self.pending = self.origin = None
            if motor in (0, 1):
                self.motor = motor
        elif ref["record_kind"] == "dat.tz_fs_input_record_data":
            ground = values.get("tz_fs_input_record_data.drone_on_ground")
            if ground in (0, 1):
                self.ground = (tick, ground)
                if ground == 0 and self.motor == 1 and self.pending and self.origin is None:
                    start_tick = self.pending["motor_start_counter"]
                    if 0 <= tick-start_tick <= 75000:
                        self.origin = dict(self.pending, air_confirmed=deepcopy(ref))
        elif ref["record_kind"] == "dat.osd_general_data":
            height = values.get("osd_general_data.relative_height")
            if self.osd and not 0 <= tick-self.osd[0] <= 15000:
                self.motor = self.ground = self.pending = self.origin = None
            if type(height) is int:
                self.osd = (tick, height, deepcopy(ref))
                if self.origin:
                    structure["height_origin"] = deepcopy(self.origin)
