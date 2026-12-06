"""Exercise clock discontinuities, ambiguous fixes, and bounded interpolation."""
from decimal import Decimal as D
import unittest

from plugins.hover_x1_pro.ulog_clock import (
    Anchor, GpsObservation, anchor_segments, gps_signature, interpolate_utc, match_anchors, segment_diagnostics,
)


def anchors(n=5):
    return [Anchor(str(i), 'ubx'+str(i), 10_000_000+i*100_000,
                   D('1700000000')+D(i)/10, i, 1000+i*100) for i in range(n)]


class ULogClockTests(unittest.TestCase):
    def test_interpolation_is_bounded_and_uses_integer_differences(self):
        groups=anchor_segments(anchors())
        self.assertIsNone(interpolate_utc(9_999_999,groups))
        self.assertIsNone(interpolate_utc(10_400_001,groups))
        utc,pair=interpolate_utc(10_150_000,groups)
        self.assertEqual(utc,D('1700000000.15'))
        self.assertEqual([a.ulog_record_id for a in pair],['1','2'])

    def test_suspend_stale_measurement_cannot_become_an_anchor(self):
        good=anchors()
        stale=Anchor('stale','stale-ubx',314_000_000,D('1700000000.5'),5,1500)
        later=[Anchor('later'+str(i),'new'+str(i),314_100_000+i*100_000,
                      D('1700000304.1')+D(i)/10,6+i,305100+i*100) for i in range(4)]
        groups=anchor_segments([*good,stale,*later])
        self.assertEqual(len(groups),2)
        self.assertIsNone(interpolate_utc(stale.boot_us,groups))
        self.assertIsNone(interpolate_utc(100_000_000,groups))

    def test_clock_reset_and_utc_reversal_do_not_get_sorted_away(self):
        a=anchors()
        reset=[Anchor('r'+str(i),'u'+str(i),1_000_000+i*100_000,
                      D('1700000010')+D(i)/10,10+i,11000+i*100) for i in range(3)]
        self.assertEqual(len(anchor_segments(a+reset)),2)
        self.assertEqual(anchor_segments(list(reversed(a))),())

    def test_duplicate_fingerprints_are_not_disambiguated_by_nearest_time(self):
        left=[GpsObservation('l',b'x',0,10),GpsObservation('l2',b'x',1,20)]
        right=[GpsObservation('r',b'x',0,utc=D(100),itow_ms=10)]
        self.assertEqual(match_anchors(left,right),[])

    def test_signature_uses_ellipsoid_height_and_all_velocity_axes(self):
        ubx=gps_signature(372000000,1270000000,123456,100,-200,300,ubx=True)
        import struct
        f=lambda x:struct.unpack('<f',struct.pack('<f',x))[0]
        ulog=gps_signature(37.2,127.0,*(f(f(x)*f(.001)) for x in (123456,100,-200,300)))
        self.assertEqual(ubx,ulog)
        self.assertNotEqual(ubx,gps_signature(37.2,127.0,f(100),f(.1),f(-.2),f(.3)))

    def test_sparse_or_inconsistent_groups_are_held(self):
        self.assertEqual(anchor_segments(anchors(2)),())
        a=anchors()
        a[2]=Anchor('bad','bad-ubx',a[2].boot_us,a[2].utc+D(1),2,1200)
        self.assertEqual(anchor_segments(a),())

    def test_fit_diagnostic_keeps_absolute_accuracy_unconfirmed(self):
        d=segment_diagnostics(anchors())
        self.assertAlmostEqual(d['diagnostic_fit_scale'],1.0)
        self.assertLess(d['fit_residual_p95_s'],1e-12)
        self.assertIsNone(d['absolute_accuracy_bound_s'])


if __name__=='__main__':
    unittest.main()
