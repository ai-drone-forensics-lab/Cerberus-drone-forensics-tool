"""Real-engine, opt-in input format/provenance checks using synthetic evidence."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import unittest
from zipfile import ZipFile
from urllib.parse import unquote

from test_desktop_manufacturers import atom_sources

ROOT = Path(__file__).resolve().parents[2]
CONFIG = os.environ.get("CERBERUS_ENGINE_CONFIG")


@unittest.skipUnless(CONFIG, "Configure an engine with Atom2 and dfVFS")
class DesktopInputFormats(unittest.TestCase):
    def setUp(self):
        base = ROOT / ".local/input-format-tests"
        base.mkdir(parents=True, exist_ok=True)
        temp = tempfile.TemporaryDirectory(dir=base)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.config = json.loads(Path(CONFIG).read_text("utf-8-sig"))

    def archive(self, extension):
        source = atom_sources(self.root / "originals")["aircraft"]
        target = self.root / ("한글 증거 " + extension)
        if extension == ".zip":
            with ZipFile(target, "w") as output:
                for path in source.rglob("*"):
                    if path.is_file(): output.write(path, path.relative_to(source).as_posix())
        else:
            with tarfile.open(target, "w:gz" if extension == ".tar.gz" else "w") as output:
                output.add(source / "ATOM_001", arcname="ATOM_001")
        return target

    def image(self):
        sys.path.insert(0, str(Path(self.config["engineRoot"]) / "engine/tests/integration"))
        from test_issue35_fat_provenance import _fat_image
        target = self.root / "한글 SD 카드.img"
        target.write_bytes(_fat_image()[0])
        return target

    def invoke(self, source=None, sd=None, success=True):
        request = {"manufacturer": "Potensic", "model": "ATOM 2", "sourceFolders": {"aircraft": str(source)} if source else {},
                   "flightRecords": [], "caseDirectory": str(self.root / "case")}
        if sd: request["additionalInputs"] = [{"key": "aircraft-sd", "role": "aircraft", "path": str(sd), "acquisitionSource": "SD card"}]
        paths = [p for p in (source, sd) if p]
        before = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in paths if p.is_file()}
        path = self.root / "request.json"
        path.write_text(json.dumps(request, ensure_ascii=False), encoding="utf-8")
        run = subprocess.run([self.config["python"], str(ROOT / "eng/desktop_bridge.py"), "--request", str(path), "--config", CONFIG],
                             capture_output=True, text=True, encoding="utf-8", timeout=180)
        messages = [json.loads(line) for line in run.stdout.splitlines()]
        self.assertEqual(before, {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in before})
        if not success:
            self.assertNotEqual(run.returncode, 0, run.stdout)
            self.assertFalse(any(m["type"] == "result" for m in messages))
            self.assertTrue(any(m["type"] == "error" for m in messages))
            return
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        result = messages[-1]["result"]
        self.assertGreater(result["recordCount"], 0)
        self.assertEqual({s["key"] for s in result["sources"]}, ({"aircraft"} if source else set()) | ({"aircraft-sd"} if sd else set()))
        self.assertEqual(len({s["inputSourceId"] for s in result["sources"]}), len(paths))
        with closing(sqlite3.connect(result["commonDatabase"])) as common:
            refs = common.execute("SELECT DISTINCT source_input_ref,source_file_ref FROM source_record").fetchall()
            for item in result["sources"]:
                self.assertEqual(item["inputRole"], "aircraft")
                self.assertEqual(item["acquisitionSource"], "SD card" if item["key"] == "aircraft-sd" else None)
                own_refs = [(input_id, file_id) for input_id, file_id in refs if input_id.hex() == item["inputSourceId"].replace("-", "")]
                self.assertTrue(own_refs, item)
                with closing(sqlite3.connect(item["database"])) as evidence:
                    kind, uri, media, platform, metadata = evidence.execute("SELECT source_kind,original_uri,acquisition_source,source_platform,source_metadata FROM input_source").fetchone()
                    selected = sd if item["key"] == "aircraft-sd" else source
                    self.assertIn(selected.name, unquote(uri))
                    self.assertEqual(media, item["acquisitionSource"])
                    self.assertIn(platform, (None, "aircraft"))
                    self.assertEqual(json.loads(metadata)["user_selected_platform"], "aircraft")
                    if selected.suffix == ".img": self.assertEqual(kind, "DISK_IMAGE")
                    for input_id, file_id in own_refs:
                        self.assertIsNotNone(evidence.execute("SELECT logical_path FROM file_entry WHERE file_entry_id=? AND input_source_id=?", (file_id, input_id)).fetchone())
        return result

    def test_zip(self): self.invoke(self.archive(".zip"))
    def test_tar(self): self.invoke(self.archive(".tar"))
    def test_tar_gz(self): self.invoke(self.archive(".tar.gz"))
    def test_individual_file(self): self.invoke(next(atom_sources(self.root / "input")["aircraft"].rglob("*.SRT")))
    def test_sd_image_only(self): self.invoke(sd=self.image())
    def test_aircraft_and_sd_have_separate_provenance(self): self.invoke(self.archive(".zip"), self.image())
    def test_sd_extracted_folder_only(self): self.invoke(sd=atom_sources(self.root / "input")["aircraft"])
    def test_bad_zip_never_becomes_success(self):
        bad = self.root / "broken.zip"; bad.write_bytes(b"PK\x03\x04broken"); self.invoke(bad, success=False)
    def test_bad_image_never_becomes_success(self):
        bad = self.root / "broken.img"; bad.write_bytes(b"not an image"); self.invoke(sd=bad, success=False)
    def test_unknown_file_never_becomes_success(self):
        bad = self.root / "unsupported.bin"; bad.write_bytes(b"unknown"); self.invoke(bad, success=False)


if __name__ == "__main__": unittest.main()
