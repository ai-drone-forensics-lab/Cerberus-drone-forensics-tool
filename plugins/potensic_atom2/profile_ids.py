# Identity of the Atom2 parsing profiles (spec 5.5): profile_id and profile_revision by profile key.
# Kept apart from parsing/profiles.py so that the ids can be read without loading the parsers. The engine's
# detection writes them to parsing_target.profile_key and profile_version. The strings are plugin-defined; no
# shared registry exists yet.
PREFIX = 'potensic.atom2.'

# profile key -> profile_revision. A revision goes up when the fields, types or record boundaries that are read change.
REVISIONS = {
    'aircraft.tracking_config_xml': '1',
    'aircraft.tracker_yaml': '1',
    'aircraft.rf_power_offset': '1',
    'aircraft.hostapd_conf': '1',
    'aircraft.last_index': '1',
    'aircraft.single_value': '1',
    'aircraft.symlink': '1',
    'aircraft.raw_byte': '1',
    'aircraft.probe_result': '1',
    'aircraft.srt': '1',
    'aircraft.media_db': '1',
    'aircraft.dcim_mp4': '1',
    'android.flight_replay': '1',
    'android.app_log': '1',
    'android.map_db': '1',
    'android.mmkv': '1',
    'android.dumpsys_package': '1',
    'android.camlinux': '1',
    'ios.flight_log': '1',
    'ios.app_log': '1',
    'ios.preferences': '1',
    'ios.container_metadata': '1',
    'ios.identifer_model': '1',
    'ios.cache_db': '1',
    'ios.camlinux': '1',
}


def profile_id(key):
    return PREFIX + key
