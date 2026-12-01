"""Alternate previous and optimized FIMI hot paths; compare every result.

python -m plugins.fimi_x8_se.tests.benchmark_bulk_paths --repeat 3
The correspondence baseline is loaded read-only from a trusted local git ref.
Only temporary synthetic evidence is created; no user cases are opened.
"""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
import subprocess
from tempfile import TemporaryDirectory
from time import perf_counter
from types import ModuleType
from unittest.mock import patch

from plugins.fimi_x8_se.loading import app_clock
from plugins.fimi_x8_se.normalization import normalizer as norm
from plugins.fimi_x8_se.tests.correspondence_fixture import fixture
from plugins.fimi_x8_se.tests.test_bulk_paths import clock_rows


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--navigation-points", type=int, default=5000)
    parser.add_argument("--clock-pairs", type=int, default=200)
    parser.add_argument("--playback-records", type=int, default=2000)
    parser.add_argument("--baseline-ref", default="5718759")
    args = parser.parse_args()
    if min(args.repeat, args.clock_pairs, args.navigation_points) < 2 or args.playback_records < args.clock_pairs:
        parser.error("repeat, pairs, and navigation points must be >= 2; records must be >= pairs")
    root = Path(__file__).resolve().parents[3]
    path = "plugins/fimi_x8_se/normalization/flight_correspondence.py"
    source = subprocess.check_output(["git", "show", f"{args.baseline_ref}:{path}"], cwd=root).decode()
    previous = ModuleType("fimi_correspondence_benchmark_baseline")
    exec(compile(source, f"{args.baseline_ref}:{path}", "exec"), previous.__dict__)
    samples = {stage: {mode: [] for mode in ("before", "after")}
               for stage in ("correspondence", "receipt_verification", "normalization")}
    signatures = {stage: set() for stage in samples}
    spool_bytes = {}
    original_app_time, original_records, original_spool = norm._app_time, norm._normalize_records, norm.TemporaryFile

    def copy_proof(*positional, **options):
        options.pop("publish_evidence", None)
        return original_app_time(*positional, **options)

    def spool_records(*positional, **options):
        options.pop("replay", None)
        return original_records(*positional, **options)

    with TemporaryDirectory() as temporary:
        directory = Path(temporary)
        rows = clock_rows(args.clock_pairs, args.playback_records)
        mapped, final = directory / "mapped.jsonl", directory / "final.jsonl"
        mapped.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
        norm.normalize_jsonl(mapped, final, run_id="benchmark-run", anchor_tolerance_ms=1)
        normalized = [json.loads(line) for line in final.read_text(encoding="utf-8").splitlines()]
        anchors = norm._Anchors(1)
        for row in rows:
            anchors.observe(row)

        for iteration in range(args.repeat):
            for mode in (("before", "after") if iteration % 2 == 0 else ("after", "before")):
                collector, anchor = fixture(args.navigation_points)
                if mode == "before":
                    collector.__class__ = previous.FlightCorrespondence
                start = perf_counter()
                collector.confirm(anchor)
                samples["correspondence"][mode].append(perf_counter() - start)
                signatures["correspondence"].add(sha256(encoded({
                    "matches": sorted(collector.matches.items()), "sessions": sorted(collector.sessions.items()),
                    "rejected": collector.rejected})).hexdigest())

                verifier, digest, proofs, elapsed = app_clock.AppClockVerifier(anchors), sha256(), set(), 0
                with patch.object(app_clock, "_app_time", copy_proof if mode == "before" else original_app_time):
                    for row in normalized:
                        start = perf_counter()
                        receipt = verifier.verify(row)
                        elapsed += perf_counter() - start
                        if receipt is not None:
                            key = receipt["proof"]["key"]
                            if key not in proofs:
                                digest.update(encoded(receipt["proof"]))
                                proofs.add(key)
                            digest.update(encoded([receipt["utc_s"], key, receipt["targets"]]))
                samples["receipt_verification"][mode].append(elapsed)
                signatures["receipt_verification"].add(digest.hexdigest())

                written = [0]

                class CountedSpool:
                    def __init__(self, *positional, **options):
                        self.stream = original_spool(*positional, **options)

                    def __enter__(self):
                        return self

                    def __exit__(self, *error):
                        return self.stream.__exit__(*error)

                    def __getattr__(self, name):
                        return getattr(self.stream, name)

                    def __iter__(self):
                        return iter(self.stream)

                    def write(self, value):
                        written[0] += len(value.encode("utf-8"))
                        return self.stream.write(value)

                output = directory / f"{iteration}-{mode}.jsonl"
                with patch.object(norm, "TemporaryFile", CountedSpool), patch.object(
                        norm, "_normalize_records", spool_records if mode == "before" else original_records):
                    start = perf_counter()
                    norm.normalize_jsonl(mapped, output, run_id="benchmark-run", anchor_tolerance_ms=1)
                    samples["normalization"][mode].append(perf_counter() - start)
                signatures["normalization"].add(sha256(output.read_bytes()).hexdigest())
                spool_bytes[mode] = written[0]
    assert all(len(values) == 1 for values in signatures.values()), "Outputs changed between modes"
    medians = {stage: {mode: median(values) for mode, values in modes.items()}
               for stage, modes in samples.items()}
    print(json.dumps({"settings": vars(args), "samples_seconds": samples, "median_seconds": medians,
                      "speedup": {stage: values["before"] / values["after"] for stage, values in medians.items()},
                      "normalization_spool_bytes": spool_bytes, "identical_results": True,
                      "result_sha256": {stage: next(iter(values)) for stage, values in signatures.items()}}, indent=2))


if __name__ == "__main__":
    main()
