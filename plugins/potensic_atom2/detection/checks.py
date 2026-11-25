# Structure checks for Atom2 candidates (형식·아티팩트 확인) and S3 signatures.
# Uses the standard library for now; swap to the shared readers once they exist.
import json
import plistlib
import re
import sqlite3
import struct
import xml.etree.ElementTree as ET
from dataclasses import dataclass


@dataclass
class Sample:
    data: bytes | None
    link: str | None
    is_file: bool
    is_link: bool
    modification_time: str | None = None   # as recorded by the source file system, read through dfVFS
    type_chain: tuple = ()                 # dfVFS type indicators from the file up to the OS layer


def _fail(reason):
    return False, reason


def _text(s, limit=None):
    d = s.data or b''
    return (d if limit is None else d[:limit]).decode('utf-8', 'replace')


def _sqlite(data):
    # In-memory databases cannot open in WAL mode, so the copy is marked as rollback mode.
    if data[18:20] == b'\x02\x02':
        data = data[:18] + b'\x01\x01' + data[20:]
    con = sqlite3.connect(':memory:')
    con.deserialize(data)
    return con


# ---- shared

def native_frames(lv):
    def check(s):
        d = s.data or b''
        if len(d) < 3 or d[0] != 0:
            return _fail('no type0 frame at offset 0')
        n = struct.unpack_from('<H', d, 1)[0]
        try:
            header = json.loads(d[3:3 + n].decode('utf-8'))
        except (UnicodeDecodeError, ValueError):
            return _fail('type0 payload is not JSON')
        if header.get('lv') != lv:
            return _fail(f'type0 lv={header.get("lv")}, expected {lv}')
        return True, f'type0 JSON header lv={lv}, fv={header.get("fv")}, av={header.get("av")}, dsn={header.get("dsn")}'
    return check


def sqlite_tables(*tables):
    def check(s):
        d = s.data or b''
        if not d.startswith(b'SQLite format 3\x00'):
            return _fail('no SQLite header')
        try:
            con = _sqlite(d)
            names = {r[0] for r in con.execute("select name from sqlite_master where type = 'table'")}
            con.close()
        except sqlite3.DatabaseError as ex:
            return _fail(f'SQLite open failed: {ex}')
        missing = [t for t in tables if t not in names]
        if missing:
            return _fail(f'missing tables: {", ".join(missing)}')
        return True, f'SQLite tables {", ".join(tables)}'
    return check


def text_pattern(pattern, what):
    rx = re.compile(pattern, re.M)

    def check(s):
        if not s.data:
            return _fail('empty')
        if not rx.search(s.data.decode('utf-8', 'replace')):
            return _fail(f'{what} not found')
        return True, what
    return check


def plist(kind, identifier=None):
    def check(s):
        try:
            value = plistlib.loads(s.data or b'')
        except Exception as ex:
            return _fail(f'plist read failed: {ex}')
        if not isinstance(value, kind):
            return _fail(f'plist top level is {type(value).__name__}')
        if identifier and value.get('MCMMetadataIdentifier') != identifier:
            return _fail(f'MCMMetadataIdentifier={value.get("MCMMetadataIdentifier")}')
        form = 'binary' if s.data.startswith(b'bplist00') else 'XML'
        return True, f'{form} plist, top level {kind.__name__}' + (f', MCMMetadataIdentifier={identifier}' if identifier else '')
    return check


def mmkv_plain(s):
    d = s.data or b''
    if len(d) < 8:
        return _fail('too short')
    actual = struct.unpack_from('<I', d, 0)[0]
    if actual + 4 > len(d):
        return _fail(f'actual size {actual} exceeds file')
    if b'key_login_account' not in d[:actual + 4]:
        return _fail('key_login_account not found')
    return True, f'MMKV actual size {actual}, key_login_account present'


def symlink(s):
    if not s.is_link or not s.link:
        return _fail('not a symbolic link')
    return True, f'symbolic link to {s.link}'


def raw_byte(s):
    if not s.data:
        return _fail('no byte at offset 0')
    return True, f'byte 0x{s.data[0]:02X} at offset 0'


def camlinux_bin(s):
    sample = bytes(b ^ 0x55 for b in (s.data or b'')[:256])
    if not re.match(rb'^\x00*\[\d{2}:\d{2}:\d{2}:\d{3}\]', sample):
        return _fail('no [HH:mm:ss:SSS] prefix after XOR 0x55')
    return True, 'CAMLinux .bin, [HH:mm:ss:SSS] prefix after XOR 0x55'


# ---- aircraft (POT01, POT02, POT15-POT18)

