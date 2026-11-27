import os
import unittest
from pathlib import Path

from normalization_harness import REPO, main

TESTSET = Path(os.environ.get('ATOM2_TESTSET', str(REPO / '.local' / 'testdata' / 'atom2')))


@unittest.skipUnless((TESTSET / 'aircraft-001' / 'manifest.json').exists(), 'Atom2 test set not available')
class NormalizationHarnessTest(unittest.TestCase):
    def test_all_fixtures_pass(self):
        self.assertEqual(main(['--testset', str(TESTSET)]), 0)


if __name__ == '__main__':
    unittest.main()
