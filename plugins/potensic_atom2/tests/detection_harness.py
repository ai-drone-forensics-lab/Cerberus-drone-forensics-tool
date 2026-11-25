#!/usr/bin/env python3
# Development harness for Atom2 detection.
# For each test set fixture: copy evidence_registered.db, run detection, write targets, then compare
# per detection ID with the fixture's evidence_detected.db and with path lists taken from the Notion
# Atom2 rules (kept here, separate from rules.py). Detection IDs without rules are shown as TODO.
#
#   python plugins/potensic_atom2/tests/detection_harness.py --testset <atom2 테스트셋> [--fixture ...] [--only POT03 ...]
import argparse
import importlib.util
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'plugins'))

from potensic_atom2.detection import detector  # noqa: E402
from potensic_atom2.detection.rules import KV, LINK, RULES  # noqa: E402
# The read-back of profile_key belongs to the parsing stage; without that package the check is left out.
if importlib.util.find_spec('potensic_atom2.parsing') is not None:
    from potensic_atom2.parsing import targets_from_db  # noqa: E402
else:
    targets_from_db = None

FIXTURES = {'aircraft-001': 'aircraft', 'aircraft-002': 'aircraft', 'android-001': 'android', 'ios-001': 'ios'}
DETECTION_IDS = ['POT01', 'POT02', KV, LINK, 'POT15', 'POT16', 'POT17', 'POT18',
                 'POT03', 'POT04', 'POT05', 'POT06', 'POT07', 'POT09',
                 'POT08', 'POT10', 'POT11', 'POT12', 'POT13', 'POT14']
CHANGED_TABLES = {'parsing_target', 'target_file', 'file_relation'}
SPEC_FILE_ROLES = {'primary', 'sidecar', 'WAL'}
NULL_COLUMNS = ['manufacturer', 'device_model', 'data_format', 'format_version', 'confidence']

# Paths from Notion "Atom2 > 1. 원본 파싱 규칙" and "제조사별 탐지 조건표"; '*' does not cross / or !.
AEXT = 'storage/emulated/0/Android/data/com.ipotensic.atom/'
AINT = 'data/user/0/com.ipotensic.atom/'
NOTION_PATHS = {
    'aircraft': [
        ('POT02', 'data_files.cpio!config/rf_power_offset'),
        ('POT01', 'appfs_files.cpio!track_configs/feature_check_config_free_track.xml'),
        ('POT01', 'appfs_files.cpio!track_configs/nano_tracker_config_quick_shotv3.yaml'),
        ('POT01', 'appfs_files.cpio!track_configs/tracking_config_quick_shot.xml'),
        ('POT01', 'appfs_files.cpio!track_configs/nano_tracker_config_quick_shot.yaml'),
        ('POT01', 'appfs_files.cpio!track_configs/nano_tracker_config_free_track.yaml'),
        ('POT01', 'appfs_files.cpio!track_configs/feature_check_config_quick_shot.xml'),
        ('POT01', 'appfs_files.cpio!track_configs/tracking_config_free_track.xml'),
        (KV, 'rootfs_files.cpio!etc/fs-version'),
        (KV, 'data_files.cpio!upgrading/big_pack_md5'),
        (KV, 'data_files.cpio!upgrading/big_pack_version'),
        (KV, 'data_files.cpio!last_index'),
        (KV, 'data_files.cpio!config/wifi/hostapd_rid.conf'),
        (KV, 'data_files.cpio!config/wifi/hostapd_5G.conf'),
        (KV, 'data_files.cpio!config/wifi/country_code.txt'),
        (KV, 'data_files.cpio!config/wifi/hostapd_2.4G.conf'),
        (KV, 'data_files.cpio!config/token'),
        (KV, 'data_files.cpio!config/cellphone_id'),
        (LINK, 'data_files.cpio!upgrading/dev_id/esc'),
        (LINK, 'data_files.cpio!config/rid'),
        ('POT18', 'rootfs_files.cpio!tmp/atom2_probe_result.txt'),
        ('POT15', '^p1!ATOM_001/DCIM/PTSC_*.SRT'),
        ('POT17', '^p1!ATOM_001/DCIM/PTSC_*.MP4'),
        ('POT16', '^p1!.atom_media.db'),
        ('POT18', '^p1!atom2_probe_result.txt'),
    ],
    'android': [
        ('POT03', AEXT + 'files/FlightReplay/*.txt'),
        ('POT04', AEXT + 'files/Logs/APP_LOG_*.log'),
        ('POT07', AEXT + 'files/FlightLog/*/*-CAMLinux.bin'),
        ('POT05', AINT + 'databases/map.db'),
        ('POT06', AINT + 'files/mmkv/mmkv.default'),
        ('POT09', 'meta/dumpsys_package.txt'),
    ],
    'ios': [
        ('POT08', 'Documents/FlightLogFiles/*/*.txt'),
        ('POT13', 'Documents/AppLogs/iOS_APP_LOG_*.log'),
        ('POT10', 'Library/Preferences/com.ipotensic.potensiceve.plist'),
        ('POT10', '.com.apple.mobile_container_manager.metadata.plist'),
        ('POT11', 'Documents/P1proFiles/identiferModel.data'),
        ('POT12', 'Library/Caches/com.ipotensic.potensiceve/Cache.db'),
        ('POT14', 'Documents/FCFPVLogsFiles/*/*-CAMLinux.bin'),
    ],
}
EXTERNAL_PROCESSING_IDS = {'POT07', 'POT14'}


