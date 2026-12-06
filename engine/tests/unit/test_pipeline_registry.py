"""Keep complete-workflow factories optional and plugin loading atomic."""

from pathlib import Path
import tempfile
import unittest

from cerberus_engine.parsing.errors import ParserError
from cerberus_engine.plugin_runtime import PluginRegistry
from plugins.hover_x1_pro.plugin import get_plugin


class PipelineRegistryTests(unittest.TestCase):
    def test_parser_only_plugin_reports_missing_complete_workflow(self):
        registry = PluginRegistry()
        profile = get_plugin()
        registry.register(profile)
        with self.assertRaises(ParserError) as error:
            registry.pipeline_for(profile.plugin_id)
        self.assertEqual(error.exception.diagnostic.code, "PLUGIN_PIPELINE_UNAVAILABLE")

    def test_bad_workflow_factory_rolls_back_loaded_profiles(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "plugin.py"
            path.write_text("from plugins.hover_x1_pro.plugin import get_plugin\n"
                            "def get_pipeline():\n    return None\n", encoding="utf-8")
            registry = PluginRegistry()
            with self.assertRaises(ParserError):
                registry.load_path(path)
            self.assertEqual(registry.available(), ())
            with self.assertRaises(ParserError):
                registry.pipeline_for(get_plugin().plugin_id)

    def test_workflow_is_resolved_by_its_loaded_plugin_identity(self):
        registry = PluginRegistry()
        profile = get_plugin()
        registry.register(profile)
        callback = lambda prepared, output, **options: {"selected": profile.plugin_id}
        registry.register_pipeline(profile.plugin_id, callback)
        self.assertIs(registry.pipeline_for(profile.plugin_id), callback)
