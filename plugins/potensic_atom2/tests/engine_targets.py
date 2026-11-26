# Parsing targets as the engine's detection leaves them.
#
# Detection belongs to the engine. It writes parsing_target with the profile id in profile_key and the revision in
# profile_version (spec 5.5). The test set DBs were built before that rule and have NULL in both columns, so the
# harnesses read a copy in which the two columns are filled from the table below: the profile of a target by the
# path of its primary file, as "Atom2 > 1. 원본 파싱 규칙" and the detection table give it.
import atexit
import re
import shutil
import sqlite3
import tempfile
from pathlib import Path

PREFIX = 'potensic.atom2.'
REVISION = '1'

# The CAMLinux camera logs are BLOCKED in the test set DBs: the detection of that time waited for an externally
# decrypted text. The engine now recognises the encoded .bin file and the plugin reads it itself (XOR 0x55), so the
# copy marks those targets READY with the CAMLinux profile, as the engine's detection leaves them now.
CAMERA_LOG_PATHS = [(re.compile(pattern), profile) for pattern, profile in (
    ('storage/emulated/0/Android/data/com\\.ipotensic\\.atom/files/FlightLog/[^/]+/[^/]+-CAMLinux\\.bin$',
     'android.camlinux'),
    ('Documents/FCFPVLogsFiles/[^/]+-Atom-Drone/[^/]+-CAMLinux\\.bin$',
     'ios.camlinux'),
)]

# (path of the primary file, profile).
PROFILE_PATHS = CAMERA_LOG_PATHS + [(re.compile(pattern), profile) for pattern, profile in (
    ('(?:^|[/!])(?:\\./)?track_configs/(?:feature_check_config_free_track|feature_check_config_quick_shot|tracking_config_free_track|tracking_config_quick_shot)\\.xml$',
     'aircraft.tracking_config_xml'),
    ('(?:^|[/!])(?:\\./)?track_configs/(?:nano_tracker_config_quick_shotv3|nano_tracker_config_quick_shot|nano_tracker_config_free_track)\\.yaml$',
     'aircraft.tracker_yaml'),
    ('(?:^|[/!])(?:\\./)?config/rf_power_offset$',
     'aircraft.rf_power_offset'),
    ('(?:^|[/!])(?:\\./)?config/wifi/hostapd_(?:rid|5G|2\\.4G)\\.conf$',
     'aircraft.hostapd_conf'),
    ('(?:^|!)(?:\\./)?last_index$',
     'aircraft.last_index'),
    ('(?:^|[/!])(?:\\./)?(?:etc/fs-version|upgrading/big_pack_md5|upgrading/big_pack_version|config/wifi/country_code\\.txt|config/token|config/cellphone_id)$',
     'aircraft.single_value'),
    ('(?:^|[/!])(?:\\./)?config/rid$',
     'aircraft.symlink'),
    ('(?:^|[/!])(?:\\./)?upgrading/dev_id/esc$',
     'aircraft.raw_byte'),
    ('(?:(?:^|[/!])(?:\\./)?tmp/atom2_probe_result\\.txt|(?:^|!)atom2_probe_result\\.txt)$',
     'aircraft.probe_result'),
    ('(?:^|[/!])ATOM_001/DCIM/PTSC_\\d+\\.SRT$',
     'aircraft.srt'),
    ('(?:^|!)\\.atom_media\\.db$',
     'aircraft.media_db'),
    ('(?:^|[/!])ATOM_001/DCIM/PTSC_\\d+\\.MP4$',
     'aircraft.dcim_mp4'),
    ('storage/emulated/0/Android/data/com\\.ipotensic\\.atom/files/FlightReplay/[^/]+$',
     'android.flight_replay'),
    ('storage/emulated/0/Android/data/com\\.ipotensic\\.atom/files/Logs/APP_LOG_[^/]*\\.log$',
     'android.app_log'),
    ('data/user/0/com\\.ipotensic\\.atom/databases/map\\.db$',
     'android.map_db'),
    ('data/user/0/com\\.ipotensic\\.atom/files/mmkv/mmkv\\.default$',
     'android.mmkv'),
    ('(?:^|/)meta/dumpsys_package\\.txt$',
     'android.dumpsys_package'),
    ('Documents/FlightLogFiles/[^/]+/[^/]+$',
     'ios.flight_log'),
    ('Library/Preferences/com\\.ipotensic\\.potensiceve\\.plist$',
     'ios.preferences'),
    ('(?:^|/)\\.com\\.apple\\.mobile_container_manager\\.metadata\\.plist$',
     'ios.container_metadata'),
    ('Documents/P1proFiles/identiferModel\\.data$',
     'ios.identifer_model'),
    ('Library/Caches/com\\.ipotensic\\.potensiceve/Cache\\.db$',
     'ios.cache_db'),
    ('Documents/AppLogs/iOS_APP_LOG_[^/]*\\.log$',
     'ios.app_log'),
)]

_copies = {}
_folder = None


def profile_of(logical_path):
    """Profile key of the target whose primary file has this path; None when no row names it."""
    found = [profile for pattern, profile in PROFILE_PATHS if pattern.search(logical_path)]
    if len(found) > 1:
        raise ValueError(f'{logical_path} matches {found}')
    return found[0] if found else None


def detected_db(fixture_dir):
    """Path of a copy of <fixture>/evidence_detected.db whose READY targets carry profile_key and profile_version.

    APK is not a handled input: a target inside an APK keeps NULL and is not parsed.
    """
    global _folder
    fixture_dir = Path(fixture_dir)
    if fixture_dir in _copies:
        return _copies[fixture_dir]
    if _folder is None:
        _folder = Path(tempfile.mkdtemp(prefix='atom2targets_'))
        atexit.register(shutil.rmtree, _folder, ignore_errors=True)
    path = _folder / f'{fixture_dir.name}.evidence_detected.db'
    shutil.copyfile(fixture_dir / 'evidence_detected.db', path)
    con = sqlite3.connect(str(path))
    blocked = con.execute(
        "select t.target_id, f.logical_path from parsing_target t join target_file tf on tf.target_id = t.target_id "
        "join file_entry f on f.file_entry_id = tf.file_entry_id "
        "where tf.file_role = 'primary' and t.target_status = 'BLOCKED'").fetchall()
    for target_id, logical_path in blocked:
        if any(pattern.search(logical_path) for pattern, _ in CAMERA_LOG_PATHS):
            con.execute("update parsing_target set target_status = 'READY' where target_id = ?", (target_id,))
    targets = con.execute(
        "select t.target_id, f.logical_path from parsing_target t join target_file tf on tf.target_id = t.target_id "
        "join file_entry f on f.file_entry_id = tf.file_entry_id "
        "where tf.file_role = 'primary' and t.target_status = 'READY'").fetchall()
    for target_id, logical_path in targets:
        profile = None if '.apk!' in logical_path else profile_of(logical_path)
        if profile is not None:
            con.execute('update parsing_target set profile_key = ?, profile_version = ? where target_id = ?',
                        (PREFIX + profile, REVISION, target_id))
    con.commit()
    con.close()
    _copies[fixture_dir] = path
    return path
