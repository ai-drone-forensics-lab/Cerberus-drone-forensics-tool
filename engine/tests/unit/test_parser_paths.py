"""Check explicit Evidence-to-workspace mapping without reading file contents."""

from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

from cerberus_engine.parsing.errors import ParserError
from cerberus_engine.parsing.models import ParsingTarget, TargetFile
from cerberus_engine.workspaces import resolve_target_paths


class ParserPathTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "workspace"
        self.root.mkdir()
        self.file = TargetFile(uuid4(), uuid4(), "/input/package.info", "main", True)
        self.target = ParsingTarget(uuid4(), uuid4(), "synthetic", "1", "READY", (self.file,))

    def assert_code(self, code, callback):
        with self.assertRaises(ParserError) as caught:
            callback()
        self.assertEqual(caught.exception.diagnostic.code, code)

    def test_explicit_mapping_accepts_nested_unicode_missing_file(self):
        actual = resolve_target_paths(self.target, self.root, {self.file.file_entry_id: "기체/p7/package.info"})
        self.assertEqual(actual[self.file.file_entry_id], self.root.resolve() / "기체/p7/package.info")
        self.assertFalse(actual[self.file.file_entry_id].exists())

    def test_explicit_mode_does_not_guess_from_existing_filename(self):
        (self.root / "package.info").write_text("unrelated", encoding="utf-8")
        self.assert_code("WORK_PATH_MAPPING_REQUIRED", lambda: resolve_target_paths(self.target, self.root))

    def test_logical_mode_joins_the_entire_declared_tree(self):
        actual = resolve_target_paths(self.target, self.root, path_mode="logical")
        self.assertEqual(actual[self.file.file_entry_id], self.root.resolve() / "input/package.info")

    def test_database_hint_and_explicit_override(self):
        file = replace(self.file, work_relative_path="prepared/p7/package.info")
        target = replace(self.target, files=(file,))
        actual = resolve_target_paths(target, self.root, path_mode="logical")
        self.assertEqual(actual[file.file_entry_id], self.root.resolve() / "prepared/p7/package.info")
        actual = resolve_target_paths(target, self.root, {file.file_entry_id: Path("override.info")})
        self.assertEqual(actual[file.file_entry_id], self.root.resolve() / "override.info")

    def test_empty_database_hint_is_not_silently_replaced_by_logical_path(self):
        target = replace(self.target, files=(replace(self.file, work_relative_path=""),))
        self.assert_code("WORK_PATH_UNSAFE", lambda: resolve_target_paths(target, self.root, path_mode="logical"))

    def test_traversal_host_paths_uri_and_ads_are_rejected(self):
        invalid = ("../secret", "a/../../secret", r"a\..\secret", "/secret", r"\secret",
                   r"C:\secret", "C:secret", r"\\server\share\file", "file:///secret",
                   "a:stream", "a\x00b", "./file", "folder/.", "NUL", "folder/COM1.txt", "file.", "file ")
        for value in invalid:
            with self.subTest(value=value):
                self.assert_code("WORK_PATH_UNSAFE", lambda value=value: resolve_target_paths(
                    self.target, self.root, {self.file.file_entry_id: value}))

    def test_bad_mapping_keys_and_values_are_structured_errors(self):
        for mapping in ({uuid4(): "file"}, {str(self.file.file_entry_id): "file"}, []):
            with self.subTest(mapping=mapping):
                self.assert_code("WORK_PATH_MAPPING_INVALID", lambda mapping=mapping: resolve_target_paths(
                    self.target, self.root, mapping))
        self.assert_code("WORK_PATH_MAPPING_INVALID", lambda: resolve_target_paths(
            self.target, self.root, {self.file.file_entry_id: None}))

    def test_unknown_mode_and_missing_directory_are_rejected(self):
        self.assert_code("WORK_PATH_MAPPING_INVALID", lambda: resolve_target_paths(self.target, self.root, path_mode="auto"))
        self.assert_code("WORK_PATH_MAPPING_INVALID", lambda: resolve_target_paths(self.target, self.root, path_mode=[]))
        self.assert_code("WORK_DIRECTORY_INVALID", lambda: resolve_target_paths(
            self.target, self.root / "missing", {self.file.file_entry_id: "input"}))

    def test_distinct_ids_cannot_alias_the_same_casefolded_path(self):
        other = replace(self.file, file_entry_id=uuid4())
        target = replace(self.target, files=(self.file, other))
        self.assert_code("WORK_PATH_COLLISION", lambda: resolve_target_paths(target, self.root, {
            self.file.file_entry_id: "Folder/Sample.json", other.file_entry_id: "folder/sample.JSON"}))

    def test_same_id_with_multiple_roles_is_allowed(self):
        target = replace(self.target, files=(self.file, replace(self.file, file_role="sidecar")))
        actual = resolve_target_paths(target, self.root, {self.file.file_entry_id: "input"})
        self.assertEqual(actual, {self.file.file_entry_id: self.root.resolve() / "input"})

    def test_logical_mode_does_not_strip_unc_or_drive_roots(self):
        for path in ("//server/share", r"\\server\share", "C:/input"):
            target = replace(self.target, files=(replace(self.file, logical_path=path),))
            with self.subTest(path=path):
                self.assert_code("WORK_PATH_UNSAFE", lambda: resolve_target_paths(target, self.root, path_mode="logical"))

    def test_symlink_ancestor_and_linked_root_are_rejected(self):
        outside = Path(self.temp.name) / "outside"
        outside.mkdir()
        link = self.root / "link"
        try:
            link.symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("This account cannot create directory symlinks")
        self.assert_code("WORK_PATH_UNSAFE", lambda: resolve_target_paths(
            self.target, self.root, {self.file.file_entry_id: "link/file"}))
        self.assert_code("WORK_PATH_UNSAFE", lambda: resolve_target_paths(
            self.target, link, {self.file.file_entry_id: "file"}))


if __name__ == "__main__":
    unittest.main()
