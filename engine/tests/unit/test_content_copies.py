from copy import deepcopy
from types import SimpleNamespace
import unittest
from uuid import uuid4

from cerberus_engine.detection.content_copies import select_content_copies
from cerberus_engine.persistence.detection_store import InventoryFile


class ContentCopyTests(unittest.TestCase):
    def setUp(self):
        self.inventory = SimpleNamespace(files={}, processing={}, original_links={})

    def target(self, path, *, digest='a'*64, profile='fixture.log', companion=None, archive='zip'):
        def member(name, role, sha):
            entry = InventoryFile(uuid4(), None, 'file', name, 'READY', sha, name, None,
                                  {'archive_format': archive} if archive else {}, size_bytes=100)
            self.inventory.files[entry.file_id] = entry
            return dict(file_entry_id=entry.file_id, file_role=role, is_required=True, content_hash_snapshot=sha)
        files = [member(path, 'primary', digest)]
        if companion:
            files.append(member(path+'.map', 'map', companion))
        return dict(file_id=files[0]['file_entry_id'], reason='TARGET_READY', detail={}, target=dict(
            target_status='READY', content_copy_safe=True, manufacturer='test', device_model='test', profile_key=profile,
            profile_version='1', data_format='log', format_version='1', files=files))

    def test_mirrors_select_same_representative_in_either_order_and_keep_members(self):
        first = self.target('app/logs/session.log', companion='b'*64)
        copy = self.target('package/extracted/app/logs/session.log', companion='b'*64)
        for order in ([first, copy], [copy, first]):
            outcomes = deepcopy(order)
            self.assertEqual(select_content_copies(outcomes, self.inventory), 1)
            selected, = [o for o in outcomes if o['target']['target_status']=='READY']
            excluded, = [o for o in outcomes if o['target']['target_status']=='EXCLUDED']
            self.assertEqual(selected['file_id'], first['file_id'])
            self.assertEqual(len(excluded['relations']), 2)
            self.assertEqual(len(excluded['target']['files']), 2)
            self.assertEqual(excluded['reason'], 'DUPLICATE_CONTENT')

    def test_different_content_profile_companions_and_independent_paths_are_kept(self):
        cases = [
            (self.target('app/logs/s.log'), self.target('copy/app/logs/s.log', digest='b'*64)),
            (self.target('app/logs/s.log'), self.target('copy/app/logs/s.log', profile='another')),
            (self.target('app/logs/s.log', companion='b'*64), self.target('copy/app/logs/s.log', companion='c'*64)),
            (self.target('app/logs/s.log'), self.target('independent/logs/s.log')),
            (self.target('app/logs/s.log'), self.target('app/logs/s.log')),
            (self.target('s.log'), self.target('copy/s.log')),
            (self.target('app/logs/s.log', archive=None), self.target('copy/app/logs/s.log', archive=None)),
        ]
        for outcomes in cases:
            with self.subTest(paths=[self.inventory.files[o['file_id']].original_path for o in outcomes]):
                self.assertEqual(select_content_copies(outcomes, self.inventory), 0)

    def test_processed_inputs_and_missing_hashes_are_never_collapsed(self):
        for processing, links, digest in [({'tool':'decode'}, {}, 'a'*64), ({}, {uuid4():[]}, 'a'*64), ({}, {}, None)]:
            self.inventory.processing, self.inventory.original_links = processing, links
            outcomes = [self.target('app/logs/s.log', digest=digest), self.target('copy/app/logs/s.log', digest=digest)]
            self.assertEqual(select_content_copies(outcomes, self.inventory), 0)

    def test_profiles_must_explicitly_allow_content_copy_selection(self):
        outcomes = [self.target('app/logs/s.log'), self.target('copy/app/logs/s.log')]
        for outcome in outcomes:
            outcome['target'].pop('content_copy_safe')
        self.assertEqual(select_content_copies(outcomes, self.inventory), 0)

