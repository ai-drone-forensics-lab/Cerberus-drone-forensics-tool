from copy import deepcopy
import unittest
from plugins.fimi_x8_se.loading.projection import project_results
from test_fimi_common_projection import finalized
from test_fimi_mapping import field,parsed

HEART='playback / 0C:01 / FcHeart';BOX='BOX / 0x0A / 431B'

def project(profile,layout,fields):
    row=finalized(parsed(profile,layout,fields));before=deepcopy(row)
    result=project_results(row)
    assert row==before
    return result

def item(results,table,column):return next(r for r in results if r['table']==table and column in r['values'])

class FimiAndroidBoxSemanticsTests(unittest.TestCase):
    def test_platform_specific_mode_does_not_borrow_ios_emergency_name(self):
        for code,label in ((1,'NORMAL'),(2,'AUTO_TAKE_OFF'),(3,'AUTO_LANDING'),(7,'AUTO_RETURN'),(11,'FOLLOW')):
            with self.subTest(code=code):
                r=item(project('android.playback',HEART,(field('ctrlModel',code,'int8'),)), 'behavior','flight_mode')
                meaning=r['quality']['flight_mode']['context']['fimi_interpretation']
                self.assertEqual((meaning['code'],meaning['label']),(code,label))
                self.assertEqual(meaning['status'],'reference_app_supported')
                self.assertEqual(r['values']['flight_mode'],code)
        r=item(project('android.playback',HEART,(field('ctrlModel',9,'int8'),)),'behavior','flight_mode')
        self.assertNotIn('fimi_interpretation',r['quality']['flight_mode']['context'])

    def test_box_mode_and_warning_use_distinct_reference_scope(self):
        fields=(field('task_mode',11,'uint8'),*(field('FCS-'+g,v,'uint32') for g,v in zip('ABCD',[0,1<<12,0,0])))
        r=item(project('aircraft.blackbox',BOX,fields),'behavior','flight_mode')
        self.assertEqual(r['quality']['flight_mode']['context']['fimi_interpretation']['status'],'cross_source_supported')
        self.assertEqual(r['quality']['warning_events_json']['context']['fimi_warning_interpretation']['active_bits'][0]['code'],'FCS-B12')

    def test_warning_zero_masks_do_not_become_active_warnings(self):
        r=item(project('android.playback','playback / 0C:04 / FcErrCode',tuple(field('code'+g,0,'uint32') for g in 'ABCD')),'behavior','warning_events_json')
        q=r['quality']['warning_events_json'];self.assertEqual(q['context']['fimi_warning_interpretation']['active_bits'],[])
        self.assertEqual(r['values']['warning_events_json'],[0,0,0,0])
        self.assertTrue(q['source_refs'])

    def test_alarm_definitions_preserve_conditions_and_undefined_bits(self):
        values=[0,(1<<12)|(1<<24),(1<<13)|(1<<17)|(1<<19),0]
        r=item(project('android.playback','playback / 0C:04 / FcErrCode',tuple(field('code'+g,v,'uint32') for g,v in zip('ABCD',values))),'behavior','warning_events_json')
        interpretation=r['quality']['warning_events_json']['context']['fimi_warning_interpretation']
        bits={v['code']:v for v in interpretation['active_bits']}
        self.assertIn('joystick',bits['FCS-B12']['definitions'][0]['text_en'])
        self.assertTrue(bits['FCS-B12']['definitions'][0]['definition']['IsInFlight'])
        self.assertIn('Maximum flight altitude',bits['FCS-B24']['definitions'][0]['text_en'])
        self.assertEqual(bits['FCS-C13']['status'],'undefined_in_reference')
        self.assertEqual(interpretation['displayed_warning'],'unconfirmed')
        self.assertEqual(interpretation['condition_evaluation'],'not_performed')
        self.assertEqual(interpretation['raw_masks'],values)

    def test_box_tracking_candidates_are_not_confirmed_or_follow_commands(self):
        r=item(project('aircraft.blackbox',BOX,(field('ai_vision_on',1,'uint8'),field('trk_status',20,'uint8'))),'behavior','tracking_state')
        for column in ('tracking_state','target_detection_state'):
            self.assertNotIn('fimi_interpretation',r['quality'][column]['context'])
            self.assertEqual(r['quality'][column]['context']['fimi_tracking_assessment']['status'],'unconfirmed')
        self.assertEqual(r['values']['tracking_state'],1)
        self.assertEqual(r['values']['target_detection_state'],20)
        self.assertNotIn('flight_mode',r['values'])

    def test_mobile_height_assessment_does_not_grant_datum_or_clamp(self):
        r=item(project('android.playback','playback / 0C:02 / FcSportState',(field('height',10574.921875,'float32',source_semantics={'unit':'m'}),)), 'time_position','height_m')
        self.assertEqual(r['values']['height_m'],10574.921875)
        self.assertEqual(r['values']['height_ref'],'unknown')
        self.assertEqual(r['quality']['height_m']['context']['fimi_height_assessment']['origin_status'],'unconfirmed')
