import unittest
from test_fimi_android_box_semantics import project,item,BOX
from test_fimi_mapping import field

def warning(phase,mode,group,bit):
    fields=[field('flight_phase',phase,'uint8'),field('task_mode',mode,'uint8')]
    fields += [field('FCS-'+g,(1<<bit) if g==group else 0,'uint32') for g in 'ABCD']
    return item(project('aircraft.blackbox',BOX,tuple(fields)),'behavior','warning_events_json')

def assessments(result):
    ctx=result['quality']['warning_events_json']['context']
    return ctx,{v['config_index']:v for v in ctx['fimi_warning_condition_assessment']['definitions']}

class FimiWarningConditionTests(unittest.TestCase):
    def test_phase_specific_definitions_are_assessed_without_removing_candidates(self):
        for phase,first,second in ((3,'matched_reference_predicates','not_matched'),(4,'not_matched','matched_reference_predicates')):
            r=warning(phase,7,'B',15);ctx,a=assessments(r)
            self.assertEqual((a[70]['status'],a[71]['status']),(first,second))
            self.assertEqual(len(ctx['warning_bits']['active'][0]['definitions']),3)
            self.assertEqual(r['values']['warning_events_json'],[0,1<<15,0,0])
            self.assertEqual(ctx['warning_bits']['evidence']['plugin_details']['condition_assessment'],ctx['fimi_warning_condition_assessment'])
            self.assertEqual(ctx['fimi_warning_condition_assessment']['displayed_warning'],'unconfirmed')
            self.assertTrue(ctx['fimi_warning_condition_assessment']['source_refs'])

    def test_ground_and_flight_are_reference_predicates_not_physical_verdicts(self):
        _,a=assessments(warning(1,1,'A',0))
        self.assertEqual((a[0]['status'],a[1]['status']),('not_matched','matched_reference_predicates'))
        _,a=assessments(warning(255,1,'A',0))
        self.assertTrue(all(v['status']=='unconfirmed' for v in a.values()))

    def test_control_mode_all_negative_list_and_positive_equality(self):
        _,a=assessments(warning(3,7,'B',7))
        self.assertEqual([a[n]['status'] for n in (56,57,58)],['not_matched','matched_reference_predicates','not_matched'])
        _,a=assessments(warning(3,1,'B',7))
        self.assertEqual(a[56]['status'],'matched_reference_predicates')

    def test_condition_bits_name_mismatch_is_not_assumed(self):
        _,a=assessments(warning(3,1,'A',3))
        self.assertEqual(a[5]['status'],'unconfirmed')
        self.assertIsNone(a[5]['criteria']['ConditionBits'])

    def test_android_warning_does_not_borrow_state_from_another_record(self):
        r=item(project('android.playback','playback / 0C:04 / FcErrCode',tuple(field('code'+g,1 if g=='A' else 0,'uint32') for g in 'ABCD')),'behavior','warning_events_json')
        ctx,a=assessments(r)
        self.assertEqual(ctx['fimi_warning_condition_assessment']['observed_fields'],{'flight_state':None,'flight_mode':None})
        self.assertTrue(all(v['status']=='unconfirmed' for v in a.values()))
