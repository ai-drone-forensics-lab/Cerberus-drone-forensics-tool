import unittest
from plugins.dji.mavic_air2.aircraft.normalization.clock_alignment import Anchor,calibrate,source_elapsed,SourceClockSegments


class MavicAlignmentTests(unittest.TestCase):
    def test_source_clock_units_and_resets_stay_file_local(self):
        self.assertEqual(source_elapsed('navi_tracking.message','107034214'),107.034214)
        self.assertEqual(source_elapsed('target_manager.message','107.018'),107.018)
        self.assertIsNone(source_elapsed('target_manager.message','nan'))
        clock=SourceClockSegments()
        def doc(value,file='a'):
            return {'record_ref':{'record_kind':'target_manager.message','structure':{},'source':{'source_file':file}},
                    'observations':[{'common_field':'raw_companion_elapsed','raw_value':value}]}
        a=doc('10');b=doc('9');c=doc('10','b')
        for item in (a,b,c):clock.observe(item)
        self.assertEqual([i['record_ref']['structure']['companion_clock_segment'] for i in (a,b,c)],[0,1,0])
    def anchors(self):return [Anchor(i*30,i*30+6.3,f'd{i}',f's{i}',f'event{i}') for i in range(4)]
    def test_bounded_relative_alignment_never_produces_utc(self):
        model,reason=calibrate(self.anchors(),dat_clock='dat/file/segment0',source_clock='nav/file/segment0')
        self.assertIsNone(reason);self.assertAlmostEqual(model.resolve(36.3)['log_elapsed_s'],30)
        self.assertIsNone(model.resolve(36.3)['utc_s']);self.assertIsNone(model.resolve(0))
        self.assertIsNone(model.resolve(100));self.assertGreaterEqual(model.uncertainty_s,.1)
    def test_single_match_repeated_event_and_resets_are_rejected(self):
        anchors=self.anchors()
        for case,expected in [(anchors[:1],'ANCHORS_INSUFFICIENT'),
            ([anchors[0]]*4,'ANCHORS_AMBIGUOUS'),(anchors[::-1],'CLOCK_RESET_OR_ORDER')]:
            model,reason=calibrate(case,dat_clock='dat',source_clock='nav')
            self.assertIsNone(model);self.assertEqual(reason,expected)
    def test_drift_outlier_and_nan_are_rejected(self):
        for value in (100,float('nan')):
            anchors=self.anchors();anchors[2]=Anchor(60,60+value,'d2','s2','event2')
            self.assertIsNone(calibrate(anchors,dat_clock='dat',source_clock='nav')[0])
