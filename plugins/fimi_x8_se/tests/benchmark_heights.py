"""Read-only height-witness coverage check for an existing sealed mapping.

python -m plugins.fimi_x8_se.tests.benchmark_heights --results-root PATH
No databases or artifacts are written. Inspect a bounded sample per BOX file.
"""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from plugins.fimi_x8_se.loading.box_evidence import BoxBootEvidence
from plugins.fimi_x8_se.loading.handoff import _published_path
from plugins.fimi_x8_se.loading.height_evidence import BoxHeightEvidence
from plugins.fimi_x8_se.loading.serialization import _load
from plugins.fimi_x8_se.normalization.normalizer import _validate
from plugins.fimi_x8_se.normalization.validation import BOX_POSITION, _identity


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results-root", type=Path, required=True)
    parser.add_argument("--sample-per-file", type=int, default=64)
    args = parser.parse_args()
    if args.sample_per_file < 1:
        parser.error("sample-per-file must be positive")
    root = args.results_root.resolve(strict=True)
    manifest = _load(_published_path(root, "manifest.json").read_text(encoding="utf-8"))
    artifact = manifest["artifacts"]["mapped"]
    boot = BoxBootEvidence()
    heights = BoxHeightEvidence(boot)
    samples, counts, digest, count = [], Counter(), sha256(), 0
    with _published_path(root, artifact["path"]).open("rb") as stream:
        for line in stream:
            digest.update(line)
            count += 1
            if b'"platform":"aircraft"' not in line:
                continue
            row = _validate(_load(line.decode("utf-8")))
            boot.observe(row)
            heights.observe(row)
            if row["record_ref"]["structure"].get("record_structure") == BOX_POSITION:
                identity = _identity(row["record_ref"]["locator"])
                if counts[identity] < args.sample_per_file:
                    samples.append(row)
                    counts[identity] += 1
    if digest.hexdigest() != artifact["sha256"] or count != artifact["record_count"]:
        raise ValueError("Mapped artifact seal differs")
    found = [heights.for_row(row, None, None) for row in samples]
    receipts = [item for item in found if item is not None]
    print(json.dumps({"sealed_records": count, "box_files": len(boot.files),
                      "monotonic_files": sum(s["eligible"] and s["count"] >= 2 for s in boot.files.values()),
                      "indexed_height_ticks": sum(len(values) for values in heights.samples.values()),
                      "sampled_nav_records": len(samples), "witnessed_heights": len(receipts),
                      "max_time_apart_s": max((r["apart_s"] for r in receipts), default=None),
                      "height_range_m": [min((r["value_m"] for r in receipts), default=None),
                                         max((r["value_m"] for r in receipts), default=None)]}, indent=2))


if __name__ == "__main__":
    main()
