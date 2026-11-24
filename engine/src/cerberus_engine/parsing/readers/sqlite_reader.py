"""Stream SELECT results from a private, read-only SQLite snapshot."""

from collections import Counter
from collections.abc import Mapping
from contextlib import closing
from dataclasses import dataclass
import hashlib
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from cerberus_engine.parsing.errors import Diagnostic, ParserError, fail
from cerberus_engine.parsing.models import ParsedField, ReadRecord


@dataclass(frozen=True, slots=True)
class _UnreadableText:
    raw: bytes


def _text(raw):
    try:
        return raw.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        return _UnreadableText(raw)


def _quote(name):
    if not isinstance(name, str) or "\x00" in name:
        raise fail("READER_INVALID_OPTIONS", "SQLite identifiers must be strings without NUL bytes.", "parser.readers.sqlite")
    return '"' + name.replace('"', '""') + '"'


_FUNCTIONS = frozenset((
    "abs", "avg", "char", "coalesce", "concat", "concat_ws", "count", "date", "datetime",
    "format", "glob", "group_concat", "hex", "if", "ifnull", "iif", "instr", "julianday",
    "length", "like", "likelihood", "likely", "lower", "ltrim", "max", "min", "nullif",
    "octet_length", "printf", "quote", "replace", "round", "rtrim", "sign", "soundex",
    "sqlite_source_id", "sqlite_version", "strftime", "string_agg", "substr", "substring",
    "sum", "time", "timediff", "total", "trim", "typeof", "unhex", "unicode", "unixepoch",
    "unlikely", "upper", "zeroblob", "json", "json_array", "json_array_length", "json_error_position",
    "json_extract", "json_group_array", "json_group_object", "json_insert", "json_object",
    "json_patch", "json_quote", "json_remove", "json_replace", "json_set", "json_type", "json_valid",
))


def _authorizer(action, arg1, arg2, database, trigger):
    if action in {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, getattr(sqlite3, "SQLITE_RECURSIVE", 33)}:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_FUNCTION and isinstance(arg2, str) and arg2.lower() in _FUNCTIONS:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def _storage(value):
    if value is None:
        return "null"
    if isinstance(value, (str, _UnreadableText)):
        return "text"
    if isinstance(value, bytes):
        return "blob"
    return "integer" if isinstance(value, int) else "real"