def tracking_config_xml(s):
    try:
        root = ET.fromstring(s.data or b'')
    except ET.ParseError as ex:
        return _fail(f'XML parse error: {ex}')
    if root.tag != 'tracking_config':
        return _fail(f'XML root <{root.tag}>, expected <tracking_config>')
    typed = [e for e in root.iter() if len(e) == 0 and e.get('type') is not None]
    if not typed:
        return _fail('no leaf with a type attribute')
    return True, f'XML <tracking_config>, {len(typed)} typed leaves'


YAML_KEYS = ('model_parameters', 'tracker_configs', 'state_configs')


def tracker_yaml(s):
    text = _text(s)
    missing = [k for k in YAML_KEYS if not re.search(rf'^{k}:', text, re.M)]
    if missing:
        return _fail(f'missing top-level keys: {", ".join(missing)}')
    return True, 'YAML top-level keys model_parameters, tracker_configs, state_configs'


PWR_OFFSET = re.compile(r'^"pwr_offset"\s*:\s*\[\s*-?\d+(?:\s*,\s*-?\d+)*\s*\]\s*,?$')


def pwr_offset_fragment(s):
    text = _text(s).strip()
    if text.startswith('{'):
        return _fail('complete JSON object, not a member fragment')
    if not PWR_OFFSET.match(text):
        return _fail('not a "pwr_offset" integer array member fragment')
    return True, 'JSON member fragment "pwr_offset" integer array'


SRT_CUE = re.compile(r'^\d{2}:\d{2}:\d{2},\d{3} --> \d{2}:\d{2}:\d{2},\d{3}\r?\n'
                     r'.*\bH:-?[\d.]+m\s+D:-?[\d.]+m\s+HS:-?[\d.]+m/s\s+DS:-?[\d.]+m/s\s+GPS:\(-?[\d.]+,-?[\d.]+\)',
                     re.M)


def atom2_srt(s):
    if not SRT_CUE.search(_text(s, 65536)):
        return _fail('no cue with timecode and H/D/HS/DS/GPS body')
    return True, 'SRT cue timecode with H, D, HS, DS, GPS body'


# declared type prefix, NOT NULL (None = not checked), primary key position
MEDIA_INFO = {'ID': ('INTEGER', None, 1), 'key': ('INT', None, 0), 'mtype': ('INT', None, 0),
              'time': ('UNSIGNED BIGINT', None, 0), 'path': ('VARCHAR', 1, 0)}


def media_info_schema(s):
    d = s.data or b''
    if not d.startswith(b'SQLite format 3\x00'):
        return _fail('no SQLite header')
    try:
        con = _sqlite(d)
        cols = {r[1]: (r[2].upper(), r[3], r[5]) for r in con.execute('pragma table_info(media_info)')}
        con.close()
    except sqlite3.DatabaseError as ex:
        return _fail(f'SQLite open failed: {ex}')
    if not cols:
        return _fail('no media_info table')
    bad = [name for name, (decl, notnull, pk) in MEDIA_INFO.items()
           if name not in cols or not cols[name][0].startswith(decl)
           or (notnull is not None and cols[name][1] != notnull) or cols[name][2] != pk]
    if bad:
        return _fail(f'media_info columns differ: {", ".join(bad)}')
    return True, 'media_info ID INTEGER PK, key INT, mtype INT, time UNSIGNED BIGINT, path VARCHAR NOT NULL'


REMOTE_ID = re.compile(r'start_rtl8821(?:\.sh)?\s+RemoteID\s+(\S+)\s+(\S+)')


def probe_remoteid(s):
    m = REMOTE_ID.search(_text(s))
    if not m:
        return _fail('no start_rtl8821 RemoteID <band> <arg> line')
    return True, f'start_rtl8821 RemoteID line, band {m.group(1)}'


def sd_mp4_entry(s):
    if (s.data or b'')[4:8] != b'ftyp':
        return _fail('no ftyp box')
    if not {'TSK', 'FAT'} & set(s.type_chain):
        return _fail('not read from a file system directory entry')
    if not s.modification_time:
        return _fail('no source modification time in the directory entry')
    return True, 'ISO BMFF ftyp, directory entry modification time present'


# S3 signatures, run on the first 64 KiB of files that S1/S2 did not select.

def s3_tracking_xml(s):
    return re.search(r'<tracking_config[\s>]', _text(s, 65536)) is not None


def s3_tracker_yaml(s):
    head = _text(s, 65536)
    return all(re.search(rf'^{k}:', head, re.M) for k in YAML_KEYS)


def s3_pwr_offset(s):
    return PWR_OFFSET.match(_text(s, 65536).strip()) is not None


def s3_srt(s):
    return SRT_CUE.search(_text(s, 65536)) is not None


def s3_media_info(s):
    d = s.data or b''
    return d.startswith(b'SQLite format 3\x00') and b'CREATE TABLE media_info' in d


def s3_probe(s):
    return REMOTE_ID.search(_text(s, 65536)) is not None
