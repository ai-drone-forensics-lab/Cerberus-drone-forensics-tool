"""Reuse a producer-verified Common projection within one pipeline context."""
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from collections import Counter, defaultdict

_ACTIVE = ContextVar("cerberus_verified_common_handoff", default=None)


class _Generation:
    def __init__(self, spool):
        self.spool = spool
        self.proof = None
        self.provider = None
        self.used = False
        self.bases = {}
        self.status = Counter()
        self.columns = defaultdict(Counter)
        self.issues = Counter()
        self.observations = Counter({"direct": 0, "normalized": 0, "excluded": 0})
        self.normalized_bases = {}

    def append(self, row, source, routed, payload):
        from .context import native
        from .bundle import _require, _line
        from cerberus_engine.mapping.records import canonical
        row = routed.row
        _require(canonical(_line(payload)) == canonical(row),
                 "Published bytes differ from the verified Common projection")
        normalized = row["normalization"]
        self.status[normalized["status"]] += 1
        self.observations.update(routed.counts)
        self.issues.update(issue["code"] for issue in normalized["issues"])
        for record in normalized["records"]:
            for column, quality in record["quality"].items():
                self.columns[record["table"] + "." + column][quality["status"]] += 1
        for basis in normalized["bases"]:
            previous = self.normalized_bases.get(basis["basis_ref"])
            _require(previous is None or canonical(previous) == canonical(basis),
                     "A basis reference has conflicting definitions")
            self.normalized_bases[basis["basis_ref"]] = basis
        for basis in routed.common_bases:
            key, value = basis["basis_ref"], canonical(native(basis))
            _require(key not in self.bases or self.bases[key] == value,
                     "A Common basis has conflicting definitions")
            self.bases[key] = value
        common_records = native(routed.common_records)
        by_result = {record["result_id"]: index for index, record in enumerate(common_records)}
        direct_indices = []
        for record in routed.direct_records:
            index = by_result.get(record["result_id"])
            _require(index is not None and canonical(native(record)) == canonical(common_records[index]),
                     "A direct result differs from the verified Common projection")
            direct_indices.append(index)
        self.spool.append({"source": source, "row": row, "direct_indices": direct_indices,
            "common_records": common_records, "common_bases": native(routed.common_bases),
            "counts": dict(routed.counts)})

    def summary(self, path, digest, size, count, cancel):
        from .bundle import _require, _file_digest
        _require(self.spool.count == count and path.stat().st_size == size
                 and _file_digest(path, cancel) == digest,
                 "Normalized bytes changed before publication")
        return {"sha256": digest, "size_bytes": size, "record_count": count,
                "normalization_status_counts": dict(self.status),
                "column_status_counts": {key: dict(value) for key, value in self.columns.items()},
                "issue_counts": dict(self.issues), "bases": list(self.normalized_bases.values()),
                "observation_counts": dict(self.observations)}

    def seal(self, mapped_manifest, normalized_manifest, provider, mapped_bytes, normalized_bytes):
        from .bundle import _json, _sibling, _require
        paths = [Path(mapped_manifest).absolute(), Path(normalized_manifest).absolute()]
        manifests = [mapped_bytes, normalized_bytes]
        _require(all(not path.is_symlink() and path.read_bytes() == original
                     for path, original in zip(paths, manifests)),
                 "A generation manifest changed before sealing")
        mapped, normalized = map(_json, manifests)
        files = [( _sibling(paths[0].parent.resolve(), mapped[key]["name"]), mapped[key]["sha256"].lower())
                 for key in ("file", "source_index")]
        files.append((_sibling(paths[1].parent.resolve(), normalized["file"]["name"]), normalized["file"]["sha256"].lower()))
        self.proof = (paths, manifests, files, normalized["file"]["record_count"])
        self.provider = provider

    def replay(self, mapped_manifest, normalized_manifest, provider, cancel):
        from .bundle import _require, _file_digest, _sibling, _cancelled, CommonInput
        from .models import RoutedRecord
        from cerberus_engine.parsing.errors import freeze
        _require(not self.used and self.proof is not None and provider is self.provider,
                 "A verified generation handoff cannot be reused or change its provider")
        paths, manifests, files, expected = self.proof
        _require(paths == [Path(mapped_manifest).absolute(), Path(normalized_manifest).absolute()],
                 "The verified generation belongs to different bundles")
        self.used = True

        def check():
            for path, original in zip(paths, manifests):
                _require(not path.is_symlink() and path.read_bytes() == original,
                         "A verified generation manifest changed")
            for path, digest in files:
                _sibling(path.parent.resolve(), path.name)
                _require(_file_digest(path, cancel) == digest, "A verified generation input changed")
        check()
        count = 0
        for item in self.spool.replay():
            _cancelled(cancel)
            count += 1
            yield CommonInput(freeze(item["source"]), RoutedRecord(item["row"],
                tuple(item["common_records"][index] for index in item["direct_indices"]), tuple(item["common_records"]),
                tuple(item["common_bases"]), item["counts"]))
        _require(count == expected, "Verified generation record count changed")
        check()


@contextmanager
def verified_common_handoff(directory=None):
    """Keep private, integrity-checked projections alive until load exhaustion."""
    from .bundle import _VerifiedSpool
    if _ACTIVE.get() is not None:
        raise ValueError("Verified Common handoffs cannot be nested")
    with _VerifiedSpool(directory) as spool:
        state = _Generation(spool)
        token = _ACTIVE.set(state)
        try:
            yield
        finally:
            _ACTIVE.reset(token)
            if state.spool is not spool:
                state.spool.close()
