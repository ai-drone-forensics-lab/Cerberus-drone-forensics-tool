# The plugin's entry file (plugin.py) loaded through the common parser runtime of the engine.
# Skipped when the runtime (cerberus_engine.plugin_runtime) is not importable.
import importlib.util
import sys
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN.parent))


def _runtime_available():
    try:
        return importlib.util.find_spec('cerberus_engine.plugin_runtime') is not None
    except ModuleNotFoundError:
        return False


@unittest.skipUnless(_runtime_available(), 'common parser runtime not available')
class PluginEntryTest(unittest.TestCase):
    def test_runtime_loads_every_profile(self):
        from cerberus_engine.plugin_runtime import PluginRegistry

        from potensic_atom2 import profile_ids

        loaded = PluginRegistry().load_path(PLUGIN / 'plugin.py')
        expected = {(profile_ids.profile_id(key), revision) for key, revision in profile_ids.REVISIONS.items()}
        self.assertEqual({(p.profile_key, p.profile_version) for p in loaded}, expected)
        for plugin in loaded:
            self.assertEqual(plugin.plugin_id, 'potensic_atom2')
            extractions = [(e.file_role, e.reader_id, callable(e.file_decoder)) for e in plugin.extractions]
            # the main file last; before it only the WAL of a SQLite target
            self.assertEqual(extractions[-1], ('primary', 'decoder-v1', True))
            self.assertIn(extractions[:-1], ([], [('wal', 'decoder-v1', True)]))
            self.assertEqual(len(plugin.detection_bindings), 1)
            self.assertRegex(plugin.detection_bindings[0].artifact_key, r'^POT\d\d$')

    def test_plugins_folder_loads(self):
        from cerberus_engine.plugin_runtime import PluginRegistry

        registry = PluginRegistry()
        registry.load_directory(PLUGIN.parent)
        self.assertEqual(sum(p.plugin_id == 'potensic_atom2' for p in registry.available()), 23)


if __name__ == '__main__':
    unittest.main()
