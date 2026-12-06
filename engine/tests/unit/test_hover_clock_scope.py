"""Regression checks for reset identity and suspend-limited AP anchors."""
from types import SimpleNamespace
import unittest
from uuid import uuid4
from plugins.hover_x1_pro.clock_scope import packet_scopes,synchronization_windows,segment_inside_sync

class ClockScopeTests(unittest.TestCase):
    def entries(self, pairs):
        input_ref,file_ref=str(uuid4()),str(uuid4())
        return [dict(identity=str(uuid4()),sequence=i,input_ref=input_ref,file_ref=file_ref,boot_ms=boot,epoch_ms=epoch)
                for i,(boot,epoch) in enumerate(pairs)]
    def test_counter_reset_changes_scope_even_when_utc_advances(self):
        rows=self.entries([(547281,1792387474082),(555952,1792387482753),(15681,1792387597023)])
        scopes=packet_scopes(rows);self.assertEqual(scopes[rows[0]['identity']]['id'],scopes[rows[1]['identity']]['id'])
        after=scopes[rows[2]['identity']];self.assertNotEqual(after['id'],scopes[rows[1]['identity']]['id'])
        self.assertEqual(after['reset']['before']['identity'],rows[1]['identity'])
        self.assertEqual(after['clock_id'],scopes[rows[0]['identity']]['clock_id'])
    def test_duplicate_old_packet_keeps_its_original_scope_and_stale_unknown_is_isolated(self):
        rows=self.entries([(1000,10000),(10,20000),(1000,10000),(999,9999),(20,21000)])
        s=packet_scopes(rows)
        self.assertEqual(s[rows[0]['identity']]['id'],s[rows[2]['identity']]['id'])
        self.assertEqual(s[rows[3]['identity']]['kind'],'isolated_packet')
        self.assertEqual(s[rows[1]['identity']]['id'],s[rows[4]['identity']]['id'])
    def test_different_files_never_share_a_boot_scope(self):
        rows=self.entries([(1,1000)]);other=self.entries([(1,1000)])[0];other['input_ref']=rows[0]['input_ref']
        s=packet_scopes([*rows,other]);self.assertNotEqual(s[rows[0]['identity']]['id'],s[other['identity']]['id'])
    def test_suspend_closes_sync_and_resume_does_not_restore_it(self):
        w=synchronization_windows(b'[5000.000 x] time sync from ap to adsp complete\n[100000.000 x] SUSPEND_NOTIFY\n[400000.000 x] RESUME_NOTIFY')
        self.assertTrue(segment_inside_sync([SimpleNamespace(boot_us=6000000),SimpleNamespace(boot_us=99000000)],w))
        self.assertFalse(segment_inside_sync([SimpleNamespace(boot_us=500000000),SimpleNamespace(boot_us=600000000)],w))
    def test_counter_reverse_requires_a_new_sync(self):
        w=synchronization_windows(b'[5000.000 x] time sync from ap to adsp complete\n[100000.000 x] message\n[100.000 x] new boot')
        self.assertFalse(segment_inside_sync([SimpleNamespace(boot_us=100000),SimpleNamespace(boot_us=1000000)],w))
    def test_sync_window_never_accepts_a_segment_crossing_suspend(self):
        w=synchronization_windows(b'[5000.000 x] time sync from ap to adsp complete\n[10000.000 x] SUSPEND_NOTIFY')
        self.assertFalse(segment_inside_sync([SimpleNamespace(boot_us=9000000),SimpleNamespace(boot_us=11000000)],w))

    def test_undated_log_tokens_never_confirm_timezone_or_latency_bounds(self):
        from plugins.hover_x1_pro.clock_scope import log_packet_diagnostics
        rows=self.entries([(1000,1792387474082),(2000,1792387475082)])
        rows[0]['log_token']='12:00:00.000';rows[1]['log_token']='12:00:02.000'
        review=next(iter(log_packet_diagnostics(rows).values()))
        self.assertFalse(review['calendar_date_recorded'])
        self.assertFalse(review['conversion_confirmed'])
        self.assertIsNone(review['absolute_delay_bound_s'])
        self.assertEqual(review['observed_elapsed_difference_max_s'],1.0)

    def test_overlapping_counter_ranges_after_reset_cannot_reuse_an_old_sync(self):
        w=synchronization_windows(b'[5000.000 x] time sync from ap to adsp complete\n[100000.000 x] message\n[100.000 x] new boot')
        self.assertFalse(segment_inside_sync([SimpleNamespace(boot_us=50000000),SimpleNamespace(boot_us=60000000)],w))
