import unittest
import tempfile
import json
from pathlib import Path
from types import SimpleNamespace as NS
from plugins.dji.parser_summary import ParserSummary

class ParserSummaryTests(unittest.TestCase):
    def test_neo_excludes_only_valid_unsupported_frames(self):
        ref = NS(logical_name='flyctrl/a.DAT', expected_sha256='a'*64)
        summary = ParserSummary('neo', 'run', [ref], {'flyctrl/a.DAT':'file-id'})
        def record(status, errors=(), kind='dat.frame'):
            return NS(parser_version='1.0.0', parsed_snapshot=NS(parse_status=status, errors=errors),
                      record_ref=NS(source=NS(source_file='flyctrl/a.DAT'),record_kind=kind,
                                    record_type=1234,locator=NS(byte_length=48)))
        excluded = record('unsupported')
        error = record('unsupported', ['CRC'])
        supported = record('ok')
        fragment = record('unsupported', kind='dat.segment_fragment')
        self.assertEqual(list(summary.records([excluded, excluded, error, supported, fragment])),
                         [error, supported, fragment])
        with tempfile.TemporaryDirectory() as directory:
            path = summary.write(Path(directory)/'mapped.jsonl')
            data = json.loads(path.read_text())
            self.assertEqual(path.name, 'dji_neo_parser_summary.json')
            self.assertEqual(data['schema_version'], 'cerberus.dji_parser_summary.v1')
            self.assertEqual(data['files'][0]['unsupported_types'],[{
                'type_namespace':'dji.dat','type_id':'1234','frame_count':2,'total_bytes':96}])
