"""Keep directory API differences separate from evidence mutations."""

from contextlib import contextmanager
import os
from pathlib import Path
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from cerberus_engine.evidence.folder_identity import snapshot_folder
from cerberus_engine.evidence.readers import _check_folder, _list_local, _open_local, _stat_signature, iter_entries


class FolderIdentityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "source"
        self.root.mkdir()
        (self.root / "nested").mkdir()
        self.file = self.root / "nested" / "flight.bin"
        self.file.write_bytes(b"original")

    @contextmanager
    def varying_directory_sizes(self):
        original = Path.lstat
        calls = 0

        def lstat(path, *args, **kwargs):
            nonlocal calls
            info = original(path, *args, **kwargs)
            if stat.S_ISDIR(info.st_mode):
                calls += 1
                values = {name: getattr(info, name) for name in dir(info) if name.startswith("st_")}
                values["st_size"] = 28672 if calls % 2 else 0
                return SimpleNamespace(**values)
            return info

        with patch.object(Path, "lstat", lstat):
            yield

    def test_directory_size_variation_survives_snapshot_and_copy(self):
        with self.varying_directory_sizes():
            snapshot = snapshot_folder(self.root)
            snapshot.verify(self.root)
            _check_folder(_list_local(self.root))
            entries = list(iter_entries(self.root, Path(self.temp.name) / "work", "fs"))
        files = [entry for entry in entries if entry.kind == "file"]
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].size, 8)
        self.assertEqual((Path(self.temp.name) / "work" / files[0].work_relative_path).read_bytes(), b"original")

    def test_registration_reuse_and_restoration_with_varying_directory_sizes(self):
        from cerberus_engine.cases.session import CaseSession
        from cerberus_engine.evidence.intake import EvidenceInput, open_inputs, restore_input
        import shutil

        with self.varying_directory_sizes(), CaseSession(
            Path(self.temp.name) / "case", aircraft_model="DJI NEO",
        ) as case:
            first = open_inputs(case, aircraft=EvidenceInput(self.root)).evidence[0]
            self.assertEqual(first.status, "SUCCEEDED")
            reused = open_inputs(case, aircraft=EvidenceInput(self.root)).evidence[0]
            self.assertTrue(reused.reused)
            shutil.rmtree(first.workspace_path)
            restored = restore_input(case, first.input_source_id)
            self.assertEqual(restored.status, "SUCCEEDED")
        self.assertEqual(self.file.read_bytes(), b"original")

    def test_change_during_listing_logs_differing_attribute(self):
        import cerberus_engine.evidence.folder_identity as identity
        original = identity.os.scandir

        @contextmanager
        def changed_listing(path):
            with original(path) as listing:
                yield listing
            if path == self.root:
                info = self.root.stat()
                os.utime(self.root, ns=(info.st_atime_ns, info.st_mtime_ns + 1000000000))

        with patch.object(identity.os, "scandir", changed_listing):
            with self.assertLogs(level="WARNING") as logs, self.assertRaisesRegex(OSError, "entries were listed"):
                snapshot_folder(self.root)
        self.assertIn("st_mtime_ns", "\n".join(logs.output))
        self.assertIn(str(self.root), "\n".join(logs.output))

    def test_add_delete_and_rename_are_detected(self):
        for operation in ("add", "delete", "rename"):
            with self.subTest(operation=operation):
                snapshot = snapshot_folder(self.root)
                if operation == "add":
                    changed = self.root / "new.bin"
                    changed.write_bytes(b"new")
                elif operation == "delete":
                    self.file.unlink()
                else:
                    self.file.rename(self.file.with_suffix(".renamed"))
                with self.assertLogs(level="WARNING") as logs, self.assertRaises(OSError):
                    snapshot.verify(self.root)
                self.assertIn(str(self.root), "\n".join(logs.output))
                if operation == "add":
                    changed.unlink()
                elif operation == "rename":
                    self.file.with_suffix(".renamed").rename(self.file)
                else:
                    self.file.write_bytes(b"original")

    def test_file_size_and_same_size_content_changes_are_detected(self):
        for content in (b"longer content", b"modified"):
            with self.subTest(content=content):
                self.file.write_bytes(b"original")
                snapshot = snapshot_folder(self.root)
                info = self.file.stat()
                self.file.write_bytes(content)
                os.utime(self.file, ns=(info.st_atime_ns, info.st_mtime_ns))
                with self.assertLogs(level="WARNING"), self.assertRaises(OSError):
                    snapshot.verify(self.root)

    def test_directory_identity_and_timestamps_remain_strict(self):
        info = self.root.stat()
        values = {name: getattr(info, name) for name in dir(info) if name.startswith("st_")}
        for name in ("st_dev", "st_ino", "st_mode", "st_mtime_ns", "st_ctime_ns"):
            with self.subTest(attribute=name):
                changed = dict(values)
                changed[name] += 1
                self.assertNotEqual(_stat_signature(info), _stat_signature(SimpleNamespace(**changed)))

    def test_file_change_during_read_reports_path_and_attributes(self):
        with self.assertLogs(level="WARNING") as logs, self.assertRaises(OSError):
            with _open_local(self.file, self.file.lstat()) as stream:
                stream.read()
                self.file.write_bytes(b"changed size")
        output = "\n".join(logs.output)
        self.assertIn(str(self.file), output)
        self.assertIn("st_size", output)
        self.assertIn("before=", output)
        self.assertIn("after=", output)

    def test_file_and_link_sizes_are_not_ignored(self):
        for mode in (stat.S_IFREG | 0o600, stat.S_IFLNK | 0o777):
            before = SimpleNamespace(st_dev=1, st_ino=2, st_mode=mode, st_size=8,
                                     st_mtime_ns=10, st_ctime_ns=11)
            after = SimpleNamespace(**{**vars(before), "st_size": 9})
            self.assertNotEqual(_stat_signature(before), _stat_signature(after))
