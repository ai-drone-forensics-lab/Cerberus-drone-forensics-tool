"""Bounded pyulog adapter with dataset-based source locators."""

from collections.abc import Mapping

from cerberus_engine.parsing.errors import ParserError, fail
from cerberus_engine.parsing.models import ParsedField, ReadRecord


class _CancellableFile:
    def __init__(self, stream, check):
        self.stream = stream
        self.check = check

    def read(self, *args):
        self.check()
        return self.stream.read(*args)

    def __getattr__(self, name):
        return getattr(self.stream, name)


class ULogReader:
    reader_version = "ulog-pyulog-v1"

    def read_source(self, source, options):
        from pyulog import ULog
        datasets = options.get("datasets")
        if datasets is None and options.get("dataset") is not None:
            datasets = [options["dataset"]]
        if datasets is not None and (isinstance(datasets, str) or
                                     any(not isinstance(item, str) for item in datasets)):
            raise fail("READER_INVALID_OPTIONS", "ULog datasets must be a sequence of names.", "parser.readers.ulog")
        required = options.get("required_datasets", ())
        if (not isinstance(required, (list, tuple))
                or any(not isinstance(item, str) or not item for item in required)):
            raise fail("READER_INVALID_OPTIONS", "Required ULog datasets must be a sequence of names.", "parser.readers.ulog")
        maximum = options.get("max_parse_bytes", 64 * 1024 * 1024)
        if type(maximum) is not int or maximum <= 0:
            raise fail("READER_INVALID_OPTIONS", "The ULog memory limit is invalid.", "parser.readers.ulog")
        if source.size > (min(source.max_file_bytes, maximum) if source.max_file_bytes is not None else maximum):
            raise fail("INPUT_DOCUMENT_LIMIT", "The ULog exceeds its bounded decoder limit.", "parser.readers.ulog")
        try:
            with source.open_binary() as stream:
                header = stream.read(16)
                if len(header) != 16 or header[:7] != ULog.HEADER_BYTES:
                    raise fail("PARSE_INVALID_HEADER", "The ULog header is invalid.", "parser.readers.ulog")
                if header[7] > 1:
                    raise fail("UNSUPPORTED_VERSION", "The ULog version is not supported.", "parser.readers.ulog")
                stream.seek(0)
                log = ULog(_CancellableFile(stream, source.check_cancel),
                           message_name_filter_list=list(datasets) if datasets is not None else None,
                           disable_str_exceptions=False)
            if log.file_corruption:
                raise fail("PARSE_CORRUPT_RECORD", "The ULog decoder reported corrupted records.", "parser.readers.ulog")
            found = {item.name for item in log.data_list}
            if set(required) - found:
                raise fail("PARSE_MISSING_DATASET", "The ULog is missing a required dataset.", "parser.readers.ulog",
                           details={"missing_datasets": sorted(set(required) - found)})
        except ParserError:
            raise
        except Exception as error:
            raise fail("PARSE_INVALID_RECORD", "The ULog could not be decoded.", "parser.readers.ulog") from error
        sequence = 0
        selected = options.get("fields")
        if isinstance(selected, str):
            raise fail("READER_INVALID_OPTIONS", "ULog fields must be a sequence of names.", "parser.readers.ulog")
        schemas = options.get("field_schemas")
        if schemas is not None and (selected is not None or not isinstance(schemas, Mapping)
                or any(not isinstance(name, str) or not isinstance(schema, Mapping) or not schema
                       or any(not isinstance(field, str) or not field or not isinstance(dtype, str) or not dtype
                              for field, dtype in schema.items()) for name, schema in schemas.items())):
            raise fail("READER_INVALID_OPTIONS", "ULog field schemas require named field types without a fields selector.",
                       "parser.readers.ulog")
        for dataset in log.data_list:
            source.check_cancel()
            if options.get("multi_id") is not None and dataset.multi_id != options["multi_id"]:
                continue
            lengths = {len(values) for values in dataset.data.values()}
            if len(lengths) > 1:
                raise fail("PARSE_INVALID_RECORD", "ULog field arrays have inconsistent lengths.", "parser.readers.ulog")
            count = next(iter(lengths), 0)
            names = selected
            if schemas is not None and dataset.name in schemas:
                names = _schema_fields(dataset.data, schemas[dataset.name])
            columns = _numeric_columns(dataset.data, names)
            block_start, block_end, block = 0, 0, {}
            block_size = min(128, max(1, 4096 // len(columns))) if columns else 1
            for index in range(count):
                source.check_cancel()
                if columns and index >= block_end:
                    block_start, block_end = index, min(count, index + block_size)
                    block = {name: values[block_start:block_end].tolist()
                             for name, (values, _, _) in columns.items()}
                locator = {"kind": "ulog", "dataset": dataset.name,
                           "multi_id": int(dataset.multi_id), "row_index": index}
                fields = []
                for name in names if names is not None else dataset.data:
                    field_locator = {**locator, "field": name}
                    if name not in dataset.data:
                        fields.append(ParsedField(name, value_state="absent", locator=field_locator))
                        continue
                    values = dataset.data[name]
                    if columns and name in columns:
                        value = block[name][index - block_start]
                        _, data_type, source_dtype = columns[name]
                    else:
                        value = values[index]
                        value = value.item() if hasattr(value, "item") else value
                        if hasattr(value, "tolist"):
                            value = value.tolist()
                        data_type, source_dtype = str(values.dtype), values.dtype.str
                    fields.append(ParsedField(name, value, data_type=data_type, locator=field_locator,
                                              context={"source_dtype": source_dtype}))
                yield ReadRecord(tuple(fields), locator, sequence, "ulog-dataset-v1")
                sequence += 1


def _schema_fields(data, expected):
    """Project verified schemas early; retain every raw field for unknown layouts."""
    import numpy as np

    # Unknown extra columns must retain their original conversion/error behavior.
    for name, values in data.items():
        if (type(name) is not str or type(values) is not np.ndarray or values.ndim != 1
                or values.dtype.kind not in "biuf" or values.dtype.itemsize > 8):
            return None
    for name, dtype in expected.items():
        values = data.get(name)
        if type(values) is not np.ndarray or values.ndim != 1 or str(values.dtype) != dtype:
            return None
    return tuple(expected)


def _numeric_columns(data, selected):
    """Convert bounded scalar blocks while retaining source dtype metadata."""
    import numpy as np

    # Mutable or one-shot selectors keep their original per-row iteration behavior.
    if selected is not None and type(selected) is not tuple:
        return None
    names = data if selected is None else selected
    columns = {}
    for name in names:
        if type(name) is not str:
            return None
        if name not in data:
            continue
        values = data[name]
        if (type(values) is not np.ndarray or values.ndim != 1
                or values.dtype.kind not in "biuf" or values.dtype.itemsize > 8):
            return None
        columns[name] = (values, str(values.dtype), values.dtype.str)
    return columns
