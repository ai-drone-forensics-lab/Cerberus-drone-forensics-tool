"""Synthetic team packages verify dispatch, not manufacturer format support."""

import hashlib
from pathlib import Path
import tempfile
import textwrap
import unittest
from uuid import uuid4

from cerberus_engine.parsing.errors import ParserError
from cerberus_engine.parsing.models import ParsingTarget, TargetFile
from cerberus_engine.parsing.runner import ParserRunner
from cerberus_engine.plugin_runtime import PluginRegistry


TEAM_PROFILES = {
    "atom": (("test.atom.aircraft.record", "1"),),
    "hover": (
        ("test.hover.aircraft.factory", "1"),
        ("test.hover.aircraft.ubx", "1"),
        ("test.hover.aircraft.ubx", "2"),
    ),
    "fimi": (("test.fimi.aircraft.record", "1"),),
    "dji_neo": (("test.dji_neo.aircraft.record", "1"),),
    "dji_fly": (("test.dji_fly.aircraft.record", "1"),),
    "mavic_air2": (("test.mavic_air2.aircraft.record", "1"),),
}


class TeamPluginDispatchTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        payload = b"value\nsynthetic\n"
        self.source = self.folder / "same.bin"
        self.source.write_bytes(payload)
        self.digest = hashlib.sha256(payload).hexdigest()

    def write_package(self, root, package, profiles):
        folder = root / package
        folder.mkdir(parents=True)
        (folder / "rules.py").write_text(f"PACKAGE = {package!r}\n", encoding="utf-8")
        (folder / "plugin.py").write_text(textwrap.dedent(f"""\
            from dataclasses import replace
            from .rules import PACKAGE
            from cerberus_engine.plugin_runtime.contracts import ExtractionDefinition, PluginSpec

            CALLS = []

            def make_decoder(profile, version):
                def decode(record, context):
                    CALLS.append((profile, version, context.profile_key, context.profile_version))
                    return replace(record, context={{
                        **record.context,
                        "test_package": PACKAGE,
                        "test_profile": profile,
                        "test_version": version,
                    }})
                return decode

            def get_plugins():
                return tuple(
                    PluginSpec(
                        "test." + PACKAGE, "1", profile, version, "rules-" + version,
                        "cerberus-parsed-record-draft-v1",
                        (ExtractionDefinition(
                            "primary", "csv-v1", "synthetic_row",
                            decoder_with_context=make_decoder(profile, version),
                        ),),
                    )
                    for profile, version in {profiles!r}
                )
            """), encoding="utf-8")

    def load_teams(self):
        root = self.folder / "plugins"
        for package, profiles in TEAM_PROFILES.items():
            self.write_package(root, package, profiles)
        registry = PluginRegistry()
        loaded = registry.load_directory(root)
        self.assertEqual(len(loaded), 8)
        self.assertEqual(len({item.plugin_id for item in loaded}), 6)
        return registry

    def target(self, profile, version):
        file = TargetFile(
            uuid4(), uuid4(), "/same.bin", "primary", True,
            self.source, self.digest, self.digest,
        )
        return ParsingTarget(
            uuid4(), uuid4(), profile, version, "READY", (file,),
            manufacturer="same unrelated hint", device_model="same model",
        )

    def calls(self, registry):
        return {
            plugin.plugin_id: plugin.extractions[0].decoder_with_context.__globals__["CALLS"]
            for plugin in registry.available()
        }

    def test_six_packages_dispatch_only_the_selected_profile(self):
        registry = self.load_teams()
        runner = ParserRunner(registry)
        expected_calls = {plugin_id: [] for plugin_id in self.calls(registry)}
        for package, profiles in TEAM_PROFILES.items():
            for profile, version in profiles:
                with self.subTest(package=package, profile=profile, version=version):
                    target = self.target(profile, version)
                    result = runner.run(target)
                    self.assertEqual(result.status, "SUCCEEDED")
                    self.assertEqual(len(result.records), 1)
                    record = result.records[0]
                    self.assertEqual(record.fields[0].value, "synthetic")
                    self.assertEqual(record.context["test_package"], package)
                    self.assertEqual(record.context["test_profile"], profile)
                    self.assertEqual(record.context["test_version"], version)
                    self.assertEqual(record.parser_ruleset_version, "rules-" + version)
                    self.assertEqual(record.target_id, target.target_id)
                    expected_calls["test." + package].append((profile, version, profile, version))
                    self.assertEqual(self.calls(registry), expected_calls)

    def test_unknown_profile_or_version_never_uses_another_decoder(self):
        registry = self.load_teams()
        runner = ParserRunner(registry)
        for profile, version in (
            ("test.hover.aircraft.unknown", "1"),
            ("test.hover.aircraft.ubx", "3"),
            ("test.hover.aircraft.factory", "2"),
        ):
            with self.subTest(profile=profile, version=version):
                with self.assertRaises(ParserError) as caught:
                    runner.run(self.target(profile, version))
                self.assertEqual(caught.exception.diagnostic.code, "PARSER_PROFILE_NOT_FOUND")
                self.assertTrue(all(not calls for calls in self.calls(registry).values()))

    def test_directory_profile_conflict_keeps_the_previous_registry(self):
        registry = self.load_teams()
        previous = registry.available()
        root = self.folder / "conflicting_plugins"
        self.write_package(root, "a_new", (("test.new.aircraft.record", "1"),))
        self.write_package(root, "z_conflict", (
            ("test.another.aircraft.record", "1"),
            ("test.hover.aircraft.ubx", "1"),
        ))
        with self.assertRaises(ParserError) as caught:
            registry.load_directory(root)
        self.assertEqual(caught.exception.diagnostic.code, "PLUGIN_CONFLICT")
        self.assertEqual(registry.available(), previous)
        self.assertTrue(all(not calls for calls in self.calls(registry).values()))
        for profile in ("test.new.aircraft.record", "test.another.aircraft.record"):
            with self.subTest(profile=profile):
                with self.assertRaises(ParserError) as absent:
                    registry.resolve(profile, "1")
                self.assertEqual(absent.exception.diagnostic.code, "PARSER_PROFILE_NOT_FOUND")


if __name__ == "__main__":
    unittest.main()
