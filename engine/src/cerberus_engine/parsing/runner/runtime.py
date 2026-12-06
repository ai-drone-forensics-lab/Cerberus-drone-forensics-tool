"""Profile dispatch and provisional, bounded-memory record streaming."""

from dataclasses import replace
from collections.abc import Mapping
import hashlib
import json
from pathlib import Path
import re
import shutil
from uuid import UUID, uuid4

from cerberus_engine.parsing.errors import Diagnostic, ParserError, fail, thaw
from cerberus_engine.parsing.models import validate_link_metadata, ParseExecution, ParsedField, ParsedRecord, ReadRecord, RunResult
from cerberus_engine.parsing.readers import default_readers
from cerberus_engine.parsing.readers.source import ReaderSource
from cerberus_engine.parsing.readers.embedded import expand_record
from cerberus_engine.plugin_runtime.decoder import DecoderContext, DecoderInput, LinkMetadataSource
from cerberus_engine.plugin_runtime.naming import valid_record_kind
from cerberus_engine.workspaces.parse_owner import snapshot_directory as _snapshot_directory


def _companion_role_matches(actual, declared):
    if actual == declared:
        return True
    return (isinstance(actual, str) and isinstance(declared, str)
            and declared.casefold() in {"wal", "shm"} and actual.casefold() == declared.casefold())


def _companion_role_matches(actual, declared):
    if actual == declared:
        return True
    return (isinstance(actual, str) and isinstance(declared, str)
            and declared.casefold() in {"wal", "shm"} and actual.casefold() == declared.casefold())


def _records_from_output(output):
    if output is None:
        return
    if isinstance(output, ReadRecord):
        yield output
        return
    try:
        iterator = iter(output)
    except TypeError:
        raise fail("PLUGIN_INVALID_OUTPUT", "A decoder must return records or an iterator.") from None
    try:
        for record in iterator:
            if not isinstance(record, ReadRecord):
                raise fail("PLUGIN_INVALID_OUTPUT", "A decoder returned a non-record value.")
            yield record
    finally:
        if hasattr(iterator, "close"):
            iterator.close()


class ParseStream:
    """Close on early termination; check result before downstream commit."""

    def __init__(self, iterator, state):
        self._iterator = iterator
        self._state = state

    @property
    def result(self):
        return self._state.get("result")

    def __iter__(self):
        return self

    def __next__(self):
        return next(self._iterator)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def close(self):
        self._iterator.close()

    def abort(self, error):
        try:
            self._iterator.throw(error)
        except StopIteration:
            pass


