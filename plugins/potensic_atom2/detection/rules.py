# Atom2 detection rules. Detection IDs follow the Notion "제조사별 탐지 조건표" (POT01-POT18);
# targets that only exist in "Atom2 > 1. 원본 파싱 규칙" use that section name.
import re
from dataclasses import dataclass
from typing import Callable

from . import checks

CP = r'(?:^|[/!])(?:\./)?'
AEXT = r'storage/emulated/0/Android/data/com\.ipotensic\.atom/'
AINT = r'data/user/0/com\.ipotensic\.atom/'

KV = '1번 규칙: 키값과 단일 문자열 읽기'
LINK = '1번 규칙: 링크 정보와 원시 바이트 읽기'


@dataclass(frozen=True)
class Companion:
    suffix: str
    role: str
    required: bool
    relation_type: str


@dataclass(frozen=True)
class Rule:
    detection_id: str
    platforms: frozenset
    path: re.Pattern                 # S1: known logical path / parent directory clue
    s1: str
    check: Callable                  # 형식·아티팩트 확인 on the selected candidate
    read: int | None = None          # bytes read for the check, None = whole file
    companions: tuple = ()
    allow_symlink: bool = False
    external_processing: bool = False
    scope: re.Pattern | None = None  # S1 directory; non-matching names inside it are reported as rejected
    name: re.Pattern | None = None   # S2: known file name anywhere
    s3: Callable | None = None       # S3: structure signature on the first 64 KiB of any other file
    profile: str | None = None       # parsing profile key (parsing/profiles.py)


def rule(detection_id, platforms, path, s1, check, **kw):
    for key in ('scope', 'name'):
        if kw.get(key) is not None:
            kw[key] = re.compile(kw[key])
    return Rule(detection_id, frozenset(platforms), re.compile(path), s1, check, **kw)


AIRCRAFT = ('aircraft',)
ANY = r'(?:^|[/!])'
ROOT = r'(?:^|!)'

POT01_XML = r'(?:feature_check_config_free_track|feature_check_config_quick_shot|tracking_config_free_track|tracking_config_quick_shot)\.xml'
POT01_YAML = r'(?:nano_tracker_config_quick_shotv3|nano_tracker_config_quick_shot|nano_tracker_config_free_track)\.yaml'

# POT17 has no S3 expansion: the detection table forbids attributing by a generic media format alone.
AIRCRAFT_RULES = [
    rule('POT01', AIRCRAFT, CP + r'track_configs/' + POT01_XML + '$', 'track_configs/ XML', checks.tracking_config_xml,
         name=ANY + POT01_XML + '$', s3=checks.s3_tracking_xml, profile='aircraft.tracking_config_xml'),
    rule('POT01', AIRCRAFT, CP + r'track_configs/' + POT01_YAML + '$', 'track_configs/ YAML', checks.tracker_yaml,
         name=ANY + POT01_YAML + '$', s3=checks.s3_tracker_yaml, profile='aircraft.tracker_yaml'),
    rule('POT02', AIRCRAFT, CP + r'config/rf_power_offset$', 'config/rf_power_offset', checks.pwr_offset_fragment,
         name=ANY + r'rf_power_offset$', s3=checks.s3_pwr_offset, profile='aircraft.rf_power_offset'),
    rule(KV, AIRCRAFT, CP + r'config/wifi/hostapd_(?:rid|5G|2\.4G)\.conf$', 'config/wifi/hostapd_*.conf',
         checks.text_pattern(r'^ssid=', 'ssid= line'), profile='aircraft.hostapd_conf'),
    rule(KV, AIRCRAFT, ROOT + r'(?:\./)?last_index$', 'last_index at the data root',
         checks.text_pattern(r'^LastIndex=\d+;$', 'LastIndex=N;'), profile='aircraft.last_index'),
    rule(KV, AIRCRAFT,
         CP + r'(?:etc/fs-version|upgrading/big_pack_md5|upgrading/big_pack_version|config/wifi/country_code\.txt'
              r'|config/token|config/cellphone_id)$',
         'single value setting file', checks.text_pattern(r'\S', 'non-empty value'), profile='aircraft.single_value'),
    rule(LINK, AIRCRAFT, CP + r'config/rid$', 'config/rid', checks.symlink, allow_symlink=True,
         profile='aircraft.symlink'),
    rule(LINK, AIRCRAFT, CP + r'upgrading/dev_id/esc$', 'upgrading/dev_id/esc', checks.raw_byte, read=1,
         profile='aircraft.raw_byte'),
    rule('POT18', AIRCRAFT, r'(?:' + CP + r'tmp/atom2_probe_result\.txt|' + ROOT + r'atom2_probe_result\.txt)$',
         'tmp/ or SD root atom2_probe_result.txt', checks.probe_remoteid,
         name=ANY + r'atom2_probe_result\.txt$', s3=checks.s3_probe, profile='aircraft.probe_result'),
    rule('POT15', AIRCRAFT, ANY + r'ATOM_001/DCIM/PTSC_\d+\.SRT$', 'SD ATOM_001/DCIM/', checks.atom2_srt,
         read=65536, name=ANY + r'PTSC_\d+\.SRT$', s3=checks.s3_srt, profile='aircraft.srt'),
    rule('POT16', AIRCRAFT, ROOT + r'\.atom_media\.db$', 'SD root .atom_media.db', checks.media_info_schema,
         name=ANY + r'\.atom_media\.db$', s3=checks.s3_media_info, profile='aircraft.media_db'),
    rule('POT17', AIRCRAFT, ANY + r'ATOM_001/DCIM/PTSC_\d+\.MP4$', 'SD ATOM_001/DCIM/', checks.sd_mp4_entry,
         read=4096, name=ANY + r'PTSC_\d+\.MP4$', profile='aircraft.dcim_mp4'),
]

