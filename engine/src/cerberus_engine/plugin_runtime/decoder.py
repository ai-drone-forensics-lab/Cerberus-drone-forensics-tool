"""Read-only decoder inputs; format layouts remain in external plugins."""

from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from types import MappingProxyType
from uuid import UUID

from cerberus_engine.parsing.errors import fail, freeze


@dataclass(frozen=True, slots=True)
class DecoderContext:
    target_id: UUID
    case_id: UUID
    input_source_id: UUID
    file_ref: UUID
    file_role: str
    logical_path: str
    profile_key: str
    profile_version: str
    locator_space: str
    provenance: Mapping = field(default_factory=dict)
    configuration: Mapping = field(default_factory=dict)
    read_options: Mapping = field(default_factory=dict)
    source_size: int | None = field(default=None, kw_only=True)

    def __post_init__(self):
        if self.source_size is not None and (type(self.source_size) is not int or self.source_size < 0):
            raise ValueError("A decoder source size must be a nonnegative integer")
        object.__setattr__(self, "provenance", freeze(self.provenance))
        object.__setattr__(self, "configuration", freeze(self.configuration))
        object.__setattr__(self, "read_options", freeze(self.read_options))


class BinaryCursor:
    """Bounded reads without exposing a writable file or DB connection."""

    def __init__(self, stream, size, limit, check_cancel):
        self._stream, self._size, self._limit, self._check = stream, size, limit, check_cancel

    @property
    def size(self):
        return self._size

    def tell(self):
        return self._stream.tell()

    def seek(self, offset):
        self._check()
        if type(offset) is not int or not 0 <= offset <= self._size:
            raise fail("PARSE_RANGE_INVALID", "The decoder seek is outside its input.", "plugin_runtime.decoder")
        self._stream.seek(offset)

    def read(self, length):
        self._check()
        if type(length) is not int or not 0 <= length <= self._limit:
            raise fail("PARSE_RANGE_INVALID", "The decoder read exceeds its configured range.", "plugin_runtime.decoder")
        return self._stream.read(min(length, self._size - self.tell()))

    def read_exact(self, length):
        start = self.tell()
        value = self.read(length)
        if len(value) != length:
            raise fail("PARSE_TRUNCATED_RECORD", "The decoder range is incomplete.", "plugin_runtime.decoder",
                       locator={"kind": "binary", "byte_offset": start, "byte_length": len(value)})
        return value


class LinkMetadataSource:
    """No content stream exists for a registered symbolic link."""

    size = None

    def __init__(self, check_cancel):
        self.check_cancel = check_cancel

    def open_binary(self):
        self.check_cancel()
        raise fail("INPUT_METADATA_ONLY", "Link metadata has no content bytes.", "plugin_runtime.decoder")


class DecoderInput:
    def __init__(self, source, context, companions=None):
        self._source = source
        self.context = context
        self._companions = MappingProxyType(dict(companions or {}))

    def companion(self, name):
        """Expose only the explicitly registered, verified companion inputs."""
        if not isinstance(name, str) or name not in self._companions:
            raise fail("INPUT_COMPANION_NOT_FOUND", "The verified companion is not available.",
                       "plugin_runtime.decoder", details={"companion": name if isinstance(name, str) else None})
        return self._companions[name]

    def read_document(self):
        return self._source.read_document()

    @property
    def size(self):
        return self._source.size

    def check_cancel(self):
        self._source.check_cancel()

    @contextmanager
    def open(self):
        with self._source.open_binary() as stream:
            yield BinaryCursor(stream, self.size, self._source.max_document_bytes, self.check_cancel)

    def read_range(self, offset, length):
        with self.open() as cursor:
            cursor.seek(offset)
            return cursor.read_exact(length)


class DecoderReader:
    reader_version = "bounded-plugin-decoder-v1"

    def read_source(self, source, options):
        raise fail("PLUGIN_DECODER_REQUIRED", "A file decoder must be supplied by the plugin.", "plugin_runtime.decoder")