class SqliteReader:
    reader_version = "sqlite-v1"

    @staticmethod
    def _table_query(db, table, columns):
        quoted = _quote(table)
        schema = db.execute("SELECT type FROM sqlite_schema WHERE name=?", (table,)).fetchone()
        if schema is None or schema[0] != "table":
            raise fail("SQLITE_TABLE_NOT_FOUND", "The selected SQLite table was not found.", "parser.readers.sqlite")
        info = db.execute(f"PRAGMA table_info({quoted})").fetchall()
        declared = {row[1]: row[2] for row in info}
        actual_names = tuple(declared)
        if columns is None:
            columns = actual_names
        if (not isinstance(columns, (list, tuple)) or not columns or
                any(not isinstance(name, str) or name not in declared for name in columns)):
            raise fail("READER_INVALID_OPTIONS", "SQLite columns must identify table columns.", "parser.readers.sqlite")
        table_rows = db.execute("PRAGMA table_list").fetchall()
        without_rowid = next(bool(row[4]) for row in table_rows if row[0] == "main" and row[1] == table)
        primary = tuple(row[1] for row in sorted(info, key=lambda item: item[5]) if row[5])
        if without_rowid:
            identity_columns = primary
            identity_sql = [_quote(name) for name in primary]
            identity_kind = "primary_key"
        else:
            available = next((name for name in ("rowid", "_rowid_", "oid")
                              if name.casefold() not in {item.casefold() for item in actual_names}), None)
            if available:
                identity_columns, identity_sql, identity_kind = ("rowid",), [available], "rowid"
            elif primary:
                identity_columns = primary
                identity_sql = [_quote(name) for name in primary]
                identity_kind = "primary_key"
            else:
                raise fail("SQLITE_IDENTITY_REQUIRED", "The table does not expose a usable row identity.",
                           "parser.readers.sqlite")
        query = f"SELECT {', '.join(identity_sql + [_quote(name) for name in columns])} FROM {quoted}"
        return query, tuple(columns), tuple(identity_columns), identity_kind, declared

    def read_source(self, source, options):
        query = options.get("query")
        table = options.get("table")
        params = options.get("params", ())
        identities = options.get("identity_columns", ())
        if query is not None and (not isinstance(query, str) or not query.strip()):
            raise fail("READER_INVALID_OPTIONS", "SQLite query must be a nonempty string.", "parser.readers.sqlite")
        if query is None and table is None:
            raise fail("READER_INVALID_OPTIONS", "Select a SQLite table or query.", "parser.readers.sqlite")
        if table is not None and not isinstance(table, str):
            raise fail("READER_INVALID_OPTIONS", "SQLite table names must be strings.", "parser.readers.sqlite")
        if (not isinstance(identities, (tuple, list)) or any(not isinstance(name, str) for name in identities)
                or not isinstance(params, (tuple, list, Mapping))):
            raise fail("READER_INVALID_OPTIONS", "SQLite query parameters or identities are invalid.",
                       "parser.readers.sqlite")
        params = dict(params) if hasattr(params, "keys") else tuple(params)
        custom_query = query is not None
        source.check_cancel()
        cancelled = None
        try:
            with TemporaryDirectory(prefix="cerberus-sqlite-") as scratch:
                scratch_main = Path(scratch) / source.path.name
                source.copy_to(scratch_main)
                companions = {}
                for role in ("wal", "shm"):
                    companion = source.companions.get(role)
                    if companion is not None:
                        source.copy_to(Path(str(scratch_main) + "-" + role), role)
                        companions[role] = {"provided": True, "included_in_snapshot": True,
                                            "file_ref": source.companion_refs.get(role),
                                            "availability": source.companion_states.get(role, "registered-and-available")}
                    else:
                        companions[role] = {"provided": False,
                                            "availability": source.companion_states.get(role, "not-registered")}
                companions["wal"]["page_use"] = "not_independently_measured"
                with closing(sqlite3.connect(scratch_main.as_uri() + "?mode=ro", uri=True,
                                             isolation_level=None)) as db:
                    db.execute("PRAGMA query_only=ON")
                    db.execute("BEGIN")
                    if custom_query:
                        columns = None
                        declared = {}
                        identity_columns = tuple(identities)
                        identity_kind = "selected_columns" if identities else "query_row"
                    else:
                        query, columns, identity_columns, identity_kind, declared = self._table_query(
                            db, table, options.get("columns"))
                    db.text_factory = _text

                    def progress():
                        nonlocal cancelled
                        try:
                            source.check_cancel()
                            return 0
                        except BaseException as error:
                            cancelled = error
                            return 1

                    db.set_progress_handler(progress, 1000)
                    db.set_authorizer(_authorizer)
                    try:
                        with closing(db.cursor()) as cursor:
                            cursor.execute(query, params)
                            if cursor.description is None:
                                raise fail("SQLITE_QUERY_NOT_READ_ONLY", "SQLite queries must return SELECT rows.",
                                           "parser.readers.sqlite")
                            selected_names = tuple(item[0] for item in cursor.description)
                            if custom_query:
                                if any(selected_names.count(name) != 1 for name in identity_columns):
                                    raise fail("SQLITE_IDENTITY_REQUIRED", "Query identity columns must be unambiguous.",
                                               "parser.readers.sqlite")
                                identity_positions = tuple(selected_names.index(name) for name in identity_columns)
                                names = selected_names
                                field_start = 0
                            else:
                                identity_positions = tuple(range(len(identity_columns)))
                                names = columns
                                field_start = len(identity_columns)
                            query_hash = hashlib.sha256(query.encode("utf-8")).hexdigest()
                            for row_index, row in enumerate(cursor):
                                source.check_cancel()
                                row_identity = {name: self._identity_value(row[position])
                                                for name, position in zip(identity_columns, identity_positions)}
                                locator = {"kind": "sqlite", "table": table, "row_index": row_index,
                                           "identity_kind": identity_kind, "row_identity": row_identity,
                                           "query_sha256": query_hash, "companions": companions}
                                fields = []
                                occurrences = Counter()
                                for column_index, name in enumerate(names):
                                    value = row[field_start + column_index]
                                    field_locator = {**locator, "column": name, "column_index": column_index}
                                    storage = _storage(value)
                                    context = {"storage_class": storage,
                                               "declared_type": declared.get(name) if not custom_query else None,
                                               "origin": "query_projection" if custom_query else "table_column",
                                               "original_column_name": name}
                                    field_path = name if name else f"column[{column_index}]"
                                    occurrence = occurrences[field_path]
                                    occurrences[field_path] += 1
                                    if isinstance(value, _UnreadableText):
                                        diagnostic = Diagnostic("PARSE_DECODE_FAILED", "SQLite TEXT is not valid UTF-8.",
                                                                "parser.readers.sqlite", scope="field", locator=field_locator)
                                        item = ParsedField(field_path, data_type="text", value_state="unreadable",
                                                           locator=field_locator, occurrence=occurrence,
                                                           context={**context, "raw_value_hex": value.raw.hex()},
                                                           diagnostic=diagnostic, value_encoding="hex")
                                    else:
                                        item = ParsedField(field_path, value, data_type=storage,
                                                           value_state="null" if value is None else "present",
                                                           locator=field_locator, occurrence=occurrence, context=context,
                                                           value_encoding="base64" if isinstance(value, bytes) else "json")
                                    fields.append(item)
                                yield ReadRecord(tuple(fields), locator, source_sequence=row_index,
                                                 locator_schema_version="sqlite-logical-v1")
                    finally:
                        db.set_progress_handler(None, 0)
                        db.set_authorizer(None)
        except sqlite3.Error as error:
            if cancelled is not None:
                raise cancelled from error
            code = "SQLITE_QUERY_NOT_READ_ONLY" if isinstance(error, sqlite3.DatabaseError) and (
                "not authorized" in str(error) or "readonly" in str(error).lower()
            ) else "SQLITE_READ_FAILED"
            raise fail(code, "SQLite could not execute the selected read query.", "parser.readers.sqlite",
                       details={"sqlite_error": getattr(error, "sqlite_errorname", type(error).__name__)}) from error
        except OSError as error:
            raise fail("INPUT_READ_FAILED", "SQLite work files could not be prepared for reading.",
                       "parser.readers.sqlite") from error

    @staticmethod
    def _identity_value(value):
        if isinstance(value, _UnreadableText):
            return {"encoding": "hex", "data": value.raw.hex()}
        return value
