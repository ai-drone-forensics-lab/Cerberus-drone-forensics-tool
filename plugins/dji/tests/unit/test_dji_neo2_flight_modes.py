"""Known mode codebooks reach COMMON without turning SOT timing into an enum."""
import unittest
from uuid import uuid4

from plugins.dji.neo2.aircraft.normalization.flight_mode import mode_code, mode_context
from plugins.dji.neo2.aircraft.contract_v4 import mapping_document, normalization_document
from plugins.dji.neo2.aircraft.mapping.mapper import map_aircraft_record
from plugins.dji.neo2.aircraft.normalization.normalizer import normalize_aircraft_record
from plugins.dji.tests.unit.test_dji_neo2_improvements import record


class Neo2FlightModeTests(unittest.TestCase):
    def test_companion_alignment_ignores_high_bit_changes(self):
        from plugins.dji.neo2.aircraft.normalization.companion_clock import CompanionClockCollector
        collector=CompanionClockCollector('session','evidence')
        for i,value in enumerate((6,134,26,154,6),1):
            collector.observe(record('osd_general_data',seq=i,ticket=i*3840000,
                values=(('osd_general_data.mode1',value),)))
        self.assertEqual([(t.before,t.after) for t in collector.transitions],[(6,26),(26,6)])

    def test_uint8_mask_rejects_other_types_and_preserves_real_82_86(self):
        for raw, code in [(6,6),(134,6),(154,26),(82,82),(86,86)]:
            self.assertEqual(mode_code(raw),code)
        for raw in [None,True,-1,256,'134',6.0]:
            self.assertIsNone(mode_code(raw))

    def test_acquired_reference_names_only_confirmed_modes(self):
        for code, name in [(6,'GPSAtti'),(11,'AutoTakeoff'),(12,'AutoLanding'),
                           (15,'GoHome'),(26,'ActiveTrack'),(41,'MotorsJustStarted')]:
            meaning=mode_context(code)['code_meaning']
            self.assertEqual((meaning['code'],meaning['enum']),(code,name))
            self.assertEqual(meaning['basis'],'reference_app_supported')
        for code in (82,86):
            self.assertNotIn('code_meaning',mode_context(code))

    def test_common_value_is_decoded_and_raw_snapshot_and_flag_are_retained(self):
        for raw, decoded in [(134,6),(154,26),(82,82),(86,86)]:
            mapped=map_aircraft_record(record('osd_general_data',values=(('osd_general_data.mode1',raw),)))
            data=mapping_document(mapped,'run',0)
            result=normalization_document(data,normalize_aircraft_record(mapped),input_id=str(uuid4()),file_id=str(uuid4()),normalization_run_id='norm',config_hash='a'*64)
            row=next(r for r in result['records'] if r['table']=='behavior')
            self.assertEqual(row['values']['flight_mode'],str(decoded))
            context=row['quality']['flight_mode']['context']
            self.assertEqual(context['raw_code'],raw)
            self.assertEqual(context['uninterpreted_flag_bits'],raw&128)
            observation=next(o for o in data['observations'] if o['common_field']=='flight_mode')
            self.assertEqual(observation['raw_value'],raw)
            if decoded in (6,26):
                self.assertEqual(str(context['code_meaning']['code']),row['values']['flight_mode'])
