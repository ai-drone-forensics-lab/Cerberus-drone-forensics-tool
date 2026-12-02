"""File-scoped identity resolution must not join unrelated prefixes."""
import unittest
from plugins.dji.app.dji_fly.flightrecord.prepared_v2 import PreparedRecord
from plugins.dji.app.dji_fly.flightrecord.binary_v14 import parse_record
from plugins.dji.app.dji_fly.flightrecord.stages_v14 import aircraft_serial_sources


def record(index, typ, payload):
    return parse_record(PreparedRecord(index,typ,0,len(payload),'',0,0,'',1,'BASE',payload))


class SerialIdentityTests(unittest.TestCase):
    def test_selection_conflicts_other_components_and_legacy(self):
        sn=b'1581ABCDEFGHIJKLMNOP'
        raw=bytearray(110);raw[0]=158;raw[5:21]=sn[:16]
        recover=record(0,13,bytes(raw))
        full=record(1,40,b'\x02\x00\x15'+sn+b'\0')
        other=record(2,40,b'\x03\x00\x15'+sn+b'\0')
        self.assertEqual(aircraft_serial_sources((recover,full),'DJI NEO 2'),{1})
        self.assertEqual(aircraft_serial_sources((recover,other),'DJI NEO 2'),{0})
        self.assertEqual(aircraft_serial_sources((recover,full),'DJI NEO'),{1})
        self.assertEqual(aircraft_serial_sources((recover,),'DJI NEO 2'),{0})
        conflict=record(3,40,b'\x02\x00\x15'+b'X'*20+b'\0')
        self.assertEqual(aircraft_serial_sources((recover,full,conflict),'DJI NEO 2'),set())
        self.assertEqual(aircraft_serial_sources((recover,conflict),'DJI NEO 2'),set())
        self.assertEqual(aircraft_serial_sources((recover,full,conflict),'DJI NEO'),set())
        self.assertEqual(aircraft_serial_sources((recover,other),'DJI NEO'),{0})
        self.assertEqual(aircraft_serial_sources((recover,full),'Other DJI'),{0})

    def test_malformed_serial_never_becomes_identity(self):
        for payload in (b'',b'\x02\x00\x15abc',b'\x02\x00\x04a\0b\0',b'\x02\x00\x02\xff\0'):
            parsed=record(0,40,payload)
            self.assertEqual(parsed.parse_status,'unsupported_layout')
            self.assertEqual(aircraft_serial_sources((parsed,),'DJI NEO 2'),set())
