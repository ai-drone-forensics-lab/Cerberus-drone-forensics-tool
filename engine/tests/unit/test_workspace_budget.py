"""Bound free-space query reuse without exceeding the registered write budget."""
import io,unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from cerberus_engine.evidence.limits import WorkspaceBudget,ResourceLimitError,WORKSPACE_RESERVE_BYTES

class WorkspaceBudgetTests(unittest.TestCase):
    def test_concurrent_copies_share_one_hard_byte_budget(self):
        with patch('cerberus_engine.evidence.limits.shutil.disk_usage',return_value=SimpleNamespace(free=WORKSPACE_RESERVE_BYTES+1000)):
            budget=WorkspaceBudget(Path('.'));target=io.BytesIO()
            def write(_):
                try:budget.write(target,b'x'*100);return True
                except ResourceLimitError:return False
            with ThreadPoolExecutor(max_workers=4) as pool:results=list(pool.map(write,range(16)))
            self.assertEqual(sum(results),10);self.assertEqual(target.tell(),1000);self.assertEqual(budget.remaining,0)
    def test_small_writes_charge_cached_space_and_reject_budget_overflow(self):
        with patch('cerberus_engine.evidence.limits.shutil.disk_usage',return_value=SimpleNamespace(free=WORKSPACE_RESERVE_BYTES+100)) as usage,patch('cerberus_engine.evidence.limits.time.monotonic',return_value=10):
            budget=WorkspaceBudget(Path('.'));target=io.BytesIO()
            for _ in range(10):budget.write(target,b'1234567890')
            self.assertEqual(usage.call_count,1)
            with self.assertRaises(ResourceLimitError):budget.write(target,b'x')
            self.assertEqual(len(target.getvalue()),100)
    def test_elapsed_time_detects_external_disk_pressure(self):
        with patch('cerberus_engine.evidence.limits.shutil.disk_usage',side_effect=[SimpleNamespace(free=WORKSPACE_RESERVE_BYTES+100),SimpleNamespace(free=WORKSPACE_RESERVE_BYTES)]) as usage,patch('cerberus_engine.evidence.limits.time.monotonic',side_effect=[10,10.3]):
            budget=WorkspaceBudget(Path('.'));target=io.BytesIO();budget.write(target,b'a')
            with self.assertRaises(ResourceLimitError):budget.write(target,b'b')
            self.assertEqual(target.getvalue(),b'a');self.assertEqual(usage.call_count,2)
    def test_byte_window_refreshes_even_when_clock_does_not_advance(self):
        with patch('cerberus_engine.evidence.limits.shutil.disk_usage',return_value=SimpleNamespace(free=WORKSPACE_RESERVE_BYTES+32*1024*1024)) as usage,patch('cerberus_engine.evidence.limits.time.monotonic',return_value=10):
            budget=WorkspaceBudget(Path('.'));target=io.BytesIO()
            for _ in range(9):budget.write(target,b'x'*1024*1024)
            self.assertEqual(usage.call_count,2);self.assertEqual(target.tell(),9*1024*1024)
    def test_failed_write_does_not_charge_bytes_that_were_not_written(self):
        target=SimpleNamespace(write=lambda chunk: (_ for _ in ()).throw(OSError('write failed')))
        with patch('cerberus_engine.evidence.limits.shutil.disk_usage',return_value=SimpleNamespace(free=WORKSPACE_RESERVE_BYTES+100)):
            budget=WorkspaceBudget(Path('.'))
            with self.assertRaises(OSError):budget.write(target,b'abc')
            self.assertEqual(budget.remaining,100)