def glob_rx(pattern):
    anchored = pattern.startswith('^')
    parts = [re.escape(p) for p in pattern.lstrip('^').split('*')]
    return re.compile(('^' if anchored else r'(?:^|[/!])') + '[^/!]*'.join(parts) + '$')


def rows(con, table):
    return sorted(tuple(bytes(x) if isinstance(x, memoryview) else x for x in r)
                  for r in con.execute(f'select * from {table}'))


def tables(con):
    return [r[0] for r in con.execute("select name from sqlite_master where type = 'table'")]


def target_view(con):
    """primary logical_path -> (status, members, fingerprint, relations)."""
    lp = {bytes(r[0]): r[1] for r in con.execute('select file_entry_id, logical_path from file_entry')}
    out = {}
    for tid, status, fp in con.execute('select target_id, target_status, target_fingerprint from parsing_target'):
        members = con.execute('select file_entry_id, file_role, is_required, content_hash_snapshot from target_file '
                              'where target_id = ?', (tid,)).fetchall()
        prim = [lp[bytes(m[0])] for m in members if m[1] == 'primary']
        key = prim[0] if len(prim) == 1 else f'<no single primary {bytes(tid).hex()[:8]}>'
        mset = frozenset((lp[bytes(m[0])], m[1], m[2], m[3]) for m in members)
        rel = frozenset((lp[bytes(a)], lp[bytes(b)], t) for a, b, t in con.execute(
            'select from_file_id, to_file_id, relation_type from file_relation where to_file_id in '
            '(select file_entry_id from target_file where target_id = ?)', (tid,)))
        out[key] = (status, mset, fp, rel)
    return out


class Report:
    def __init__(self):
        self.lines = []
        self.fail = self.todo = self.ok = 0

    def row(self, fixture, did, state, expected, notion, actual, note=''):
        if state == 'FAIL':
            self.fail += 1
        elif state == 'TODO':
            self.todo += 1
        else:
            self.ok += 1
        self.lines.append((fixture, did, state, expected, notion, actual, note))
        print(f'{state:<5} {fixture:<13} {did:<24} expected {expected:<3} notion {notion:<3} actual {actual:<3} {note}',
              flush=True)


