"""Offline replay: python benchmarks/aircraft_types.py ../base/pipeline/images.py

Use a baseline checkout with the same aircraft dictionary. Time only model
matching, excluding article loading, rendering and comparisons.
"""
import argparse
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from statistics import median
import sys
from time import perf_counter
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
import build
import images


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("--rounds", type=int, default=3)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("--rounds must be positive")

    after = images._aircraft_types_in_text
    samples = []

    def record(text, models=()):
        samples.append((text, tuple(models)))
        return after(*samples[-1])

    with patch.object(images, "_aircraft_types_in_text", record):
        articles = build.collect_articles()
    if not samples:
        raise RuntimeError("No model lookups recorded")
    print(f"{len(articles)} articles, {len(samples)} lookups")

    spec = spec_from_file_location("baseline_images", args.baseline)
    baseline = module_from_spec(spec)
    spec.loader.exec_module(baseline)
    if not images._types or baseline._types != images._types:
        parser.error("Baseline and candidate must use the same nonempty dictionary")
    before = baseline._aircraft_types_in_text
    for label, inputs in (("articles", samples), ("long miss", [("航班快訊" * 50000, ())])):
        times = {before: [], after: []}
        order = [before, after]
        reference = None
        for _ in range(args.rounds):
            for match in order:
                start = perf_counter()
                outputs = [match(*sample) for sample in inputs]
                times[match].append(perf_counter() - start)
                if reference is None:
                    reference = outputs
                elif outputs != reference:
                    raise AssertionError(f"{label}: aircraft types or order changed")
            order.reverse()
        old, new = median(times[before]), median(times[after])
        print(f"{label}: {old:.4f}s -> {new:.4f}s ({old / new:.2f}x)")


if __name__ == "__main__":
    main()
