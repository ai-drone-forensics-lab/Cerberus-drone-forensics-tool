"""Opt-in real Atom2/FIMI input-to-Analysis checks; no acquired evidence."""
from contextlib import closing
from pathlib import Path
import hashlib
import json
import os
import sqlite3
import struct
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]
CONFIG = os.environ.get("CERBERUS_ENGINE_CONFIG")


def atom_sources(root):
    sources = {role: root/role for role in ("aircraft", "android", "ios")}
    dcim = sources["aircraft"]/"ATOM_001/DCIM"
    dcim.mkdir(parents=True)
    (dcim/"PTSC_0001.SRT").write_text(
        "1\n00:00:00,000 --> 00:00:01,000\n{\\a2\\fs8}F1.8 SS:1/34 ISO: 112 EV:0 H:2m D:1m HS:0m/s DS:0m/s GPS:(127.000000,37.000000) ZOOM:1.00X\n\n",encoding="utf-8")
    raw = b"\0[12:30:15:123]:CameraLog(31):transition to uav mode(manual_flying)\r\n[12:30:16:000]:CameraLog(33):frame received\n"
    for role, logical in (("android","files/FlightLog/Fixture/flight-CAMLinux.bin"),("ios","Documents/FCFPVLogsFiles/Fixture-Atom-Drone/flight-CAMLinux.bin")):
        path=sources[role]/logical;path.parent.mkdir(parents=True);path.write_bytes(bytes(b^0x55 for b in raw))
    return sources


def fimi_sources(root, runtime, *, mismatch=False):
    sys.path.insert(0,str(runtime/"engine/tests/integration"))
    from test_fimi_automatic_scope import AutomaticScopeTests
    fixture=AutomaticScopeTests();fixture.root=root
    sources={role:fixture.source(prefix=role,platform=role,mismatch=mismatch) for role in ("android","ios")}
    aircraft=root/"aircraft";folder=aircraft/"BLACKBOX";folder.mkdir(parents=True)
    def box(kind,size,tick,fields):
        frame=bytearray(size);struct.pack_into("<BHB3sI",frame,0,0xAA,size,kind,b"\x02\x00\x00",tick)
        if kind==0x0A:frame[18],frame[158]=0x43,0xF0
        for offset,code,value in fields:struct.pack_into("<"+code,frame,offset+11,value)
        struct.pack_into("<H",frame,size-2,sum(frame[:-2])&0xFFFF);return bytes(frame)
    (folder/"000001.BOX").write_bytes(box(0x0A,431,1200,((169,"f",12.5),(128,"B",20)))+box(0x32,519,1300,((331,"f",2.5),)))
    return {"aircraft":aircraft,**sources}


@unittest.skipUnless(CONFIG,"Configure an engine containing both public plugins")
class ManufacturerDesktopTests(unittest.TestCase):
    def setUp(self):
        base=ROOT/".local/manufacturer-tests";base.mkdir(parents=True,exist_ok=True)
        temp=tempfile.TemporaryDirectory(dir=base);self.addCleanup(temp.cleanup);self.root=Path(temp.name)
        self.config=json.loads(Path(CONFIG).read_text("utf-8-sig"))

    def invoke(self, manufacturer, model, sources, *, success=True):
        request={"manufacturer":manufacturer,"model":model,"sourceFolders":{k:str(v) for k,v in sources.items()},"flightRecords":[],"caseDirectory":str(self.root/"case")}
        hashes={p:hashlib.sha256(p.read_bytes()).hexdigest() for source in sources.values() for p in source.rglob("*") if p.is_file()}
        path=self.root/"request.json";path.write_text(json.dumps(request),encoding="utf-8")
        run=subprocess.run([self.config["python"],str(ROOT/"eng/desktop_bridge.py"),"--request",str(path),"--config",CONFIG],capture_output=True,text=True,encoding="utf-8",env={**os.environ,"PYTHONUTF8":"1"},timeout=180)
        messages=[json.loads(line) for line in run.stdout.splitlines()]
        after={p:hashlib.sha256(p.read_bytes()).hexdigest() for source in sources.values() for p in source.rglob("*") if p.is_file()}
        self.assertEqual(hashes,after)
        if not success:
            self.assertNotEqual(run.returncode,0,run.stdout);self.assertFalse(any(m["type"]=="result" for m in messages));return
        self.assertEqual(run.returncode,0,run.stderr)
        result=messages[-1]["result"];self.assertGreater(result["recordCount"],0)
        stages=[m["stage"] for m in messages if m["type"]=="progress"]
        for stage in ("Detection","Parsing","Mapping","Normalization","CommonDatabase","Analysis","AnalysisDatabase"):self.assertIn(stage,stages)
        self.assertEqual(stages[-1],"AnalysisDatabase")
        with closing(sqlite3.connect(result["commonDatabase"])) as common,closing(sqlite3.connect(result["analysisDatabase"])) as analysis:
            self.assertEqual({r[0] for r in common.execute("SELECT DISTINCT platform FROM source_record")},set(sources))
            self.assertEqual(analysis.execute("SELECT status FROM analysis_run").fetchone()[0],"done")
            self.assertEqual(analysis.execute("PRAGMA integrity_check").fetchone()[0],"ok")
            self.assertFalse(analysis.execute("PRAGMA foreign_key_check").fetchall())
            for (input_id,) in common.execute("SELECT DISTINCT source_input_ref FROM source_record"):
                self.assertIn(input_id.hex(),{s["inputSourceId"].replace("-","") for s in result["sources"]})
            for file_id,input_id in common.execute("SELECT DISTINCT source_file_ref,source_input_ref FROM source_record"):
                inventory=next(s["database"] for s in result["sources"] if s["inputSourceId"].replace("-","")==input_id.hex())
                with closing(sqlite3.connect(inventory)) as evidence:
                    self.assertIsNotNone(evidence.execute("SELECT logical_path FROM file_entry WHERE file_entry_id=? AND input_source_id=?",(file_id,input_id)).fetchone())
        self.assertEqual(hashlib.sha256(Path(result["commonDatabase"]).read_bytes()).hexdigest(),result["commonSha256"])
        return result

    def test_atom_all_three_sources(self):
        self.invoke("Potensic","ATOM 2",atom_sources(self.root/"input"))

    def test_atom_archives_remain_inside_selected_folders(self):
        originals=atom_sources(self.root/"originals");sources={}
        for role,folder in originals.items():
            wrapper=self.root/"input"/role;wrapper.mkdir(parents=True)
            with ZipFile(wrapper/"acquisition.zip","w") as archive:
                for p in folder.rglob("*"):
                    if p.is_file():archive.write(p,p.relative_to(folder).as_posix())
            sources[role]=wrapper
        self.invoke("Potensic","ATOM 2",sources)

    def test_fimi_all_three_sources(self):
        self.invoke("FIMI","X8 SE",fimi_sources(self.root/"input",Path(self.config["engineRoot"])))

    def test_unrecognized_input_never_becomes_a_dashboard(self):
        folder=self.root/"input";folder.mkdir();(folder/"unknown.txt").write_text("unsupported")
        self.invoke("FIMI","X8 SE",{"aircraft":folder},success=False)
