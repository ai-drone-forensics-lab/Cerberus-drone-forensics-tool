"""Connect registered parsing targets to a mapped bundle consumer."""

from pathlib import Path
from uuid import uuid4

from cerberus_engine.parsing.handoff import run_prepared_input
from cerberus_engine.parsing.errors import ParserError
from cerberus_engine.persistence.evidence import EvidenceStore

from .models import MappingSource
from .records import RecordMapper


def map_prepared_input(prepared, registry, output_dir: Path, mapper, *, mapping_version: str,
                       parser_version: str, manufacturer: str, platform: str, run_id=None,
                       runner=None, cancel=None, codec_limits=None):
    """Write the first data JSONL after mapping; preserve failed target ranges."""
    from .bundle import MappedBundleWriter

    run_id = run_id or uuid4()
    sources = {}
    store = EvidenceStore(Path(prepared.database_path))
    for target in prepared.targets:
        try:
            snapshot = store.describe_target(target.target_id, case_id=prepared.case_id,
                                             input_source_id=prepared.input_source_id)
        except ParserError:
            # The handoff records the actual preflight failure without a parse attempt.
            continue
        for member in snapshot.members:
            if member.sha256 is None:
                continue
            source = MappingSource(member.source_file, member.sha256.lower())
            if member.file_entry_id in sources and source != sources[member.file_entry_id]:
                raise ValueError("One registered file cannot have different source identities")
            sources[member.file_entry_id] = source
    session = RecordMapper(mapper, run_id=run_id, mapping_version=mapping_version,
                           parser_version=parser_version, codec_limits=codec_limits)
    writer = MappedBundleWriter(output_dir, run_id=run_id, case_id=prepared.case_id,
        input_source_id=prepared.input_source_id, manufacturer=manufacturer, platform=platform,
        parser_version=parser_version, mapping_version=mapping_version, codec_limits=session.codec_limits)

    def consume(record):
        if record.file_ref not in sources:
            raise ValueError("The mapped record is outside the prepared file membership")
        writer.write(session.map(record, sources[record.file_ref]), record)

    try:
        outcomes = run_prepared_input(prepared, registry, consume, runner=runner, cancel=cancel)
        bundle = writer.finish(outcomes)
    finally:
        writer.close()
    return {**bundle, "outcomes": outcomes}
