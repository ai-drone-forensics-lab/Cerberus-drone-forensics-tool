from copy import deepcopy
import unittest
from plugins.fimi_x8_se.loading.projection import project_results
from test_fimi_common_projection import finalized
from test_fimi_mapping import field,parsed

HEART='playback / 0C:01 / FcHeart';BOX='BOX / 0x0A / 431B'

def project(profile,layout,fields):
    row=finalized(parsed(profile,layout,fields,kind="raw_record" if layout.startswith("fc /") else None));before=deepcopy(row)
    result=project_results(row)
    assert row==before
    return result

def item(results,table,column):return next(r for r in results if r['table']==table and column in r['values'])

class FimiAndroidBoxSemanticsTests(unittest.TestCase):
    def test_platform_specific_modes_keep_native_enum_and_ui_wording_separate(self):
        for code,label in ((1,'NORMAL'),(2,'AUTO_TAKE_OFF'),(3,'AUTO_LANDING'),(7,'AUTO_RETURN'),(11,'FOLLOW')):
            with self.subTest(code=code):
                r=item(project('android.playback',HEART,(field('ctrlModel',code,'int8'),)), 'behavior','flight_mode')
                meaning=r['quality']['flight_mode']['context']['fimi_interpretation']
                self.assertEqual((meaning['code'],meaning['label']),(code,label))
                self.assertEqual(meaning['status'],'reference_app_supported')
                self.assertEqual(r['values']['flight_mode'],code)
        r=item(project('android.playback',HEART,(field('ctrlModel',9,'int8'),)),'behavior','flight_mode')
        meaning=r['quality']['flight_mode']['context']['fimi_interpretation']
        self.assertEqual(meaning['label'],'EMERGENCY_LANDING')
        self.assertEqual(meaning['native_label'],'VCM_EMERGENCY_LANDING')
        self.assertEqual(meaning['ui_wording_candidate'],'LOW_POWER_RETURN_HOME')
        self.assertFalse(meaning['ui_wording_is_protocol_name'])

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

    def test_emergency_return_is_android_enum_not_unverified_box_claim(self):
        r=item(project('android.playback',HEART,(field('ctrlModel',8,'int8'),)),'behavior','flight_mode')
        meaning=r['quality']['flight_mode']['context']['fimi_interpretation']
        self.assertEqual(meaning['label'],'EMERGENCY_RETURN')
        self.assertEqual(meaning['native_label'],'VCM_EMERGENCY_RTH')
        for code in (8,9,127):
            box=item(project('aircraft.blackbox',BOX,(field('task_mode',code,'uint8'),)),'behavior','flight_mode')
            self.assertNotIn('fimi_interpretation',box['quality']['flight_mode']['context'])

    def test_ios_height_origin_is_not_inferred_from_same_height_field_name(self):
        r=item(project('ios.playback','playback / 0C:02 / FcSportState',(field('height',5.25,'float32',source_semantics={'unit':'m'}),)),'time_position','height_m')
        q=r['quality']['height_m']['context']['fimi_height_assessment']
        self.assertEqual((r['values']['height_m'],r['values']['height_ref']),(5.25,'unknown'))
        self.assertEqual(q['origin_status'],'unconfirmed')
        self.assertIn('sdk_sha256',q['evidence'])

    def test_gnss_and_barometric_height_keep_distinct_fields_and_unknown_origins(self):
        for platform in ('android','ios'):
            for layout,name,kind,value in (('fc / 0A:31 / 64B','baro_alt','barometric',-5.0),
                                           ('fc / 0A:32 / 104B','gnss_alt','gnss',10574.921875)):
                with self.subTest(platform=platform,kind=kind):
                    r=item(project(platform+'.additional_log',layout,(field(name,value,'float32',source_semantics={'unit':'m','height_kind':kind,'height_ref':'unknown'}),)),'time_position','height_m')
                    assessment=r['quality']['height_m']['context']['fimi_height_assessment']
                    self.assertEqual(assessment['reported_field'],name)
                    self.assertEqual((r['values']['height_m'],r['values']['height_ref']),(value,'unknown'))
                    self.assertEqual(assessment['origin_status'],'unconfirmed')
