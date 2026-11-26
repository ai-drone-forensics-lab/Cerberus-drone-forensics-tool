from pathlib import Path
import plistlib
from tempfile import TemporaryDirectory
import unittest

from engine.src.cerberus_engine.cases.session import CaseSession
from engine.src.cerberus_engine.detection.catalog import catalog_rules
from engine.src.cerberus_engine.detection.models import ParserProfile
from engine.src.cerberus_engine.detection.service import detect_and_prepare_inputs
from engine.src.cerberus_engine.evidence.intake import EvidenceInput, open_inputs


class HoverCaptureVariantTest(unittest.TestCase):
    def test_verified_capture_roles_select_their_platform_profiles(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        aircraft, android, ios = (root / platform for platform in ("aircraft", "android", "ios"))
        filename = "HOVER_X1PRO_0001.mp4"
        png = b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR\0\0\0\1\0\0\0\1\x08\x02\0\0\0"
        package = "com.zerozerorobotics.hover"
        samples = {
            aircraft / filename: b"\0\0\0\x18ftypisom\0\0\x02\0isomiso2",
            android / "data/user/0" / package / "files/preview_image_log/frame.png": png,
            android / "data/user/0/com.example.other/files/preview_image_log/frame.png": png,
            ios / "Library/lastframe/frame.png": png,
            ios / ".com.apple.mobile_container_manager.metadata.plist": plistlib.dumps({
                "MCMMetadataIdentifier": package,
            }),
        }
        for path, content in samples.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        variants = ("aircraft", "android", "ios")
        profiles = tuple(
            ParserProfile(f"hover.x1_pro.{platform}.acquired_media", "1", "HOV15", None,
                          aircraft_model="Hover X1 Pro", format_variant=platform)
            for platform in variants
        )
        rule = next(rule for rule in catalog_rules() if rule.key == "HOV15")
        with CaseSession(root / "case", aircraft_model="Hover X1 Pro") as case:
            evidence = open_inputs(case, aircraft=EvidenceInput(aircraft), android=EvidenceInput(android),
                                   ios=EvidenceInput(ios)).evidence
            outputs = detect_and_prepare_inputs(
                case, (entry.input_source_id for entry in evidence), rules=(rule,), parser_profiles=profiles,
                available_profiles={(profile.key, profile.version) for profile in profiles},
            )
        self.assertEqual(len(outputs), 3)
        for platform, profile, (detection, prepared) in zip(variants, profiles, outputs, strict=True):
            with self.subTest(platform=platform):
                self.assertEqual(sum(candidate.status == "READY" for candidate in detection.candidates), 1)
                target, = prepared.targets
                self.assertEqual(target.profile_key, profile.key)
                self.assertEqual(target.decision_detail["format_variant"], platform)
