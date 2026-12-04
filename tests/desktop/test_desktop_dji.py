"""Opt-in DJI PR168 end-to-end transport tests, using public synthetic fixtures."""
from pathlib import Path
from contextlib import closing
import hashlib,json,os,sqlite3,subprocess,tempfile,unittest

ROOT=Path(__file__).resolve().parents[2]
CONFIG=os.environ.get("CERBERUS_ENGINE_CONFIG")

@unittest.skipUnless(CONFIG,"Configure the isolated DJI engine before running")
class DjiDesktopTests(unittest.TestCase):
    def setUp(self):
        base=ROOT/".local/dji-tests";base.mkdir(parents=True,exist_ok=True)
        temp=tempfile.TemporaryDirectory(dir=base);self.addCleanup(temp.cleanup);self.root=Path(temp.name)
        self.config=json.loads(Path(CONFIG).read_text(encoding="utf-8-sig"))
    def invoke(self,model,folders,keys=None):
        request={"manufacturer":"DJI","model":model,"sourceFolders":{k:str(v) for k,v in folders.items()},"flightRecords":[],"caseDirectory":str(self.root/"case"),"djiKeys":{k:str(v) for k,v in (keys or {}).items()}}
        before={str(p):hashlib.sha256(p.read_bytes()).hexdigest() for folder in folders.values() for p in folder.rglob("*") if p.is_file()}
        request_path=self.root/"request.json";request_path.write_text(json.dumps(request),encoding="utf-8")
        result=subprocess.run([self.config["python"],str(ROOT/"eng/desktop_bridge.py"),"--request",str(request_path),"--config",CONFIG],capture_output=True,text=True,encoding="utf-8",env={**os.environ,"PYTHONUTF8":"1"},timeout=120)
        messages=[json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual(result.returncode,0,result.stderr)
        summary=messages[-1]["result"];self.assertGreater(summary["recordCount"],0)
        with closing(sqlite3.connect(summary["analysisDatabase"])) as db:self.assertEqual(db.execute("select status from analysis_run").fetchone()[0],"done")
        self.assertEqual(summary["commonSha256"],hashlib.sha256(Path(summary["commonDatabase"]).read_bytes()).hexdigest())
        self.assertTrue(all(hashlib.sha256(Path(p).read_bytes()).hexdigest()==h for p,h in before.items()))
        return summary
    def aircraft(self,model):
        source=self.root/"aircraft"
        if model=="Mavic Air 2":
            from plugins.dji.tests.unit.test_dji_mavic_aircraft import _frame
            folder=source/"blackbox/flyctrl";folder.mkdir(parents=True)
            header=b"DJI_LOG_V3 BUILD ";data=header+bytes(256-len(header))+_frame(9999,b"a")+bytes(256)+_frame(9999,b"b")
            (folder/"FLY056.DAT").write_bytes(data)
        else:
            from plugins.dji.tests.unit.test_dji_neo_aircraft import _osd_dat,_frame
            source.mkdir();data=_osd_dat()[:-96]+_frame(999,b"a")
            if model=="Neo 2":
                from plugins.dji.tests.unit.test_dji_neo2_aircraft import _neo2_osd
                data=_neo2_osd()
                info=source/"blackbox/info";info.mkdir(parents=True);(info/"export_list.json").write_text(json.dumps({"product_info":{"sn":"TEST-NEO2","type":"WA020","drone_type":158}}))
            (source/"FLY-0152-01.DAT").write_bytes(data)
        return source
    def test_raw_fly_requires_key_before_case_creation(self):
        from plugins.dji.tests.unit.test_dji_fly_app_pipeline import _fixture
        import importlib.util
        source,_=_fixture(self.root)
        spec=importlib.util.spec_from_file_location("desktop_dji_pipeline",ROOT/"eng/desktop_dji_pipeline.py")
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        request={"model":"DJI Fly","sourceFolders":{"ios":str(source)},"flightRecords":[],"caseDirectory":str(self.root/"case")}
        with self.assertRaisesRegex(ValueError,"key/IV"):
            module.validate(request)
        self.assertFalse((self.root/"case").exists())
    def test_neo(self):self.invoke("Neo",{"aircraft":self.aircraft("Neo")})
    def test_neo2(self):self.invoke("Neo 2",{"aircraft":self.aircraft("Neo 2")})
    def test_mavic(self):self.invoke("Mavic Air 2",{"aircraft":self.aircraft("Mavic Air 2")})
    def test_fly(self):
        from plugins.dji.tests.unit.test_dji_fly_app_pipeline import _fixture
        source,key=_fixture(self.root)
        self.invoke("DJI Fly",{"ios":source},{"ios":key})
        outputs="\n".join(p.read_text(encoding="utf-8") for p in (self.root/"case").rglob("*.json"))
        self.assertNotIn(bytes(range(32)).hex(),outputs)
    def test_fly_and_aircraft_same_common(self):
        from plugins.dji.tests.unit.test_dji_fly_app_pipeline import _fixture
        source,key=_fixture(self.root);aircraft=self.aircraft("Neo")
        summary=self.invoke("Neo",{"aircraft":aircraft,"ios":source},{"ios":key})
        with closing(sqlite3.connect(summary["commonDatabase"])) as db:
            self.assertEqual({r[0] for r in db.execute("SELECT DISTINCT platform FROM source_record")},{"aircraft","ios"})
    def test_app_db_without_key(self):
        from plugins.dji.tests.unit.test_dji_fly_app_pipeline import _fixture
        source,_=_fixture(self.root)
        for p in source.rglob("FlightRecord_*.txt"):p.unlink()
        self.invoke("DJI Fly",{"ios":source})

if __name__=="__main__":unittest.main()
