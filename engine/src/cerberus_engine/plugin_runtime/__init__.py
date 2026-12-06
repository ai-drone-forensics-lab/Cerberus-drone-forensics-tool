"""Explicitly registered local plugin definitions."""

from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from collections.abc import Mapping
import sys
from uuid import uuid4

from cerberus_engine.parsing.errors import fail
from .contracts import CompanionBinding, DetectionBinding, ExtractionDefinition, PluginSpec
from .naming import valid_profile_id, valid_profile_revision, valid_record_kind


class PluginRegistry:
    def __init__(self):
        self._plugins = {}
        self._pipelines = {}

    def register_pipeline(self, plugin_id, pipeline):
        """Register an optional prepared-input workflow without changing parser DTOs."""
        if (not callable(pipeline)
                or not any(item.plugin_id == plugin_id for item in self._plugins.values())):
            raise fail("PLUGIN_INVALID_CONTRACT", "A workflow needs a registered plugin and callable entry point.",
                       "plugin_runtime")
        if plugin_id in self._pipelines and self._pipelines[plugin_id] is not pipeline:
            raise fail("PLUGIN_CONFLICT", "More than one workflow matches the plugin.", "plugin_runtime")
        self._pipelines[plugin_id] = pipeline

    def pipeline_for(self, plugin_id):
        try:
            return self._pipelines[plugin_id]
        except KeyError:
            raise fail("PLUGIN_PIPELINE_UNAVAILABLE", "The selected plugin has no complete workflow.",
                       "plugin_runtime", details={"plugin_id": plugin_id}) from None

    def register(self, plugin: PluginSpec):
        if not isinstance(plugin, PluginSpec) or not plugin.extractions:
            raise fail("PLUGIN_INVALID_CONTRACT", "Plugin definition is invalid.", "plugin_runtime")
        metadata = (plugin.plugin_id, plugin.plugin_version, plugin.profile_key,
                    plugin.profile_version, plugin.parser_ruleset_version, plugin.output_contract_version)
        if any(not isinstance(value, str) or not value.strip() for value in metadata):
            raise fail("PLUGIN_INVALID_CONTRACT", "Plugin metadata is incomplete.", "plugin_runtime")
        if not valid_profile_id(plugin.profile_key) or not valid_profile_revision(plugin.profile_version):
            raise fail("PLUGIN_INVALID_CONTRACT", "Plugin profile ID or revision is invalid.", "plugin_runtime")
        if plugin.output_contract_version != "cerberus-parsed-record-draft-v1":
            raise fail("PLUGIN_UNSUPPORTED_CONTRACT", "Plugin output contract is not supported.", "plugin_runtime")
        if any(not isinstance(item, ExtractionDefinition)
               or not isinstance(item.file_role, str) or not item.file_role.strip()
               or not isinstance(item.reader_id, str) or not item.reader_id.strip()
               or not valid_record_kind(item.record_kind) or
               (item.decoder is not None and not callable(item.decoder)) for item in plugin.extractions):
            raise fail("PLUGIN_INVALID_CONTRACT", "Extraction definition is invalid.", "plugin_runtime")
        for item in plugin.extractions:
            if not isinstance(item.options, Mapping) or not isinstance(item.context, Mapping):
                raise fail("PLUGIN_INVALID_CONTRACT", "Plugin options and context must be mappings.", "plugin_runtime")
            companions = item.options.get("companions", {})
            if (not isinstance(companions, Mapping) or any(not isinstance(k, str) or not k or not isinstance(v, str) or not v for k, v in companions.items())):
                raise fail("PLUGIN_INVALID_CONTRACT", "Companion roles must be named strings.", "plugin_runtime")
            callbacks = (item.decoder, item.decoder_with_context, item.file_decoder)
            if any(callback is not None and not callable(callback) for callback in callbacks) or sum(callback is not None for callback in callbacks) > 1:
                raise fail("PLUGIN_INVALID_CONTRACT", "Choose one valid decoder interface per extraction.", "plugin_runtime")
            if (item.reader_id == "decoder-v1") != (item.file_decoder is not None):
                raise fail("PLUGIN_INVALID_CONTRACT", "File decoders require the bounded decoder reader.", "plugin_runtime")
        selectors = set()
        for binding in plugin.detection_bindings:
            if (not isinstance(binding, DetectionBinding) or not isinstance(binding.artifact_key, str)
                    or not binding.artifact_key.strip()
                    or any(value is not None and (not isinstance(value, str) or not value.strip())
                           for value in (binding.format_version, binding.aircraft_model, binding.manufacturer,
                                         binding.data_format, binding.format_variant))):
                raise fail("PLUGIN_INVALID_CONTRACT", "Detection binding metadata is invalid.", "plugin_runtime")
            model = binding.aircraft_model.casefold().removeprefix("dji ") if binding.aircraft_model else None
            selector = (binding.artifact_key, binding.format_version, model, binding.data_format, binding.format_variant)
            if selector in selectors:
                raise fail("PLUGIN_INVALID_CONTRACT", "Duplicate detection selectors are not allowed.", "plugin_runtime")
            selectors.add(selector)
            for companion in binding.companions:
                if (not isinstance(companion, CompanionBinding)
                        or any(not isinstance(value, str) or not value.strip()
                               for value in (companion.role, companion.relation_type))
                        or any(type(value) is not bool for value in
                               (companion.required, companion.require_adjacent_name, companion.block_if_registered))
                        or any(value is not None and (not isinstance(value, str) or not value)
                               for value in (companion.suffix, companion.verified_file_key))):
                    raise fail("PLUGIN_INVALID_CONTRACT", "Detection companion metadata is invalid.", "plugin_runtime")
                if ((companion.suffix is None and companion.verified_file_key is None)
                        or (companion.suffix is not None and any(char in companion.suffix for char in ("/", "\\", "\0")))):
                    raise fail("PLUGIN_INVALID_CONTRACT", "Detection companions need a filename suffix or verified probe key.", "plugin_runtime")
        key = (plugin.profile_key, plugin.profile_version)
        if key in self._plugins:
            raise fail("PLUGIN_CONFLICT", "More than one plugin matches the profile.", "plugin_runtime")
        self._plugins[key] = plugin

    def load_path(self, path: Path):
        name = "_cerberus_local_plugin_" + uuid4().hex
        path = Path(path)
        spec = spec_from_file_location(name, path, submodule_search_locations=[str(path.parent)])
        if spec is None or spec.loader is None:
            raise fail("PLUGIN_LOAD_FAILED", "Plugin module could not be loaded.", "plugin_runtime")
        try:
            module = module_from_spec(spec)
            sys.modules[name] = module
            spec.loader.exec_module(module)
            plugins = tuple(module.get_plugins()) if hasattr(module, "get_plugins") else (module.get_plugin(),)
            if not plugins:
                raise fail("PLUGIN_INVALID_CONTRACT", "Plugin package exports no profiles.", "plugin_runtime")
            previous = self._plugins.copy()
            previous_pipelines = self._pipelines.copy()
            try:
                for plugin in plugins:
                    self.register(plugin)
                factory = getattr(module, "get_pipeline", None)
                if factory is not None:
                    if not callable(factory):
                        raise fail("PLUGIN_INVALID_CONTRACT", "The workflow factory must be callable.",
                                   "plugin_runtime")
                    pipeline = factory()
                    for plugin_id in {plugin.plugin_id for plugin in plugins}:
                        self.register_pipeline(plugin_id, pipeline)
            except Exception:
                self._plugins = previous
                self._pipelines = previous_pipelines
                raise
            return plugins
        except Exception as error:
            sys.modules.pop(name, None)
            from cerberus_engine.parsing.errors import ParserError
            if isinstance(error, ParserError):
                raise
            if isinstance(error, (TypeError, ValueError, AttributeError)):
                raise fail("PLUGIN_INVALID_CONTRACT", "Plugin definitions violate the runtime contract.", "plugin_runtime") from error
            raise fail("PLUGIN_LOAD_FAILED", "Plugin module could not be loaded.", "plugin_runtime") from error

    def load_directory(self, directory: Path):
        directory = Path(directory)
        if not directory.is_dir() or directory.is_symlink():
            raise fail("PLUGIN_LOAD_FAILED", "Plugin directory is not available.", "plugin_runtime")
        entries = []
        own_entry = directory / "plugin.py"
        if own_entry.is_file():
            entries.append(own_entry)
        else:
            for child in sorted(directory.iterdir()):
                if child.is_dir() and not child.is_symlink():
                    for filename in ("plugin.py", "__init__.py"):
                        entry = child / filename
                        if entry.is_file():
                            entries.append(entry)
                            break
        previous = self._plugins.copy()
        previous_pipelines = self._pipelines.copy()
        loaded = []
        try:
            for entry in entries:
                loaded.extend(self.load_path(entry))
        except Exception:
            self._plugins = previous
            self._pipelines = previous_pipelines
            raise
        return tuple(loaded)

    def available(self):
        return tuple(self._plugins[key] for key in sorted(self._plugins))

    def resolve(self, profile_key, profile_version):
        try:
            return self._plugins[(profile_key, profile_version)]
        except KeyError:
            raise fail("PARSER_PROFILE_NOT_FOUND", "No plugin matches the selected profile.", "plugin_runtime") from None
