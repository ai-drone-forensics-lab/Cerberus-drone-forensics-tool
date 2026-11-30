"""Mavic mobile layouts remain distinct from NEO OSD lengths."""
import math
import struct
import unittest
from pathlib import Path
from plugins.dji.app.dji_fly.flightrecord.binary_v14 import parse_file
from plugins.dji.app.dji_fly.flightrecord.prepared_v2 import PreparedFile, PreparedRecord
from plugins.dji.app.dji_fly.output.common_db import _analysis_plugin_id


class MavicMobileTests(unittest.TestCase):
    def test_repeated_osd_codes_are_state_not_new_requests_or_executions(self):
        from plugins.dji.app.dji_fly.flightrecord.binary_v14 import parse_record
        from plugins.dji.app.dji_fly.flightrecord.stages_v14 import map_record, normalize_record
        from plugins.dji.app.dji_fly.output.common_db import _values, _osd_code_state
        import json
        states = []
        for command, action in [(1, 0), (1, 0), (2, 13)]:
            osd = bytearray(70); osd[31] = command; osd[37] = action
            parsed = parse_record(PreparedRecord(0,1,0,70,'',0,0,'',1,None,bytes(osd)))
            mapped = map_record(parsed, model='DJI Mavic Air 2')
            normalized = normalize_record(parsed, mapped)
            grouped = _values({'normalization': {'observations': normalized}})
            self.assertNotIn('request_command', grouped)
            self.assertNotIn('flight_action', grouped)
            states.append(json.loads(_osd_code_state(grouped)))
            self.assertEqual(next(f.value for f in parsed.fields if f.path=='osd.app_command'), command)
        self.assertEqual(states[0], {'osd.app_command': 1, 'osd.flight_action': 0})
        self.assertEqual(states[0], states[1])
        self.assertNotEqual(states[1], states[2])

    def test_mavic_70_byte_osd_and_25_byte_rc(self):
        recover=bytes([67])+bytes(109)
        osd=bytearray(70)
        struct.pack_into('<d',osd,0,math.radians(127))
        struct.pack_into('<d',osd,8,math.radians(37))
        osd[33]=128
        rc=struct.pack('<HHHH',1024,1025,1026,1027)+bytes(17)
        records=tuple(PreparedRecord(i,t,0,len(b),'',0,0,'',1,None,bytes(b))
                      for i,(t,b) in enumerate(((13,recover),(1,osd),(4,rc))))
        file=PreparedFile(Path('source'),Path('index'),'a'*64,'b'*64,records)
        model,parsed=parse_file(file)
        self.assertEqual(model,'DJI Mavic Air 2')
        self.assertEqual(_analysis_plugin_id(model),'dji.mavic_air2.aircraft')
        self.assertEqual(_analysis_plugin_id('Mavic'),'dji_fly.app')
        self.assertEqual([r.structure for r in parsed],['recover','osd','rc'])
        self.assertEqual(parsed[2].fields[0].value,1024)
