"""Adapt integrity-checked legacy decrypted bundles to the common binary stages."""
from pathlib import Path
from plugins.dji.models import EvidenceFileRef, LocalPreparedFlightRecordTarget
from plugins.dji._shared.decoder import DecoderRegistry
from .reader import DecryptedV1FlightRecordParser
from .prepared_v2 import PreparedFile, PreparedRecord
import hashlib


def read_bundle(binary: Path, platform: str) -> PreparedFile:
    binary = Path(binary).resolve(strict=True)
    index = binary.with_suffix('.index.json')
    manifest = binary.parent / 'format-manifest.json'
    target = LocalPreparedFlightRecordTarget(
        binary=EvidenceFileRef('bundle', 'binary', binary),
        index=EvidenceFileRef('bundle', 'index', index),
        manifest=EvidenceFileRef('bundle', 'manifest', manifest), platform=platform)
    parser = DecryptedV1FlightRecordParser(model='DJI', decoder_registry=DecoderRegistry())
    records=[]
    with binary.open('rb') as stream:
        for parsed in parser.iter_records(target):
            ref=parsed.record_ref
            stream.seek(ref.output_payload_offset)
            payload=stream.read(ref.output_payload_length)
            if hashlib.sha256(payload).hexdigest() != ref.output_payload_sha256:
                raise ValueError('prepared payload changed during reading')
            records.append(PreparedRecord(
                ref.record_index, ref.record_type, ref.source_offset,
                ref.source_payload_length, ref.source_payload_sha256,
                ref.output_offset, ref.output_payload_offset, ref.output_payload_sha256,
                1 if ref.conversion_status == 'aes_plaintext' else 2,
                ref.feature, payload))
    return PreparedFile(binary,index,hashlib.sha256(binary.read_bytes()).hexdigest(),
                        hashlib.sha256(index.read_bytes()).hexdigest(),tuple(records))
