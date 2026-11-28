"""FIMI X8 SE 2022 V2 profiles for the Cerberus parser registry."""

from cerberus_engine.plugin_runtime.contracts import DetectionBinding, ExtractionDefinition, PluginSpec

from plugins.fimi_x8_se.parsing.aircraft import decode_blackbox
from plugins.fimi_x8_se.parsing.mobile import get_mobile_plugins
from plugins.fimi_x8_se.profile_ids import PLUGIN_ID, PROFILE_PREFIX
from plugins.fimi_x8_se.parsing.sd_media import decode_sd_media


def _aircraft_profile(name, artifact_key, decoder, record_kind):
    return PluginSpec(
        plugin_id=PLUGIN_ID,
        plugin_version="1",
        profile_key=f"{PROFILE_PREFIX}.aircraft.{name}",
        profile_version="1",
        parser_ruleset_version="fimi-" + name + ("-v2" if name == "blackbox" else "-v1"),
        output_contract_version="cerberus-parsed-record-draft-v1",
        extractions=(
            ExtractionDefinition("primary", "decoder-v1", record_kind, file_decoder=decoder),
        ),
        detection_bindings=(
            DetectionBinding(artifact_key, None, aircraft_model="X8 SE 2022 V2", manufacturer="FIMI"),
        ),
    )


def get_plugins():
    return (
        _aircraft_profile("blackbox", "FIM01", decode_blackbox, "box_frame"),
        _aircraft_profile("sd_media", "FIM08", decode_sd_media, "media_file"),
        *get_mobile_plugins(),
    )


def get_pipeline():
    """Return the FIMI workflow for registered prepared inputs."""
    from plugins.fimi_x8_se.pipeline import process_prepared_inputs
    return process_prepared_inputs
