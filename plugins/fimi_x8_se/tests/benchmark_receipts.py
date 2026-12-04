"""Read-only receipt verification benchmark against a sealed FIMI result.

python -m plugins.fimi_x8_se.tests.benchmark_receipts --results-root PATH
Recomputes source anchors; checks full artifact hashes/counts; samples playback
records per parser run. Does not open or write the Common DB or source evidence.
"""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
from time import perf_counter
from unittest.mock import patch

from plugins.fimi_x8_se.loading import app_clock
from plugins.fimi_x8_se.loading.handoff import _published_path
from plugins.fimi_x8_se.normalization import normalizer as norm


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results-root", type=Path, required=True)
    parser.add_argument("--sample-per-run", type=int, default=128)
    parser.add_argument("--repeat", type=int, default=2)
    args = parser.parse_args()
    if min(args.sample_per_run, args.repeat) <= 0:
        parser.error("sample-per-run and repeat must be positive")
    root = args.results_root.resolve(strict=True)
    manifest = norm._load_json(_published_path(root, "manifest.json").read_bytes())
    wanted = set()
    for source in manifest["inputs"]:
        for target in source["targets"]:
            if ".playback" in target["target"]["profile_id"]:
                span = manifest["record_ranges_by_parse_run"].get(target["parse_run_id"])
                if span and span["artifact"] == "mapped":
                    wanted.update(range(span["first_record_seq"], span["first_record_seq"] +
                                        min(span["count"], args.sample_per_run)))
    anchors = norm._Anchors({"android": 32, "ios": 5})
    rows, totals = [], {}
    for kind in ("mapped", "normalized"):
        artifact = manifest["artifacts"][kind]
        digest, count = sha256(), 0
        with _published_path(root, artifact["path"]).open("rb") as stream:
            for index, line in enumerate(stream):
                digest.update(line)
                count += 1
                if kind == "mapped":
                    if b'"platform":"android"' in line or b'"platform":"ios"' in line:
                        anchors.observe(norm._validate(norm._load_json(line)))
                elif index in wanted:
                    rows.append(norm._validate(norm._load_json(line)))
        if digest.hexdigest() != artifact["sha256"] or count != artifact["record_count"]:
            raise ValueError(f"{kind} artifact seal differs")
        totals[kind] = count
        print(json.dumps({"stage": "sealed_" + kind, "records": count}), flush=True)
    original = norm._app_time

    def previous(*positional, **options):
        options.pop("publish_evidence", None)
        return original(*positional, **options)

    samples, signatures, verified = {"before": [], "after": []}, set(), Counter()
    for iteration in range(args.repeat):
        for mode in (("before", "after") if iteration % 2 == 0 else ("after", "before")):
            verifier, digest, proofs, elapsed = app_clock.AppClockVerifier(anchors), sha256(), set(), 0
            with patch.object(app_clock, "_app_time", previous if mode == "before" else original):
                for row in rows:
                    start = perf_counter()
                    receipt = verifier.verify(row)
                    elapsed += perf_counter() - start
                    if receipt is None:
                        continue
                    verified[mode] += 1
                    key = receipt["proof"]["key"]
                    if key not in proofs:
                        digest.update(json.dumps(receipt["proof"], sort_keys=True).encode())
                        proofs.add(key)
                    digest.update(json.dumps([receipt["utc_s"], key, receipt["targets"]], sort_keys=True).encode())
            signatures.add(digest.hexdigest())
            samples[mode].append(elapsed)
            print(json.dumps({"stage": mode, "seconds": elapsed}), flush=True)
    assert len(signatures) == 1 and verified["before"] == verified["after"] > 0
    medians = {mode: median(values) for mode, values in samples.items()}
    print(json.dumps({"sealed_records": totals, "sampled_playback_records": len(rows),
                      "verified_receipts_per_run": verified["after"] // args.repeat,
                      "samples_seconds": samples, "median_seconds": medians,
                      "speedup": medians["before"] / medians["after"],
                      "identical_results": True, "result_sha256": next(iter(signatures))}, indent=2))


if __name__ == "__main__":
    main()
