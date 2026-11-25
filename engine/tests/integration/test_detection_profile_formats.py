from pathlib import Path
import plistlib
from tempfile import TemporaryDirectory
import unittest

from engine.src.cerberus_engine.cases.session import CaseSession
from engine.src.cerberus_engine.detection.catalog import catalog_rules
from engine.src.cerberus_engine.detection.models import ParserProfile
from engine.src.cerberus_engine.detection.profiles import select_profile
from engine.src.cerberus_engine.detection.service import detect_artifacts, prepare_parsing_targets
from engine.src.cerberus_engine.evidence.intake import EvidenceInput, open_inputs


_XML_SETTINGS = """<tracking_config>
  <config_name type="text">Tracking</config_name>
  <min_resp_select type="float">0.25</min_resp_select>
  <min_resp_detect type="float">0.25</min_resp_detect>
  <learning_rate type="float">0.01</learning_rate>
  <padding_size type="float">0.2</padding_size>
  <max_lost_count type="int">5</max_lost_count>
</tracking_config>"""
_YAML_SETTINGS = "model_parameters: {}\ntracker_configs: {}\nstate_configs: {}\n"


def _rule(key):
    return next(rule for rule in catalog_rules() if rule.key == key)


def _select(profiles, *, data_format=None, installed=None):
    if installed is None:
        installed = {(profile.key, profile.version) for profile in profiles}
    return select_profile(
        "POT01", None, "Potensic Atom2", profiles, installed, data_format=data_format,
    )


class DetectionProfileFormatTest(unittest.TestCase):
    def test_tracking_configuration_formats_prepare_different_profiles(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        evidence_folder = root / "aircraft"
        settings = evidence_folder / "track_configs"
        settings.mkdir(parents=True)
        (settings / "tracking_config_free_track.xml").write_text(_XML_SETTINGS, encoding="utf-8")
        (settings / "nano_tracker_config_free_track.yaml").write_text(_YAML_SETTINGS, encoding="utf-8")
        profiles = (
            ParserProfile("fixture.tracking.xml", "1", "POT01", None, data_format="xml"),
            ParserProfile("fixture.tracking.yaml", "2", "POT01", None, data_format="yaml"),
        )
        with CaseSession(root / "case", aircraft_model="Potensic Atom2") as case:
            evidence = open_inputs(case, aircraft=EvidenceInput(evidence_folder)).evidence[0]
            result = detect_artifacts(
                case, evidence.input_source_id, rules=(_rule("POT01"),), parser_profiles=profiles,
                available_profiles={(profile.key, profile.version) for profile in profiles},
            )
            targets = prepare_parsing_targets(case, evidence.input_source_id)

        self.assertCountEqual(
            [(candidate.data_format, candidate.status) for candidate in result.candidates],
            [("xml", "READY"), ("yaml", "READY")],
        )
        self.assertEqual(
            {target.data_format: (target.profile_key, target.profile_version) for target in targets},
            {"xml": ("fixture.tracking.xml", "1"), "yaml": ("fixture.tracking.yaml", "2")},
        )
        self.assertTrue(all(target.format_version is None for target in targets))

    def test_unconstrained_profile_remains_available_as_a_fallback(self):
        fallback = ParserProfile("fallback", "1", "POT01", None)
        xml = ParserProfile("xml", "1", "POT01", None, data_format="xml")

        self.assertEqual(_select((xml, fallback), data_format="xml"), (xml, None, [("xml", "1")]))
        self.assertEqual(_select((xml, fallback), data_format="yaml"), (fallback, None, [("fallback", "1")]))
        self.assertEqual(_select((xml, fallback)), (fallback, None, [("fallback", "1")]))
        self.assertEqual(_select((xml,)), (None, "NO_COMPATIBLE_PROFILE", []))

    def test_format_priority_preserves_model_and_availability(self):
        fallback = ParserProfile("fallback", "1", "POT01", None, aircraft_model="Potensic Atom2")
        xml = ParserProfile("xml", "1", "POT01", None, data_format="xml")
        other_model = ParserProfile(
            "xml.other_model", "1", "POT01", None, aircraft_model="Potensic Atom", data_format="xml",
        )
        model_xml = ParserProfile(
            "xml.atom2", "1", "POT01", None, aircraft_model="Potensic Atom2", data_format="xml",
        )
        self.assertEqual(
            _select((xml, fallback, other_model), data_format="xml"),
            (fallback, None, [("fallback", "1")]),
        )
        self.assertEqual(
            _select((model_xml, fallback), data_format="xml"),
            (model_xml, None, [("xml.atom2", "1")]),
        )
        self.assertEqual(
            _select((model_xml, fallback), data_format="xml", installed={("fallback", "1")}),
            (fallback, None, [("fallback", "1")]),
        )
        self.assertEqual(
            _select((model_xml, fallback), data_format="xml", installed=()),
            (model_xml, "PROFILE_UNAVAILABLE", [("xml.atom2", "1")]),
        )

    def test_equally_specific_profiles_remain_ambiguous(self):
        first = ParserProfile("xml.one", "1", "POT01", None, data_format="xml")
        second = ParserProfile("xml.two", "1", "POT01", None, data_format="xml")
        self.assertEqual(
            _select((first, second), data_format="xml"),
            (None, "PROFILE_AMBIGUOUS", [("xml.one", "1"), ("xml.two", "1")]),
        )

    def test_plist_targets_use_verified_structure_without_changing_format_version(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        evidence_folder = root / "ios"
        preferences = {"preAcount": "account"}
        container = {"MCMMetadataIdentifier": "com.ipotensic.potensiceve"}
        samples = {
            "Library/Preferences/com.ipotensic.potensiceve.plist": preferences,
            ".com.apple.mobile_container_manager.metadata.plist": container,
            "mixed/com.ipotensic.potensiceve.plist": {**preferences, **container},
        }
        for name, value in samples.items():
            path = evidence_folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(plistlib.dumps(value, fmt=plistlib.FMT_BINARY))

        profiles = (
            ParserProfile("fixture.preferences", "1", "POT10", None, data_format="plist", format_variant="preferences"),
            ParserProfile("fixture.container", "1", "POT10", None, data_format="plist", format_variant="container_metadata"),
        )
        with CaseSession(root / "case", aircraft_model="Potensic Atom2") as case:
            evidence = open_inputs(case, ios=EvidenceInput(evidence_folder)).evidence[0]
            result = detect_artifacts(
                case, evidence.input_source_id, rules=(_rule("POT10"),), parser_profiles=profiles,
                available_profiles={(profile.key, profile.version) for profile in profiles},
            )
            targets = prepare_parsing_targets(case, evidence.input_source_id)

        self.assertEqual(
            {candidate.original_path: (candidate.status, candidate.reason) for candidate in result.candidates},
            {
                "Library/Preferences/com.ipotensic.potensiceve.plist": ("READY", "TARGET_READY"),
                ".com.apple.mobile_container_manager.metadata.plist": ("READY", "TARGET_READY"),
                "mixed/com.ipotensic.potensiceve.plist": ("BLOCKED", "NO_COMPATIBLE_PROFILE"),
            },
        )
        self.assertEqual(
            {
                target.files[0].original_path: (target.data_format, target.format_version, target.profile_key)
                for target in targets
            },
            {
                "Library/Preferences/com.ipotensic.potensiceve.plist": ("plist", None, "fixture.preferences"),
                ".com.apple.mobile_container_manager.metadata.plist": ("plist", None, "fixture.container"),
            },
        )
