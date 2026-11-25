from io import BytesIO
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


def _select(profiles, *, key="POT01", data_format=None, format_variant=None):
    installed = {(profile.key, profile.version) for profile in profiles}
    return select_profile(
        key, None, "Potensic Atom2", profiles, installed,
        data_format=data_format, format_variant=format_variant,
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
            ParserProfile("fixture.tracking.yaml", "1", "POT01", None, data_format="yaml"),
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
            {target.data_format: target.profile_key for target in targets},
            {"xml": "fixture.tracking.xml", "yaml": "fixture.tracking.yaml"},
        )
        self.assertTrue(all(target.format_version is None for target in targets))

    def test_unconstrained_profile_remains_available_as_a_fallback(self):
        fallback = ParserProfile("fallback", "1", "POT01", None)
        xml = ParserProfile("xml", "1", "POT01", None, data_format="xml")

        self.assertEqual(_select((xml, fallback), data_format="xml"), (xml, None, [("xml", "1")]))
        self.assertEqual(_select((xml, fallback), data_format="yaml"), (fallback, None, [("fallback", "1")]))
        self.assertEqual(_select((xml,)), (None, "NO_COMPATIBLE_PROFILE", []))

    def test_plist_profiles_use_verified_structure_without_changing_format_version(self):
        profiles = (
            ParserProfile("fixture.preferences", "1", "POT10", None, data_format="plist", format_variant="preferences"),
            ParserProfile("fixture.container", "1", "POT10", None, data_format="plist", format_variant="container_metadata"),
        )
        check = _rule("POT10").probe
        samples = (
            {"preAcount": "account"},
            {"MCMMetadataIdentifier": "com.ipotensic.potensiceve"},
        )
        for value, profile in zip(samples, profiles, strict=True):
            with self.subTest(profile=profile.key):
                probe = check(BytesIO(plistlib.dumps(value, fmt=plistlib.FMT_BINARY)), Path("arbitrary.plist"))
                self.assertEqual((probe.format, probe.version, probe.status), ("plist", None, "identified"))
                self.assertEqual(probe.details["format_variant"], profile.format_variant)
                self.assertEqual(
                    _select(profiles, key="POT10", data_format=probe.format, format_variant=probe.details["format_variant"]),
                    (profile, None, [(profile.key, profile.version)]),
                )

        mixed = check(BytesIO(plistlib.dumps({**samples[0], **samples[1]})), Path("arbitrary.plist"))
        self.assertEqual(mixed.status, "identified")
        self.assertNotIn("format_variant", mixed.details)
        self.assertEqual(_select(profiles, key="POT10", data_format="plist"), (None, "NO_COMPATIBLE_PROFILE", []))
