import sqlite3
import unittest
from contextlib import closing
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from engine.src.cerberus_engine.cases.session import CaseSession
from engine.src.cerberus_engine.detection.catalog import catalog_rules
from engine.src.cerberus_engine.detection.metadata_checks import timed_caption_check
from engine.src.cerberus_engine.detection.models import ParserProfile
from engine.src.cerberus_engine.detection.service import detect_artifacts
from engine.src.cerberus_engine.evidence.intake import EvidenceInput, open_inputs


_TELEMETRY = "H:0m D:0m HS:0m/s DS:0m/s GPS:(0.000000,0.000000)"
_CAMERA_METADATA = r"{\a2\fs8}F1.8 SS:1/34 ISO: 112 EV:0 "
_MEASUREMENTS = (("H", "m"), ("D", "m"), ("HS", "m/s"), ("DS", "m/s"))


def _caption(body: str, timing: str = "00:00:00,000 --> 00:00:01,000") -> bytes:
    return f"1\r\n{timing}\r\n{body}\r\n\r\n".encode("utf-8")


def _media_db(path: Path, declaration: str = "VARCHAR(255)", not_null: str = "NOT NULL") -> None:
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(f"""CREATE TABLE media_info (
            ID INTEGER PRIMARY KEY AUTOINCREMENT, key INT, mtype INT, capmode INT, w INT, h INT,
            ratio INT, star INT, result INT, time UNSIGNED BIGINT, maincapmode INT, format INT,
            size INT, duration INT, sub INT, path {declaration} {not_null}, thmpath VARCHAR(255),
            lrvpath VARCHAR(255), scrpath VARCHAR(255)
        )""")


class Atom2FormatTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.rules = {rule.key: rule for rule in catalog_rules() if rule.key in {"POT15", "POT16", "POT18"}}

    def test_timed_caption_matches_complete_telemetry_tokens(self) -> None:
        probe = self.rules["POT15"].probe
        path = self.root / "PTSC_0001.SRT"
        decorated = _caption(f"{_CAMERA_METADATA}{_TELEMETRY} ZOOM:1.00X")
        self.assertEqual(probe(BytesIO(decorated), path).status, "identified")
        for body, timing in (
            (f"A{_TELEMETRY}", "00:00:00,000 --> 00:00:01,000"),
            (f"{_TELEMETRY}suffix", "00:00:00,000 --> 00:00:01,000"),
            (_TELEMETRY.replace("DS:0m/s", "DS:0m"), "00:00:00,000 --> 00:00:01,000"),
            (_TELEMETRY, "00:00:01,000 --> 00:00:00,000"),
        ):
            with self.subTest(body=body, timing=timing):
                self.assertEqual(probe(BytesIO(_caption(body, timing)), path).status, "unknown")

        strict = timed_caption_check(measurements=_MEASUREMENTS, coordinate_key="GPS")
        self.assertEqual(strict(BytesIO(_caption(_TELEMETRY)), path).status, "identified")
        self.assertEqual(strict(BytesIO(decorated), path).status, "unknown")

    def test_sqlite_path_accepts_only_supported_declarations(self) -> None:
        for index, (declaration, not_null, expected) in enumerate((
            ("VARCHAR", "NOT NULL", "identified"),
            ("VARCHAR(255)", "NOT NULL", "identified"),
            ("VARCHAR(254)", "NOT NULL", "unknown"),
            ("TEXT", "NOT NULL", "unknown"),
            ("VARCHAR(255)", "", "unknown"),
        )):
            with self.subTest(declaration=declaration, not_null=not_null):
                path = self.root / f"media-{index}.db"
                _media_db(path, declaration, not_null)
                with path.open("rb") as stream:
                    self.assertEqual(self.rules["POT16"].probe(stream, path).status, expected)

    def test_sd_layout_confirms_fifteen_captions_and_media_db(self) -> None:
        source = self.root / "sd-content"
        dcim = source / "ATOM_001" / "DCIM"
        dcim.mkdir(parents=True)
        for number in range(1, 16):
            (dcim / f"PTSC_{number:04d}.SRT").write_bytes(_caption(f"{_CAMERA_METADATA}{_TELEMETRY} ZOOM:1.00X"))
        _media_db(source / ".atom_media.db")
        profiles = (ParserProfile("atom2.srt", "1", "POT15", None), ParserProfile("atom2.media", "1", "POT16", None))
        available = tuple((profile.key, profile.version) for profile in profiles)
        with CaseSession(self.root / "case", aircraft_model="Potensic Atom2") as case:
            evidence = open_inputs(case, aircraft=EvidenceInput(source)).evidence[0]
            result = detect_artifacts(case, evidence.input_source_id, rules=tuple(self.rules.values()),
                                      parser_profiles=profiles, available_profiles=available)

        self.assertCountEqual(
            [(item.original_path, item.artifact_key, item.data_format, item.status) for item in result.candidates],
            [(f"ATOM_001/DCIM/PTSC_{number:04d}.SRT", "POT15", "srt", "READY") for number in range(1, 16)]
            + [(".atom_media.db", "POT16", "sqlite", "READY")],
        )

    def test_acquisition_process_needs_a_band_and_both_arguments(self) -> None:
        source = self.root / "acquisition"
        process = "1587 root 0:00 {start_rtl8821.s} /bin/sh /app/start_rtl8821.sh RemoteID"
        samples = {
            "rootfs/tmp/atom2_probe_result.txt": f"{process} 5G arg1 arg2",
            "atom2_probe_result.txt": f"{process} 2.4G arg1 arg2",
            "incomplete/tmp/atom2_probe_result.txt": f"{process} 5G arg1",
            "unsupported/tmp/atom2_probe_result.txt": f"{process} invalid arg1 arg2",
            "comment/tmp/atom2_probe_result.txt": "start_rtl8821.sh RemoteID 5G arg1 arg2",
        }
        for name, content in samples.items():
            path = source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content + "\n", encoding="utf-8")
        profile = ParserProfile("fixture.atom2.aircraft.acquisition", "1", "POT18", None, data_format="text")
        with CaseSession(self.root / "case", aircraft_model="Potensic Atom2") as case:
            evidence, = open_inputs(case, aircraft=EvidenceInput(source)).evidence
            result = detect_artifacts(
                case, evidence.input_source_id, rules=(self.rules["POT18"],), parser_profiles=(profile,),
                available_profiles={(profile.key, profile.version)},
            )
        self.assertEqual(
            {item.original_path for item in result.candidates if item.status == "READY"},
            {"rootfs/tmp/atom2_probe_result.txt", "atom2_probe_result.txt"},
        )
        self.assertEqual(len(result.candidates), len(samples))