ANDROID = ('android',)

# relation_type strings are not defined by the spec yet; they match the test set.
ANDROID_RULES = [
    rule('POT03', ANDROID, AEXT + r'files/FlightReplay/[^/]+$', 'external app root files/FlightReplay/',
         checks.native_frames(2), read=4096, scope=AEXT + r'files/FlightReplay/', profile='android.flight_replay'),
    rule('POT04', ANDROID, AEXT + r'files/Logs/APP_LOG_[^/]*\.log$', 'external app root files/Logs/APP_LOG_*.log',
         checks.text_pattern(r'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3} [VDIWEFA]/[^:]+:', 'APP_LOG line prefix'),
         read=65536, profile='android.app_log'),
    rule('POT05', ANDROID, AINT + r'databases/map\.db$', 'internal app root databases/map.db',
         checks.sqlite_tables('flightitemheader', 'localfileitem'),
         companions=(Companion('-wal', 'WAL', False, 'SQLITE_WAL_OF'),
                     Companion('-shm', 'sidecar', False, 'SQLITE_SHM_OF')), profile='android.map_db'),
    rule('POT06', ANDROID, AINT + r'files/mmkv/mmkv\.default$', 'internal app root files/mmkv/mmkv.default',
         checks.mmkv_plain, companions=(Companion('.crc', 'sidecar', False, 'MMKV_CRC_OF'),), profile='android.mmkv'),
    rule('POT07', ANDROID, AEXT + r'files/FlightLog/[^/]+/[^/]*-CAMLinux\.bin$',
         'external app root files/FlightLog/{date}/*-CAMLinux.bin', checks.camlinux_bin, read=256,
         external_processing=True),
    rule('POT09', ANDROID, r'(?:^|/)meta/dumpsys_package\.txt$', 'acquisition root meta/dumpsys_package.txt',
         checks.text_pattern(r'Package \[com\.ipotensic\.atom\]', 'Package [com.ipotensic.atom] block'),
         profile='android.dumpsys_package'),
]

IOS = ('ios',)

IOS_RULES = [
    rule('POT08', IOS, r'Documents/FlightLogFiles/[^/]+/[^/]+$', 'app root Documents/FlightLogFiles/{aircraft}/',
         checks.native_frames(0), read=4096, scope=r'Documents/FlightLogFiles/[^/]+/', profile='ios.flight_log'),
    rule('POT10', IOS, r'Library/Preferences/com\.ipotensic\.potensiceve\.plist$',
         'Library/Preferences/com.ipotensic.potensiceve.plist', checks.plist(dict),
         profile='ios.preferences'),
    rule('POT10', IOS, r'(?:^|/)\.com\.apple\.mobile_container_manager\.metadata\.plist$', 'container metadata plist',
         checks.plist(dict, identifier='com.ipotensic.potensiceve'),
         profile='ios.container_metadata'),
    rule('POT11', IOS, r'Documents/P1proFiles/identiferModel\.data$', 'Documents/P1proFiles/identiferModel.data',
         checks.plist(list), profile='ios.identifer_model'),
    rule('POT12', IOS, r'Library/Caches/com\.ipotensic\.potensiceve/Cache\.db$', 'app Caches Cache.db',
         checks.sqlite_tables('cfurl_cache_response', 'cfurl_cache_blob_data', 'cfurl_cache_receiver_data'),
         companions=(Companion('-wal', 'WAL', True, 'SQLITE_WAL_OF'),
                     Companion('-shm', 'sidecar', False, 'SQLITE_SHM_OF')), profile='ios.cache_db'),
    rule('POT13', IOS, r'Documents/AppLogs/iOS_APP_LOG_[^/]*\.log$', 'Documents/AppLogs/iOS_APP_LOG_*.log',
         checks.text_pattern(r'\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}', 'date and time prefix'), read=65536,
         profile='ios.app_log'),
    rule('POT14', IOS, r'Documents/FCFPVLogsFiles/[^/]+/[^/]*-CAMLinux\.bin$',
         'Documents/FCFPVLogsFiles/{date}-Atom-Drone/*-CAMLinux.bin', checks.camlinux_bin, read=256,
         external_processing=True),
]

RULES = AIRCRAFT_RULES + ANDROID_RULES + IOS_RULES
