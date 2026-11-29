import unittest
from copy import deepcopy
from test_fimi_android_box_semantics import project,item,HEART,BOX
from test_fimi_mapping import field
from plugins.fimi_x8_se.loading.common_contract import common_code_meaning,common_warning_bits

class FimiCommonReferenceContractTests(unittest.TestCase):
    def test_three_reference_bases_and_code_provenance_survive_common_contract(self):
        for profile,layout,name,kind,basis in (
            ('ios.playback',HEART,'taskMode','uint8','reference_sdk_verified'),
            ('android.playback',HEART,'ctrlModel','int8','reference_app_supported'),
            ('aircraft.blackbox',BOX,'task_mode','uint8','cross_source_supported')):
            r=item(project(profile,layout,(field(name,7,kind),)),'behavior','flight_mode')
            ctx=r['quality']['flight_mode']['context'];legacy=ctx['fimi_interpretation'];common=ctx['code_meaning']
            self.assertEqual(r['values']['flight_mode'],7)
            self.assertEqual(common['basis'],basis)
            self.assertEqual((common['codebook'],common['code'],common['label']),(legacy['version'],legacy['code'],legacy['label']))
            for key,value in legacy['evidence'].items():
                self.assertEqual(common['evidence'][key],value)
            self.assertTrue(r['quality']['flight_mode']['source_refs'])

    def test_android_native_enum_and_ui_wording_are_kept_in_common_evidence(self):
        r=item(project('android.playback',HEART,(field('ctrlModel',9,'int8'),)),'behavior','flight_mode')
        ctx=r['quality']['flight_mode']['context'];common=ctx['code_meaning']
        details=common['evidence']['plugin_details']
        self.assertEqual(details['native_label'],'VCM_EMERGENCY_LANDING')
        self.assertEqual(details['ui_wording_candidate'],'LOW_POWER_RETURN_HOME')
        self.assertFalse(details['ui_wording_is_protocol_name'])
        self.assertNotIn('plugin_details',ctx['fimi_interpretation']['evidence'])

    def test_warning_basis_masks_conditions_and_undefined_bits_survive(self):
        for platform,layout,prefix,basis in (('android.playback','playback / 0C:04 / FcErrCode','code','reference_app_supported'),('aircraft.blackbox',BOX,'FCS-','cross_source_supported')):
            masks=[0,1<<12,1<<13,0]
            r=item(project(platform,layout,tuple(field(prefix+g,v,'uint32') for g,v in zip('ABCD',masks))),'behavior','warning_events_json')
            ctx=r['quality']['warning_events_json']['context'];bits=ctx['warning_bits'];old=ctx['fimi_warning_interpretation']
            self.assertEqual((bits['raw'],bits['basis']),(masks,basis))
            self.assertEqual(bits['active'][0]['definitions'],old['active_bits'][0]['definitions'])
            self.assertEqual(bits['active'][1]['definitions'],[])
            self.assertEqual(bits['evidence']['plugin_details']['active_bits'][1]['status'],'undefined_in_reference')
            self.assertEqual(bits['evidence']['plugin_details']['displayed_warning'],'unconfirmed')
            self.assertEqual(r['values']['warning_events_json'],masks)

    def test_candidates_and_unsupported_scope_cannot_be_promoted(self):
        r=item(project('aircraft.blackbox',BOX,(field('trk_status',20,'uint8'),)),'behavior','target_detection_state')
        ctx=r['quality']['target_detection_state']['context']
        self.assertNotIn('code_meaning',ctx)
        self.assertEqual(ctx['fimi_tracking_assessment']['status'],'unconfirmed')
        candidate={'status':'unconfirmed','label':'TRACK_LOST'};before=deepcopy(candidate)
        self.assertIsNone(common_code_meaning(candidate));self.assertEqual(candidate,before)
        self.assertIsNone(common_warning_bits({'status':'reference_app_definitions','scope':'unknown'}))
