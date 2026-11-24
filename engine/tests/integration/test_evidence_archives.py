import gzip
import hashlib
import io
import tarfile
import unittest
import zipfile
from contextlib import ExitStack, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from engine.src.cerberus_engine.evidence import ileapp_file_seeker
from engine.src.cerberus_engine.evidence.readers import iter_entries


def tar_payload(*entries: tuple[str, bytes]) -> bytes:
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w") as archive:
        for name, payload in entries:
            member = tarfile.TarInfo(name)
            member.size = len(payload)
            archive.addfile(member, io.BytesIO(payload))
    return output.getvalue()


class EvidenceArchiveTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))

    def read(self, source, input_format, work_name="work"):
        workspace = self.root / work_name
        workspace.mkdir()
        issues = []
        entries = list(iter_entries(source, workspace, input_format, report_issue=issues.append))
        return workspace, entries, issues

    def test_supported_inputs_use_file_seeker_helpers(self):
        payload = b"flight record"
        folder = self.root / "folder"
        folder.mkdir()
        single = folder / "flight.dat"
        single.write_bytes(payload)
        zipped = self.root / "flight.zip"
        with zipfile.ZipFile(zipped, "w") as archive:
            archive.writestr(single.name, payload)
        tar_data = tar_payload((single.name, payload))
        tar = self.root / "flight.tar"
        tar.write_bytes(tar_data)
        gzipped = self.root / "flight.tar.gz"
        gzipped.write_bytes(gzip.compress(tar_data, mtime=0))

        for input_format, source, helpers in (
            ("fs", folder, ("directory_entries",)),
            ("file", single, ("single_file_path",)),
            ("zip", zipped, ("zip_members",)),
            ("tar", tar, ("tar_members",)),
            ("tar.gz", gzipped, ("stage_tar_gz", "tar_members")),
        ):
            with self.subTest(input_format=input_format), ExitStack() as stack:
                calls = [
                    stack.enter_context(patch.object(
                        ileapp_file_seeker, name, wraps=getattr(ileapp_file_seeker, name),
                    ))
                    for name in (*helpers, "stage_stream")
                ]
                workspace, entries, issues = self.read(source, input_format, f"work-{input_format}")
                self.assertEqual(issues, [])
                self.assertEqual((workspace / entries[-1].work_relative_path).read_bytes(), payload)
                for call in calls:
                    call.assert_called()

    def test_folder_lists_the_whole_tree_before_copying_files(self):
        source = self.root / "source"
        nested = source / "last-folder"
        nested.mkdir(parents=True)
        (source / "first.dat").write_bytes(b"first")
        (nested / "second.dat").write_bytes(b"second")
        events = []
        directory_entries = ileapp_file_seeker.directory_entries
        stage_stream = ileapp_file_seeker.stage_stream

        def list_directory(directory):
            children = directory_entries(directory)
            events.append(("list", directory.relative_to(source).as_posix()))
            return children

        def copy_file(opener, destination, expected_size, **kwargs):
            events.append(("copy", destination.name))
            return stage_stream(opener, destination, expected_size, **kwargs)

        with (
            patch.object(ileapp_file_seeker, "directory_entries", side_effect=list_directory),
            patch.object(ileapp_file_seeker, "stage_stream", side_effect=copy_file),
        ):
            _, entries, issues = self.read(source, "fs")

        self.assertEqual(issues, [])
        self.assertEqual(events, [
            ("list", "."), ("list", "last-folder"), ("copy", "first.dat"), ("copy", "second.dat"),
        ])
        self.assertEqual([entry.original_path for entry in entries], ["first.dat", "last-folder", "last-folder/second.dat"])

    def test_tar_lists_member_headers_before_reading_member_payloads(self):
        source = self.root / "source.tar"
        source.write_bytes(tar_payload(("first.dat", b"first"), ("second.dat", b"second")))
        events = []
        tar_members = ileapp_file_seeker.tar_members

        @contextmanager
        def track_members(path, tarinfo):
            with tar_members(path, tarinfo) as members:
                def track_headers():
                    for index, member, opener in members:
                        events.append(("header", member.name))

                        def open_payload(open_member=opener, name=member.name):
                            events.append(("read", name))
                            return open_member()

                        yield index, member, open_payload
                    events.append(("headers_done", None))

                yield track_headers()

        with patch.object(ileapp_file_seeker, "tar_members", side_effect=track_members):
            workspace, entries, issues = self.read(source, "tar")

        self.assertEqual(issues, [])
        self.assertEqual(events, [
            ("header", "first.dat"), ("header", "second.dat"), ("headers_done", None),
            ("read", "first.dat"), ("read", "second.dat"),
        ])
        self.assertEqual([(workspace / entry.work_relative_path).read_bytes() for entry in entries[1:]], [b"first", b"second"])

    def test_tar_keeps_identical_members_and_records_links_without_following_them(self):
        source = self.root / "duplicates.tar"
        payload = b"same record"
        record_name = "record.dat"
        with tarfile.open(source, "w") as archive:
            for _ in range(2):
                member = tarfile.TarInfo(record_name)
                member.size = len(payload)
                archive.addfile(member, io.BytesIO(payload))
            link = tarfile.TarInfo("record-link.dat")
            link.type = tarfile.SYMTYPE
            link.linkname = record_name
            archive.addfile(link)

        workspace, entries, issues = self.read(source, "tar")

        self.assertEqual(issues, [])
        _, first, second, link_entry = entries
        self.assertEqual((first.original_path, second.original_path), (record_name, record_name))
        self.assertEqual((first.archive_member_index, second.archive_member_index), (0, 1))
        self.assertNotEqual(first.work_relative_path, second.work_relative_path)
        for member in (first, second):
            self.assertEqual(member.sha256, hashlib.sha256(payload).hexdigest())
            self.assertEqual((workspace / member.work_relative_path).read_bytes(), payload)
        self.assertEqual((link_entry.original_path, link_entry.link_target), (link.name, link.linkname))
        self.assertEqual(link_entry.kind, "symlink")
        self.assertEqual(link_entry.status, "not_followed")
        self.assertIsNone(link_entry.work_relative_path)

    def test_tar_duplicate_paths_skip_reserved_suffixes_and_casefold_collisions(self):
        members = (
            ("Straße.dat", b"first"),
            ("STRASSE~2.DAT", b"reserved"),
            ("Straße.dat", b"duplicate"),
            ("STRASSE.DAT", b"case variant"),
            ("Straße.dat", b"last duplicate"),
        )
        source = self.root / "collisions.tar"
        source.write_bytes(tar_payload(*members))

        workspace, entries, issues = self.read(source, "tar")

        self.assertEqual(issues, [])
        self.assertEqual([entry.original_path for entry in entries[1:]], [name for name, _ in members])
        copies = [workspace / entry.work_relative_path for entry in entries[1:]]
        self.assertEqual(
            [copy.name for copy in copies],
            ["Straße.dat", "STRASSE~2.DAT", "Straße~3.dat", "STRASSE~4.DAT", "Straße~5.dat"],
        )
        self.assertEqual([copy.read_bytes() for copy in copies], [payload for _, payload in members])

    def test_renamed_nested_archives_are_identified_by_content(self):
        source = self.root / "source"
        source.mkdir()
        tar = tar_payload(("logs/flight.dat", b"original record"))
        with zipfile.ZipFile(source / "attachment.bin", "w") as archive:
            archive.writestr("plain.blob", tar)
            archive.writestr("compressed.blob", gzip.compress(tar, mtime=0))

        workspace, entries, issues = self.read(source, "fs")

        self.assertEqual(issues, [])
        by_path = {entry.work_relative_path: entry for entry in entries}
        for basename in ("plain.blob", "compressed.blob"):
            member_path = f"attachment.bin.contents/{basename}.contents/logs/flight.dat"
            member = by_path[member_path]
            self.assertEqual(member.parent_sequence, by_path[f"attachment.bin.contents/{basename}"].sequence)
            self.assertEqual((workspace / member_path).read_bytes(), b"original record")

    def test_structured_zip_documents_remain_opaque(self):
        source = self.root / "source"
        source.mkdir()
        document = source / "document.bin"
        with zipfile.ZipFile(document, "w") as archive:
            archive.writestr("[Content_Types].xml", b"<Types/>")
            archive.writestr("word/document.xml", b"<document/>")

        workspace, entries, issues = self.read(source, "fs")

        self.assertEqual(issues, [])
        self.assertEqual([entry.original_path for entry in entries], ["document.bin"])
        self.assertEqual((workspace / "document.bin").read_bytes(), document.read_bytes())

    def test_invalid_later_tar_headers_are_reported_after_valid_members(self):
        valid = tar_payload(("first.dat", b"first"), ("second.dat", b"second"))
        invalid_header = valid[:1024] + b"x" * 512 + valid[1536:]
        for name, payload in (("invalid", invalid_header), ("truncated", valid[:1200])):
            with self.subTest(case=name):
                source = self.root / f"{name}.tar"
                source.write_bytes(payload)

                workspace, entries, issues = self.read(source, "tar", f"work-{name}")

                self.assertEqual([entry.original_path for entry in entries], [source.name, "first.dat"])
                self.assertEqual((workspace / entries[1].work_relative_path).read_bytes(), b"first")
                self.assertEqual(len(issues), 1)
                self.assertEqual(issues[0].sequence, entries[0].sequence)
                self.assertIn("TAR header", issues[0].detail)

    def test_gzip_tar_copy_is_reusable_and_linked_to_original_and_members(self):
        data = tar_payload(("folder/flight.dat", b"record"))
        source = self.root / "capture.tar.gz"
        compressed = gzip.compress(data, mtime=0)
        source.write_bytes(compressed)

        workspace, entries, issues = self.read(source, "tar.gz")

        self.assertEqual(issues, [])
        root, member = entries
        copy = root.original_metadata["uncompressed_tar"]
        self.assertEqual((workspace / copy["work_relative_path"]).read_bytes(), data)
        self.assertEqual(copy["size_bytes"], len(data))
        self.assertEqual(copy["sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual(copy, member.original_metadata["uncompressed_tar"])
        self.assertEqual(member.original_metadata["offset_basis"], "uncompressed_tar")
        offset = member.original_metadata["tar_data_offset"]
        self.assertEqual(data[offset:offset + member.size], b"record")
        self.assertEqual(root.sha256, hashlib.sha256(compressed).hexdigest())
        self.assertEqual(source.read_bytes(), compressed)

    def test_damaged_gzip_trailer_never_publishes_tar_copy(self):
        source = self.root / "capture.tar.gz"
        compressed = bytearray(gzip.compress(tar_payload(("flight.dat", b"record")), mtime=0))
        compressed[-8] ^= 0xFF
        source.write_bytes(compressed)

        workspace, entries, issues = self.read(source, "tar.gz")

        self.assertEqual([entry.original_path for entry in entries], [source.name])
        self.assertEqual(len(issues), 1)
        self.assertIn("CRC", issues[0].detail)
        self.assertNotIn("uncompressed_tar", entries[0].original_metadata)
        self.assertEqual(list(workspace.rglob("*.tar")), [])
        self.assertEqual((workspace / source.name).read_bytes(), compressed)
