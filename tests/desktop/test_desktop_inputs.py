"""Private request validation and platform-hint contract, without acquired data."""
from dataclasses import dataclass
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "eng"))
from desktop_inputs import inputs_for, register_inputs


class DesktopInputContract(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "증거 파일.img"
        self.path.write_bytes(b"request fixture")
        self.sd = {"key": "aircraft-sd", "role": "aircraft", "path": str(self.path), "acquisitionSource": "SD card"}
        self.request = {"manufacturer": "Potensic", "model": "ATOM 2", "sourceFolders": {}, "additionalInputs": [self.sd]}

    def test_legacy_request(self):
        self.assertEqual(inputs_for({"sourceFolders": {"ios": str(self.path)}})[0]["role"], "ios")

    def test_only_atom_accepts_sd(self):
        for model in (("HOVERAir", "X1 Pro"), ("DJI", "Neo"), ("FIMI", "X8 SE")):
            with self.subTest(model=model), self.assertRaises(ValueError):
                inputs_for({**self.request, "manufacturer": model[0], "model": model[1]})

    def test_duplicate_root_and_path(self):
        for changes in ({"additionalInputs": [self.sd, self.sd]}, {"sourceFolders": {"aircraft": str(self.path)}}):
            with self.subTest(changes=changes), self.assertRaises(ValueError): inputs_for({**self.request, **changes})

    def test_sd_cannot_become_a_platform(self):
        with self.assertRaises(ValueError): inputs_for({**self.request, "additionalInputs": [{**self.sd, "role": "sd"}]})

    def test_registration_only_sets_platform_hint(self):
        @dataclass
        class Result:
            input_role: str = "aircraft"
            input_source_id: str = "immutable-id"
        intake = SimpleNamespace(EvidenceInput=Mock(side_effect=lambda *args, **kw: SimpleNamespace(**kw)),
                                 open_inputs=Mock(return_value=SimpleNamespace(evidence=(Result(),))))
        with patch.dict(sys.modules, {"cerberus_engine.evidence.intake": intake}):
            result, = register_inputs(object(), inputs_for(self.request))
        kwargs = intake.EvidenceInput.call_args.kwargs
        self.assertEqual(kwargs, {"user_selected_platform": "aircraft", "acquisition_source": "SD card"})
        self.assertEqual((result.input_source_id, result.input_role, result.desktop_key), ("immutable-id", "aircraft", "aircraft-sd"))

    def test_engine_workspace_failure_is_not_swallowed(self):
        intake = SimpleNamespace(EvidenceInput=Mock(), open_inputs=Mock(side_effect=OSError("Cannot write within the workspace budget")))
        with patch.dict(sys.modules, {"cerberus_engine.evidence.intake": intake}), self.assertRaisesRegex(OSError, "workspace budget"):
            register_inputs(object(), inputs_for(self.request))


if __name__ == "__main__": unittest.main()
