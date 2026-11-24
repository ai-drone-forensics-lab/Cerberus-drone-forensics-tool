import gzip
import io
import tarfile
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path
from unittest.mock import patch

from engine.src.cerberus_engine.evidence import preflight, readers
from engine.src.cerberus_engine.evidence.format_probe import (
    SIGNATURE_READ_BYTES,
    detect_image,
    probe_file_format,
)


class EvidencePreflightTests(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(temporary)

    def test_preflight_counts_direct_archive_entries_without_materializing(self):
        zipped = self.root / "input.zip"
        with zipfile.ZipFile(zipped, "w") as archive:
            archive.writestr("record", b"content")
            archive.writestr("./record", b"again")
            archive.writestr("unfinished.partial", b"")
            archive.writestr("../unsafe", b"invalid path")
            archive.writestr("nested.zip", b"not read during preflight")
        inbox = self.root / "input.img"
        inbox.write_bytes(b"metadata deferred")
        workspace = self.root / "case" / "work"

        report = preflight.inspect_inputs(
            [("android", zipped, "zip", "android"), ("aircraft", inbox, "img", None)],
            workspace_root=workspace,
        )
        zip_report, image_report = report.sources
        self.assertFalse(workspace.parent.exists())
        self.assertIsInstance(report.free_bytes, int)
        self.assertIsNone(report.insufficient_space)
        self.assertEqual(zip_report.inventory_status, "partial")
        self.assertEqual(zip_report.file_count, 5)
        self.assertEqual(zip_report.duplicate_name_count, 1)
        self.assertEqual(zip_report.partial_name_count, 1)
        self.assertEqual(zip_report.zero_byte_count, 1)
        self.assertIn("nested archives deferred", zip_report.inventory_scope)
        self.assertEqual(zip_report.read_issue_count, 1)
        self.assertEqual(image_report.inventory_status, "not_checked")
        self.assertIsNone(image_report.file_count)
        self.assertIsNone(image_report.estimated_workspace_bytes)
        self.assertTrue(image_report.missing_acquisition_source)

    def test_tar_gz_estimate_includes_staged_tar_and_respects_metadata_budget(self):
        uncompressed = io.BytesIO()
        with tarfile.open(fileobj=uncompressed, mode="w") as archive:
            member = tarfile.TarInfo("record")
            member.size = 3
            archive.addfile(member, io.BytesIO(b"abc"))
        source = self.root / "source.tar.gz"
        source.write_bytes(gzip.compress(uncompressed.getvalue()))
        inputs = [("ios", source, "tar.gz", "ios")]
        report = preflight.inspect_inputs(inputs, workspace_root=self.root).sources[0]
        self.assertEqual(report.estimated_workspace_bytes, source.stat().st_size + uncompressed.tell() + 3)
        self.assertFalse(report.estimate_complete)
        self.assertIn("nested archives deferred", report.inventory_scope)

        with patch.object(preflight, "_MAX_ARCHIVE_METADATA_BYTES", 1024):
            limited = preflight.inspect_inputs(inputs, workspace_root=self.root).sources[0]
        self.assertEqual(limited.inventory_status, "not_checked")
        self.assertIsNone(limited.file_count)
        self.assertFalse(limited.estimate_complete)

    def test_probe_reports_recognition_scope_and_all_terminal_states(self):
        samples = {
            "opaque": (b"SQLite format 3\x00", "sqlite"),
            "metadata": (b'{"name":"test"}', "json"),
            "render": (b'<?xml version="1.0"?><test/>', "xml"),
            "plist": (b'<?xml version="1.0"?><!DOCTYPE plist SYSTEM "file:///missing"><plist/>', "plist"),
            "columns": (b"first,second\n1,2\n", "csv"),
            "opaque.bin": (b"\x00\x80", None),
        }
        for name, (payload, expected) in samples.items():
            with self.subTest(name=name):
                source = self.root / name
                source.write_bytes(payload)
                result = probe_file_format(source, entry_type="file", access_state="READY", sha256="a" * 64)
                self.assertEqual(result["format"], expected)
                self.assertEqual(result["status"], "identified" if expected else "unknown")
                self.assertEqual(result["target_sha256"], "a" * 64)
                self.assertEqual(result["scope"]["validation"], "generic recognition only")
                self.assertEqual(result["scope"]["bytes_read"], len(payload))
        self.assertEqual(probe_file_format(None, entry_type="file", access_state="READY", sha256=None)["status"], "not_checked")
        self.assertEqual(probe_file_format(None, entry_type="file", access_state="FAILED", sha256=None)["status"], "failed")
        self.assertEqual(probe_file_format(None, entry_type="link", access_state="NOT_FOLLOWED", sha256=None)["status"], "not_applicable")

    def test_captured_sample_preserves_format_audit_without_reopening_file(self):
        cases = (
            ("capture.sqlite", b"SQLite format 3\x00", True),
            ("capture.csv", b"name,value\nfirst,1\nsecond,2\n" * 5000, False),
        )
        for name, payload, complete in cases:
            with self.subTest(name=name):
                source = self.root / name
                source.write_bytes(payload)
                fields = {"entry_type": "file", "access_state": "READY", "sha256": "a" * 64}
                by_path = probe_file_format(source, **fields)
                self.assertIs(by_path["scope"]["complete_file_sample"], complete)
                sample = payload[:by_path["scope"]["bytes_read"]], len(payload)
                with patch.object(readers, "_open_local", wraps=readers._open_local) as reopen:
                    by_sample = probe_file_format(source, sample=sample, **fields)
                self.assertEqual(by_sample, by_path)
                reopen.assert_not_called()

    def test_image_content_probe_distinguishes_partition_table_from_boot_signature(self):
        prefix = bytearray(SIGNATURE_READ_BYTES)
        prefix[510:512] = b"\x55\xaa"
        self.assertIsNone(detect_image(prefix, total_size=8192))
        prefix[450] = 0x83
        prefix[454:458] = (2).to_bytes(4, "little")
        prefix[458:462] = (5).to_bytes(4, "little")
        self.assertEqual(detect_image(prefix, total_size=8192), "MBR")
        self.assertIsNone(detect_image(prefix, total_size=2048))

        gpt = bytearray(92)
        gpt[:8] = b"EFI PART"
        gpt[8:12] = (0x00010000).to_bytes(4, "little")
        gpt[12:16] = len(gpt).to_bytes(4, "little")
        gpt[24:32] = (1).to_bytes(8, "little")
        gpt[16:20] = zlib.crc32(gpt).to_bytes(4, "little")
        prefix[4096:4096 + len(gpt)] = gpt
        self.assertEqual(detect_image(prefix, total_size=8192), "GPT")
