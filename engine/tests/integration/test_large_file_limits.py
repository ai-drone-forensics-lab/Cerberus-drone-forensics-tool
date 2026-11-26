"""Stream file hashes while keeping document allocation limits separate."""

from contextlib import redirect_stderr
from dataclasses import replace
import hashlib
import io
import os
from pathlib import Path
import struct
import tempfile
import unittest
from uuid import uuid4

from cerberus_engine.__main__ import main
from cerberus_engine.parsing.errors import ParserError
from cerberus_engine.parsing.models import ParsingTarget, TargetFile
from cerberus_engine.parsing.readers.source import ReaderSource
from cerberus_engine.parsing.runner import ParserRunner
from cerberus_engine.plugin_runtime import PluginRegistry
from cerberus_engine.plugin_runtime.contracts import ExtractionDefinition, PluginSpec


class LargeFileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temporary.cleanup)
        cls.path = Path(cls.temporary.name) / "large.mp4"
        cls.length = 512 * 1024 * 1024 + 16
        with cls.path.open("wb") as output:
            if os.name == "nt":
                import ctypes
                from ctypes import wintypes
                import msvcrt
                kernel = ctypes.WinDLL("kernel32", use_last_error=True)
                control = kernel.DeviceIoControl
                control.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID,
                                    wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                    ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID)
                control.restype = wintypes.BOOL
                returned = wintypes.DWORD()
                control(msvcrt.get_osfhandle(output.fileno()), 0x900C4,
                        None, 0, None, 0, ctypes.byref(returned), None)
            output.write(struct.pack(">I4sQ", 1, b"mdat", cls.length))
            if os.name == "nt":
                output.flush()
                handle = msvcrt.get_osfhandle(output.fileno())
                kernel.SetFilePointerEx.argtypes = (wintypes.HANDLE, ctypes.c_longlong,
                                                   ctypes.POINTER(ctypes.c_longlong), wintypes.DWORD)
                kernel.SetEndOfFile.argtypes = (wintypes.HANDLE,)
                if (not kernel.SetFilePointerEx(handle, cls.length, None, 0)
                        or not kernel.SetEndOfFile(handle)):
                    raise ctypes.WinError(ctypes.get_last_error())
            else:
                output.truncate(cls.length)
        with cls.path.open("rb") as source:
            cls.digest = hashlib.file_digest(source, "sha256").hexdigest()

    def setUp(self):
        self.registry = PluginRegistry()
        self.registry.register(PluginSpec(
            "synthetic.media", "1", "synthetic.media.aircraft.mp4", "1", "1",
            "cerberus-parsed-record-draft-v1",
            (ExtractionDefinition("primary", "isobmff-v1", "media_box"),),
        ))
        self.file = TargetFile(uuid4(), uuid4(), "/large.mp4", "primary", True,
                               self.path, self.digest, self.digest, size_bytes=self.length)
        self.target = ParsingTarget(uuid4(), uuid4(), "synthetic.media.aircraft.mp4",
                                    "1", "READY", (self.file,))

    def test_range_reader_accepts_large_file_and_checks_its_hash(self):
        result = ParserRunner(self.registry).run(self.target)
        self.assertEqual(result.status, "SUCCEEDED")
        self.assertEqual(len(result.records), 1)
        self.assertEqual(result.records[0].locator["byte_length"], self.length)
        bad = replace(self.file, sha256="0" * 64, content_hash_snapshot="0" * 64)
        with self.assertRaises(ParserError) as caught:
            ParserRunner(self.registry).run(replace(self.target, files=(bad,)))
        self.assertEqual(caught.exception.diagnostic.code, "INPUT_HASH_MISMATCH")

    def test_explicit_file_limit_rejects_large_file(self):
        with self.assertRaises(ParserError) as caught:
            ParserRunner(self.registry, max_file_bytes=512 * 1024 * 1024).run(self.target)
        self.assertEqual(caught.exception.diagnostic.code, "INPUT_SIZE_LIMIT")

    def test_document_memory_limit_still_applies(self):
        source = ReaderSource(self.path, max_document_bytes=128)
        with self.assertRaises(ParserError) as caught:
            source.read_document()
        self.assertEqual(caught.exception.diagnostic.code, "INPUT_DOCUMENT_LIMIT")

    def test_invalid_file_limits_are_rejected(self):
        for value in (0, -1, True, 1.5):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    ParserRunner(self.registry, max_file_bytes=value)
                with self.assertRaises(ValueError):
                    ReaderSource(self.path, max_file_bytes=value)
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
            main(["--list-plugins", "--max-file-bytes", "0"])
        self.assertEqual(caught.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