class ParserRunner:
    def __init__(self, registry, readers=None, max_file_bytes=None,
                 max_document_bytes=8 * 1024 * 1024, max_records=1_000_000,
                 max_retained_records=10_000, max_retained_bytes=32 * 1024 * 1024,
                 max_snapshot_bytes=32 * 1024**3, snapshot_reserve_bytes=256 * 1024**2):
        self.max_snapshot_bytes = max_snapshot_bytes
        self.snapshot_reserve_bytes = snapshot_reserve_bytes
        if type(max_snapshot_bytes) is not int or max_snapshot_bytes <= 0 or type(snapshot_reserve_bytes) is not int or snapshot_reserve_bytes < 0:
            raise ValueError("Snapshot budgets must be nonnegative integers with a positive size limit")
        self.registry = registry
        self.readers = dict(default_readers() if readers is None else readers)
        self.max_file_bytes = max_file_bytes
        self.max_document_bytes = max_document_bytes
        self.max_records = max_records
        self.max_retained_records = max_retained_records
        self.max_retained_bytes = max_retained_bytes
        if (max_file_bytes is not None and (type(max_file_bytes) is not int or max_file_bytes <= 0)):
            raise ValueError("The file limit must be a positive integer or None")
        if min(max_document_bytes, max_records, max_retained_records, max_retained_bytes) <= 0:
            raise ValueError("Parser limits must be positive")

    def configuration_hash(self, plugin):
        reader_versions = {item.reader_id: getattr(self.readers.get(item.reader_id), "reader_version", "unavailable")
                           for item in plugin.extractions}
        config = {"plugin": plugin.plugin_id, "version": plugin.plugin_version,
                  "ruleset": plugin.parser_ruleset_version, "contract": plugin.output_contract_version,
                  "max_file_bytes": self.max_file_bytes, "max_document_bytes": self.max_document_bytes,
                  "max_records": self.max_records, "reader_versions": reader_versions,
                  "definitions": [{"file_role": item.file_role, "reader": item.reader_id,
                                   "record_kind": item.record_kind, "options": thaw(item.options),
                                   "context": thaw(item.context),
                                   "decoder_mode": ("file" if item.file_decoder else "context" if item.decoder_with_context else "record" if item.decoder else "none")}
                                  for item in plugin.extractions]}
        return hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()


    def _source(self, file, check_cancel, **kwargs):
        if file.path is None:
            raise fail("INPUT_NOT_FOUND", "No work path was supplied for the file.")
        return ReaderSource(Path(file.path), check_cancel,
                            max_file_bytes=self.max_file_bytes,
                            max_document_bytes=self.max_document_bytes,
                            expected_hash=file.content_hash_snapshot or file.sha256, **kwargs)

    def _verify_file(self, file, check_cancel):
        if file.entry_type == "symlink":
            check_cancel()
            validate_link_metadata(file)
            return None
        source = self._source(file, check_cancel)
        digest = hashlib.sha256()
        length = 0
        with source.open_binary() as stream:
            if file.is_required and not file.content_hash_snapshot:
                raise fail("INPUT_HASH_REQUIRED", "A required file needs its target hash snapshot.")
            expected = file.content_hash_snapshot or file.sha256
            if not expected:
                raise fail("INPUT_HASH_REQUIRED", "A content hash is required for parser execution.")
            if any(value is not None and (not isinstance(value, str) or
                       re.fullmatch(r"[0-9a-fA-F]{64}", value) is None)
                   for value in (file.sha256, file.content_hash_snapshot)):
                raise fail("INPUT_HASH_INVALID", "Registered content hashes must be SHA-256 hex strings.")
            if file.sha256 and file.content_hash_snapshot and file.sha256.lower() != file.content_hash_snapshot.lower():
                raise fail("INPUT_HASH_MISMATCH", "Registered file hashes disagree.")
            while chunk := stream.read(64 * 1024):
                check_cancel()
                length += len(chunk)
                if self.max_file_bytes is not None and length > self.max_file_bytes:
                    raise fail("INPUT_SIZE_LIMIT", "The work file exceeds the configured limit.")
                digest.update(chunk)
        if digest.hexdigest() != expected.lower():
            raise fail("INPUT_HASH_MISMATCH", "The work file does not match its registered hash.")
        if file.size_bytes is not None and (type(file.size_bytes) is not int or file.size_bytes != length):
            raise fail("INPUT_SIZE_MISMATCH", "The work file does not match its registered size.")
        return length

    def _preflight(self, target, check_cancel):
        """Reject unprepared inputs before allocating a parsing attempt."""
        check_cancel()
        if target.status != "READY" or not target.files:
            raise fail("INPUT_TARGET_INVALID", "A ready target with file members is required.")
        identities = [(item.file_entry_id, item.file_role) for item in target.files]
        if len(identities) != len(set(identities)):
            raise fail("INPUT_TARGET_INVALID", "Duplicate target file roles are not allowed.")
        plugin = self.registry.resolve(target.profile_key, target.profile_version)
        for definition in plugin.extractions:
            if definition.reader_id not in self.readers:
                raise fail("READER_NOT_FOUND", "The requested reader is not registered.")
            if type(definition.options.get("fail_on_field_errors", False)) is not bool:
                raise fail("READER_INVALID_OPTIONS", "The field-error policy must be a boolean.")
            required = definition.options.get("required_companions", ())
            companions = definition.options.get("companions", {})
            if (not isinstance(companions, Mapping) or any(not isinstance(name, str) or not name
                    or not isinstance(role, str) or not role for name, role in companions.items())):
                raise fail("READER_INVALID_OPTIONS", "Companions require named string roles.")
            if (not isinstance(required, (list, tuple))
                    or any(not isinstance(name, str) or name not in companions for name in required)):
                raise fail("READER_INVALID_OPTIONS", "Required companion names must refer to declared companion roles.")
        available, diagnostics = {}, []
        for file in target.files:
            try:
                available[file.file_entry_id] = self._verify_file(file, check_cancel)
            except Exception as error:
                diagnostic = self._file_error(error, file)
                if not file.is_required and diagnostic.code == "INPUT_NOT_FOUND":
                    diagnostics.append(replace(diagnostic, severity="warning"))
                else:
                    raise ParserError(diagnostic) from error
        links = [file for file in target.files if file.entry_type == "symlink"]
        if links and (target.data_format != "symlink" or len(target.files) != 1
                      or links[0].file_role != "primary" or not links[0].is_required):
            raise fail("INPUT_LINK_METADATA_INVALID", "A symlink target must contain one required primary link.")
        handled = set()
        for definition in plugin.extractions:
            for file in target.files:
                if file.file_role != definition.file_role or file.file_entry_id not in available:
                    continue
                if file.entry_type == "symlink" and (definition.file_decoder is None or definition.options.get("companions")):
                    raise fail("PLUGIN_METADATA_DECODER_REQUIRED", "Link metadata requires a file decoder without companions.",
                               file_ref=file.file_entry_id)
                handled.add((file.file_entry_id, file.file_role))
                for name, role in definition.options.get("companions", {}).items():
                    candidates = [item for item in target.files if _companion_role_matches(item.file_role, role)]
                    if len(candidates) > 1:
                        raise fail("INPUT_TARGET_INVALID", "A companion role is ambiguous.",
                                   file_ref=file.file_entry_id, details={"companion_role": name})
                    if candidates:
                        item = candidates[0]
                        if item.input_source_id != file.input_source_id:
                            raise fail("INPUT_TARGET_INVALID", "A companion belongs to a different input.",
                                       file_ref=item.file_entry_id, details={"companion_role": name})
                        if item.file_entry_id in available:
                            handled.add((item.file_entry_id, item.file_role))
                    if name in definition.options.get("required_companions", ()) and (
                            not candidates or candidates[0].file_entry_id not in available):
                        raise fail("INPUT_NOT_FOUND", "A required companion is not available.",
                                   file_ref=file.file_entry_id, details={"companion_role": name})
        if any(file.is_required and (file.file_entry_id, file.file_role) not in handled
               for file in target.files):
            raise fail("PLUGIN_UNHANDLED_FILE", "A required file has no extraction or companion definition.")
        check_cancel()
        return plugin, available, diagnostics

    @staticmethod
    def _validate(raw, data_length):
        if not isinstance(raw, ReadRecord) or type(raw.source_sequence) is not int or raw.source_sequence < 0:
            raise fail("PLUGIN_INVALID_OUTPUT", "The decoder returned an invalid record.")
        if raw.record_kind is not None and not valid_record_kind(raw.record_kind):
            raise fail("PLUGIN_INVALID_OUTPUT", "The decoder returned an invalid record kind.")
        if not isinstance(raw.locator, Mapping) or not isinstance(raw.context, Mapping):
            raise fail("PLUGIN_INVALID_OUTPUT", "Record context and locator must be mappings.")
        locator = raw.locator
        kind = locator.get("kind", "byte_range")
        physical = "byte_offset" in locator or "byte_length" in locator
        if data_length is None:
            if physical or kind != "metadata" or locator.get("key", locator.get("field")) != "link_target":
                raise fail("PLUGIN_INVALID_OUTPUT", "Link records need a link_target metadata locator.")
        elif kind == "metadata":
            raise fail("PLUGIN_INVALID_OUTPUT", "Content files cannot use metadata-only locators.")
        elif physical:
            start, length = locator.get("byte_offset"), locator.get("byte_length")
            if (type(start) is not int or type(length) is not int or start < 0 or
                    length < 0 or start + length > data_length):
                raise fail("PLUGIN_INVALID_OUTPUT", "The record locator is outside the source file.")
        elif kind in {"json", "jsonl", "plist", "xml", "yaml", "msgpack"}:
            if not any(key in locator for key in ("path", "pointer", "json_pointer")):
                raise fail("PLUGIN_INVALID_OUTPUT", "A structured record needs an object path.")
        elif kind == "sqlite":
            if (not any(locator.get(key) for key in ("table", "query_sha256", "query_hash")) or
                    not any(key in locator for key in ("row_identity", "rowid", "primary_key", "row_index"))):
                raise fail("PLUGIN_INVALID_OUTPUT", "A database record needs table and row identity.")
        elif kind == "csv":
            if not any(key in locator for key in ("record_index", "row_index", "line_start", "line_number")):
                raise fail("PLUGIN_INVALID_OUTPUT", "A CSV record needs a record or line position.")
        elif kind == "ulog":
            if not locator.get("dataset") or type(locator.get("row_index")) is not int:
                raise fail("PLUGIN_INVALID_OUTPUT", "A ULog sample needs a dataset and row position.")
        elif kind == "exif":
            if not any(key in locator for key in ("ifd", "path", "tag_id")):
                raise fail("PLUGIN_INVALID_OUTPUT", "EXIF records need an IFD or tag location.")
        else:
            raise fail("PLUGIN_INVALID_OUTPUT", "The record has no supported source locator.")
        if raw.element_index is not None and (type(raw.element_index) is not int or raw.element_index < 0):
            raise fail("PLUGIN_INVALID_OUTPUT", "Array positions must be nonnegative integers.")
        if any(key is not None and (not isinstance(key, str) or not key) for key in (raw.record_key, raw.parent_key)):
            raise fail("PLUGIN_INVALID_OUTPUT", "Decoder record keys must be nonempty strings.")
        seen = set()
        ids = set()
        for item in raw.fields:
            if not isinstance(item, ParsedField):
                raise fail("PLUGIN_INVALID_OUTPUT", "The decoder returned an invalid field.")
            try:
                item.validate()
            except (TypeError, ValueError) as error:
                raise fail("PLUGIN_INVALID_OUTPUT", "The decoder returned an invalid field contract.") from error
            key = (item.field_path, item.occurrence)
            if key in seen or item.field_id in ids:
                raise fail("PLUGIN_INVALID_OUTPUT", "Field identities must be unique within a record.")
            seen.add(key)
            ids.add(item.field_id)
            if data_length is None and ("byte_offset" in item.locator or "byte_length" in item.locator
                    or item.locator.get("kind") != "metadata"
                    or item.locator.get("key", item.locator.get("field")) != "link_target"):
                raise fail("PLUGIN_INVALID_OUTPUT", "Link fields cannot claim byte positions.")
            if item.value_state == "absent":
                continue
            if "byte_offset" in item.locator or "byte_length" in item.locator:
                start, length = item.locator.get("byte_offset"), item.locator.get("byte_length")
                lower = locator["byte_offset"] if physical else 0
                upper = lower + locator["byte_length"] if physical else data_length
                if (type(start) is not int or type(length) is not int or start < lower or
                        length < 0 or start + length > upper):
                    raise fail("PLUGIN_INVALID_OUTPUT", "A field locator is outside the source record.")
            elif not item.locator:
                raise fail("PLUGIN_INVALID_OUTPUT", "A present field needs a source locator.")

    @staticmethod
    def _file_error(error, file):
        if isinstance(error, ParserError):
            return replace(error.diagnostic, file_ref=error.diagnostic.file_ref or file.file_entry_id)
        code = ("PLUGIN_INVALID_OUTPUT" if isinstance(error, (TypeError, ValueError, AttributeError)) else "INPUT_NOT_FOUND" if isinstance(error, FileNotFoundError) else
                "INPUT_ACCESS_DENIED" if isinstance(error, PermissionError) else
                "INPUT_READ_FAILED" if isinstance(error, OSError) else "INTERNAL_UNEXPECTED")
        return Diagnostic(code, "The selected file could not be processed.",
                          "parser.runner.file", file_ref=file.file_entry_id)

    def stream(self, target, store=None, cancel=None):
        state = {}
        return ParseStream(self._execute(target, store, cancel, state), state)

    def run(self, target, store=None, cancel=None):
        records = []
        retained_bytes = 0
        with self.stream(target, store, cancel) as stream:
            for record in stream:
                retained_bytes += len(json.dumps(record.to_dict(), ensure_ascii=False).encode("utf-8"))
                if len(records) >= self.max_retained_records or retained_bytes > self.max_retained_bytes:
                    stream.abort(fail("PARSE_RESULT_LIMIT", "Use the streaming API for larger result sets.", scope="run"))
                    break
                records.append(record)
        return replace(stream.result, records=tuple(records) if stream.result.status == "SUCCEEDED" else ())

    def _execute(self, target, store, cancel, state):
        if target.files and all(file.entry_type == "symlink" for file in target.files):
            yield from self._execute_verified(target, store, cancel, state, target)
            return
        with _snapshot_directory(target.case_id) as scratch:
            current_file = None
            try:
                _, available, _ = self._preflight(target, lambda: self._check_cancel(cancel))
                total = sum(size for size in available.values() if size is not None)
                if total > self.max_snapshot_bytes or shutil.disk_usage(scratch).free < total + self.snapshot_reserve_bytes:
                    raise fail("INPUT_SNAPSHOT_LIMIT", "Verified input snapshots exceed the disk budget.")
                paths = {}
                files = []
                for file in target.files:
                    current_file = file
                    if file.file_entry_id in available and file.entry_type != "symlink":
                        if file.file_entry_id not in paths:
                            path = Path(scratch) / (file.file_entry_id.hex + Path(file.path).suffix)
                            self._source(file, lambda: self._check_cancel(cancel)).copy_to(path, max_bytes=available[file.file_entry_id])
                            path.chmod(0o400)
                            paths[file.file_entry_id] = path
                        file = replace(file, path=paths[file.file_entry_id])
                    files.append(file)
            except Exception as error:
                if isinstance(error, ParserError):
                    diagnostic = error.diagnostic
                elif current_file is not None:
                    diagnostic = self._file_error(error, current_file)
                else:
                    diagnostic = Diagnostic("INPUT_READ_FAILED", "Verified snapshots could not be prepared.", "parser.runner")
                if store is not None and not diagnostic.code.startswith("STORE_"):
                    store.record_preflight_failure(target.target_id, diagnostic, case_id=target.case_id)
                raise ParserError(diagnostic) from error
            yield from self._execute_verified(replace(target, files=tuple(files)), store, cancel, state, target)

    @staticmethod
    def _check_cancel(cancel):
        if cancel is not None and cancel.is_set():
            raise fail("PARSE_CANCELLED", "Parser execution was cancelled.", scope="run")

    def _execute_verified(self, target, store, cancel, state, original_target):
        def check_cancel():
            if cancel is not None and cancel.is_set():
                raise fail("PARSE_CANCELLED", "Parser execution was cancelled.", scope="run")

        try:
            plugin, available, diagnostics = self._preflight(target, check_cancel)
        except ParserError as error:
            if store is not None and not error.diagnostic.code.startswith("STORE_"):
                store.record_preflight_failure(target.target_id, error.diagnostic, case_id=target.case_id)
            raise
        reader_versions = {item.reader_id: getattr(self.readers.get(item.reader_id), "reader_version", "unavailable")
                           for item in plugin.extractions}
        execution = ParseExecution(
            profile_id=target.profile_key, profile_revision=target.profile_version,
            plugin_id=plugin.plugin_id, plugin_version=plugin.plugin_version,
            parser_ruleset_version=plugin.parser_ruleset_version,
            output_contract_version=plugin.output_contract_version,
            manufacturer=target.manufacturer, model=target.device_model, reader_versions=reader_versions,
        )
        config_hash = self.configuration_hash(plugin)
        run_id = store.start_run(target, plugin, config_hash, reader_versions=reader_versions) if store else uuid4()
        produced = 0
        status = "SUCCEEDED"
        strict_field_error = None
        started_files = set()
        last_emitted = None

        try:
            check_cancel()
            handled = set()
            for definition in plugin.extractions:
                if definition.reader_id not in self.readers:
                    raise fail("READER_NOT_FOUND", "The requested reader is not registered.")
                reader = self.readers[definition.reader_id]
                for file in target.files:
                    if file.file_role != definition.file_role or file.file_entry_id not in available:
                        continue
                    companions, refs, hashes, states, decoder_companions = {}, {}, {}, {}, {}
                    for name, role in definition.options.get("companions", {}).items():
                        candidates = [item for item in target.files if _companion_role_matches(item.file_role, role)]
                        if len(candidates) > 1:
                            raise fail("INPUT_TARGET_INVALID", "A companion role is ambiguous.",
                                       file_ref=file.file_entry_id, details={"companion_role": name})
                        states[name] = "not-registered" if not candidates else "registered-but-unavailable"
                        if candidates:
                            item = candidates[0]
                            refs[name] = str(item.file_entry_id)
                            if item.input_source_id != file.input_source_id:
                                raise fail("INPUT_TARGET_INVALID", "A companion belongs to a different input.",
                                           file_ref=item.file_entry_id, details={"companion_role": name})
                            if item.file_entry_id in available and item.entry_type == "symlink":
                                raise fail("INPUT_LINK_METADATA_INVALID", "Link metadata cannot be a byte companion.", file_ref=item.file_entry_id)
                            if item.file_entry_id in available:
                                states[name] = "registered-and-available"
                                companions[name] = Path(item.path)
                                hashes[name] = item.content_hash_snapshot or item.sha256
                                handled.add((item.file_entry_id, item.file_role))
                                child_source = self._source(item, check_cancel)
                                child_context = DecoderContext(
                                    target.target_id, target.case_id, item.input_source_id,
                                    item.file_entry_id, item.file_role, item.logical_path,
                                    target.profile_key, target.profile_version, item.locator_space,
                                    item.provenance, definition.context, read_options=definition.options,
                                    source_size=child_source.size)
                                decoder_companions[name] = DecoderInput(child_source, child_context)
                    source = (LinkMetadataSource(check_cancel) if file.entry_type == "symlink" else
                              self._source(file, check_cancel, companions=companions,
                                           companion_refs=refs, companion_hashes=hashes,
                                           companion_states=states))
                    iterator = None
                    context = DecoderContext(target.target_id, target.case_id, file.input_source_id,
                                             file.file_entry_id, file.file_role, file.logical_path,
                                             target.profile_key, target.profile_version, file.locator_space,
                                             file.provenance, definition.context, read_options=definition.options,
                                             source_size=source.size)
                    emitted_ids = {}
                    reader_execution = replace(execution, reader_id=definition.reader_id,
                                               reader_version=reader_versions[definition.reader_id])
                    try:
                        started_files.add(file.file_entry_id)
                        started_files.update(UUID(refs[name]) for name in companions)
                        base_output = (definition.file_decoder(DecoderInput(source, context, decoder_companions))
                                       if definition.file_decoder else
                                       reader.read_source(source, definition.options)
                                  if hasattr(reader, "read_source") else
                                  reader.read(source.read_document(), definition.options, check_cancel))
                        base_iterator = iter(_records_from_output(base_output))
                        def expanded_output():
                            try:
                                for base_record in base_iterator:
                                    check_cancel()
                                    decoded = (definition.decoder_with_context(base_record, context)
                                               if definition.decoder_with_context else
                                               definition.decoder(base_record) if definition.decoder else base_record)
                                    decoded_iterator = _records_from_output(decoded)
                                    try:
                                        for decoded_record in decoded_iterator:
                                            yield from expand_record(decoded_record, definition.options, check_cancel)
                                    finally:
                                        decoded_iterator.close()
                            finally:
                                if hasattr(base_iterator, "close"):
                                    base_iterator.close()
                        iterator = iter(expanded_output())
                        handled.add((file.file_entry_id, file.file_role))
                        for raw in iterator:
                            check_cancel()
                            self._validate(raw, available[file.file_entry_id])
                            if raw.record_key is not None and raw.record_key in emitted_ids:
                                raise fail("PLUGIN_DUPLICATE_RECORD_KEY", "A decoder emitted a duplicate record key.")
                            if raw.parent_key is not None and raw.parent_key not in emitted_ids:
                                raise fail("PLUGIN_PARENT_NOT_FOUND", "A child must follow its emitted parent record.")
                            fields = []
                            for item in raw.fields:
                                if item.diagnostic:
                                    diagnostic = replace(item.diagnostic, file_ref=file.file_entry_id)
                                    # Record errors fail the attempt; field diagnostics stay on the field.
                                    if diagnostic.severity == "error" and diagnostic.scope in {"record", "target", "run", "system"}:
                                        raise ParserError(diagnostic)
                                    diagnostics.append(diagnostic)
                                    item = replace(item, diagnostic=diagnostic)
                                    if (definition.options.get("fail_on_field_errors", False)
                                            and (diagnostic.severity == "error" or item.value_state == "unreadable")
                                            and strict_field_error is None):
                                        strict_field_error = diagnostic
                                    if len(diagnostics) > 1000:
                                        raise fail("PARSE_DIAGNOSTIC_LIMIT", "Too many diagnostics were produced.", scope="run")
                                fields.append(item)
                            if produced >= self.max_records:
                                raise fail("PARSE_RECORD_LIMIT", "The configured record limit was exceeded.", scope="run")
                            kind = raw.locator.get("kind", "byte_range")
                            schema = raw.locator_schema_version
                            if schema == "byte-line-v1" and kind not in {"byte_range", "text", "srt", "binary", "mmkv"}:
                                schema = kind + "-locator-draft-v1"
                            record = ParsedRecord(
                                parse_run_id=run_id, target_id=target.target_id,
                                input_source_id=file.input_source_id, file_ref=file.file_entry_id,
                                record_kind=raw.record_kind or definition.record_kind, fields=tuple(fields), locator=raw.locator,
                                parser_ruleset_version=plugin.parser_ruleset_version, source_sequence=raw.source_sequence,
                                platform=file.source_platform, file_role=file.file_role,
                                reader_version=reader_versions[definition.reader_id], locator_schema_version=schema,
                                parent_locator=raw.parent_locator, element_index=raw.element_index,
                                context={**definition.context, **raw.context}, provenance=file.provenance,
                                locator_space=file.locator_space,
                                parent_record_id=emitted_ids.get(raw.parent_key),
                                execution=reader_execution)
                            if raw.record_key is not None:
                                emitted_ids[raw.record_key] = record.parsed_record_id
                            produced += 1
                            last_emitted = {"file_ref": str(file.file_entry_id), "locator": raw.locator}
                            yield record
                    except Exception as error:
                        raise ParserError(self._file_error(error, file)) from error
                    finally:
                        if iterator is not None and hasattr(iterator, "close"):
                            iterator.close()
            if any(file.is_required and (file.file_entry_id, file.file_role) not in handled for file in target.files):
                raise fail("PLUGIN_UNHANDLED_FILE", "A required file has no extraction or companion definition.")
            for file in target.files:
                if file.file_entry_id in available:
                    try:
                        self._verify_file(file, check_cancel)
                    except Exception as error:
                        raise ParserError(self._file_error(error, file)) from error
            for original in original_target.files:
                if original.file_entry_id in available:
                    self._verify_file(original, check_cancel)
            check_cancel()
            if strict_field_error is not None:
                raise ParserError(replace(strict_field_error, scope="run"))
        except GeneratorExit:
            status = "CANCELLED"
            diagnostics.append(Diagnostic("PARSE_STREAM_CLOSED", "The consumer stopped before validation finished.",
                                          "parser.runner", scope="run"))
        except ParserError as error:
            diagnostics.append(error.diagnostic)
            status = "CANCELLED" if error.diagnostic.code == "PARSE_CANCELLED" else "FAILED"
        except KeyboardInterrupt:
            diagnostics.append(Diagnostic("PARSE_INTERRUPTED", "Parser execution was interrupted.",
                                          "parser.runner", scope="run"))
            status = "INTERRUPTED"
        except Exception:
            diagnostics.append(Diagnostic("INTERNAL_UNEXPECTED", "Parser execution failed unexpectedly.",
                                          "parser.runner", scope="run"))
            status = "FAILED"
        except BaseException:
            diagnostics.append(Diagnostic("PARSE_INTERRUPTED", "A decoder interrupted parser execution.",
                                          "parser.runner", scope="run"))
            status = "INTERRUPTED"
        finally:
            persistence_confirmed = None
            coverage = {"produced_record_count": produced, "last_emitted": last_emitted,
                        "unstarted_file_refs": [str(item.file_entry_id) for item in target.files
                            if item.file_entry_id in available and item.file_entry_id not in started_files],
                        "unread_record_count": None}
            if status != "SUCCEEDED" and diagnostics:
                diagnostics[-1] = replace(diagnostics[-1], details={**diagnostics[-1].details,
                    "coverage": coverage})
            if store:
                attempted_status = status
                try:
                    final_status = store.finish_run(run_id, status, produced, tuple(diagnostics))
                    if final_status == "FAILED" and status == "SUCCEEDED":
                        status = "FAILED"
                        diagnostics.append(Diagnostic("INPUT_TARGET_CHANGED", "The stored target changed during parsing.",
                                                      "parser.runner", scope="target"))
                except Exception as error:
                    persistence_confirmed = False
                    if status not in {"CANCELLED", "INTERRUPTED"}:
                        status = "FAILED"
                    diagnostic = (error.diagnostic if isinstance(error, ParserError) else
                                  Diagnostic("STORE_WRITE_FAILED", "The final parsing state could not be saved.",
                                             "parser.runner", scope="system"))
                    diagnostics.append(replace(diagnostic, scope="system", details={**diagnostic.details,
                        "parse_run_id": str(run_id), "attempted_parse_status": attempted_status,
                        "persistence_confirmed": False, "coverage": coverage}))
                else:
                    persistence_confirmed = True
            state["result"] = RunResult(run_id, status, (), tuple(diagnostics), produced, execution,
                                        persistence_confirmed)
