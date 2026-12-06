"""Preserve ordered evidence and mutation checks while copying files concurrently."""
import hashlib,tempfile,threading,unittest,zipfile
from pathlib import Path
from unittest.mock import patch
from cerberus_engine.evidence import readers

class EvidenceCopyPrefetchTests(unittest.TestCase):
    def test_copy_queue_crosses_directories_without_reordering_entries(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);source=root/'input';work=root/'work';source.mkdir();work.mkdir()
            for i in range(4):
                folder=source/str(i);folder.mkdir();(folder/'value.txt').write_text(str(i))
            original=readers._Reader._stage_local;barrier=threading.Barrier(4)
            def stage(reader,item,destination):
                barrier.wait(timeout=5)
                return original(reader,item,destination)
            with patch.object(readers._Reader,'_stage_local',stage):entries=list(readers.iter_entries(source,work,'fs'))
            self.assertEqual([e.original_path for e in entries],[p for i in range(4) for p in [str(i),f'{i}/value.txt']])
            self.assertTrue(all(e.status=='ready' for e in entries))
    def test_skipped_changed_folder_does_not_stall_later_planned_files(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);source=root/'input';work=root/'work';source.mkdir();work.mkdir()
            for name in ['a','b']:
                folder=source/name;folder.mkdir();(folder/'file.txt').write_bytes(b'data')
            copied=threading.Event();original=readers._Reader._stage_local
            def stage(reader,item,destination):
                value=original(reader,item,destination)
                if item.path.parent.name=='a':copied.set()
                return value
            issues=[]
            with patch.object(readers._Reader,'_stage_local',stage):
                stream=readers.iter_entries(source,work,'fs',report_issue=issues.append)
                try:
                    self.assertEqual(next(stream).original_path,'a');self.assertTrue(copied.wait(5))
                    (source/'a').rename(source/'renamed')
                    rest=list(stream)
                    self.assertTrue(issues)
                    self.assertTrue(any(e.original_path=='b/file.txt' and e.status=='ready' for e in rest))
                finally:stream.close()
    def test_filesystem_paths_keep_priority_over_archive_expansion(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);source=root/'input';work=root/'work';source.mkdir();work.mkdir()
            folder=source/'a.zip.contents';folder.mkdir();(folder/'real.txt').write_bytes(b'real')
            with zipfile.ZipFile(source/'a.zip','w') as z:z.writestr('member.txt',b'archive')
            entries=list(readers.iter_entries(source,work,'fs'))
            member=next(e for e in entries if e.original_path=='member.txt')
            self.assertEqual((work/'a.zip.contents/real.txt').read_bytes(),b'real')
            self.assertEqual((work/member.work_relative_path).read_bytes(),b'archive')
            self.assertEqual(member.parent_sequence,next(e.sequence for e in entries if e.original_path=='a.zip'))
    def test_parallel_copy_is_bounded_and_inventory_order_and_hashes_are_stable(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);source=root/'input';work=root/'work';source.mkdir();work.mkdir()
            for i in range(12):(source/f'{i:02}.txt').write_bytes(bytes([i])*3000)
            original=readers._Reader._stage_local;barrier=threading.Barrier(4);lock=threading.Lock();active=0;maximum=0
            def stage(reader,item,destination):
                nonlocal active,maximum
                with lock:active+=1;maximum=max(maximum,active)
                try:
                    if int(item.path.stem)<4:barrier.wait(timeout=5)
                    return original(reader,item,destination)
                finally:
                    with lock:active-=1
            with patch.object(readers._Reader,'_stage_local',stage):entries=list(readers.iter_entries(source,work,'fs'))
            self.assertEqual([e.original_path for e in entries],[f'{i:02}.txt' for i in range(12)])
            self.assertEqual([e.sequence for e in entries],list(range(12)))
            self.assertEqual(maximum,4)
            for i,e in enumerate(entries):
                self.assertEqual(e.status,'ready');self.assertEqual(e.sha256,hashlib.sha256(bytes([i])*3000).hexdigest())
                self.assertEqual((work/e.work_relative_path).read_bytes(),bytes([i])*3000)
    def test_mutation_after_prefetch_is_rejected_before_registration(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);source=root/'input';work=root/'work';source.mkdir();work.mkdir()
            (source/'a.txt').write_bytes(b'a');(source/'b.txt').write_bytes(b'original')
            copied=threading.Event();original=readers._Reader._stage_local
            def stage(reader,item,destination):
                result=original(reader,item,destination)
                if item.path.name=='b.txt':copied.set()
                return result
            with patch.object(readers._Reader,'_stage_local',stage):
                stream=readers.iter_entries(source,work,'fs')
                try:
                    first=next(stream);self.assertEqual(first.original_path,'a.txt');self.assertTrue(copied.wait(5))
                    (source/'b.txt').write_bytes(b'changed source with another size')
                    second=next(stream);self.assertEqual(second.status,'failed');self.assertIsNone(second.sha256)
                    self.assertIn('changed',second.error.lower())
                finally:stream.close()
    def test_one_failed_copy_keeps_other_entries_and_closes_workers(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);source=root/'input';work=root/'work';source.mkdir();work.mkdir()
            for name in ['a.txt','b.txt','c.txt']:(source/name).write_bytes(b'value')
            original=readers._Reader._stage_local
            def stage(reader,item,destination):
                if item.path.name=='b.txt':raise OSError('copy failed')
                return original(reader,item,destination)
            with patch.object(readers._Reader,'_stage_local',stage):entries=list(readers.iter_entries(source,work,'fs'))
            self.assertEqual([e.status for e in entries],['ready','failed','ready'])