def run_fixture(rep, fixture, platform, fdir, only, reader):
    reg = fdir / 'evidence_registered.db'
    exp_db = fdir / 'evidence_detected.db'
    manifest = json.loads((fdir / 'manifest.json').read_text(encoding='utf-8'))
    tmp = Path(tempfile.mkdtemp(prefix='atom2det_'))
    try:
        out_db = tmp / 'evidence.db'
        shutil.copy2(reg, out_db)
        con = sqlite3.connect(out_db)
        con.execute('pragma foreign_keys = on')
        before = {t: rows(con, t) for t in tables(con) if t not in CHANGED_TABLES}
        result = detector.detect(con, reader)
        written = detector.write(con, result)
        again = detector.write(con, detector.detect(con, reader))
        after = {t: rows(con, t) for t in tables(con) if t not in CHANGED_TABLES}
        fk = con.execute('pragma foreign_key_check').fetchall()
        actual = target_view(con)
        exp_con = sqlite3.connect(f'file:{exp_db}?mode=ro', uri=True)
        expected = target_view(exp_con)

        rep.row(fixture, '[DB]', 'FAIL' if fk or before != after else 'PASS', '-', '-', '-',
                'foreign keys ok, only parsing_target/target_file/file_relation changed' if not fk and before == after
                else f'fk {len(fk)}, other tables changed {[t for t in before if before[t] != after[t]]}')
        rep.row(fixture, '[rerun]', 'PASS' if again == 0 else 'FAIL', '-', '-', '-',
                f'second write added {again} targets (first {written})')

        # APK is not a handled input; the test set still lists APK members and one target inside base.apk.
        exp_id = {t['primary_logical_path']: t['detection_id'] for t in manifest['targets']
                  if '.apk!' not in t['primary_logical_path']}
        act_id = {t.primary.logical_path: t.rule.detection_id for t in result.targets}
        lps = [r[0] for r in con.execute('select logical_path from file_entry')]
        implemented = {r.detection_id for r in RULES if platform in r.platforms}
        for did in DETECTION_IDS:
            if only and did not in only:
                continue
            e = {k for k, v in exp_id.items() if v == did}
            a = {k for k, v in act_id.items() if v == did}
            n = set()
            for nid, pat in NOTION_PATHS.get(platform, []):
                if nid == did:
                    rx = glob_rx(pat)
                    n |= {lp for lp in lps if rx.search(lp)}
            if not e and not n and not a:
                continue
            if did not in implemented:
                rep.row(fixture, did, 'TODO', len(e), len(n), len(a), 'no rule yet')
                continue
            problems = []
            if a != e:
                problems.append(f'vs test set: missing {sorted(e - a)[:2]} extra {sorted(a - e)[:2]}')
            if a != n:
                problems.append(f'vs Notion paths: missing {sorted(n - a)[:2]} extra {sorted(a - n)[:2]}')
            diff = [k for k in a & e if actual[k] != expected[k]]
            if diff:
                k = diff[0]
                what = [name for i, name in enumerate(('status', 'members', 'fingerprint', 'relations'))
                        if actual[k][i] != expected[k][i]]
                problems.append(f'{len(diff)} targets differ ({", ".join(what)}), e.g. {k}')
            if did in EXTERNAL_PROCESSING_IDS and any(actual[k][0] != 'BLOCKED' for k in a):
                problems.append('CAMLinux .bin target not BLOCKED')
            rep.row(fixture, did, 'FAIL' if problems else 'PASS', len(e), len(n), len(a), '; '.join(problems))

        if any(r.s3 is not None for r in RULES if platform in r.platforms) and (not only or only & set(S3_VARIANTS)):
            exp_inc = {x['logical_path'] for x in manifest['not_expanded'] if x['file_format'] == 'ubi_image'} | \
                      {x['logical_path'] for x in manifest['expand_failed']}
            act_inc = {p for p, _ in result.search_incomplete}
            rep.row(fixture, '[search-incomplete]', 'PASS' if act_inc == exp_inc else 'FAIL', len(exp_inc), '-',
                    len(act_inc), '' if act_inc == exp_inc else
                    f'missing {sorted(exp_inc - act_inc)[:2]} extra {sorted(act_inc - exp_inc)[:2]}')
            run_variants(rep, fixture, reg, manifest, only, reader)

        exp_rej = {(r['detection_id'], r['logical_path']) for r in manifest['rejected_candidates']}
        act_rej = {(d, p) for d, p, _ in result.rejected}
        if not only:
            if implemented >= {d for d, _ in exp_rej}:
                rep.row(fixture, '[rejected]', 'PASS' if act_rej == exp_rej else 'FAIL', len(exp_rej), '-', len(act_rej),
                        '' if act_rej == exp_rej else f'missing {sorted(exp_rej - act_rej)[:2]} extra {sorted(act_rej - exp_rej)[:2]}')
            spec = []
            for col in NULL_COLUMNS:
                if con.execute(f'select count(*) from parsing_target where {col} is not null').fetchone()[0]:
                    spec.append(f'{col} filled')
            # spec 5.5: profile_key is the profile_id, profile_version its revision; only BLOCKED targets have none
            profiles = {t.fingerprint: t.rule.profile for t in result.targets}
            for fp, key, version, status in con.execute(
                    'select target_fingerprint, profile_key, profile_version, target_status from parsing_target'):
                want = profiles.get(fp)
                if (key, version) != ((f'potensic.atom2.{want}', '1') if want else (None, None)) \
                        or (key is None and status != 'BLOCKED') or (key and f'.{platform}.' not in key):
                    spec.append(f'profile_key {key!r} {version!r} for {want} ({status})')
                    break
            if targets_from_db is not None:
                stored = {t.fingerprint: t.profile.key if t.profile else None for t in targets_from_db(con, reader)}
                if stored != profiles:
                    spec.append('profiles read back from profile_key differ from the detection result')
            roles = {r[0] for r in con.execute('select distinct file_role from target_file')}
            if roles - SPEC_FILE_ROLES:
                spec.append(f'file_role {sorted(roles - SPEC_FILE_ROLES)}')
            if {r[0] for r in con.execute('select distinct decision_source from parsing_target')} - {'automatic'}:
                spec.append('decision_source')
            for t in ('parse_run', 'audit_event'):
                if con.execute(f'select count(*) from {t}').fetchone()[0]:
                    spec.append(f'{t} written')
            rep.row(fixture, '[spec]', 'FAIL' if spec else 'PASS', '-', '-', '-',
                    '; '.join(spec) or 'profile_key and profile_version set, other undefined columns NULL, roles '
                    'primary/sidecar/WAL, no parse_run/audit_event'
                    + ('' if targets_from_db is not None else '; read-back by the parsing stage not run'))
        con.close()
        exp_con.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# Detection IDs whose rows in the detection table define S3 structure expansion, with an S1/S2-style decoy path.
