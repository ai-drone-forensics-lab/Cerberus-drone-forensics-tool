"""Check automatic proof discovery without packaging private evidence."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as DTO
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4
import hashlib
import json
import zipfile

from cerberus_engine.cases.session import CaseSession
from cerberus_engine.evidence.intake import EvidenceInput, open_inputs
from cerberus_engine.mapping.models import MappingSource
from cerberus_engine.mapping.records import RecordMapper
from cerberus_engine.normalization.routing import CommonRecordRouter
from cerberus_engine.persistence.detection_store import load_inventory
from plugins.hover_x1_pro.basis_runtime import prepare_runtime_basis
from plugins.hover_x1_pro.normalization.firmware_basis import HASHES
from plugins.hover_x1_pro.normalization import rules_for
from test_hover_mapping_aircraft import raw, record


class HoverBasisRuntimeTests(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.blobs = {name: ("synthetic reviewed " + name).encode() for name in HASHES}
        self.hashes = {name: hashlib.sha256(blob).hexdigest() for name, blob in self.blobs.items()}
        self.version = b"deb version: 8.0.503\n[captain2]: 002b445bb build\n[ffc]: 192605056 build\n"
        for patcher in (
            patch.dict(HASHES, self.hashes),
            patch("plugins.hover_x1_pro.normalization.firmware_basis.VERSION_HASH", hashlib.sha256(self.version).hexdigest()),
            patch("plugins.hover_x1_pro.normalization.realtime_basis._CAPTAIN", self.hashes["captain"]),
            patch("plugins.hover_x1_pro.normalization.realtime_basis._BINARY", self.hashes["control_engine"]),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.target_path = "remote_fly/160.zip.contents/captain_log/trajectory_wp.csv"
        self.version_path = "remote_fly/160.zip.contents/bin/hover.version"

    def prepare(self, files=None, *, target_path=None):
        folder = self.root / uuid4().hex
        source = folder / "sources"
        source.mkdir(parents=True)
        files = files or {self.target_path: b"t,x,y,z,yaw\n1250,1,2,3,0.5\n", self.version_path: self.version}
        for name, content in files.items():
            path = source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        case = CaseSession(folder / "case", aircraft_model="HOVER X1 Pro")
        case.__enter__()
        self.addCleanup(case.__exit__, None, None, None)
        opened, = open_inputs(case, aircraft=EvidenceInput(source, input_format="fs")).evidence
        self.assertEqual(opened.status, "SUCCEEDED")
        inventory = load_inventory(opened.database_path, case.case_id, opened.input_source_id)
        selected = next(file for file in inventory.files.values()
                        if file.original_path == (target_path or self.target_path))
        member = DTO(file_entry_id=selected.file_id, file_role="primary",
            work_path=opened.workspace_path / selected.work_relative_path,
            content_hash_snapshot=selected.sha256)
        return DTO(database_path=opened.database_path, case_id=case.case_id,
            input_source_id=opened.input_source_id, workspace_path=opened.workspace_path,
            targets=(DTO(files=(member,)),)), selected

    def proof_directory(self, *, prefix="", roles=None):
        folder = self.root / ("proof-" + uuid4().hex)
        folder.mkdir()
        names = {"dsp": "libffc_adsp_fcs.so", "captain": "captain",
            "waypoint": "libcaptain2_bt_node.so", "control_engine": "control_engine"}
        for role in roles or names:
            (folder / (prefix + names[role])).write_bytes(self.blobs[role])
        return folder

    def mapped(self, prepared, selected, basis):
        original = record("waypoint", (raw("t", 1250), raw("yaw", 0.5)), profile="waypoint")
        original = replace(original, input_source_id=prepared.input_source_id, file_ref=selected.file_id)
        mapper = RecordMapper(basis.mapper, run_id=uuid4(), parser_version="test", mapping_version="test")
        row = mapper.map(original, MappingSource(selected.original_path, selected.sha256))
        source = {"source_input_ref": original.input_source_id.hex, "source_file_ref": original.file_ref.hex,
            "run_id": row["run_id"], "record_id": row["record_ref"]["record_id"],
            "profile_id": row["profile_id"], "profile_revision": "1",
            "snapshot_id": row["record_ref"]["snapshot_id"], "observation_id": None, "path": None}
        return row, source

    def test_missing_producers_keep_raw_and_report_unconfirmed_definitions(self):
        prepared, _ = self.prepare()
        basis = prepare_runtime_basis(prepared)
        self.assertEqual(basis.config_factory(lambda: iter(())), {"overrides": []})
        self.assertFalse(basis.report["source_bindings"])
        self.assertTrue(all(item["status"] == "unavailable" for item in basis.report["producers"].values()))
        json.dumps(basis.report)

    def test_prefixed_external_proofs_bind_fresh_registered_session_and_normalize(self):
        prepared, selected = self.prepare()
        basis = prepare_runtime_basis(prepared, proof_directory=self.proof_directory(prefix="cache-"))
        self.assertEqual(len(basis.report["source_bindings"]), 1)
        binding = basis.report["source_bindings"][0]
        self.assertEqual(binding["source"]["source_file_ref"], str(selected.file_id))
        self.assertEqual(binding["source"]["source_input_ref"], str(prepared.input_source_id))
        row, source = self.mapped(prepared, selected, basis)
        config = basis.config_factory(lambda: iter(((row, source),)))
        router = CommonRecordRouter(rules_for, run_id=uuid4(), version="test", config=config)
        router.register_evidence(row, source)
        router.seal_evidence()
        result = router.route(row, source_ref=source)
        values = {key: value for common in result.common_records for key, value in common["values"].items()}
        self.assertEqual(values["boot_elapsed_s"], 1.25)
        self.assertAlmostEqual(values["yaw_deg"], 0.5 * 180 / 3.141592653589793)
        self.assertEqual(result.row["normalization"]["status"], "completed")
        json.dumps(basis.report)

    def test_registered_producers_are_discovered_by_exact_inventory_hash(self):
        files = {self.target_path: b"t,x,y,z,yaw\n1250,1,2,3,0.5\n", self.version_path: self.version,
            **{"firmware/" + name: content for name, content in self.blobs.items()}}
        prepared, _ = self.prepare(files)
        basis = prepare_runtime_basis(prepared)
        self.assertTrue(all(item["source_kind"] == "registered_evidence"
                            for item in basis.report["producers"].values()))
        self.assertEqual(len(basis.report["source_bindings"]), 1)

    def test_another_sessions_version_cannot_supply_the_target_basis(self):
        prepared, _ = self.prepare({self.target_path: b"sample", self.version_path.replace("160", "156"): self.version})
        basis = prepare_runtime_basis(prepared, proof_directory=self.proof_directory())
        self.assertFalse(basis.report["source_bindings"])
        self.assertIn("BASIS_SESSION_VERSION_UNCONFIRMED", {item["code"] for item in basis.report["issues"]})

    def test_changed_registered_target_cannot_be_confirmed(self):
        prepared, _ = self.prepare()
        prepared.targets[0].files[0].work_path.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "hash changed"):
            prepare_runtime_basis(prepared, proof_directory=self.proof_directory())

    def test_changed_explicit_producer_is_an_error(self):
        prepared, _ = self.prepare()
        path = self.root / "changed-captain"
        path.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "explicit firmware producer"):
            prepare_runtime_basis(prepared, producer_paths={"captain": path})

    def test_searched_unsupported_producer_is_left_unconfirmed(self):
        prepared, _ = self.prepare()
        folder = self.proof_directory(roles=("captain",))
        (folder / "captain").write_bytes(b"unsupported revision")
        basis = prepare_runtime_basis(prepared, proof_directory=folder)
        self.assertEqual(basis.report["producers"]["captain"]["status"], "unavailable")

    def test_conflicting_versions_in_one_session_are_not_selected(self):
        prepared, _ = self.prepare({self.target_path: b"sample", self.version_path: self.version,
            "remote_fly/160.zip.contents/other/hover.version": self.version + b"different"})
        basis = prepare_runtime_basis(prepared, proof_directory=self.proof_directory())
        self.assertFalse(basis.report["source_bindings"])

    def test_archive_member_uses_its_registered_container_ancestry(self):
        archive = self.root / "160.zip"
        with zipfile.ZipFile(archive, "w") as stream:
            stream.writestr("captain_log/trajectory_wp.csv", b"t,x,y,z,yaw\n1250,1,2,3,0.5\n")
            stream.writestr("bin/hover.version", self.version)
        prepared, selected = self.prepare({"remote_fly/160.zip": archive.read_bytes()},
            target_path="captain_log/trajectory_wp.csv")
        basis = prepare_runtime_basis(prepared, proof_directory=self.proof_directory())
        self.assertEqual(len(basis.report["source_bindings"]), 1)
        self.assertEqual(basis.report["source_bindings"][0]["source"]["source_file_ref"], str(selected.file_id))
