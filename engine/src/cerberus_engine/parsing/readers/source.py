"""Path-based inputs shared by streaming readers."""

from collections.abc import Callable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
import hashlib
import io
import os
from pathlib import Path
import stat
from types import MappingProxyType
from uuid import UUID

from cerberus_engine.parsing.errors import Diagnostic, ParserError, fail


def no_cancel():
    pass


@dataclass(frozen=True, slots=True)
class ReaderSource:
    path: Path
    check_cancel: Callable = no_cancel
    companions: Mapping[str, Path] = field(default_factory=dict)
    companion_refs: Mapping[str, str] = field(default_factory=dict)
    max_document_bytes: int = 8 * 1024 * 1024
    max_file_bytes: int | None = None
    expected_hash: str | None = None
    companion_hashes: Mapping[str, str] = field(default_factory=dict)
    companion_states: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self):
        if self.max_file_bytes is not None and (type(self.max_file_bytes) is not int or self.max_file_bytes <= 0):
            raise ValueError("The file limit must be a positive integer or None")
        object.__setattr__(self, "path", Path(self.path))
        for name in ("companions", "companion_refs", "companion_hashes", "companion_states"):
            object.__setattr__(self, name, MappingProxyType(dict(getattr(self, name))))

    @property
    def size(self):
        return self.path.stat().st_size

    def _validate(self, path):
        self.check_cancel()
        if any(part.is_symlink() or getattr(part, "is_junction", lambda: False)()
               for part in (path, *path.parents)):
            raise fail("INPUT_UNSAFE_PATH", "Linked work paths are not supported.", "parser.readers.source")
        info = path.stat()
        if not stat.S_ISREG(info.st_mode):
            raise fail("INPUT_READ_FAILED", "The work path is not a regular file.", "parser.readers.source")
        if self.max_file_bytes is not None and info.st_size > self.max_file_bytes:
            raise fail("INPUT_SIZE_LIMIT", "The work file exceeds the configured limit.", "parser.readers.source")

    @contextmanager
    def _open_path(self, path):
        self._validate(path)
        before = path.stat()
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(descriptor, "rb") as stream:
            opened = os.fstat(stream.fileno())
            self._validate(path)
            current = path.stat()
            if (not stat.S_ISREG(opened.st_mode)
                    or (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino)
                    or (opened.st_dev, opened.st_ino) != (current.st_dev, current.st_ino)):
                raise fail("INPUT_IDENTITY_CHANGED", "The work file changed while opening.", "parser.readers.source")
            witness = os.dup(stream.fileno())
            try:
                yield stream
                after = os.fstat(witness)
                if (opened.st_size, opened.st_mtime_ns, opened.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                    raise fail("INPUT_IDENTITY_CHANGED", "The opened file changed while reading.", "parser.readers.source")
            finally:
                os.close(witness)

    @contextmanager
    def open_binary(self):
        with self._open_path(self.path) as stream:
            yield stream

    @contextmanager
    def open_text(self, encoding="utf-8", newline=None):
        with self.open_binary() as stream:
            text = io.TextIOWrapper(stream, encoding=encoding, errors="strict", newline=newline)
            try:
                yield text
            finally:
                if not text.closed:
                    text.detach()

    def read_document(self):
        with self.open_binary() as stream:
            chunks = []
            length = 0
            while chunk := stream.read(64 * 1024):
                self.check_cancel()
                length += len(chunk)
                if length > self.max_document_bytes:
                    raise fail("INPUT_DOCUMENT_LIMIT", "The document exceeds the configured memory limit.", "parser.readers.source")
                chunks.append(chunk)
            return b"".join(chunks)

    def copy_to(self, destination, role=None, max_bytes=None):
        try:
            return self._copy_to(destination, role, max_bytes)
        except Exception as error:
            if role is None:
                raise
            reference = None
            if self.companion_refs.get(role):
                try:
                    reference = UUID(self.companion_refs[role])
                except ValueError:
                    pass
            diagnostic = error.diagnostic if isinstance(error, ParserError) else Diagnostic(
                "INPUT_READ_FAILED", "A companion could not be copied.", "parser.readers.source")
            diagnostic = replace(diagnostic, file_ref=reference,
                                 details={**diagnostic.details, "companion_role": role})
            raise ParserError(diagnostic) from error

    def _copy_to(self, destination, role=None, max_bytes=None):
        path = self.path if role is None else Path(self.companions[role])
        expected = self.expected_hash if role is None else self.companion_hashes.get(role)
        self._validate(path)
        digest = hashlib.sha256()
        length = 0
        with self._open_path(path) as source, Path(destination).open("xb") as output:
            while chunk := source.read(64 * 1024):
                self.check_cancel()
                length += len(chunk)
                if self.max_file_bytes is not None and length > self.max_file_bytes:
                    raise fail("INPUT_SIZE_LIMIT", "The work file exceeds the configured limit.", "parser.readers.source")
                if max_bytes is not None and length > max_bytes:
                    raise fail("INPUT_COPY_LIMIT", "The verified copy exceeds its byte budget.", "parser.readers.source")
                digest.update(chunk)
                output.write(chunk)
        if expected is not None and digest.hexdigest() != expected.lower():
            raise fail("INPUT_HASH_MISMATCH", "The reader copy does not match the registered hash.", "parser.readers.source")
        return length
