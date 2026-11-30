"""OSD scales, height origin boundaries, and final Common provenance."""
import json,sqlite3,struct,tempfile,unittest
from pathlib import Path
from uuid import uuid4
from contextlib import closing
from unittest.mock import patch
from plugins.dji.tests.unit.test_dji_mavic_aircraft import _frame,_ref
from plugins.dji.mavic_air2.aircraft.parsing.dat import _SELECTED
from plugins.dji.mavic_air2.aircraft import MavicAircraftTarget
from plugins.dji.mavic_air2.aircraft.common_db import EvidenceBinding
from plugins.dji.plugin import DjiPlugin


class Schema:
    def selected(self,typ,size):
        spec=_SELECTED.get(typ)
        return spec if spec and size==spec[1] else None


def sample(typ,tick,*,height=0,motor=0,ground=1):
    data=bytearray(_SELECTED[typ][1])
    if typ==12:struct.pack_into('<dd7h',data,0,2.2,.65,height,10,-20,-3,30,-40,1790)
    if typ==1000:data[20]=6;data[22]=motor
    if typ==20560:data[29]=ground
    return _frame(typ,bytes(data),(tick<<8)|0x30)


class MavicPhysicalTests(unittest.TestCase):
    def run_case(self,nonzero=False,reset=False):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup);root=Path(temp.name)
        parts=[sample(12,30000),sample(20560,30100),sample(1000,30200),
               sample(12,30300,height=30 if nonzero else 0),sample(1000,30400,motor=1),
               sample(20560,30500,ground=0),sample(12,30600,height=10),sample(12,31000,height=15)]
        if reset:parts += [sample(12,100,height=20),sample(12,200,height=30)]
        dat=_ref(root,'FLY056.DAT',b'DJI_LOG_V3 BUILD '+bytes(256-len(b'DJI_LOG_V3 BUILD '))+b''.join(parts))
        binding=EvidenceBinding(str(uuid4()),str(uuid4()),{dat.file_id:str(uuid4())})
        with patch('plugins.dji.mavic_air2.aircraft.parsing.dat.learn_schema',return_value=Schema()):
            DjiPlugin().run_aircraft_pipeline(MavicAircraftTarget('flight',(dat,)),model='mavic_air2',
                jsonl_path=root/'final.jsonl',common_db_path=root/'common.db',run_id='physical',
                case_id=str(uuid4()),evidence={'mavic-evidence':binding})
        return root

    def test_units_and_per_flight_origin_reach_common(self):
        root=self.run_case()
        with closing(sqlite3.connect(root/'common.db')) as db:
            velocity=db.execute('SELECT velocity_x_m_s,velocity_y_m_s,velocity_z_m_s,horizontal_speed_m_s,vertical_speed_m_s,pitch_deg,roll_deg,yaw_deg FROM behavior WHERE velocity_x_m_s IS NOT NULL LIMIT 1').fetchone()
            self.assertEqual(velocity[:3],(1,-2,-.3));self.assertAlmostEqual(velocity[3],5**.5)
            self.assertEqual(velocity[4:],(.3,3,-4,179))
            heights=db.execute('SELECT height_m,height_ref,height_basis_id FROM time_position WHERE height_m IS NOT NULL').fetchall()
            self.assertEqual([r[0] for r in heights],[1,1.5]);self.assertTrue(all(r[1]=='takeoff_relative' for r in heights))
            self.assertEqual(len({r[2] for r in heights}),1)
            self.assertIsNotNone(db.execute("SELECT anchor_record_id FROM value_basis WHERE basis_kind='height'").fetchone()[0])
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(),[])

    def test_nonzero_origin_does_not_become_takeoff_height(self):
        root=self.run_case(nonzero=True)
        with closing(sqlite3.connect(root/'common.db')) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM time_position WHERE height_m IS NOT NULL').fetchone()[0],0)

    def test_counter_reset_does_not_reuse_old_height_origin(self):
        root=self.run_case(reset=True)
        with closing(sqlite3.connect(root/'common.db')) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM time_position WHERE height_m IS NOT NULL').fetchone()[0],2)


if __name__=='__main__':unittest.main()