S3_VARIANTS = {
    'POT01': 'decoy/track_configs/feature_check_config_free_track.xml',
    'POT02': 'decoy/config/rf_power_offset',
    'POT15': 'decoy/ATOM_001/DCIM/PTSC_9999.SRT',
    'POT16': 'decoy/.atom_media.db',
    'POT18': 'decoy/tmp/atom2_probe_result.txt',
}
# Acquisition-side text files used as decoys; their content is not any Atom2 artifact.
DECOY_SOURCES = ('rootfs_file_list.txt', 'appfs_file_list.txt', 'data_file_list.txt', 'sha256_manifest.txt',
                 'ACQUISITION_COMPLETE.txt')


def _variant(reg, tmp, name, renames):
    db = tmp / name
    shutil.copy2(reg, db)
    con = sqlite3.connect(db)
    with con:
        for old, new in renames:
            con.execute('update file_entry set logical_path = ? where logical_path = ?', (new, old))
    return con


def run_variants(rep, fixture, reg, manifest, only, reader):
    ids = [d for d in S3_VARIANTS if (not only or d in only)]
    tmp = Path(tempfile.mkdtemp(prefix='atom2var_'))
    try:
        # S3 rename: one real target per ID gets a meaningless path; structure alone must select it again.
        picks = {}
        for did in ids:
            t = next((t for t in manifest['targets'] if t['detection_id'] == did), None)
            if t:
                picks[did] = (t['primary_logical_path'], f'renamed/{did.lower()}_{len(picks)}.dat', t['status'])
        con = _variant(reg, tmp, 'rename.db', [(old, new) for old, new, _ in picks.values()])
        res = detector.detect(con, reader)
        con.close()
        for did, (old, new, status) in picks.items():
            hit = [t for t in res.targets if t.primary.logical_path == new]
            ok = len(hit) == 1 and hit[0].rule.detection_id == did and hit[0].stages == ('S3',) and hit[0].status == status
            rep.row(fixture, f'[S3 rename] {did}', 'PASS' if ok else 'FAIL', 1, '-', len(hit),
                    f'{old.rsplit("/", 1)[-1]} -> {new}' + ('' if ok else
                    f'; got {[(t.rule.detection_id, t.stages, t.status) for t in hit]}'))

        # Decoy: a non-artifact text file renamed to an S1/S2 path must be rejected by the format check.
        con = sqlite3.connect(f'file:{reg}?mode=ro', uri=True)
        sources = [r[0] for r in con.execute('select logical_path from file_entry') if
                   r[0].rsplit('/', 1)[-1] in DECOY_SOURCES and '!' not in r[0].split('/')[-1]]
        con.close()
        decoys = {did: (sources[i], S3_VARIANTS[did]) for i, did in enumerate(ids) if i < len(sources)}
        con = _variant(reg, tmp, 'decoy.db', list(decoys.values()))
        res = detector.detect(con, reader)
        con.close()
        for did, (src, new) in decoys.items():
            hit = [t for t in res.targets if t.primary.logical_path == new]
            rej = [r for r in res.rejected if r[0] == did and r[1] == new]
            rep.row(fixture, f'[decoy] {did}', 'PASS' if not hit and rej else 'FAIL', 0, '-', len(hit),
                    f'{src.rsplit("/", 1)[-1]} as {new}: ' + (rej[0][2] if rej else 'not rejected'))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def write_markdown(rep, path):
    out = ['# Atom2 detection harness', '',
           f'PASS {rep.ok}, FAIL {rep.fail}, TODO {rep.todo}', '',
           '| fixture | detection ID | result | test set | Notion paths | detected | note |',
           '|---|---|---|---|---|---|---|']
    for f, d, s, e, n, a, note in rep.lines:
        out.append(f'| {f} | {d} | {s} | {e} | {n} | {a} | {str(note).replace("|", "/")} |')
    Path(path).write_text('\n'.join(out) + '\n', encoding='utf-8')


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('--testset', default=os.environ.get('ATOM2_TESTSET', str(REPO / '.local' / 'testdata' / 'atom2')))
    ap.add_argument('--fixture', nargs='*', choices=list(FIXTURES))
    ap.add_argument('--only', nargs='*', help='detection IDs to check')
    ap.add_argument('--report', help='write a markdown table to this path')
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    testset = Path(args.testset)
    if not (testset / 'aircraft-001' / 'manifest.json').exists():
        sys.exit(f'test set not found: {testset}')
    schema_repo = (REPO / 'database' / 'evidence' / 'migrations' / '0001_init.sql').read_text(encoding='utf-8')
    schema_set = (testset / 'schema' / 'evidence_0001_init.sql').read_text(encoding='utf-8')
    if schema_repo.replace('\r\n', '\n') != schema_set.replace('\r\n', '\n'):
        sys.exit('Evidence DDL in the repo differs from the test set schema; rebuild the test set first')
    from potensic_atom2.detection.file_access import DfvfsReader
    reader = DfvfsReader()
    rep = Report()
    for fixture, platform in FIXTURES.items():
        if args.fixture and fixture not in args.fixture:
            continue
        run_fixture(rep, fixture, platform, testset / fixture, set(args.only or []), reader)
    print(f'\nPASS {rep.ok}, FAIL {rep.fail}, TODO {rep.todo}')
    if args.report:
        write_markdown(rep, args.report)
    return 1 if rep.fail else (2 if rep.todo else 0)


if __name__ == '__main__':
    sys.exit(main())
