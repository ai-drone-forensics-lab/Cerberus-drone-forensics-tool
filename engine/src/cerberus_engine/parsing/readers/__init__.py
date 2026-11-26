"""Reusable format readers."""

from .key_value import KeyValueReader
from .binary_reader import BinaryReader
from .csv_reader import CsvReader
from .json_reader import JsonReader
from .mmkv_reader import MmkvReader
from .plist_reader import PlistReader
from .sqlite_reader import SqliteReader
from .srt_reader import SrtReader
from .text_reader import TextReader
from .ulog_reader import ULogReader
from .xml_reader import XmlReader
from cerberus_engine.plugin_runtime.decoder import DecoderReader
from .yaml_reader import YamlReader
from .msgpack_reader import MsgpackReader
from .exif_reader import ExifReader
from .box_reader import IsoBmffReader


def default_readers():
    return {"text-key-value-v1": KeyValueReader(), "csv-v1": CsvReader(),
            "json-v1": JsonReader(), "jsonl-v1": JsonReader("jsonl"),
            "sqlite-v1": SqliteReader(), "plist-v1": PlistReader(), "xml-v1": XmlReader(),
            "text-v1": TextReader(), "srt-v1": SrtReader(), "binary-v1": BinaryReader(),
            "mmkv-v1": MmkvReader(), "ulog-v1": ULogReader(), "decoder-v1": DecoderReader(),
            "yaml-v1": YamlReader(), "msgpack-v1": MsgpackReader(), "exif-v1": ExifReader(),
            "isobmff-v1": IsoBmffReader()}
