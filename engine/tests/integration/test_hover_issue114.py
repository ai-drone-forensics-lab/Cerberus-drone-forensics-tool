"""Cover published exceptions and app-use-case messages missing from Common."""
import unittest
from uuid import uuid4
from cerberus_engine.normalization.runtime import Normalizer
from plugins.hover_x1_pro.normalization import rules_for,NORMALIZATION_VERSION
from test_hover_field_repair import convert,cells
from test_hover_normalization_rules import map_native,source_scope
import test_hover_mapping_mobile as mobile

class HoverIssue114Tests(unittest.TestCase):
    def test_exception_code_and_annotation_reach_common(self):
        row,result=convert('PublishToModules: {module_id: MODULE_ID_EM exceptions { exceptions { error_code: 131207(0x20087 MODULE_ID_FC DRONE_HORI_COLLISION) domains: DOMAIN_TRAJECTORY_ALL } exceptions { error_code: 131201(0x20081 MODULE_ID_FC DRONE_FREE_FALLING) } } }')
        values=cells(result,'warning_events_json')
        self.assertEqual([x['code'] for x in values],[131207,131201])
        self.assertEqual([x['name'] for x in values],['DRONE_HORI_COLLISION','DRONE_FREE_FALLING'])
        self.assertTrue(all(x['annotation_verified'] for x in values))
    def test_numeric_unknown_exception_is_preserved_without_invented_name(self):
        _,result=convert('PublishToModules: {module_id: MODULE_ID_EM exceptions { exceptions { error_code: 777777 } } }')
        value=cells(result,'warning_events_json')[0]
        self.assertEqual(value['code'],777777);self.assertIsNone(value['name'])
    def test_conflicting_annotation_does_not_assert_its_name(self):
        _,result=convert('PublishToModules: {module_id: MODULE_ID_EM exceptions { exceptions { error_code: 131207(0x20088 MODULE_ID_FC DRONE_VERT_COLLISION) } } }')
        value=cells(result,'warning_events_json')[0]
        self.assertFalse(value['annotation_verified']);self.assertIsNone(value['name'])
    def test_repeated_error_code_in_one_exception_is_not_selected(self):
        _,result=convert('PublishToModules: {module_id: MODULE_ID_EM exceptions { exceptions { error_code: 131207 error_code: 131208 } } }')
        self.assertEqual(cells(result,'warning_events_json'),[])
    def test_registration_text_does_not_become_a_warning(self):
        _,result=convert('internal_event: EVENT_ID_EMERGENCY_ABORT_DRONE_HORI_COLLISION')
        self.assertEqual(cells(result,'warning_events_json'),[])
    def mobile_results(self,text):
        fixture=mobile.HoverMobileMappingTests();fixture.setUp();self.addCleanup(fixture.doCleanups)
        records=fixture.parse('android','app_log',text)
        return [(row,Normalizer(rules_for,run_id=uuid4(),version=NORMALIZATION_VERSION).normalize(row,source_ref=source_scope(row))) for native in records for row in [map_native(native)]]
    def test_app_request_and_result_keep_distinct_roles(self):
        rows=self.mobile_results('2026-10-30 14:20:58.881 main DEBUG CUSTOM FlightUseCases land\n2026-10-30 14:20:58.977 main DEBUG CUSTOM FlightUseCases land success\n')
        self.assertEqual(len(rows),2)
        self.assertEqual(cells(rows[0][1],'request_command'),['land'])
        self.assertEqual(cells(rows[1][1],'request_result'),['success'])
        self.assertEqual(cells(rows[1][1],'command_state'),['success'])
        self.assertEqual(cells(rows[1][1],'event_role'),['command_state'])
        self.assertEqual(cells(rows[0][1],'link_key'),[None])
    def test_short_fraction_is_preserved_without_guessed_time(self):
        rows=self.mobile_results('2026-10-30 14:20:01.45 main DEBUG CUSTOM FlightUseCases takeOff\n')
        self.assertEqual(cells(rows[0][1],'request_command'),['takeOff'])
        self.assertFalse(any(o['common_field'] in {'raw_sample_time','raw_log_elapsed'} for o in rows[0][0]['observations']))
    def test_similar_or_unverified_messages_are_not_success(self):
        rows=self.mobile_results('2026-10-30 14:20:58.881 main DEBUG CUSTOM FlightUseCases landscape success\n2026-10-30 14:20:58.882 main DEBUG CUSTOM FlightUseCases land failure\n')
        self.assertEqual(rows,[])
