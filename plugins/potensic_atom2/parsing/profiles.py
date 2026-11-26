# Parsing profiles of the Atom2 plugin. The id and the revision of each key are in profile_ids.py; the engine's
# detection writes them to parsing_target, and targets_from_db finds the profile by that id.
# record_kind strings are plugin-defined; no shared registry exists yet.
from dataclasses import dataclass
from typing import Callable

from .. import profile_ids
from . import aircraft, android, camlinux, framelog, ios

PARSER_VERSION = '0.7.0'
PLUGIN_ID = 'potensic_atom2'
MANUFACTURER = 'Potensic'
ATOM2 = 'Atom2'


@dataclass(frozen=True)
class Profile:
    key: str
    parse: Callable
    db: bool = False          # SQLite: records carry the target fingerprint as snapshot_id
    # Aircraft model written to the JSONL `model` field. App data that does not identify the aircraft stays None
    # ("앱 자료에서 기체가 확인되지 않으면 null"); the app flight logs follow the Notion Atom2 mapping example.
    model: str | None = None
    # One file of this profile is one session of the source: a flight log file holds one flight (one header), a
    # subtitle file belongs to one video. Its records name that file in record_ref.session_id.
    session: bool = False

    @property
    def profile_id(self):
        return profile_ids.profile_id(self.key)

    @property
    def revision(self):
        return profile_ids.REVISIONS[self.key]


PROFILES = {p.key: p for p in (
    Profile('aircraft.tracking_config_xml', aircraft.tracking_config_xml, model=ATOM2),
    Profile('aircraft.tracker_yaml', aircraft.tracker_yaml, model=ATOM2),
    Profile('aircraft.rf_power_offset', aircraft.rf_power_offset, model=ATOM2),
    Profile('aircraft.hostapd_conf', aircraft.hostapd_conf, model=ATOM2),
    Profile('aircraft.last_index', aircraft.last_index, model=ATOM2),
    Profile('aircraft.single_value', aircraft.single_value, model=ATOM2),
    Profile('aircraft.symlink', aircraft.symlink_target, model=ATOM2),
    Profile('aircraft.raw_byte', aircraft.raw_byte, model=ATOM2),
    Profile('aircraft.probe_result', aircraft.probe_result, model=ATOM2),
    Profile('aircraft.srt', aircraft.srt_cues, model=ATOM2, session=True),
    Profile('aircraft.media_db', aircraft.media_info_rows, db=True, model=ATOM2),
    Profile('aircraft.dcim_mp4', aircraft.dcim_entry, model=ATOM2),
    Profile('android.flight_replay', framelog.flight_replay, model=ATOM2, session=True),
    Profile('android.app_log', android.app_log),
    Profile('android.map_db', android.map_db, db=True),
    Profile('android.mmkv', android.mmkv),
    Profile('android.dumpsys_package', android.dumpsys_package),
    Profile('android.camlinux', camlinux.camera_log, model=ATOM2),
    Profile('ios.flight_log', framelog.flight_log_files, model=ATOM2, session=True),
    Profile('ios.app_log', ios.app_log),
    Profile('ios.preferences', ios.preferences),
    Profile('ios.container_metadata', ios.container_metadata),
    Profile('ios.identifer_model', ios.identifer_model),
    Profile('ios.cache_db', ios.cache_db, db=True),
    Profile('ios.camlinux', camlinux.camera_log, model=ATOM2),
)}
assert set(PROFILES) == set(profile_ids.REVISIONS), 'profiles and profile_ids.py list different keys'
